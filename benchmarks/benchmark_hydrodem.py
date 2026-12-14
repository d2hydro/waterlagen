"""Prepare, time and compare the offline 10 km HydroDEM benchmark."""

import argparse
import json
import logging
import platform
import re
import subprocess
from collections import Counter
from contextlib import ExitStack
from functools import wraps
from hashlib import file_digest, sha256
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

import numpy as np
import pandas as pd
import psutil
import pyogrio
import rasterio
import requests
from rasterio.features import rasterize
from rasterio.transform import from_origin
from rasterio.windows import Window, bounds as window_bounds
from shapely.geometry import box
from waterlagen.ahn import interpolate
from waterlagen.ahn.gti import verify_snapshot
from waterlagen.raster.grid import RasterGrid
from wswo_lagen.dem import gebouwen, productie as dem
from wswo_lagen.functioneel_landgebruik.paths import building_paths, source_path

CORES = {
    "stad": (101000, 422000, 111000, 432000),
    "land": (109000, 430000, 119000, 440000),
}


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _work_path(work: Path, *parts: str) -> Path:
    path = work.joinpath(*parts).resolve()
    if not path.is_relative_to(work):
        raise ValueError(f"Pad valt buiten de werkmap: {path}")
    return path


def _run_id(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", value):
        raise argparse.ArgumentTypeError(
            "Gebruik letters, cijfers, '-' of '_' voor de runnaam."
        )
    return value


def _prepare_area(
    name: str, bounds: tuple[int, int, int, int], work: Path, ahn: Path, bag: Path
) -> dict[str, object]:
    left, bottom, right, top = bounds
    core = box(*bounds)
    # HydroDEM reads one extra pixel on each side of its 250 m margin.
    buffered = box(left - 250.5, bottom - 250.5, right + 250.5, top + 250.5)
    sheets = pyogrio.read_dataframe(ahn, layer="bladen", bbox=buffered.bounds)
    assert sheets.geometry.union_all().covers(buffered)
    sheet_counts = Counter(
        map(int, sheets.loc[sheets.intersects(buffered), "generation"])
    )
    bag_path = bag / f"{name}-bag.gpkg"
    rows = pyogrio.read_dataframe(bag_path, layer="pand", columns=["identificatie"])
    assert rows.crs.to_epsg() == 28992 and rows.geometry.is_valid.all()
    rows = rows.sort_values("identificatie").reset_index(drop=True)
    assert rows.identificatie.is_unique
    rows["gebouw_id"] = np.arange(1, len(rows) + 1, dtype="uint32")
    rows["output_pair"] = name
    grid = RasterGrid.from_bounds(bounds, resolution=0.5, crs="EPSG:28992")
    tile = _work_path(work, "input", name, "functioneel_landgebruik.tif")
    tile.parent.mkdir(parents=True, exist_ok=True)
    ids_path, geometry_path = building_paths(tile)
    for path in (tile, source_path(tile), ids_path, geometry_path):
        if path.exists() or path.is_symlink():
            raise FileExistsError(path)
    pyogrio.write_dataframe(rows, geometry_path, layer="gebouwen")
    profile = dict(
        driver="GTiff",
        count=1,
        width=grid.width,
        height=grid.height,
        transform=from_origin(left, top, 0.5, 0.5),
        crs=28992,
        tiled=True,
        blockxsize=512,
        blockysize=512,
        compress="ZSTD",
        nodata=0,
    )
    burned_ids = set()
    with (
        rasterio.open(tile, "w", dtype="uint8", **profile) as landuse,
        rasterio.open(source_path(tile), "w", dtype="uint8", **profile) as sources,
        rasterio.open(ids_path, "w", dtype="uint32", **profile) as ids_ds,
    ):
        for dataset in (landuse, sources, ids_ds):
            dataset.update_tags(output_pair=name, building_context_m=6)
        for _, window in ids_ds.block_windows(1):
            candidates = rows.iloc[
                sorted(rows.sindex.query(box(*window_bounds(window, grid.transform))))
            ]
            shape = (int(window.height), int(window.width))
            ids = np.zeros(shape, dtype="uint32")
            if not candidates.empty:
                rasterize(
                    zip(candidates.geometry, candidates.gebouw_id, strict=True),
                    out=ids,
                    transform=ids_ds.window_transform(window),
                )
                burned_ids.update(map(int, np.unique(ids[ids > 0])))
            ids_ds.write(ids, 1, window=window)
            landuse.write(np.where(ids, 20, 78).astype("uint8"), 1, window=window)
            sources.write(np.where(ids, 10, 2).astype("uint8"), 1, window=window)
    return {
        "kern": bounds,
        "buffer": buffered.bounds,
        "bladen": dict(sheet_counts),
        "bag_sha256": _digest(bag_path),
        "bag_rijen": len(rows),
        "bag_geometrie_bereik": rows.total_bounds.tolist(),
        "bag_binnen_kern": int(rows.intersects(core).sum()),
        "panden_in_raster": len(burned_ids),
        "invoer_sha256": {
            p.name: _digest(p)
            for p in (tile, source_path(tile), ids_path, geometry_path)
        },
    }


class _StepTimes:
    def __init__(self) -> None:
        self.seconds = Counter()
        self.calls = Counter()
        self.stack = []

    def run(self, step, original, *args, **kwargs):
        frame = [perf_counter(), 0.0]
        self.stack.append(frame)
        try:
            return original(*args, **kwargs)
        finally:
            elapsed = perf_counter() - frame[0]
            self.seconds[step] += elapsed - frame[1]
            self.calls[step] += 1
            self.stack.pop()
            if self.stack:
                self.stack[-1][1] += elapsed

    def wrap(self, step, original):
        @wraps(original)
        def wrapped(*args, **kwargs):
            return self.run(step, original, *args, **kwargs)

        return wrapped


def _measure(area: str, run_id: str, work: Path, ahn: Path) -> None:
    tile = work / "input" / area / "functioneel_landgebruik.tif"
    target = _work_path(work, run_id, area)
    if platform.system() != "Windows":
        raise RuntimeError("De meting van peak_wset vereist Windows.")
    if not tile.is_file():
        raise FileNotFoundError(tile)
    if target.exists():
        raise FileExistsError(target)
    times = _StepTimes()
    instrumentation = (
        ("bron verifiÃ«ren", dem, ("verify_snapshot", "prepare_explicit_ahn")),
        (
            "panden en hoogteopslag",
            dem,
            (
                "_prepare_heights",
                "calculate_building_elevations",
                "_plan_tile_group",
                "_tile_building_heights",
                "_append_heights",
            ),
        ),
        ("interpolatie", interpolate, ("interpolate_masked",)),
        ("tegelbewerking", dem, ("_build_tiles", "_build_tile")),
        ("tegelrasters schrijven", dem, ("_write_tile",)),
        (
            "diagnostiek",
            dem,
            ("_refresh_tile_diagnostics", "_merge_diagnostics", "_check_coverage"),
        ),
        (
            "eindproducten schrijven",
            dem,
            ("_create_dem_vrt", "_publish_elevation_style", "create_float_dem"),
        ),
        ("eindproducten schrijven", dem.herkomst, ("publish_provenance",)),
    )
    windows = Counter()
    read = rasterio.io.DatasetReader.read

    def tracked_read(dataset, *args, **kwargs):
        if dataset.name == str(ahn):
            window = kwargs.get("window")
            size = None if window is None else (window.width, window.height)
            windows[str(size)] += 1
            return times.run("AHN lezen", read, dataset, *args, **kwargs)
        return read(dataset, *args, **kwargs)

    git_head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    code = [Path(module.__file__).resolve() for module in (dem, gebouwen)]
    fingerprints = {path.name: _digest(path) for path in code}
    ps = psutil.Process()
    start_rss = ps.memory_info().rss
    status = "mislukt"
    started = perf_counter()
    try:
        with ExitStack() as context:
            context.enter_context(rasterio.Env(GDAL_CACHEMAX=256 * 1024**2))
            context.enter_context(
                patch.object(rasterio.io.DatasetReader, "read", tracked_read)
            )
            context.enter_context(
                patch.object(
                    requests.Session,
                    "request",
                    side_effect=AssertionError("Netwerkverzoek"),
                )
            )
            for label, module, names in instrumentation:
                for name in names:
                    original = getattr(module, name, None)
                    if original is not None:
                        context.enter_context(
                            patch.object(module, name, times.wrap(label, original))
                        )
            started = perf_counter()
            result = times.run(
                "overige workflow",
                dem.bouw_dem_tiles,
                target,
                ahn_vrt_path=ahn,
                landuse_tiles=[tile],
                config=dem.DemConfig(),
                workers=1,
                building_workers=1,
            )
            assert result.is_file() and (target / "dem_complete.json").is_file()
            if fingerprints != {path.name: _digest(path) for path in code}:
                raise ValueError("Productcode is tijdens de meting gewijzigd")
            status = "gereed"
    finally:
        elapsed = perf_counter() - started
        report = {
            "status": status,
            "gebied": area,
            "run": run_id,
            "commit_bij_start": git_head,
            "productcode_sha256": fingerprints,
            "platform": platform.platform(),
            "python": platform.python_version(),
            "gdal": rasterio.__gdal_version__,
            "workers": 1,
            "building_workers": 1,
            "gdal_cache_bytes": 256 * 1024**2,
            "windows_bytes_rss_start": start_rss,
            "windows_peak_working_set_bytes": ps.memory_info().peak_wset,
            "totaal_seconden": elapsed,
            "seconden_per_stap_exclusief": dict(times.seconds),
            "aanroepen_per_stap": dict(times.calls),
            "ahn_vensters": dict(windows),
        }
        _work_path(work, f"{run_id}-{area}.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        print(json.dumps(report, indent=2), flush=True)


def _signature(raster):
    nodata = raster.nodata
    if nodata is not None and np.isnan(nodata):
        nodata = "NaN"
    return (
        raster.shape,
        raster.transform,
        raster.crs,
        raster.dtypes,
        raster.scales,
        raster.offsets,
        nodata,
        raster.units,
        raster.overviews(1),
    )


def _compare_raster(first: Path, second: Path, *, source_codes: bool = False) -> dict:
    pixels, masks = sha256(), sha256()
    counts = Counter()
    with rasterio.open(first) as left, rasterio.open(second) as right:
        assert _signature(left) == _signature(right), first.name
        if source_codes:
            assert left.colormap(1) == right.colormap(1), first.name
        for row in range(0, left.height, 256):
            window = Window(0, row, left.width, min(256, left.height - row))
            values = left.read(1, window=window)
            valid = left.read_masks(1, window=window)
            np.testing.assert_array_equal(
                values, right.read(1, window=window), err_msg=f"{first.name} {window}"
            )
            np.testing.assert_array_equal(
                valid,
                right.read_masks(1, window=window),
                err_msg=f"{first.name} {window}",
            )
            pixels.update(values.tobytes())
            masks.update(valid.tobytes())
            if source_codes:
                counts.update(
                    {i: int(n) for i, n in enumerate(np.bincount(values.ravel())) if n}
                )
    return {
        "pixels_sha256": pixels.hexdigest(),
        "masker_sha256": masks.hexdigest(),
        "broncodes": dict(counts),
    }


def _compare_heights(first: Path, second: Path) -> dict[str, int]:
    def load(path):
        frame = (
            pyogrio.read_dataframe(path, layer="gebouwen")
            .set_index("gebouw_id")
            .sort_index()
        )
        assert frame.index.is_unique and not frame.empty
        frame["geometry_wkb"] = frame.geometry.to_wkb()
        return frame.drop(columns="geometry"), frame.crs

    left, crs_left = load(first)
    right, crs_right = load(second)
    assert crs_left == crs_right
    pd.testing.assert_frame_equal(left, right, check_exact=True)
    return {"panden": len(left), "onopgelost": int(left.hoogte_m.isna().sum())}


def _compare_diagnostics(first: Path, second: Path) -> int:
    left = pyogrio.read_dataframe(first, layer="nodata")
    right = pyogrio.read_dataframe(second, layer="nodata")
    assert left.crs == right.crs
    pd.testing.assert_frame_equal(
        left.drop(columns="geometry").assign(geometry_wkb=left.geometry.to_wkb()),
        right.drop(columns="geometry").assign(geometry_wkb=right.geometry.to_wkb()),
        check_exact=True,
    )
    return len(left)


def _compare(area: str, first: str, second: str, work: Path) -> None:
    left, right = work / first / area, work / second / area
    report = {
        "gebied": area,
        "runs": [first, second],
        "gebouwhoogten": _compare_heights(
            left / "gebouwhoogten.gpkg", right / "gebouwhoogten.gpkg"
        ),
        "nodata_gpkg_records": _compare_diagnostics(
            left / "nodata.gpkg", right / "nodata.gpkg"
        ),
    }
    for name in (
        "dem.tif",
        "dem_bron.tif",
        "dem_float.tif",
        "dem.gti.gpkg",
        "dem_bron.gti.gpkg",
    ):
        report[name] = _compare_raster(
            left / name, right / name, source_codes=name == "dem_bron.tif"
        )
        print(f"{area}: {name} gelijk", flush=True)
    for path in sorted((left / "tiles").glob("*/*.tif")):
        relative = path.relative_to(left)
        report[str(relative)] = _compare_raster(path, right / relative)
    coverage = "dem_coverage.json"
    assert (left / coverage).read_bytes() == (right / coverage).read_bytes()
    _work_path(work, f"vergelijk-{area}.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, indent=2), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("--ahn", type=Path, required=True)
    prep.add_argument("--bag", type=Path, required=True)
    run = commands.add_parser("measure")
    run.add_argument("gebied", choices=CORES)
    run.add_argument("run", type=_run_id)
    check = commands.add_parser("compare")
    check.add_argument("gebied", choices=CORES)
    check.add_argument("eerste", type=_run_id)
    check.add_argument("tweede", type=_run_id)

    args = parser.parse_args()
    work = args.work.resolve()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if args.command == "prepare":
        ahn = args.ahn.resolve(strict=True)
        verify_snapshot(ahn)
        metadata = {"ahn": str(ahn), "ahn_sha256": _digest(ahn)}
        for area, bounds in CORES.items():
            metadata[area] = _prepare_area(area, bounds, work, ahn, args.bag.resolve())
        _work_path(work, "input.json").write_text(
            json.dumps(metadata, indent=2), encoding="utf-8"
        )
    elif args.command == "measure":
        metadata = json.loads((work / "input.json").read_text(encoding="utf-8"))
        ahn = Path(metadata["ahn"])
        if _digest(ahn) != metadata["ahn_sha256"]:
            raise ValueError(f"AHN-index gewijzigd: {ahn}")
        for name, signature in metadata[args.gebied]["invoer_sha256"].items():
            path = work / "input" / args.gebied / name
            if _digest(path) != signature:
                raise ValueError(f"Meetinvoer gewijzigd: {path}")
        _measure(args.gebied, args.run, work, ahn)
    else:
        _compare(args.gebied, args.eerste, args.tweede, work)


if __name__ == "__main__":
    main()
