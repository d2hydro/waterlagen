"""Reproduce the AHN-01 comparison in the Waterlagen Pixi environment."""

import argparse
import csv
import hashlib
import json
import logging
import platform
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from random import Random
from typing import TypeVar

import geopandas as gpd
import numpy as np
import psutil
import rasterio
from osgeo import gdal
from shapely.geometry import box

from scripts._benchmark_ahn_downloads import (
    REGION,
    Bounds,
    PeakMemory,
    Sheet,
    download_missing,
    published_sheets,
)
from scripts._benchmark_ahn_mosaics import (
    CRS,
    RESOLUTION,
    build_gti,
    build_vrt,
    check_hole,
    check_index,
    check_region,
    simulate_vrt,
)
from waterlagen import _geopandas as wgpd
from waterlagen import datastore, settings
from waterlagen.ahn import dekking
from waterlagen.bag.download import get_bag_features_from_wfs
from wswo_lagen.dem.config import DemConfig
from wswo_lagen.dem.gebouwen import aligned_window, calculate_building_elevations
from wswo_lagen.functioneel_landgebruik.rasteriseren import rasterize_features

LOG = logging.getLogger(__name__)
CASES = {
    "stad": (104500, 425000, 105000, 425500),
    "land": (115000, 434000, 117000, 436000),
}
LARGE_WINDOWS = (
    (104000, 425000, 106000, 427000),
    (110000, 429000, 115000, 434000),
)
T = TypeVar("T")


@dataclass(frozen=True)
class Timing:
    workload: str
    index: str
    seconds: float
    rss_start_bytes: int
    rss_peak_bytes: int


def _measure(
    results: list[Timing], workload: str, index: str, job: Callable[[], T]
) -> T:
    LOG.info("Meten %s (%s)", workload, index)
    with PeakMemory() as memory:
        start = time.perf_counter()
        result = job()
        seconds = time.perf_counter() - start
    results.append(
        Timing(workload, index, seconds, memory.start_bytes, memory.peak_bytes)
    )
    LOG.info("Gereed %s (%s): %.3f s", workload, index, seconds)
    return result


def _write_selection(root: Path, sheets: list[Sheet]) -> str:
    path = root / "bladen.csv"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["rd_locatie", "generatie", "blad", "url"])
        writer.writerows((s.location, s.generation, s.name, s.url) for s in sheets)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _building_case(
    root: Path, name: str, limits: Bounds, *, offline: bool
) -> tuple[gpd.GeoDataFrame, set[int], str]:
    path = root / f"{name}-bag.gpkg"
    if path.is_file():
        buildings = wgpd.read_file(path, layer="pand")
    elif offline:
        raise FileNotFoundError(f"BAG-uitsnede {name} ontbreekt: {path}")
    else:
        left, bottom, right, top = limits
        # Keep complete footprints and surrounding neighbours for donor exclusion.
        buildings = get_bag_features_from_wfs(
            (left - 200, bottom - 200, right + 200, top + 200)
        )
        buildings.to_file(path, layer="pand", index=False)
    buildings = buildings[["identificatie", "geometry"]].sort_values("identificatie")
    if buildings.empty or buildings.crs is None or buildings.crs.to_epsg() != 28992:
        raise ValueError(f"Ongeldige RD-panden voor {name}")
    if not buildings.identificatie.is_unique:
        raise ValueError(f"Dubbele BAG-identificaties in {name}")
    buildings["gebouw_id"] = np.arange(1, len(buildings) + 1, dtype="uint32")
    left, bottom, right, top = limits
    selected_geometry = buildings[buildings.intersects(box(*limits))]
    extent = selected_geometry.total_bounds
    if (
        extent[0] < left - 194
        or extent[1] < bottom - 194
        or extent[2] > right + 194
        or extent[3] > top + 194
    ):
        raise ValueError(f"Onvoldoende buurcontext voor volledige panden in {name}")
    transform = rasterio.transform.from_origin(left, top, RESOLUTION, RESOLUTION)
    ids = np.zeros(
        (round((top - bottom) / RESOLUTION), round((right - left) / RESOLUTION)),
        dtype="uint32",
    )
    rasterize_features(ids, selected_geometry, transform, value_column="gebouw_id")
    selected = {int(value) for value in np.unique(ids) if value}
    if not selected:
        raise ValueError(f"Geen pandcellen voor {name}")
    digest = hashlib.sha256()
    for identifier, geometry in zip(
        buildings.identificatie, buildings.geometry, strict=True
    ):
        digest.update(str(identifier).encode("utf-8"))
        digest.update(geometry.wkb)
    return buildings, selected, digest.hexdigest()


def _building_heights(
    path: Path, buildings: gpd.GeoDataFrame, selected: set[int]
) -> np.ndarray:
    with rasterio.open(path) as source:
        result = calculate_building_elevations(buildings, selected, source, DemConfig())
    return result[["hoogte_m", "zoekafstand_m", "donor_aantal"]].to_numpy()


def _open_index(path: Path) -> None:
    with rasterio.open(path) as source:
        if source.count != 1:
            raise ValueError(f"Onverwacht aantal banden: {path}")


def _read_windows(path: Path, windows: list[Bounds], *, boundless: bool) -> None:
    with rasterio.open(path) as source:
        for bounds in windows:
            window = aligned_window(bounds, source.transform)
            source.read(1, window=window, masked=True, boundless=boundless)


def _small_windows() -> list[Bounds]:
    rng = Random(148)
    windows = []
    for _ in range(96):
        x = rng.randrange(REGION[0] + 20, REGION[2] - 20)
        y = rng.randrange(REGION[1] + 20, REGION[3] - 20)
        windows.append((x - 8, y - 8, x + 8, y + 8))
    return windows + [
        (x - 8, 430992, x + 8, 431008) for x in range(101000, 120000, 1000)
    ]


def _compare_national(regional: Path, national: Path, bounds: list[Bounds]) -> None:
    """Verify equivalent reads inside the real region of each simulated index."""
    with rasterio.open(regional) as real, rasterio.open(national) as simulated:
        for limits in bounds:
            window = aligned_window(limits, real.transform)
            expected = real.read(1, window=window, masked=True, boundless=True)
            window = aligned_window(limits, simulated.transform)
            actual = simulated.read(1, window=window, masked=True, boundless=True)
            np.testing.assert_array_equal(actual.data, expected.data)
            np.testing.assert_array_equal(actual.mask, expected.mask)


def _benchmark(
    root: Path,
    region: dict[str, Sheet],
    national: dict[str, Sheet],
    *,
    repeats: int,
    offline: bool,
) -> dict:
    results: list[Timing] = []
    regional_dir = root / "regionaal"
    national_dir = root / "landelijk-gesimuleerd"
    regional_dir.mkdir(exist_ok=True)
    national_dir.mkdir(exist_ok=True)
    regional_vrt = regional_dir / "dtm.vrt"
    regional_gti = regional_dir / "dtm.gti.gpkg"
    national_vrt = national_dir / "dtm.vrt"
    national_gti = national_dir / "dtm.gti.gpkg"
    regional_sheets = list(region.values())
    national_sheets = list(national.values())
    jobs = (
        ("regionale opbouw", "VRT", lambda: build_vrt(regional_vrt, regional_sheets)),
        ("regionale opbouw", "GTI", lambda: build_gti(regional_gti, regional_sheets)),
        (
            "landelijke metadata",
            "VRT",
            lambda: simulate_vrt(national_vrt, regional_vrt, national_sheets),
        ),
        (
            "landelijke metadata",
            "GTI",
            lambda: build_gti(national_gti, national_sheets),
        ),
    )
    for _ in range(repeats):
        for workload, label, job in jobs:
            _measure(results, workload, label, job)
    national_bounds = (
        min(s.bounds[0] for s in national_sheets),
        min(s.bounds[1] for s in national_sheets),
        max(s.bounds[2] for s in national_sheets),
        max(s.bounds[3] for s in national_sheets),
    )
    check_index(national_gti, national_bounds)
    check_index(national_vrt, national_bounds)

    variants = [
        ("regionaal VRT", regional_vrt),
        ("regionaal GTI", regional_gti),
        ("landelijk VRT", national_vrt),
        ("landelijk GTI", national_gti),
    ]
    small = _small_windows()
    buildings_report = {}
    cases = {}
    for name, bounds in CASES.items():
        buildings, selected, digest = _building_case(
            root, name, bounds, offline=offline
        )
        cases[name] = (buildings, selected)
        buildings_report[name] = {
            "panden": len(selected),
            "inclusief_buren": len(buildings),
            "sha256": digest,
        }

    for trial in range(repeats):
        expected_heights: dict[str, np.ndarray] = {}
        ordered = variants if trial % 2 == 0 else list(reversed(variants))
        for label, path in ordered:
            _measure(results, "openen", label, lambda: _open_index(path))
            _measure(
                results,
                "kleine vensters",
                label,
                lambda: _read_windows(path, small, boundless=True),
            )
            _measure(
                results,
                "grote vensters",
                label,
                lambda: _read_windows(path, list(LARGE_WINDOWS), boundless=False),
            )
            for name, (buildings, ids) in cases.items():
                heights = _measure(
                    results,
                    f"HydroDEM {name}",
                    label,
                    lambda: _building_heights(path, buildings, ids),
                )
                np.testing.assert_array_equal(
                    heights, expected_heights.setdefault(name, heights)
                )
                buildings_report[name]["onopgelost"] = int(
                    np.isnan(heights[:, 0]).sum()
                )

    check = _measure(
        results,
        "validatie alle regionale cellen",
        "VRT en GTI",
        lambda: check_region(regional_gti, regional_vrt, regional_sheets, REGION),
    )
    _compare_national(regional_vrt, national_vrt, small)
    _compare_national(regional_gti, national_gti, small)
    check_hole(root / "ontbrekend-blad", region)
    return {
        "metingen": [asdict(result) for result in results],
        "indexbytes": {label: path.stat().st_size for label, path in variants}
        | {
            "regionaal VRT herkomst": regional_vrt.with_name("ahn_versie.vrt")
            .stat()
            .st_size
        },
        "checks": check,
        "panden": buildings_report,
        "vensters": {"klein": len(small), "groot": LARGE_WINDOWS},
        "landelijke_bladen": len(national),
        "landelijke_grenzen": national_bounds,
    }


def main() -> int:
    """Run the cache, runtime and content comparison with reproducible inputs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Map voor meetbestanden en tijdelijke indexen",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Gebruik uitsluitend aanwezige bronbestanden",
    )
    parser.add_argument(
        "--download-only",
        action="store_true",
        help="Meet downloads en controleer de broncache",
    )
    parser.add_argument(
        "--allow-32",
        action="store_true",
        help="Meet 32 workers als 16 meer dan 5%% sneller is dan 4 en 8",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=3,
        help="Aantal herhalingen van de index- en rekentests",
    )
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats moet positief zijn")
    if not settings.m_to_cm or settings.crs != CRS:
        parser.error("De benchmark vereist M_TO_CM=true en CRS=EPSG:28992")
    gdal.UseExceptions()
    if gdal.GetDriverByName("GTI") is None:
        parser.error("GDAL heeft geen GTI-driver")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    root = args.output.resolve()
    root.mkdir(exist_ok=True, parents=True)
    publications, national = published_sheets(datastore)
    region = {
        location: national[location]
        for location in sorted(dekking.required(box(*REGION), dekking.Product.AHN6_KM))
    }
    counts = dict(Counter(sheet.generation for sheet in region.values()))
    if counts != {5: 200, 6: 200}:
        raise ValueError(f"Verwacht 200 AHN5- en 200 AHN6-bladen: {counts}")
    report = {
        "datum_utc": datetime.now(UTC).isoformat(),
        "runtime": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "logische_cores": psutil.cpu_count(),
            "geheugen_bytes": psutil.virtual_memory().total,
            "gdal": gdal.VersionInfo("RELEASE_NAME"),
            "rasterio": rasterio.__version__,
            "rasterio_gdal": rasterio.__gdal_version__,
        },
        "regionale_grenzen": REGION,
        "generaties": counts,
        "publicaties": {
            generation: {
                "controle_utc": datetime.fromtimestamp(pub.checked, UTC).isoformat(),
                "etag": pub.etag,
                "url": pub.product.url,
            }
            for generation, pub in publications.items()
        },
        "selectie_sha256": _write_selection(root, list(region.values())),
    }
    reused, phases, advised, complete = download_missing(
        list(region.values()),
        allow_32=args.allow_32,
        offline=args.offline,
    )
    report["downloads"] = {
        "hergebruikt": reused,
        "gemeten": [asdict(phase) for phase in phases],
        "advies": advised,
        "gereed": complete,
    }
    if phases:
        (root / "download-meting.json").write_text(
            json.dumps(report["downloads"], indent=2), encoding="utf-8"
        )
    report_path = root / "benchmark.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    if not complete:
        return 1
    if not args.download_only:
        with rasterio.Env(GDAL_CACHEMAX=128 * 1024**2, GDAL_NUM_THREADS="1"):
            report.update(
                _benchmark(
                    root, region, national, repeats=args.repeats, offline=args.offline
                )
            )
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
