"""Meet definitieve NoData-cellen en leg de gaten ruimtelijk vast."""

from contextlib import ExitStack
from math import ceil
from pathlib import Path

import geopandas as gpd
import numpy as np
import pyogrio
import rasterio
from numpy.typing import NDArray
from rasterio.features import shapes
from rasterio.io import DatasetReader
from rasterio.windows import Window, bounds
from shapely import intersects_xy, prepare
from shapely.geometry import box, shape
from shapely.geometry.base import BaseGeometry
from tqdm.auto import tqdm

from waterlagen._crs import horizontal_crs, same_crs
from waterlagen._geopandas import read_file
from waterlagen.administratieve_gebieden import read_landsgrens
from waterlagen.raster.vrt import create_vrt_file
from wswo_lagen.quality import CellCounts, QualityFinding, RasterQuality, cell_counts

_ZONES = {
    1: "buiten_landgebied",
    2: "binnen_landgebied",
    3: "open_water",
    4: "overig_land",
}
_LAYER = "raster_nodata"


def _land_mask(
    land: BaseGeometry,
    grid: DatasetReader,
    window: Window,
) -> NDArray[np.bool_]:
    extent = box(*bounds(window, grid.transform))
    size = int(window.height), int(window.width)
    if land.covers(extent):
        return np.ones(size, dtype=bool)
    if not land.intersects(extent):
        return np.zeros(size, dtype=bool)
    transform = grid.window_transform(window)
    x = transform.c + (np.arange(size[1]) + 0.5) * transform.a
    y = transform.f + (np.arange(size[0]) + 0.5) * transform.e
    # Een celmiddelpunt op de grens telt mee bij landgebied.
    return intersects_xy(land, x[np.newaxis, :], y[:, np.newaxis])


def _missing(grid: DatasetReader, window: Window) -> NDArray[np.bool_]:
    values = grid.read(1, window=window, masked=True)
    return np.ma.getmaskarray(values) | ~np.isfinite(values.data)


def _require_same_grid(
    reference: DatasetReader, other: DatasetReader, *, horizontal: bool = False
) -> None:
    same = reference.crs == other.crs
    if horizontal and reference.crs is not None and other.crs is not None:
        same = horizontal_crs(reference.crs.to_wkt()) == horizontal_crs(
            other.crs.to_wkt()
        )
    if (reference.shape, reference.transform) != (
        other.shape,
        other.transform,
    ) or not same:
        raise ValueError(f"Rastergrids verschillen: {reference.name} en {other.name}")


def _write_gaps(path: Path, polygons: list[dict], grid: DatasetReader) -> None:
    frame = gpd.GeoDataFrame(
        polygons,
        geometry="geometry",
        crs=horizontal_crs(grid.crs.to_wkt()),
        columns=["zone", "cellen", "oppervlakte_m2", "verklaring", "geometry"],
    ).astype({"cellen": "int64", "oppervlakte_m2": "float64"})
    pyogrio.write_dataframe(
        frame,
        path,
        layer=_LAYER,
        driver="GPKG",
        geometry_type="Polygon",
        append=path.is_file(),
    )


def _copy_diagnostics(path: Path, target: Path) -> None:
    if not path.is_file():
        return
    data = read_file(path, layer="nodata")
    # Bewaar bronaanwijzingen in hun eigen laag. Interne bronpaden blijven in de run.
    fields = [
        key
        for key in ("bron", "categorie", "stap", "werking", "reden")
        if key in data.columns
    ]
    pyogrio.write_dataframe(
        data[[*fields, "geometry"]], target, layer="diagnostiek", driver="GPKG"
    )


def measure_raster_quality(
    raster: Path,
    land_boundary: Path,
    control: Path,
    *,
    float_dem: Path | None = None,
    water_tiles: list[Path] | None = None,
    water_codes: tuple[int, ...] = (),
    diagnostics: Path | None = None,
) -> tuple[RasterQuality, list[QualityFinding]]:
    """Meet het definitieve raster per blok en schrijf de werkelijke eindgaten."""
    is_dem = float_dem is not None
    if is_dem and (not water_tiles or not water_codes):
        raise ValueError(
            "HydroDEM vereist de gebruikte landgebruiktegels en watercodes"
        )
    with ExitStack() as stack:
        grid = stack.enter_context(rasterio.open(raster))
        if (
            grid.crs is None
            or not grid.crs.is_projected
            or grid.transform.b != 0
            or grid.transform.d != 0
            or grid.transform.a <= 0
            or grid.transform.e >= 0
        ):
            raise ValueError(
                "Kwaliteitscontrole vereist een noordgericht, geprojecteerd rastergrid"
            )
        _, to_metres = grid.crs.linear_units_factor
        cell_area = abs(grid.transform.a * grid.transform.e) * to_metres**2
        land = read_landsgrens(path=land_boundary)
        if land.empty or land.crs is None:
            raise ValueError("Landgebied heeft geen geometrie of CRS")
        land_crs = horizontal_crs(grid.crs.to_wkt())
        if not same_crs(land.crs, land_crs):
            land = land.to_crs(land_crs)
        polygon = land.geometry.make_valid().union_all()
        if polygon.is_empty or polygon.area <= 0:
            raise ValueError("Landgebied heeft geen oppervlakte")
        prepare(polygon)
        other = stack.enter_context(rasterio.open(float_dem)) if float_dem else None
        landuse = None
        if water_tiles is not None:
            vrt = create_vrt_file(
                control.with_name("controle_landgebruik.vrt"), files=water_tiles
            )
            landuse = stack.enter_context(rasterio.open(vrt))
            _require_same_grid(grid, landuse, horizontal=True)
        if other is not None:
            _require_same_grid(grid, other)
        totals = [0] * 5
        gaps = [0] * 5
        polygons = []
        block_height, block_width = grid.block_shapes[0]
        for _, window in tqdm(
            grid.block_windows(1),
            total=ceil(grid.height / block_height) * ceil(grid.width / block_width),
            desc="Kwaliteitscontrole eindraster",
            unit="blok",
        ):
            missing = _missing(grid, window)
            if other is not None and not np.array_equal(
                missing, _missing(other, window)
            ):
                raise ValueError(
                    "NoData-dekking wijkt af tussen dem.tif en dem_float.tif"
                )
            inside = _land_mask(polygon, grid, window)
            totals[1] += int(np.count_nonzero(~inside))
            totals[2] += int(np.count_nonzero(inside))
            gaps[1] += int(np.count_nonzero(missing & ~inside))
            gaps[2] += int(np.count_nonzero(missing & inside))
            zones = np.where(inside, 2, 1).astype("uint8")
            if landuse is not None:
                classes = landuse.read(1, window=window, masked=True)
                water = (
                    inside
                    & ~np.ma.getmaskarray(classes)
                    & np.isin(classes.data, water_codes)
                )
                totals[3] += int(np.count_nonzero(water))
                totals[4] += int(np.count_nonzero(inside & ~water))
                gaps[3] += int(np.count_nonzero(missing & water))
                gaps[4] += int(np.count_nonzero(missing & inside & ~water))
                zones[inside] = 4
                zones[water] = 3
            if not missing.any():
                continue
            for geometry, category in shapes(
                zones, mask=missing, transform=grid.window_transform(window)
            ):
                gap = shape(geometry)
                cells = round(gap.area * to_metres**2 / cell_area)
                polygons.append(
                    {
                        "zone": _ZONES[int(category)],
                        "cellen": cells,
                        "oppervlakte_m2": cells * cell_area,
                        "geometry": gap,
                        "verklaring": "Celmiddelpunt buiten landgebied"
                        if category == 1
                        else "Geen geldige eindwaarde. Zie diagnostiek voor eventuele bronaanwijzingen.",
                    }
                )
            if len(polygons) >= 10_000:
                _write_gaps(control, polygons, grid)
                polygons.clear()
        if polygons or not control.exists():
            _write_gaps(control, polygons, grid)
        if diagnostics is not None:
            _copy_diagnostics(diagnostics, control)

    def zone(code: int) -> CellCounts:
        return cell_counts(totals[code], gaps[code], cell_area)

    report = RasterQuality(
        cell_area_m2=cell_area,
        total=cell_counts(totals[1] + totals[2], gaps[1] + gaps[2], cell_area),
        inside_landgebied=zone(2),
        outside_landgebied=zone(1),
        open_water=zone(3) if is_dem else None,
        other_land=zone(4) if is_dem else None,
        same_dem_coverage=True if is_dem else None,
    )
    findings = (
        [
            QualityFinding(
                severity="warning",
                code="nodata_binnen_landgebied",
                message=f"{gaps[2]} NoData-cellen binnen landgebied.",
            )
        ]
        if gaps[2]
        else []
    )
    return report, findings
