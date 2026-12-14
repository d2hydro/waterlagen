"""Bereken de lokale afvoer per afwateringseenheid uit mm/dag."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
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


def local_supply(
    run: CompletedRun,
    constant: float | None,
    raster: Path | None,
    *,
    raster_percentage: float = 100.0,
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
    return measure_supply(units, constant, raster, raster_percentage=raster_percentage)


def measure_supply(
    units: gpd.GeoDataFrame,
    constant: float | None,
    raster: Path | None,
    *,
    raster_percentage: float = 100.0,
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
    flows, gaps = {}, {}
    with _open_discharge_raster(raster) as source:
        if source.crs == units.crs and not (source.transform.b or source.transform.d):
            for segment, geometry in zip(units.segment_id, units.geometry, strict=True):
                flows[segment], gaps[segment] = _integrate(
                    source, geometry, areas[segment]
                )
        else:
            # Laat GDAL een noordgerichte metergrid maken. Een ontbrekende
            # bronpixel blijft via het alfakanaal ook buiten de bronextent zichtbaar.
            with WarpedVRT(source, crs=units.crs, add_alpha=True) as grid:
                for segment, geometry in zip(
                    units.segment_id, units.geometry, strict=True
                ):
                    flows[segment], gaps[segment] = _integrate(
                        grid, geometry, areas[segment], alpha=True
                    )
    if raster_percentage != 100:
        factor = raster_percentage / 100
        flows = {
            segment: replace(flow, known=flow.known * factor)
            for segment, flow in flows.items()
        }
    return LocalSupply(flows, areas, gaps)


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
        areas = shapely.area(shapely.intersection(cells, clipped))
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
