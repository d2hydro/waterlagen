"""Bereken de lokale afvoer per afwateringseenheid uit mm/dag."""

import json
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from hashlib import sha256
from math import fsum, isfinite
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
import shapely
from pyproj import CRS
from rasterio.features import geometry_window, rasterize
from rasterio.vrt import WarpedVRT
from rasterio.windows import Window, transform
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from waterlagen._geopandas import read_file
from waterlagen.logger import get_logger

from .analysis_resources import raster_workers
from .pcraster import SUBCATCHMENTS_LAYER
from .specific_discharge import Flow
from .upstream_network import CompletedRun

logger = get_logger(__name__)
MM_DAY_M2_PER_M3_SECOND = 86_400_000


@contextmanager
def _open_discharge_raster(path: Path) -> Iterator[rasterio.DatasetReader]:
    message = (
        "Kies of exporteer het afvoerraster als GeoTIFF met één band "
        f"en een geldig CRS: {path}."
    )
    try:
        dataset = rasterio.open(path, driver="GTiff")
    except rasterio.errors.RasterioIOError as error:
        raise ValueError(message) from error
    with dataset:
        if dataset.count != 1 or dataset.crs is None:
            raise ValueError(message)
        yield dataset


def validate_discharge_raster(path: Path) -> None:
    """Controleer het formaat, de band en het CRS zonder rastercellen te lezen."""
    with _open_discharge_raster(path):
        pass


@dataclass(frozen=True)
class LocalSupply:
    flows: dict[int, Flow]
    area: dict[int, float]
    missing_area: dict[int, float]


# Verhoog de versie bij een andere integratiemethode of indeling van de gegevens.
_SUPPLY_VERSION = 1


def supply_cache_path(
    directory: Path, model_sha256: str, raster: dict[str, str]
) -> Path:
    """Deel de ongeschaalde uitkomst alleen binnen dezelfde analyse."""
    key = json.dumps([_SUPPLY_VERSION, model_sha256, raster], sort_keys=True).encode()
    return directory / f"bijdrage-{sha256(key).hexdigest()}.json"


def _write_supply(path: Path, supply: LocalSupply) -> None:
    rows = [
        (
            segment,
            flow.known,
            flow.unknown,
            flow.assumed,
            supply.area[segment],
            supply.missing_area[segment],
        )
        for segment, flow in supply.flows.items()
    ]
    content = json.dumps(rows, allow_nan=False, separators=(",", ":")).encode()
    digest = sha256(path.name.encode() + content).hexdigest()
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(digest.encode() + b"\n" + content)
    temporary.replace(path)


def _read_supply(path: Path) -> LocalSupply | None:
    try:
        digest, _, content = path.read_bytes().partition(b"\n")
    except FileNotFoundError:
        return None
    if digest != sha256(path.name.encode() + content).hexdigest().encode():
        print(
            "De tijdelijke lokale bijdrage is beschadigd of hoort bij andere invoer. "
            "De bijdrage wordt opnieuw berekend.",
            flush=True,
        )
        return None
    rows = json.loads(content)
    return LocalSupply(
        {
            key: Flow(value, unknown, assumed)
            for key, value, unknown, assumed, _, _ in rows
        },
        {row[0]: row[4] for row in rows},
        {row[0]: row[5] for row in rows},
    )


def local_supply(
    run: CompletedRun,
    constant: float | None,
    raster: Path | None,
    *,
    raster_percentage: float = 100.0,
    cache: Path | None = None,
) -> LocalSupply:
    """Lees de lokale polygonen en integreer de bijdrage over hun oppervlak."""
    units = read_file(run.units_path, layer=SUBCATCHMENTS_LAYER, columns=["segment_id"])
    if units.crs != run.network.crs or any(
        axis.unit_conversion_factor != 1 for axis in CRS(run.network.crs).axis_info
    ):
        raise ValueError(
            "Afwateringseenheden en netwerk vereisen hetzelfde CRS in meters."
        )
    if not units.segment_id.isin(run.network.segments.index).all():
        raise ValueError("Een afwateringseenheid verwijst naar een onbekend segment.")
    return measure_supply(
        units, constant, raster, raster_percentage=raster_percentage, cache=cache
    )


def measure_supply(
    units: gpd.GeoDataFrame,
    constant: float | None,
    raster: Path | None,
    *,
    raster_percentage: float = 100.0,
    cache: Path | None = None,
) -> LocalSupply:
    """Integreer mm/dag per segment en bepaal het oppervlak met ontbrekende bronterm."""
    if not isfinite(raster_percentage) or raster_percentage < 0:
        raise ValueError("Kies een eindig rasterpercentage van 0 of hoger.")
    if raster is None and raster_percentage != 100:
        raise ValueError("Een rasterpercentage vereist een afvoerraster.")
    if (constant is None) == (raster is None):
        raise ValueError("Kies precies één constante afvoer of afvoerraster.")
    if constant is not None and (not isfinite(constant) or constant < 0):
        raise ValueError(
            "De specifieke afvoer moet een eindig getal vanaf 0 mm/dag zijn."
        )

    supply = _read_supply(cache) if cache is not None and raster is not None else None
    if supply is None:
        if cache is not None and raster is not None:
            print("Bereken de lokale bijdrage van het afvoerraster.", flush=True)
        supply = _unscaled_supply(units, constant, raster)
        if cache is not None and raster is not None:
            _write_supply(cache, supply)
    else:
        print("Hergebruik de lokale bijdrage van het afvoerraster.", flush=True)
    if raster_percentage == 100:
        return supply
    factor = raster_percentage / 100
    return replace(
        supply,
        flows={
            segment: replace(flow, known=flow.known * factor)
            for segment, flow in supply.flows.items()
        },
    )


def _unscaled_supply(
    units: gpd.GeoDataFrame, constant: float | None, raster: Path | None
) -> LocalSupply:
    # De productie levert lokale polygonen, geen overlappende bovenstroomse totalen.
    # Meervoudige polygonen van hetzelfde segment worden voor de som verenigd.
    if units.segment_id.duplicated().any():
        units = units[["segment_id", units.geometry.name]].dissolve(
            by="segment_id", as_index=False
        )
    areas = {
        int(segment): float(area)
        for segment, area in zip(units.segment_id, units.area, strict=True)
    }
    if constant is not None:
        return LocalSupply(
            {
                segment: Flow(constant * area / MM_DAY_M2_PER_M3_SECOND)
                for segment, area in areas.items()
            },
            areas,
            {},
        )

    assert raster is not None
    logger.info("Integreer het afvoerraster per lokale afwateringseenheid: %s", raster)
    count = len(units)
    workers = min(raster_workers(), max(1, count // 250))
    records = [
        (segment, geometry, areas[segment])
        for segment, geometry in zip(areas, units.geometry, strict=True)
    ]
    if workers == 1:
        results = _integrate_part(raster, units.crs, records, progress=True)
    else:
        results = _parallel_integrate(raster, units.crs, records, workers)
    # Houd dezelfde optelvolgorde als bij serieel rekenen, ook na een snelle laatste portie.
    return LocalSupply(
        {key: results[key][0] for key in areas},
        areas,
        {key: results[key][1] for key in areas},
    )


def _parallel_integrate(raster, crs, records, workers):
    count = len(records)
    parts = workers * 4
    ordered = sorted(records, key=lambda row: row[2], reverse=True)
    results = {}
    print(f"Bereken {count} eenheden met {workers} processen.", flush=True)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(_integrate_part, raster, crs, ordered[i::parts])
            for i in range(parts)
        ]
        try:
            for future in as_completed(futures):
                results.update(future.result())
                print(f"{len(results)}/{count} eenheden verwerkt.", flush=True)
        except BaseException:
            for future in futures:
                future.cancel()
            raise
    return results


def _integrate_part(raster, crs, records, *, progress=False):
    """Een proces leest uitsluitend de eigen polygonen en opent het raster zelf."""
    results = {}
    with _open_discharge_raster(raster) as source:
        warped = source.crs != crs or bool(source.transform.b or source.transform.d)
        # Behoud ook bij een gedraaide bron de oorspronkelijke behandeling van ontbrekende cellen.
        with (
            WarpedVRT(source, crs=crs, add_alpha=True)
            if warped
            else nullcontext(source) as grid
        ):
            for index, (segment, geometry, area) in enumerate(records, 1):
                results[segment] = _integrate(grid, geometry, area, alpha=warped)
                if progress and (index % 1000 == 0 or index == len(records)):
                    print(f"{index}/{len(records)} eenheden verwerkt.", flush=True)
    return results


def _windows(window: Window):
    row0, column0 = int(window.row_off), int(window.col_off)
    row_end, column_end = row0 + int(window.height), column0 + int(window.width)
    for row in range(row0, row_end, 512):
        for column in range(column0, column_end, 512):
            yield Window(
                column, row, min(512, column_end - column), min(512, row_end - row)
            )


def _integrate(
    source: rasterio.DatasetReader | WarpedVRT,
    geometry: BaseGeometry,
    area: float,
    *,
    alpha: bool = False,
) -> tuple[Flow, float]:
    if area == 0:
        return Flow(), 0.0
    try:
        bounding_window = geometry_window(source, [geometry])
    except rasterio.errors.WindowError:
        return Flow(unknown=True), area

    known_areas, volume_terms = [], []
    for window in _windows(bounding_window):
        values = source.read(1, window=window, masked=True)
        valid = ~np.ma.getmaskarray(values)
        if alpha:
            valid &= source.read(source.count, window=window) != 0
        block_transform = transform(window, source.transform)
        block = Polygon(
            [
                block_transform * coordinate
                for coordinate in (
                    (0, 0),
                    (window.width, 0),
                    (window.width, window.height),
                    (0, window.height),
                )
            ]
        )
        clipped = geometry.intersection(block)
        if clipped.area <= 0 or not valid.any():
            continue
        first = values.data[valid][0]
        if (
            valid.all()
            and np.isfinite(first)
            and first >= 0
            and np.all(values.data == first)
        ):
            known_areas.append(clipped.area)
            volume_terms.append(first * clipped.area)
            continue

        covered = rasterize(
            [clipped],
            out_shape=values.shape,
            transform=block_transform,
            all_touched=True,
            dtype="uint8",
        )
        rows, columns = np.nonzero(valid & (covered != 0))
        left = block_transform.c + block_transform.a * columns
        top = block_transform.f + block_transform.e * rows
        cells = shapely.box(
            left, top + block_transform.e, left + block_transform.a, top
        )
        # Meet volledige cellen rechtstreeks aan hun hoeken, ook bij decimale
        # pixelmaten. Snijd alleen de overige cellen met de exacte polygoon.
        shapely.prepare(clipped)
        edge = ~shapely.contains_properly(clipped, cells)
        areas = shapely.area(cells)
        if edge.any():
            areas[edge] = shapely.area(shapely.intersection(cells[edge], clipped))
        data = values.data[rows, columns]
        used = areas > 0
        if np.any(used & (~np.isfinite(data) | (data < 0))):
            raise ValueError(
                "Het afvoerraster bevat negatieve of niet-eindige waarden binnen een afwateringseenheid."
            )
        known_areas.append(float(areas[used].sum()))
        volume_terms.append(float(np.dot(data[used].astype("float64"), areas[used])))

    missing = max(0.0, area - fsum(known_areas))
    if missing <= max(1e-8, area * 1e-10):
        missing = 0.0
    return Flow(fsum(volume_terms) / MM_DAY_M2_PER_M3_SECOND, missing > 0), missing
