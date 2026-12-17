"""Tile orchestration for afwateringseenheden calculations."""

import json
import multiprocessing
from collections.abc import Collection, Iterable, Mapping
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, replace
from math import isclose, isfinite
from pathlib import Path
from time import perf_counter
from typing import Any, Literal

import geopandas as gpd
import pandas as pd
import rasterio
from shapely import get_parts, union_all
from shapely.geometry import GeometryCollection, box
from shapely.geometry.base import BaseGeometry

from waterlagen import _geopandas as wgpd
from waterlagen import datastore as default_datastore
from waterlagen._crs import format_crs, same_crs
from waterlagen._downloads import _temporary_path
from waterlagen._filesystem import replace_file
from waterlagen._geopackage import (
    write_geopackage_layer,
    write_geopackage_layer_atomically,
)
from waterlagen._run_logging import (
    console_progress,
    executor_logging,
    refresh_console_progress,
)
from waterlagen.datastore import DataStore
from waterlagen.ahn.gti import verify_snapshot
from waterlagen.ahn.productie import default_ahn_mosaic, local_ahn_mosaic
from waterlagen.logger import get_logger, tile_logging
from waterlagen.raster.tiles import (
    TILES_LAYER,
    Tile,
    _snap_bounds,
    _tile_id,
    read_tiles,
    tile_from_row,
)
from waterlagen.settings import settings

from ._coverage import _landsgrens_version
from ._duiker_inbranding import _read_burn_counts
from ._resampling import _validate_dem_resampling
from .brandlagen import _burn_signature, _prepare_brandlagen, _PreparedBrandlagen
from .config import DEFAULT_TILE_SIZE_M, BrandlagenConfig
from .model import VISPASSAGES_LAYER, append_model_data, read_model
from .pcraster import (
    SUBCATCHMENTS_FILENAME,
    SUBCATCHMENTS_GPKG_FILENAME,
    SUBCATCHMENTS_LAYER,
    SubcatchmentResult,
    calculate_subcatchments,
    require_pcraster,
)
from .raster import (
    BRANDBRON_FILENAME,
    WatersysteemRasters,
    _grid_for_square,
    _prepare_rasters,
    has_target_cells,
    prepare_watersysteem_rasters,
)
from .vispassages import recognize_model_vispassages
from .workflow import _network_run_dir

logger = get_logger(__name__)

# Numerical tolerance in square metres, not a minimum gap size.
_AREA_TOLERANCE = 0.0001
TILES_FILENAME = "tiles.gpkg"


@dataclass(frozen=True, slots=True)
class AfwateringseenhedenTileResult:
    """Result for one afwateringseenheden tile calculation.

    calculation_duration_seconds measures elapsed tile processing time,
    including reuse checks, but excluding pool queue time.
    Direct construction without calculation_buffer_m assumes no buffer.
    """

    tile: Tile
    output_dir: Path
    rasters: WatersysteemRasters | None
    subcatchments: SubcatchmentResult | None
    usable_subcatchments: gpd.GeoDataFrame
    has_boundary_issue: bool = False
    skipped_reason: str | None = None
    calculation_buffer_m: float = 0.0
    calculation_duration_seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class AfwateringseenhedenTilesResult:
    """Results and merged output from a tiled afwateringseenheden workflow."""

    output_dir: Path
    tile_results: tuple[AfwateringseenhedenTileResult, ...]
    merged_path: Path | None
    merged_subcatchments: gpd.GeoDataFrame
    boundary_issue_tile_ids: tuple[str, ...]
    skipped_tile_ids: tuple[str, ...]
    gap_additions: gpd.GeoDataFrame | None = None
    remaining_gaps: gpd.GeoDataFrame | None = None


@dataclass
class _GapDonor:
    tile_id: str
    calculation_geometry: BaseGeometry
    subcatchments: gpd.GeoDataFrame


@dataclass
class _GapCandidate:
    tile_id: str
    subcatchments: gpd.GeoDataFrame
    coverage_area: float
    boundary_distance: float


@dataclass
class _GapFillResult:
    additions: gpd.GeoDataFrame
    remaining: gpd.GeoDataFrame


@dataclass(frozen=True, slots=True)
class _TileJob:
    """Explicit paths and settings passed to one independent tile calculation."""

    tile: Tile
    output_dir: Path
    ahn_vrt_path: Path
    watersysteem_path: Path
    burn_depth_m: float
    tile_buffer_m: float
    resolution_m: float
    max_fill_depth_m: float
    overwrite: bool
    engine: Literal["pcraster"]
    crs: str
    random_seed: int | None
    landsgrens_path: Path | None = None
    brandlagen: _PreparedBrandlagen | None = None
    dem_resampling: str = "min"


def _validate_tile_inputs(
    gebied: BaseGeometry,
    *,
    tile_size_m: int,
    tile_buffer_m: float,
    origin_x: int,
    origin_y: int,
) -> None:
    if gebied.is_empty:
        raise ValueError("gebied must not be empty")
    if not isinstance(tile_size_m, int) or isinstance(tile_size_m, bool):
        raise TypeError("tile_size_m must be an integer")
    if tile_size_m <= 0:
        raise ValueError("tile_size_m must be greater than zero")
    if tile_buffer_m < 0:
        raise ValueError("tile_buffer_m must not be negative")
    if not isinstance(origin_x, int) or isinstance(origin_x, bool):
        raise TypeError("origin_x must be an integer")
    if not isinstance(origin_y, int) or isinstance(origin_y, bool):
        raise TypeError("origin_y must be an integer")


def _tiles_for_gebied(
    gebied: BaseGeometry,
    *,
    tile_size_m: int,
    origin_x: int,
    origin_y: int,
) -> tuple[Tile, ...]:
    xmin, ymin, xmax, ymax = _snap_bounds(
        gebied.bounds,
        tile_size_m=tile_size_m,
        origin_x=origin_x,
        origin_y=origin_y,
    )
    tiles = []
    for y in range(ymin, ymax, tile_size_m):
        for x in range(xmin, xmax, tile_size_m):
            geometry = box(x, y, x + tile_size_m, y + tile_size_m)
            if not geometry.intersects(gebied):
                continue
            tiles.append(
                Tile(
                    tile_id=_tile_id(x, y, x + tile_size_m, y + tile_size_m),
                    column=(x - origin_x) // tile_size_m,
                    row=(y - origin_y) // tile_size_m,
                    xmin=x,
                    ymin=y,
                    xmax=x + tile_size_m,
                    ymax=y + tile_size_m,
                )
            )
    if not tiles:
        raise ValueError("No tiles intersect gebied")
    return tuple(tiles)


def _select_tiles(
    tiles: Iterable[Tile],
    tile_ids: Collection[str] | None,
) -> tuple[Tile, ...]:
    selected = tuple(tiles)
    if tile_ids is None:
        return selected
    if isinstance(tile_ids, (str, bytes)):
        raise TypeError("tile_ids must be a collection of strings, not a string")

    requested = {str(tile_id) for tile_id in tile_ids}
    available = {tile.tile_id for tile in selected}
    missing = sorted(requested - available)
    if missing:
        labels = ", ".join(missing)
        raise ValueError(f"Unknown tile ID(s): {labels}")
    return tuple(tile for tile in selected if tile.tile_id in requested)


def _read_intersecting_tiles(
    tiles_path: Path,
    gebied: BaseGeometry,
) -> tuple[Tile, ...]:
    tiles = read_tiles(tiles_path)
    if tiles.empty:
        raise ValueError("Tile index is empty")
    if "geometry" not in tiles.columns:
        raise ValueError("Tile index is missing required column: geometry")
    selected = tiles[tiles.geometry.intersects(gebied)].copy()
    if selected.empty:
        raise ValueError("No tiles from the tile index intersect gebied")
    return tuple(tile_from_row(row) for _, row in selected.iterrows())


def _tile_geometry(tile: Tile) -> BaseGeometry:
    return box(*tile.bounds)


def _calculation_geometry(tile: Tile, *, tile_buffer_m: float) -> BaseGeometry:
    geometry = _tile_geometry(tile)
    if tile_buffer_m == 0:
        return geometry
    return geometry.buffer(tile_buffer_m, join_style="mitre")


def _has_segment_cells(rasters: WatersysteemRasters) -> bool:
    """Return whether any segment cell overlaps a valid DEM elevation."""
    return has_target_cells(rasters.hydroobject_segment_path, rasters.dem_path)


def _empty_like_subcatchments(
    subcatchments: gpd.GeoDataFrame | None,
) -> gpd.GeoDataFrame:
    if subcatchments is not None:
        return subcatchments.iloc[0:0].copy()
    return gpd.GeoDataFrame(
        {
            "segment_id": pd.Series(dtype="int64"),
            "segment_key": pd.Series(dtype="object"),
        },
        geometry=gpd.GeoSeries([], crs=None),
    )


def _read_existing_subcatchments(path: Path) -> gpd.GeoDataFrame | None:
    if not path.exists():
        return None
    try:
        return wgpd.read_file(path, layer=SUBCATCHMENTS_LAYER)
    except Exception as exc:
        logger.warning(
            "Existing afwateringseenheden tile output %s is invalid and will be replaced: %s",
            path,
            exc,
            exc_info=True,
        )
        return None


def _cached_buffer_m(job: _TileJob) -> float:
    """Read the actual buffer from the cached raster grid."""
    raster_path = job.output_dir / SUBCATCHMENTS_FILENAME
    if not raster_path.is_file():
        raise FileNotFoundError(f"Cannot verify cached tile buffer: {raster_path}")
    tolerance = job.resolution_m * 1e-6
    with rasterio.open(raster_path) as raster:
        resolution_matches = all(
            isclose(resolution, job.resolution_m, rel_tol=0, abs_tol=tolerance)
            for resolution in raster.res
        )
        if not same_crs(raster.crs, job.crs) or not resolution_matches:
            raise ValueError(
                f"Cached grid CRS or resolution differs in tile {job.tile.tile_id}"
            )
        bounds = raster.bounds
    distances = (
        job.tile.xmin - bounds.left,
        job.tile.ymin - bounds.bottom,
        bounds.right - job.tile.xmax,
        bounds.top - job.tile.ymax,
    )
    if distances[0] < 0 or not all(
        isfinite(distance)
        and isclose(distance, distances[0], rel_tol=0, abs_tol=tolerance)
        for distance in distances
    ):
        raise ValueError(
            f"Cached grid has an inconsistent buffer in tile {job.tile.tile_id}"
        )
    return distances[0]


def _polygonal_geometry(geometry: BaseGeometry) -> BaseGeometry:
    """Keep polygon parts, including those in nested geometry collections."""
    if geometry.geom_type in ("Polygon", "MultiPolygon"):
        return geometry
    if geometry.geom_type == "GeometryCollection":
        return union_all([_polygonal_geometry(part) for part in geometry.geoms])
    return GeometryCollection()


def _clean_polygon_geometries(subcatchments: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Remove line/point remnants without filling holes or moving polygon edges."""
    cleaned = subcatchments.loc[subcatchments.geometry.notna()].copy()
    cleaned.geometry = cleaned.geometry.map(_polygonal_geometry)
    return cleaned.loc[~cleaned.geometry.is_empty].reset_index(drop=True)


def _boundary_hits(
    subcatchments: gpd.GeoDataFrame,
    *,
    tile: Tile,
    tile_buffer_m: float,
    resolution_m: float,
) -> pd.Series:
    """Apply the same outer-boundary filter to core results and neighbour donors."""
    if tile_buffer_m == 0:
        return pd.Series(False, index=subcatchments.index)
    boundary_distance = max(tile_buffer_m - resolution_m, 0)
    boundary_geometry = (
        _tile_geometry(tile).buffer(boundary_distance, join_style="mitre").exterior
    )
    return subcatchments.geometry.intersects(boundary_geometry)


def _usable_subcatchments_for_tile(
    subcatchments: gpd.GeoDataFrame,
    *,
    tile: Tile,
    tile_buffer_m: float,
    resolution_m: float,
) -> tuple[gpd.GeoDataFrame, bool]:
    subcatchments = _clean_polygon_geometries(subcatchments)
    tile_geometry = _tile_geometry(tile)
    boundary_hits = _boundary_hits(
        subcatchments, tile=tile, tile_buffer_m=tile_buffer_m, resolution_m=resolution_m
    )

    boundary_issue = bool(
        subcatchments.loc[boundary_hits].geometry.intersects(tile_geometry).any()
    )
    usable = subcatchments.loc[~boundary_hits].copy()
    if usable.empty:
        return usable, boundary_issue

    clipped = gpd.clip(usable, tile_geometry)
    return _clean_polygon_geometries(clipped), boundary_issue


def _merge_subcatchments(
    subcatchments: Iterable[gpd.GeoDataFrame],
    *,
    gebied: BaseGeometry,
) -> gpd.GeoDataFrame:
    frames = [frame for frame in subcatchments if not frame.empty]
    if not frames:
        return gpd.GeoDataFrame(
            {
                "segment_id": pd.Series(dtype="int64"),
                "segment_key": pd.Series(dtype="object"),
            },
            geometry=gpd.GeoSeries([], crs=None),
        )

    combined = gpd.GeoDataFrame(
        pd.concat(frames, ignore_index=True),
        geometry="geometry",
        crs=frames[0].crs,
    )
    if combined.groupby("segment_key").segment_id.nunique().gt(1).any():
        raise ValueError("A segment_key has different segment_id values across tiles")
    merged = combined.dissolve(
        by="segment_key",
        as_index=False,
        aggfunc={"segment_id": "first"},
    )
    merged = gpd.clip(merged, gebied)
    merged = _clean_polygon_geometries(merged)
    return merged[["segment_id", "segment_key", "geometry"]].reset_index(drop=True)


def _gap_donor(
    result: AfwateringseenhedenTileResult, *, resolution_m: float
) -> _GapDonor:
    """Reuse the raw tile polygons, retaining their usable buffer portions."""
    if result.subcatchments is not None:
        raw = result.subcatchments.subcatchments
    else:
        raw = wgpd.read_file(
            result.output_dir / SUBCATCHMENTS_GPKG_FILENAME, layer=SUBCATCHMENTS_LAYER
        )
    raw = _clean_polygon_geometries(raw)
    boundary_hits = _boundary_hits(
        raw,
        tile=result.tile,
        tile_buffer_m=result.calculation_buffer_m,
        resolution_m=resolution_m,
    )
    return _GapDonor(
        tile_id=result.tile.tile_id,
        calculation_geometry=_calculation_geometry(
            result.tile, tile_buffer_m=result.calculation_buffer_m
        ),
        subcatchments=raw.loc[~boundary_hits].copy(),
    )


def _fill_gap(
    gap: BaseGeometry, donors: Collection[_GapDonor]
) -> tuple[list[gpd.GeoDataFrame], BaseGeometry]:
    """Prefer most coverage, then most distance from the edge, then tile ID."""
    gap = _polygonal_geometry(gap)
    if gap.is_empty:
        return [], gap
    candidates = []
    for donor in donors:
        if not donor.calculation_geometry.intersects(gap):
            continue
        clipped = _clean_polygon_geometries(gpd.clip(donor.subcatchments, gap))
        if clipped.empty:
            continue
        coverage = clipped.geometry.union_all()
        candidates.append(
            _GapCandidate(
                tile_id=donor.tile_id,
                subcatchments=clipped,
                coverage_area=coverage.area,
                boundary_distance=coverage.distance(
                    donor.calculation_geometry.boundary
                ),
            )
        )
    candidates.sort(
        key=lambda candidate: (
            -candidate.coverage_area,
            -candidate.boundary_distance,
            candidate.tile_id,
        )
    )

    remaining = gap
    additions = []
    for priority, candidate in enumerate(candidates, start=1):
        if remaining.is_empty:
            break
        selected = _clean_polygon_geometries(
            gpd.clip(candidate.subcatchments, remaining)
        )
        if selected.empty:
            continue
        coverage = selected.geometry.union_all()
        if abs(selected.area.sum() - coverage.area) > _AREA_TOLERANCE:
            raise ValueError(f"Overlapping subcatchments in donor {candidate.tile_id}")
        selected["bron_tegel"] = candidate.tile_id
        selected["keuzevolgorde"] = priority
        additions.append(selected)
        remaining = _polygonal_geometry(remaining.difference(coverage))
    return additions, remaining


def _fill_gaps_from_neighbours(
    merged: gpd.GeoDataFrame,
    *,
    tile_results: Collection[AfwateringseenhedenTileResult],
    gebied: BaseGeometry,
    resolution_m: float,
) -> _GapFillResult:
    """Fill only uncovered parts of selected cores; never replace existing assignments."""
    crs = merged.crs or settings.crs
    spatial_index = merged.sindex
    ordered_results = sorted(tile_results, key=lambda result: result.tile.tile_id)
    donor_cache: dict[str, _GapDonor] = {}
    additions = []
    remaining_rows = []
    gap_id = 0
    missing_area = 0.0
    for result in ordered_results:
        area = _tile_geometry(result.tile).intersection(gebied)
        indices = spatial_index.query(area, predicate="intersects")
        occupied = merged.iloc[indices].geometry.intersection(area).union_all()
        missing = area.difference(occupied)
        missing_area += missing.area
        gaps = [part for part in get_parts(missing) if part.area > 0]
        if not gaps:
            continue
        logger.info(
            "Checking gaps in tile %s: %.4f ha",
            result.tile.tile_id,
            missing.area / 10000,
        )
        donors = []
        for neighbour in ordered_results:
            if (
                neighbour.tile.tile_id == result.tile.tile_id
                or neighbour.skipped_reason is not None
            ):
                continue
            calculation_geometry = _calculation_geometry(
                neighbour.tile, tile_buffer_m=neighbour.calculation_buffer_m
            )
            if calculation_geometry.intersection(missing).area == 0:
                continue
            tile_id = neighbour.tile.tile_id
            if tile_id not in donor_cache:
                donor_cache[tile_id] = _gap_donor(neighbour, resolution_m=resolution_m)
            donor = donor_cache[tile_id]
            if not same_crs(donor.subcatchments.crs, crs):
                raise ValueError(f"Donor tile {tile_id} has a different CRS")
            donors.append(donor)
        tile_additions = []
        for gap in sorted(gaps, key=lambda geometry: geometry.bounds):
            gap_id += 1
            filled, remaining = _fill_gap(gap, donors)
            for frame in filled:
                frame["doel_tegel"] = result.tile.tile_id
                frame["gat_id"] = gap_id
                tile_additions.append(frame)
            if remaining.area > 0:
                remaining_rows.append(
                    {
                        "doel_tegel": result.tile.tile_id,
                        "gat_id": gap_id,
                        "opp_m2": remaining.area,
                        "geometry": _polygonal_geometry(remaining),
                    }
                )
        if tile_additions:
            combined = gpd.GeoDataFrame(
                pd.concat(tile_additions, ignore_index=True), crs=crs
            )
            coverage = combined.geometry.union_all()
            if coverage.intersection(occupied).area > _AREA_TOLERANCE:
                raise ValueError("Gap additions overlap existing subcatchments")
            if coverage.difference(area).area > _AREA_TOLERANCE:
                raise ValueError("Gap additions extend outside the selected area")
            additions.append(combined)
            logger.info(
                "Filled gaps in tile %s: %.4f ha",
                result.tile.tile_id,
                coverage.area / 10000,
            )
    if additions:
        added = gpd.GeoDataFrame(pd.concat(additions, ignore_index=True), crs=crs)
        if abs(added.area.sum() - added.geometry.union_all().area) > _AREA_TOLERANCE:
            raise ValueError("Gap additions overlap one another")
    else:
        added = gpd.GeoDataFrame(
            columns=[
                "segment_id",
                "segment_key",
                "bron_tegel",
                "keuzevolgorde",
                "doel_tegel",
                "gat_id",
                "geometry",
            ],
            geometry="geometry",
            crs=crs,
        )
    added["opp_m2"] = added.area
    remaining = gpd.GeoDataFrame(
        remaining_rows,
        columns=["doel_tegel", "gat_id", "opp_m2", "geometry"],
        geometry="geometry",
        crs=crs,
    )
    if abs(missing_area - added.area.sum() - remaining.area.sum()) > _AREA_TOLERANCE:
        raise ValueError("Gap filling changed the area balance")
    logger.info(
        "Gap filling complete: %.4f ha added, %.4f ha remain without a usable neighbour",
        added.area.sum() / 10000,
        remaining.area.sum() / 10000,
    )
    return _GapFillResult(added, remaining)


def _write_merged_subcatchments(
    output_path: Path,
    subcatchments: gpd.GeoDataFrame,
    *,
    watersysteem_path: Path | None = None,
    coverage: BaseGeometry | None = None,
    model_metadata: dict | None = None,
    vispassages: gpd.GeoDataFrame | None = None,
    culvert_codes: Mapping[str, str] | None = None,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = _temporary_path(output_path, suffix=".gpkg")
    try:
        write_geopackage_layer(
            subcatchments,
            temporary_path,
            layer_name=SUBCATCHMENTS_LAYER,
            mode="w",
        )
        written = wgpd.read_file(temporary_path, layer=SUBCATCHMENTS_LAYER)
        if len(written) != len(subcatchments) or not written.is_valid.all():
            raise ValueError(f"Invalid written layer {SUBCATCHMENTS_LAYER}")
        if not written.geom_type.isin(["Polygon", "MultiPolygon"]).all():
            raise ValueError(
                f"Non-polygon geometry in written layer {SUBCATCHMENTS_LAYER}"
            )
        if model_metadata is not None:
            if watersysteem_path is None or coverage is None:
                raise ValueError("A model requires a network and coverage")
            append_model_data(
                temporary_path,
                watersysteem_path,
                coverage,
                model_metadata,
                vispassages=vispassages,
                culvert_codes=culvert_codes,
            )
            read_model(temporary_path)
        temporary_path.replace(output_path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise


def _write_selected_tiles(output_dir: Path, tiles: Collection[Tile]) -> Path:
    """Write the selected core tiles with the matching result-folder names."""
    output_path = output_dir / TILES_FILENAME
    features = gpd.GeoDataFrame(
        {"tile_id": [tile.tile_id for tile in tiles]},
        geometry=[_tile_geometry(tile) for tile in tiles],
        crs=settings.crs,
    )
    temporary_path = _temporary_path(output_path, suffix=".gpkg")
    try:
        write_geopackage_layer(
            features,
            temporary_path,
            layer_name=TILES_LAYER,
            mode="w",
        )
        written = wgpd.read_file(temporary_path, layer=TILES_LAYER)
        if len(written) != len(features):
            raise ValueError("Written selected tile count does not match the selection")
        if written["tile_id"].tolist() != features["tile_id"].tolist():
            raise ValueError("Written selected tile IDs do not match the selection")
        if not written.geom_type.eq("Polygon").all() or not written.is_valid.all():
            raise ValueError("Written selected tiles must be valid polygons")
        temporary_path.replace(output_path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise
    logger.info("Wrote %s selected core tile(s) to %s", len(features), output_path)
    return output_path


def _matching_completion(path: Path, burn_signature: str, dem_resampling: str) -> bool:
    """Accept complete JSON identities or the historical bilinear signature."""
    try:
        contents = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    if contents == burn_signature:
        return dem_resampling == "bilinear"
    try:
        identity = json.loads(contents)
    except ValueError:
        return False
    return identity == {
        "burn_signature": burn_signature,
        "dem_resampling": dem_resampling,
    }


def _calculate_tile(job: _TileJob) -> AfwateringseenhedenTileResult:
    """Calculate a tile once with the configured buffer, or reuse its cached result."""
    tile = job.tile
    job.output_dir.mkdir(parents=True, exist_ok=True)
    calculation_buffer_m = job.tile_buffer_m
    existing_subcatchments = None
    burn_signature = _burn_signature(
        job.watersysteem_path, job.burn_depth_m, job.brandlagen
    )
    burn_manifest = job.output_dir / "subcatchments_burn.txt"
    current_burn = _matching_completion(
        burn_manifest, burn_signature, job.dem_resampling
    )
    dem_path = job.output_dir / "dem_2m.tif"
    waternet_manifest = (
        _network_run_dir(job.watersysteem_path)
        / "berekening"
        / "waterlopen_duikers"
        / "manifest.json"
    )
    if (
        current_burn
        and waternet_manifest.exists()
        and not _read_burn_counts([dem_path])[1]
    ):
        current_burn = False
    if current_burn:
        current_burn = False
        if dem_path.is_file():
            with rasterio.open(dem_path) as dem:
                current_burn = (
                    dem.tags().get("waterlagen_dem_resampling", "bilinear")
                    == job.dem_resampling
                )
    if not job.overwrite and current_burn:
        existing_subcatchments = _read_existing_subcatchments(
            job.output_dir / SUBCATCHMENTS_GPKG_FILENAME
        )
        if existing_subcatchments is not None:
            dem_path = job.output_dir / "dem_2m.tif"
            boundary_version = "none"
            if dem_path.exists():
                with rasterio.open(dem_path) as dem:
                    boundary_version = dem.tags().get(
                        "waterlagen_dem_landsgrens", "none"
                    )
            if boundary_version != _landsgrens_version(job.landsgrens_path):
                logger.info(
                    "Recalculating tile %s with changed landsgrens", tile.tile_id
                )
                existing_subcatchments = None
        if existing_subcatchments is not None:
            calculation_buffer_m = _cached_buffer_m(job)
            if not (job.output_dir / BRANDBRON_FILENAME).is_file():
                logger.info(
                    "Recalculating tile %s with missing burn-source raster",
                    tile.tile_id,
                )
                existing_subcatchments = None

    if existing_subcatchments is None:
        burn_manifest.unlink(missing_ok=True)
        logger.info(
            "Calculating afwateringseenheden tile %s with a %s m buffer",
            tile.tile_id,
            calculation_buffer_m,
        )
        calculation_geometry = _calculation_geometry(
            tile, tile_buffer_m=calculation_buffer_m
        )
        raster_options: dict[str, Any] = {
            "dem_resampling": job.dem_resampling,
            "burn_depth_m": job.burn_depth_m,
            "ahn_vrt_path": job.ahn_vrt_path,
            "landsgrens_path": job.landsgrens_path,
            "watersysteem_path": job.watersysteem_path,
            "output_dir": job.output_dir,
            "overwrite": job.overwrite,
        }
        if job.brandlagen is None:
            rasters = prepare_watersysteem_rasters(
                calculation_geometry, resolution_m=job.resolution_m, **raster_options
            )
        else:
            rasters = _prepare_rasters(
                grid=_grid_for_square(
                    calculation_geometry, resolution_m=job.resolution_m
                ),
                prepared=job.brandlagen,
                **raster_options,
            )
        if not _has_segment_cells(rasters):
            logger.info(
                "Skipping afwateringseenheden tile %s without hydroobject segments "
                "within valid DEM coverage",
                tile.tile_id,
            )
            return AfwateringseenhedenTileResult(
                tile=tile,
                output_dir=job.output_dir,
                rasters=rasters,
                subcatchments=None,
                usable_subcatchments=_empty_like_subcatchments(None),
                calculation_buffer_m=calculation_buffer_m,
                skipped_reason="no hydroobject_segment cells",
            )
        if job.random_seed is not None:
            require_pcraster().setrandomseed(job.random_seed)
        subcatchment_result = calculate_subcatchments(
            rasters,
            watersysteem_path=job.watersysteem_path,
            max_fill_depth_m=job.max_fill_depth_m,
            engine=job.engine,
        )
        subcatchments = subcatchment_result.subcatchments
        temporary_manifest = burn_manifest.with_suffix(".tmp")
        temporary_manifest.write_text(
            json.dumps(
                {
                    "burn_signature": burn_signature,
                    "dem_resampling": job.dem_resampling,
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        replace_file(temporary_manifest, burn_manifest)
    else:
        rasters = WatersysteemRasters(
            dem_path=job.output_dir / "dem_2m.tif",
            hydroobject_segment_path=job.output_dir / "hydroobject_segment.tif",
        )
        subcatchment_result = None
        subcatchments = existing_subcatchments
        logger.info("Reusing afwateringseenheden tile %s", tile.tile_id)

    usable_subcatchments, has_boundary_issue = _usable_subcatchments_for_tile(
        subcatchments,
        tile=tile,
        tile_buffer_m=calculation_buffer_m,
        resolution_m=job.resolution_m,
    )
    if has_boundary_issue:
        logger.warning(
            "Buffer of %s m may be insufficient for afwateringseenheden tile %s",
            calculation_buffer_m,
            tile.tile_id,
        )
    return AfwateringseenhedenTileResult(
        tile=tile,
        output_dir=job.output_dir,
        rasters=rasters,
        subcatchments=subcatchment_result,
        usable_subcatchments=usable_subcatchments,
        calculation_buffer_m=calculation_buffer_m,
        has_boundary_issue=has_boundary_issue,
    )


def _calculate_tile_worker(job: _TileJob) -> AfwateringseenhedenTileResult:
    """Open data in a separate process; keep worker logs in its own tile folder."""
    job.output_dir.mkdir(parents=True, exist_ok=True)
    settings.crs = job.crs
    with (
        tile_logging(
            job.output_dir / "workflow.log", namespaces=("afwateringseenheden",)
        ),
        rasterio.Env(
            GDAL_NUM_THREADS="1", VRT_NUM_THREADS="1", GDAL_CACHEMAX=256 * 1024 * 1024
        ),
    ):
        return _calculate_tile_timed(job)


def _calculate_tile_timed(job: _TileJob) -> AfwateringseenhedenTileResult:
    """Calculate one tile and retain its elapsed worker time."""
    started_at = perf_counter()
    result = _calculate_tile(job)
    duration_seconds = perf_counter() - started_at
    logger.info(
        "Calculated afwateringseenheden tile %s in %.1f s",
        job.tile.tile_id,
        duration_seconds,
    )
    return replace(result, calculation_duration_seconds=duration_seconds)


def _calculate_tiles_parallel(
    jobs: list[_TileJob], workers: int
) -> list[AfwateringseenhedenTileResult]:
    """Collect worker results in tile order; never merge a partially failed run."""
    if not jobs:
        return []
    results: dict[str, AfwateringseenhedenTileResult] = {}
    failures: dict[str, str] = {}
    worker_count = min(workers, len(jobs))
    logger.info(
        "%s tegels berekenen met %s processen",
        len(jobs),
        worker_count,
        extra={"terminal_step": True},
    )
    with (
        console_progress("Tegels berekenen", len(jobs), "tegels") as progress,
        refresh_console_progress(progress),
        ProcessPoolExecutor(
            max_workers=worker_count,
            mp_context=multiprocessing.get_context("spawn"),
            **executor_logging(),
        ) as executor,
    ):
        futures = {executor.submit(_calculate_tile_worker, job): job for job in jobs}
        for future in as_completed(futures):
            job = futures[future]
            try:
                result = future.result()
            except Exception as exc:
                failures[job.tile.tile_id] = str(exc)
                logger.exception("Failed afwateringseenheden tile %s", job.tile.tile_id)
                continue
            results[job.tile.tile_id] = result
            progress.update()
            logger.info(
                "Completed tile %s (%s/%s) in %.1f s, buffer %s m, boundary issue: %s, skipped: %s",
                job.tile.tile_id,
                len(results),
                len(jobs),
                result.calculation_duration_seconds,
                result.calculation_buffer_m,
                result.has_boundary_issue,
                result.skipped_reason,
            )
    if failures:
        details = "; ".join(
            f"{tile_id}: {error}" for tile_id, error in failures.items()
        )
        raise RuntimeError(
            f"Failed afwateringseenheden tiles; merged output not written: {details}"
        )
    return [results[job.tile.tile_id] for job in jobs]


def _run_tile_jobs(
    jobs: list["_TileJob"], workers: int, ahn_vrt_path: Path, watersysteem_path: Path
) -> list:
    """Calculate all tiles; one failure is re-raised, several are combined."""
    if workers > 1:
        for path in (ahn_vrt_path, watersysteem_path):
            if not path.is_file():
                raise FileNotFoundError(path)
        return _calculate_tiles_parallel(jobs, workers)
    tile_results = []
    failures = []
    errors = []
    with (
        console_progress("Tegels berekenen", len(jobs), "tegels") as progress,
        refresh_console_progress(progress),
    ):
        for job in jobs:
            try:
                tile_results.append(_calculate_tile_timed(job))
            except Exception as error:
                logger.exception("Failed afwateringseenheden tile %s", job.tile.tile_id)
                failures.append(f"{job.tile.tile_id}: {error}")
                errors.append(error)
            else:
                progress.update()
    if len(errors) == 1:
        raise errors[0]
    if failures:
        raise RuntimeError("Failed afwateringseenheden tiles: " + "; ".join(failures))
    return tile_results


def _merge_with_gap_fill(tile_results, output_area, resolution_m: float):
    """Merge usable tile results and add gap fills without changing coverage."""
    merged_subcatchments = _merge_subcatchments(
        (result.usable_subcatchments for result in tile_results),
        gebied=output_area,
    )
    gap_fill = _fill_gaps_from_neighbours(
        merged_subcatchments,
        tile_results=tile_results,
        gebied=output_area,
        resolution_m=resolution_m,
    )
    if not gap_fill.additions.empty:
        expected_area = merged_subcatchments.area.sum() + gap_fill.additions.area.sum()
        merged_subcatchments = _merge_subcatchments(
            [merged_subcatchments, gap_fill.additions], gebied=output_area
        )
        if abs(merged_subcatchments.area.sum() - expected_area) > _AREA_TOLERANCE:
            raise ValueError("Merging gap additions changed existing coverage")
    return merged_subcatchments, gap_fill


def _write_merged_outputs(
    merged_path: Path,
    merged_subcatchments: gpd.GeoDataFrame,
    gap_fill: _GapFillResult,
    watersysteem_path: Path,
    coverage: BaseGeometry,
    model_metadata: dict | None,
    culvert_codes: Mapping[str, str] | None = None,
):
    """Write control layers and the merged result with segment provenance.

    Returns the merged features and their path, or None when all tiles are empty.
    """
    control_path = merged_path.parent / "controle.gpkg"
    for layer, features in (
        ("aanvulling_buurtegels", gap_fill.additions),
        ("niet_toegewezen", gap_fill.remaining),
    ):
        write_geopackage_layer_atomically(
            features.set_crs(settings.crs),
            control_path,
            layer_name=layer,
            preserve_other_layers=True,
        )
    if merged_subcatchments.empty:
        logger.warning(
            "No merged afwateringseenheden written because all selected tiles are empty"
        )
        return merged_subcatchments, None
    if watersysteem_path.is_file():
        segments = wgpd.read_file(watersysteem_path, layer="hydroobject_segment")
        provenance = [
            name
            for name in (
                "bron_id",
                "waterbeheercode",
                "nen3610id",
                "globalid",
                "bronbestand",
                "bronlaag",
                "bron_fid",
            )
            if name in segments
        ]
        if provenance:
            merged_subcatchments = merged_subcatchments.merge(
                segments[["segment_key", *provenance]],
                on="segment_key",
                how="left",
                validate="many_to_one",
            )
    vispassages = None
    if model_metadata is not None:
        selection = recognize_model_vispassages(
            watersysteem_path,
            model_metadata,
            2**0.5 * model_metadata["parameters"]["resolution_m"],
        )
        vispassages = selection.routes
        write_geopackage_layer_atomically(
            selection.controls,
            control_path,
            layer_name=VISPASSAGES_LAYER,
            preserve_other_layers=True,
        )
    _write_merged_subcatchments(
        merged_path,
        merged_subcatchments,
        watersysteem_path=watersysteem_path,
        coverage=coverage,
        model_metadata=model_metadata,
        vispassages=vispassages,
        culvert_codes=culvert_codes,
    )
    logger.info(
        "Wrote merged afwateringseenheden with %s feature(s) to %s",
        len(merged_subcatchments),
        merged_path,
    )
    return merged_subcatchments, merged_path


def calculate_afwateringseenheden_tiles(
    gebied: BaseGeometry,
    *,
    burn_depth_m: float,
    ahn_vrt_path: Path | None = None,
    landsgrens_path: Path | None = None,
    watersysteem_path: Path | None = None,
    output_dir: Path | None = None,
    merged_output_path: Path | None = None,
    model_metadata: dict | None = None,
    culvert_codes: Mapping[str, str] | None = None,
    tiles_path: Path | None = None,
    data_store: DataStore | None = None,
    tile_ids: Collection[str] | None = None,
    tile_size_m: int = DEFAULT_TILE_SIZE_M,
    tile_buffer_m: float = 2000,
    origin_x: int = 0,
    origin_y: int = 0,
    resolution_m: float = 2.0,
    max_fill_depth_m: float = 50.0,
    overwrite: bool = False,
    engine: Literal["pcraster"] = "pcraster",
    workers: int = 1,
    clip_to_area: bool = True,
    random_seed: int | None = None,
    brandlagen: BrandlagenConfig | None = None,
    dem_resampling: str = "min",
) -> AfwateringseenhedenTilesResult:
    """Bereken per tegel welk gebied afwatert naar welk waterloopsegment.

    Parameters
    ----------
    gebied : shapely.geometry.base.BaseGeometry
        Gebied in het project-CRS. Elke tegel die dit gebied raakt, telt mee.
    burn_depth_m : float
        Inbranddiepte in meters bij het voorbereiden van de watersysteemrasters.
    ahn_vrt_path : Path, optional
        Terreinraster. Standaard wordt de AHN4-index uit de datastore gebruikt.
    landsgrens_path : Path, optional
        GeoPackage met de laag ``landgebied``. Begrenst de geldige hoogtes en
        de interpolatie, ook in de tegelbuffers. Zonder grens geldt de brondekking.
        Een gewijzigde grens vereist nieuwe tegelresultaten.
    watersysteem_path : Path, optional
        Voorbereid watersysteem als GeoPackage. Standaard afkomstig uit de datastore.
    output_dir : Path, optional
        Map voor de tegelresultaten. Standaard de map ``tiles`` onder
        ``datastore.afwateringseenheden_path``. In ``tiles.gpkg`` staat per
        kerntegel de ``tile_id``, tevens de naam van de bijbehorende map.
    merged_output_path : Path, optional
        Doelbestand voor de samengevoegde afwateringseenheden. Een geslaagde
        berekening met vlakken vervangt dit bestand, ook bij ``overwrite=False``.
        Daarnaast komen de lagen ``aanvulling_buurtegels`` en ``niet_toegewezen``
        in ``controle.gpkg``, ook als alle tegels leeg zijn. Zonder dit pad
        krijgt u de samengevoegde vlakken alleen als Python-resultaat.
    model_metadata : dict, optional
        Herkomst en rekeninstellingen van de basisrun. Hiermee worden het
        netwerk en de dekking samen met de afwateringseenheden gepubliceerd.
    culvert_codes : Mapping[str, str], optional
        Bekende beheerdercodes per bron-ID van de geselecteerde duikers.
        Het model bewaart alleen codes bij segmentverwijzingen. Bij weglaten
        kan een vastgelegd HyDAMO-bestand de codes leveren.
    tiles_path : Path, optional
        GeoPackage met een bestaand tegelrooster. Zonder dit bestand wordt een
        rooster gemaakt met ``tile_size_m``, ``origin_x`` en ``origin_y``.
    data_store : waterlagen.datastore.DataStore, optional
        Datastore voor de standaardpaden van invoer en uitvoer.
    tile_ids : Collection[str], optional
        Bereken alleen deze tegels binnen de gebiedsselectie.
    tile_size_m : int, optional
        Zijde van een kerntegel in meters bij het maken van een nieuw rooster.
    tile_buffer_m : float, optional
        Afstand in meters die rondom elke kerntegel wordt meegerekend.
    origin_x : int, optional
        X-coördinaat van de oorsprong van het nieuwe tegelrooster.
    origin_y : int, optional
        Y-coördinaat van de oorsprong van het nieuwe tegelrooster.
    resolution_m : float, optional
        Celgrootte van het rekenraster in meters.
    max_fill_depth_m : float, optional
        Maximale diepte in meters tot waar PCRaster laagtes mag opvullen.
    overwrite : bool, optional
        Bereken bestaande tegelrasters en afwateringseenheden opnieuw.
        Bij hergebruik gelden de buffer van het bestaande raster en dezelfde
        resolutie en hetzelfde CRS. Voor hergebruik van afwateringseenheden
        is naast het GeoPackage ook ``subcatchments.tif`` nodig.
        Kies een nieuwe uitvoermap als u met een andere buffer wilt rekenen.
    engine : {"pcraster"}, optional
        Rekenmethode voor de stroomrichting.
    workers : int, optional
        Aantal gelijktijdige rekenprocessen. Met één proces worden tegels na
        elkaar berekend. Start parallel rekenen vanuit een script met een
        ``if __name__ == "__main__":``-blok.
    clip_to_area : bool, optional
        Knip het eindresultaat op ``gebied``. Met ``False`` blijven de hele
        kerntegels behouden, zoals bij een productierun.
    random_seed : int, optional
        Positief startgetal voor PCRaster. Gebruik hetzelfde getal om nieuwe
        berekeningen te kunnen herhalen, ook bij meerdere workers. Een andere
        seed dwingt bij ``overwrite=False`` geen nieuwe berekening af.
    brandlagen : BrandlagenConfig, optional
        Extra lagen om in te branden. Bereid openbare bronnen vooraf voor met
        ``prepare_brand_sources`` en het HYDAMO-netwerk met ``prepare_waternet``
        op dezelfde rekenrasters. De functie gebruikt lokale bestanden.
        Gewijzigde brandbronnen, brandinstellingen of inbranddiepte vereisen
        nieuwe rasters en tegelresultaten.
    dem_resampling : str, optional
        Methode om AHN-hoogtes om te zetten naar het rekenraster. Standaard
        kiest ``min`` de laagste waarde. Andere opties zijn ``nearest``,
        ``bilinear``, ``cubic``, ``cubic_spline``, ``lanczos``, ``average``,
        ``max``, ``med``, ``q1`` en ``q3``. Hergebruik vereist dezelfde
        methode. Oudere tegelbestanden zonder methode gelden als ``bilinear``.

    Returns
    -------
    AfwateringseenhedenTilesResult
        ``merged_subcatchments`` bevat de afwateringsvlakken. Bekijk
        ``gap_additions`` voor de aanvulling uit buurtegels en ``remaining_gaps``
        voor de plekken die daarna nog open zijn. In ``boundary_issue_tile_ids``
        staan de tegels met een randprobleem vóór het aanvullen.

    Notes
    -----
    Een tegel wordt overgeslagen als er nergens een afwateringsdoel op een
    rastercel met een geldige hoogte ligt. Bij het samenvoegen worden open
    plekken waar mogelijk gevuld met al berekende vlakken uit buurtegels.
    Vlakken die de buitenrand van hun rekengebied raken, vallen daarbij af.
    """
    _validate_dem_resampling(dem_resampling)
    if not isinstance(workers, int) or isinstance(workers, bool):
        raise TypeError("workers must be an integer")
    if workers < 1:
        raise ValueError("workers must be at least 1")
    if random_seed is not None:
        if not isinstance(random_seed, int) or isinstance(random_seed, bool):
            raise TypeError("random_seed must be an integer or None")
        if random_seed < 1:
            raise ValueError("random_seed must be positive")
    _validate_tile_inputs(
        gebied,
        tile_size_m=tile_size_m,
        tile_buffer_m=tile_buffer_m,
        origin_x=origin_x,
        origin_y=origin_y,
    )
    data_store = data_store or default_datastore
    ahn_vrt_path = (
        local_ahn_mosaic(data_store, Path(ahn_vrt_path))
        if ahn_vrt_path is not None
        else default_ahn_mosaic(data_store)
    )
    verify_snapshot(ahn_vrt_path)
    watersysteem_path = Path(
        watersysteem_path or data_store.afwateringseenheden_path / "watersysteem.gpkg"
    )
    output_dir = Path(output_dir or data_store.afwateringseenheden_path / "tiles")
    output_dir.mkdir(parents=True, exist_ok=True)

    tiles = (
        _read_intersecting_tiles(Path(tiles_path), gebied)
        if tiles_path is not None
        else _tiles_for_gebied(
            gebied,
            tile_size_m=tile_size_m,
            origin_x=origin_x,
            origin_y=origin_y,
        )
    )
    selected_tiles = _select_tiles(tiles, tile_ids)
    if len({tile.tile_id for tile in selected_tiles}) != len(selected_tiles):
        raise ValueError("Selected tiles must have unique tile IDs")
    output_area = (
        gebied
        if clip_to_area
        else union_all([box(*tile.bounds) for tile in selected_tiles])
    )
    _write_selected_tiles(output_dir, selected_tiles)
    logger.info("Selected %s afwateringseenheden tile(s)", len(selected_tiles))

    grids = [
        _grid_for_square(
            _calculation_geometry(tile, tile_buffer_m=tile_buffer_m),
            resolution_m=resolution_m,
        )
        for tile in selected_tiles
    ]
    prepared = _prepare_brandlagen(
        brandlagen, grids, output_dir / "brandlagen_voorbereid.gpkg"
    )

    jobs = [
        _TileJob(
            tile=tile,
            output_dir=output_dir / tile.tile_id,
            ahn_vrt_path=ahn_vrt_path,
            landsgrens_path=landsgrens_path,
            watersysteem_path=watersysteem_path,
            burn_depth_m=burn_depth_m,
            tile_buffer_m=tile_buffer_m,
            resolution_m=resolution_m,
            max_fill_depth_m=max_fill_depth_m,
            overwrite=overwrite,
            engine=engine,
            crs=format_crs(settings.crs),
            random_seed=random_seed,
            brandlagen=prepared,
            dem_resampling=dem_resampling,
        )
        for tile in selected_tiles
    ]
    tile_results = _run_tile_jobs(jobs, workers, ahn_vrt_path, watersysteem_path)
    verify_snapshot(ahn_vrt_path)

    boundary_issue_tile_ids = [
        result.tile.tile_id for result in tile_results if result.has_boundary_issue
    ]
    skipped_tile_ids = [
        result.tile.tile_id
        for result in tile_results
        if result.skipped_reason is not None
    ]

    logger.info(
        "Tegelresultaten samenvoegen en afwateringseenheden schrijven",
        extra={"terminal_step": True},
    )
    merged_subcatchments, gap_fill = _merge_with_gap_fill(
        tile_results, output_area, resolution_m
    )
    merged_path = None
    if merged_output_path is not None:
        coverage = union_all(
            [
                _tile_geometry(result.tile)
                for result in tile_results
                if result.skipped_reason is None
            ]
        ).intersection(output_area)
        merged_subcatchments, merged_path = _write_merged_outputs(
            Path(merged_output_path),
            merged_subcatchments,
            gap_fill,
            watersysteem_path,
            coverage,
            model_metadata,
            culvert_codes,
        )

    return AfwateringseenhedenTilesResult(
        output_dir=output_dir,
        tile_results=tuple(tile_results),
        merged_path=merged_path,
        merged_subcatchments=merged_subcatchments,
        boundary_issue_tile_ids=tuple(boundary_issue_tile_ids),
        skipped_tile_ids=tuple(skipped_tile_ids),
        gap_additions=gap_fill.additions,
        remaining_gaps=gap_fill.remaining,
    )
