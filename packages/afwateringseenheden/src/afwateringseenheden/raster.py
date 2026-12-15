"""Raster preparation for afwateringseenheden calculations."""

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.fill import fillnodata
from rasterio.transform import from_origin
from rasterio.warp import reproject
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry

from waterlagen import _geopandas as wgpd
from waterlagen import datastore as default_datastore
from waterlagen._crs import same_crs
from waterlagen.datastore import DataStore
from waterlagen.ahn.gti import verify_snapshot
from waterlagen.ahn.productie import default_ahn_mosaic, local_ahn_mosaic
from waterlagen.logger import get_logger
from waterlagen.raster.config import RasterOutputConfig
from waterlagen.raster.grid import RasterGrid
from waterlagen.settings import settings

from ._coverage import _coverage_mask, _landsgrens_version
from ._duiker_inbranding import _burn_counts, _read_burn_counts, _write_burn_counts
from ._resampling import _validate_dem_resampling
from .brandlagen import (
    _burn_signature,
    _optional_burn_raster,
    _prepare_brandlagen,
    _PreparedBrandlagen,
)
from .config import BrandlagenConfig
from .waternet import read_waternet, waternet_path

logger = get_logger(__name__)

DEM_FILENAME = "dem_2m.tif"
HYDROOBJECT_SEGMENT_FILENAME = "hydroobject_segment.tif"
BRANDBRON_FILENAME = "brandbron.tif"
COVERAGE_VERSION = "source_extents_v2"


@dataclass(frozen=True)
class WatersysteemRasters:
    """Paths to the aligned rasters prepared for one spatial square."""

    dem_path: Path
    hydroobject_segment_path: Path

    @property
    def brandbron_path(self) -> Path:
        """Winning burn sources, including HYDAMO, on the buffered DEM grid."""
        return self.dem_path.with_name(BRANDBRON_FILENAME)


def has_target_cells(segment_path: Path, dem_path: Path | None) -> bool:
    """Controleer of een segmentcel binnen de geldige dekking van het DEM valt."""
    with rasterio.open(segment_path) as segments:
        if dem_path is None:
            return any(
                np.any(segments.read(1, window=window, masked=True).filled(0))
                for _, window in segments.block_windows(1)
            )
        with rasterio.open(dem_path) as dem:
            if segments.shape != dem.shape or segments.transform != dem.transform:
                raise ValueError(
                    "Het segmentraster en hoogteraster liggen niet op hetzelfde raster."
                )
            for _, window in segments.block_windows(1):
                targets = segments.read(1, window=window, masked=True).filled(0)
                if not targets.any():
                    continue
                heights = dem.read(1, window=window, masked=True)
                valid = ~np.ma.getmaskarray(heights) & np.isfinite(heights.data)
                if np.any((targets != 0) & valid):
                    return True
    return False


def _write_brandbron(
    path: Path,
    sources: np.ndarray,
    grid: RasterGrid,
    legend: dict[int, str],
    signature: str,
) -> None:
    """Write a categorical source raster; -1 is outside valid DEM coverage."""
    output = RasterOutputConfig()
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        count=1,
        dtype="int32",
        nodata=-1,
        width=grid.width,
        height=grid.height,
        transform=grid.transform,
        crs=grid.crs,
        tiled=True,
        blockxsize=output.block_size,
        blockysize=output.block_size,
        compress="deflate",
    ) as target:
        target.write(sources, 1)
        target.set_band_description(1, "Winnende brandbron")
        target.update_tags(
            waterlagen_burn=signature, broncodes=json.dumps(legend, ensure_ascii=False)
        )
        factors = [
            factor
            for factor in output.overview_factors
            if min(grid.width, grid.height) // factor >= 1
        ]
        if factors:
            target.build_overviews(factors, Resampling.nearest)


def _validate_brandbron(path: Path, grid: RasterGrid, signature: str) -> None:
    with rasterio.open(path) as source:
        if (
            source.shape != (grid.height, grid.width)
            or source.transform != grid.transform
            or not same_crs(source.crs, grid.crs)
            or source.dtypes != ("int32",)
            or source.nodata != -1
            or source.tags().get("waterlagen_burn") != signature
        ):
            raise ValueError(f"Invalid brandbron raster: {path}")
        if not source.tags().get("broncodes"):
            raise ValueError(f"Missing brandbron legend: {path}")


def _temporary_raster_path(target_path: Path) -> Path:
    """Create an unused temporary GeoTIFF path beside its target."""
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=target_path.suffix,
        dir=target_path.parent,
    )
    os.close(descriptor)
    temporary_path = Path(temporary_name)
    temporary_path.unlink(missing_ok=True)
    return temporary_path


def _grid_for_square(
    ruimtelijk_vierkant: BaseGeometry,
    *,
    resolution_m: float,
) -> RasterGrid:
    """Create an exact raster grid for a square aligned to its requested resolution."""
    if ruimtelijk_vierkant.is_empty:
        raise ValueError("ruimtelijk_vierkant must not be empty")
    if resolution_m <= 0:
        raise ValueError("resolution_m must be greater than zero")

    minx, miny, maxx, maxy = ruimtelijk_vierkant.bounds
    width_m = maxx - minx
    height_m = maxy - miny
    if not np.isclose(width_m, height_m):
        raise ValueError("ruimtelijk_vierkant must have equal width and height")
    width = round(width_m / resolution_m)
    height = round(height_m / resolution_m)
    if width <= 0 or height <= 0:
        raise ValueError("ruimtelijk_vierkant must be larger than one raster cell")
    if not np.isclose(width * resolution_m, width_m) or not np.isclose(
        height * resolution_m,
        height_m,
    ):
        raise ValueError(
            "ruimtelijk_vierkant bounds must align with the requested resolution"
        )

    return RasterGrid(
        bounds=(minx, miny, maxx, maxy),
        resolution=resolution_m,
        crs=settings.crs,
        width=width,
        height=height,
        transform=from_origin(minx, maxy, resolution_m, resolution_m),
    )


def _nearest_dem_value(
    data: np.ndarray, donors: np.ndarray, row: int, col: int
) -> float:
    """Find the nearest donor using expanding windows, without a full-grid index.

    Call only with at least one donor. Stop when no cell outside the search
    window can be closer than the best donor found inside it.
    """
    height, width = data.shape
    radius = 1
    while True:
        row_start = max(0, row - radius)
        row_stop = min(height, row + radius + 1)
        col_start = max(0, col - radius)
        col_stop = min(width, col + radius + 1)
        donor_rows, donor_cols = np.nonzero(
            donors[row_start:row_stop, col_start:col_stop]
        )
        if donor_rows.size:
            donor_rows += row_start
            donor_cols += col_start
            distances_squared = (donor_rows - row) ** 2 + (donor_cols - col) ** 2
            nearest = int(np.argmin(distances_squared))
            entire_grid = (
                row_start == 0
                and row_stop == height
                and col_start == 0
                and col_stop == width
            )
            if distances_squared[nearest] <= radius**2 or entire_grid:
                return float(data[donor_rows[nearest], donor_cols[nearest]])
        radius *= 2


def _fill_dem_nodata(
    data: np.ndarray, coverage_mask: np.ndarray | None = None
) -> np.ndarray:
    """Fill only covered gaps, excluding outside cells as targets and donors.

    The inverse-distance method and full-grid search distance are unchanged.
    GDAL's mask marks outside cells as *not to be filled*; its NODATA option
    excludes their temporary sentinel from interpolation donors. Original finite
    values are restored exactly; only candidate cells change. If the masked
    search leaves gaps, use their nearest original finite donor within coverage.
    """
    valid_cells = np.isfinite(data)
    if coverage_mask is None:
        coverage_mask = np.ones(data.shape, dtype=bool)
    if coverage_mask.shape != data.shape:
        raise ValueError("coverage_mask must match the DEM shape")
    candidates = coverage_mask & ~valid_cells
    if not candidates.any():
        return data
    donors = coverage_mask & valid_cells
    if not donors.any():
        raise ValueError("DEM has no finite elevation values to fill NoData cells")

    max_search_distance = float(np.hypot(*data.shape))
    sentinel = float(np.finfo(np.float32).min)
    if np.any(data[valid_cells] <= sentinel):
        raise ValueError("DEM values conflict with the interpolation NoData sentinel")
    working = data.copy()
    outside = ~coverage_mask
    working[outside] = sentinel
    logger.info(
        "Interpolating %s covered DEM cells; excluding %s outside cells",
        int(candidates.sum()),
        int(outside.sum()),
    )
    filled_data = fillnodata(
        working,
        mask=~candidates,
        max_search_distance=max_search_distance,
        nodata=sentinel,
    )
    unfilled = candidates & (~np.isfinite(filled_data) | (filled_data == sentinel))
    remaining = int(unfilled.sum())
    if remaining:
        logger.info(
            "Filling %s remaining covered DEM cells from nearest original "
            "elevations within coverage",
            remaining,
        )
        for row, col in zip(*np.nonzero(unfilled)):
            filled_data[row, col] = _nearest_dem_value(data, donors, row, col)
    filled_data[valid_cells] = data[valid_cells]
    filled_data[outside] = data[outside]
    return filled_data


def _validate_source_coverage(
    source: rasterio.io.DatasetReader,
    grid: RasterGrid,
) -> None:
    """Check extents for standalone rasters and allow empty GTI tile windows."""
    if source.driver == "GTI" or not same_crs(source.crs, grid.crs):
        return
    if box(*source.bounds).intersects(box(*grid.bounds)):
        return
    raise ValueError(
        "Requested square "
        f"{grid.bounds} does not intersect AHN VRT extent {tuple(source.bounds)}"
    )


def _resample_dem(
    source: rasterio.io.DatasetReader,
    grid: RasterGrid,
    coverage_mask: np.ndarray | None = None,
    resampling: Resampling = Resampling.min,
) -> np.ndarray:
    """Resample DEM values and fill NoData only within full source raster extents."""
    _validate_source_coverage(source, grid)
    data = np.full((grid.height, grid.width), np.nan, dtype=np.float64)
    if coverage_mask is None:
        coverage_mask = _coverage_mask(source, grid)
    if not coverage_mask.any():
        return data
    reproject(
        source=rasterio.band(source, 1),
        destination=data,
        src_transform=source.transform,
        src_crs=source.crs,
        src_nodata=source.nodata,
        dst_transform=grid.transform,
        dst_crs=grid.crs,
        dst_nodata=np.nan,
        resampling=resampling,
    )
    # Resampling en rasteriseren kunnen een cel op de bronrand anders indelen.
    # Het dekkingsmasker is leidend, ook voor de donorcellen bij interpolatie.
    data[~coverage_mask] = np.nan
    return _fill_dem_nodata(data, coverage_mask)


def _features_in_project_crs(
    path: Path,
    *,
    layer_name: str,
    grid: RasterGrid,
    fid_as_index: bool = False,
) -> gpd.GeoDataFrame:
    """Read a watersysteem layer and normalize it to the raster CRS."""
    features = wgpd.read_file(
        path,
        layer=layer_name,
        bbox=grid.bounds,
        fid_as_index=fid_as_index,
    )
    if features.crs is None:
        raise ValueError(f"Layer '{layer_name}' has no CRS")
    if not same_crs(features.crs, grid.crs):
        features = features.to_crs(grid.crs)
    return features


def _rasterize_mask(features: gpd.GeoDataFrame, grid: RasterGrid) -> np.ndarray:
    """Rasterize non-empty geometries as a boolean mask on the target grid."""
    shapes = [
        (geometry, 1)
        for geometry in features.geometry
        if geometry is not None and not geometry.is_empty
    ]
    if not shapes:
        return np.zeros((grid.height, grid.width), dtype=bool)
    return rasterize(
        shapes,
        out_shape=(grid.height, grid.width),
        transform=grid.transform,
        fill=0,
        dtype=np.uint8,
        all_touched=False,
    ).astype(bool)


def _burn_depth_in_stored_units(burn_depth_m: float, *, scale: float) -> float:
    """Convert a physical burn depth in metres to the DEM storage units."""
    if not np.isfinite(burn_depth_m) or burn_depth_m < 0:
        raise ValueError("burn_depth_m must be finite and non-negative")
    if not np.isfinite(scale) or scale == 0:
        raise ValueError("DEM scale must be a finite, non-zero value")
    return burn_depth_m / scale


def _cast_dem_data(
    data: np.ndarray, *, dtype: str, nodata: float | None = None
) -> np.ndarray:
    """Cast elevations to source units, restoring declared NoData after burning."""
    target_dtype = np.dtype(dtype)
    if np.issubdtype(target_dtype, np.integer):
        limits = np.iinfo(target_dtype)
        rounded = np.rint(data)
        missing = ~np.isfinite(rounded)
        if missing.any():
            if nodata is None or not np.isfinite(nodata):
                raise ValueError(
                    "Integer DEM requires a finite NoData value outside coverage"
                )
            rounded[missing] = nodata
        if (rounded < limits.min).any() or (rounded > limits.max).any():
            raise ValueError(f"Burned DEM values do not fit in {target_dtype}")
        if nodata is not None and np.any((rounded == nodata) & ~missing):
            raise ValueError("Burned DEM values collide with NoData")
        return rounded.astype(target_dtype)
    float_limits = np.finfo(target_dtype)
    finite = np.isfinite(data)
    if np.any(np.abs(data[finite]) > float_limits.max):
        raise ValueError(f"Burned DEM values do not fit in {target_dtype}")
    result = data.astype(target_dtype)
    if nodata is not None and np.any((result == nodata) & finite):
        raise ValueError("Burned DEM values collide with NoData")
    if nodata is not None:
        result[~np.isfinite(result)] = nodata
    return result


def _dem_nodata(source: rasterio.io.DatasetReader) -> float | None:
    """Preserve source NoData, using NaN for floating-point DEMs without it."""
    nodata = source.nodata
    if nodata is None and np.issubdtype(np.dtype(source.dtypes[0]), np.floating):
        nodata = np.nan
    return nodata


def _dem_profile(source: rasterio.io.DatasetReader, grid: RasterGrid) -> dict:
    """Create a GeoTIFF profile that preserves the source DEM data type and nodata."""
    return {
        "driver": "GTiff",
        "count": 1,
        "dtype": source.dtypes[0],
        "nodata": _dem_nodata(source),
        "width": grid.width,
        "height": grid.height,
        "transform": grid.transform,
        "crs": grid.crs,
        "compress": source.profile.get("compress", "deflate"),
    }


def _write_dem(
    target_path: Path,
    *,
    data: np.ndarray,
    profile: dict,
    scales: tuple[float, ...],
    offsets: tuple[float, ...],
    landsgrens_version: str = "none",
    burn_signature: str = "",
    dem_resampling: str = "min",
) -> None:
    """Write a DEM while retaining its source scale and offset metadata."""
    with rasterio.open(target_path, "w", **profile) as destination:
        destination.scales = scales
        destination.offsets = offsets
        destination.update_tags(waterlagen_dem_resampling=dem_resampling)
        destination.update_tags(waterlagen_dem_coverage=COVERAGE_VERSION)
        destination.update_tags(waterlagen_dem_landsgrens=landsgrens_version)
        destination.update_tags(waterlagen_burn=burn_signature)
        destination.write(data, 1)


def _segment_raster(
    segments: gpd.GeoDataFrame,
    grid: RasterGrid,
) -> np.ndarray:
    """Rasterize hydroobject segment FIDs, reserving zero for cells without a segment."""
    if "afwateringsdoel" not in segments:
        raise ValueError("hydroobject_segment requires afwateringsdoel")
    segments = segments.loc[segments.afwateringsdoel.eq(True)]
    shapes = [
        (geometry, int(fid))
        for fid, geometry in zip(segments.index, segments.geometry)
        if geometry is not None and not geometry.is_empty
    ]
    if not shapes:
        return np.zeros((grid.height, grid.width), dtype=np.int32)
    return rasterize(
        shapes,
        out_shape=(grid.height, grid.width),
        transform=grid.transform,
        fill=0,
        dtype=np.int32,
        all_touched=False,
    )


def _write_segment_raster(
    target_path: Path, *, data: np.ndarray, grid: RasterGrid
) -> None:
    """Write one aligned hydroobject-segment identifier raster."""
    profile = {
        "driver": "GTiff",
        "count": 1,
        "dtype": "int32",
        "nodata": 0,
        "width": grid.width,
        "height": grid.height,
        "transform": grid.transform,
        "crs": grid.crs,
        "compress": "deflate",
    }
    with rasterio.open(target_path, "w", **profile) as destination:
        destination.write(data, 1)


def _validate_rasters(
    dem_path: Path,
    segment_path: Path,
    *,
    grid: RasterGrid,
    coverage_mask: np.ndarray | None = None,
) -> None:
    """Validate the grid and require finite elevations inside coverage only."""
    with rasterio.open(dem_path) as dem, rasterio.open(segment_path) as segment:
        for raster_path, dataset in ((dem_path, dem), (segment_path, segment)):
            if dataset.count != 1:
                raise ValueError(f"{raster_path} must contain exactly one band")
            if dataset.width != grid.width or dataset.height != grid.height:
                raise ValueError(
                    f"{raster_path} does not match the requested grid size"
                )
            if not same_crs(dataset.crs, grid.crs):
                raise ValueError(f"{raster_path} does not match the requested CRS")
            if dataset.transform != grid.transform:
                raise ValueError(
                    f"{raster_path} does not match the requested alignment"
                )
        values = dem.read(1, masked=True)
        missing = np.ma.getmaskarray(values) | ~np.isfinite(values.data)
        if coverage_mask is None:
            coverage_mask = np.ones(missing.shape, dtype=bool)
        if (missing & coverage_mask).any():
            raise ValueError(f"{dem_path} still contains NoData cells inside coverage")
        if (~missing & ~coverage_mask).any():
            raise ValueError(f"{dem_path} contains elevation values outside coverage")


def prepare_watersysteem_rasters(
    ruimtelijk_vierkant: BaseGeometry,
    *,
    burn_depth_m: float,
    ahn_vrt_path: Path | None = None,
    landsgrens_path: Path | None = None,
    watersysteem_path: Path | None = None,
    output_dir: Path | None = None,
    data_store: DataStore | None = None,
    resolution_m: float = 2.0,
    overwrite: bool = False,
    brandlagen: BrandlagenConfig | None = None,
    dem_resampling: str = "min",
) -> WatersysteemRasters:
    """Create aligned DEM, segment and winning-source rasters for one square.

    The AHN ``dtm_05`` terrain raster is resampled to a 2 by 2 metre grid by default.
    Missing elevation cells inside cached full source raster extents are filled
    with ``rasterio.fill.fillnodata`` using the original full-grid search
    distance. NoData outside all source extents is not offered for interpolation.
    With ``landsgrens_path``, source extents are limited to the national boundary.
    All NoData inside that coverage remains fillable, including at its edges.
    Gaps left by the masked interpolation use the nearest original finite
    elevation within coverage. Existing valid outputs are still reused.
    Outside cells are NoData and cannot be interpolation targets or donors.
    Primary and secondary hydroobjects are rasterized separately.
    The primary mask has priority, so its two-times burn depth is not added to
    the one-times secondary depth in overlapping cells. The companion segment
    raster stores GeoPackage feature IDs, with zero denoting no segment.

    Parameters
    ----------
    ruimtelijk_vierkant : shapely.geometry.base.BaseGeometry
        Square output extent in :data:`waterlagen.settings.settings.crs`. Its
        width and height must be equal and exactly divisible by ``resolution_m``.
    burn_depth_m : float
        Physical burn depth in metres. Primary hydroobjects are lowered by two
        times this value and secondary hydroobjects by one times this value.
    ahn_vrt_path : Path, optional
        Terrain raster. Defaults to the configured AHN4 source mosaic.
    watersysteem_path : Path, optional
        GeoPackage containing ``hydroobject_primair``,
        ``hydroobject_secundair``, and ``hydroobject_segment``. Defaults to
        ``datastore.afwateringseenheden_path / 'watersysteem.gpkg'``.
        With culvert preparation, ``hydroobject_primair`` already excludes
        culvert routes and internal lines of recognized culvert complexes;
        the full source layer is never burned. Only segments
        with ``afwateringsdoel=True`` supply targets, retaining their stored FIDs.
    landsgrens_path : Path, optional
        Bestuurlijke gebieden GeoPackage with the Dutch ``landgebied`` layer.
        Reprojected to the target CRS; pixel centres determine inclusion.
        No download is performed. None retains full source-extent coverage.
    output_dir : Path, optional
        Directory for ``dem_2m.tif`` and ``hydroobject_segment.tif``. Defaults
        to ``datastore.afwateringseenheden_path / 'rasters'``.
    data_store : waterlagen.datastore.DataStore, optional
        Datastore used for all default paths.
    dem_resampling : str, optional
        DEM warp method, default bilinear. Supported: nearest, bilinear, cubic,
        cubic_spline, lanczos, average, min, max, med, q1, q3. Changed methods
        regenerate cached rasters; missing legacy tags mean bilinear.
    resolution_m : float, optional
        Cell size in project-CRS metres, by default 2.
    overwrite : bool, optional
        Whether existing validated raster pairs are regenerated. With False,
        both existing valid outputs from this coverage policy are reused.
        Outputs with missing or outdated coverage metadata or a changed
        landsgrens source (path, modification time or size) or masking policy
        are regenerated.
    brandlagen : BrandlagenConfig, optional
        Local optional burn layers, checked for attribute and pixel conflicts
        before reading AHN elevations. Primary and secondary masks always win.
        Source or default changes invalidate the cached raster pair. A validated
        local snapshot is stored in ``output_dir/brandlagen_voorbereid.gpkg``.

    Returns
    -------
    WatersysteemRasters
        Paths to the validated DEM and hydroobject-segment GeoTIFFs.

    Side Effects
    ------------
    Writes both GeoTIFFs through temporary files beside their targets. Each
    completed temporary raster is validated before it atomically replaces its
    corresponding target.
    """
    _validate_dem_resampling(dem_resampling)
    data_store = data_store or default_datastore
    grid = _grid_for_square(ruimtelijk_vierkant, resolution_m=resolution_m)
    ahn_vrt_path = (
        local_ahn_mosaic(data_store, Path(ahn_vrt_path))
        if ahn_vrt_path is not None
        else default_ahn_mosaic(data_store)
    )
    verify_snapshot(ahn_vrt_path)
    watersysteem_path = Path(
        watersysteem_path or data_store.afwateringseenheden_path / "watersysteem.gpkg"
    )
    output_dir = Path(output_dir or data_store.afwateringseenheden_path / "rasters")
    prepared = _prepare_brandlagen(
        brandlagen, [grid], output_dir / "brandlagen_voorbereid.gpkg"
    )
    return _prepare_rasters(
        grid=grid,
        burn_depth_m=burn_depth_m,
        ahn_vrt_path=ahn_vrt_path,
        landsgrens_path=landsgrens_path,
        watersysteem_path=watersysteem_path,
        output_dir=output_dir,
        overwrite=overwrite,
        prepared=prepared,
        dem_resampling=dem_resampling,
    )


def _prepare_rasters(
    *,
    grid: RasterGrid,
    burn_depth_m: float,
    ahn_vrt_path: Path,
    landsgrens_path: Path | None,
    watersysteem_path: Path,
    output_dir: Path,
    overwrite: bool,
    prepared: _PreparedBrandlagen | None,
    dem_resampling: str = "min",
) -> WatersysteemRasters:
    """Apply already validated optional burns; used by independent tile workers."""
    resampling = _validate_dem_resampling(dem_resampling)
    dem_path = output_dir / DEM_FILENAME
    segment_path = output_dir / HYDROOBJECT_SEGMENT_FILENAME
    result = WatersysteemRasters(dem_path, segment_path)
    source_path = result.brandbron_path
    landsgrens_version = _landsgrens_version(landsgrens_path)
    burn_signature = _burn_signature(watersysteem_path, burn_depth_m, prepared)

    if (
        dem_path.exists()
        and segment_path.exists()
        and source_path.exists()
        and not overwrite
    ):
        with rasterio.open(dem_path) as existing:
            version = existing.tags().get("waterlagen_dem_coverage")
            boundary_version = existing.tags().get("waterlagen_dem_landsgrens", "none")
            previous_burn = existing.tags().get("waterlagen_burn")
            previous_method = existing.tags().get(
                "waterlagen_dem_resampling", "bilinear"
            )
        if (
            version == COVERAGE_VERSION
            and boundary_version == landsgrens_version
            and previous_burn == burn_signature
            and previous_method == dem_resampling
            and (
                not waternet_path(watersysteem_path, grid).exists()
                or _read_burn_counts([dem_path])[1]
            )
        ):
            with rasterio.open(ahn_vrt_path) as source:
                coverage = _coverage_mask(source, grid, landsgrens_path)
            _validate_rasters(dem_path, segment_path, grid=grid, coverage_mask=coverage)
            _validate_brandbron(source_path, grid, burn_signature)
            verify_snapshot(ahn_vrt_path)
            logger.info("Reusing validated watersysteem rasters in %s", output_dir)
            return result
        logger.info(
            "Regenerating rasters with changed DEM resampling, burn inputs or coverage metadata in %s",
            output_dir,
        )

    if not ahn_vrt_path.exists():
        raise FileNotFoundError(f"AHN raster not found: {ahn_vrt_path}")
    if not watersysteem_path.exists():
        raise FileNotFoundError(
            f"Watersysteem GeoPackage not found: {watersysteem_path}"
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    temporary_dem_path = _temporary_raster_path(dem_path)
    temporary_segment_path = _temporary_raster_path(segment_path)
    temporary_source_path = _temporary_raster_path(source_path)
    try:
        logger.info("Reading AHN raster %s for square %s", ahn_vrt_path, grid.bounds)
        with rasterio.open(ahn_vrt_path) as source:
            if source.crs is None:
                raise ValueError(f"AHN raster has no CRS: {ahn_vrt_path}")
            _validate_source_coverage(source, grid)
            coverage = _coverage_mask(source, grid, landsgrens_path)
            logger.info("Resampling DEM with %s", dem_resampling)
            dem_data = _resample_dem(source, grid, coverage, resampling)
            scale = source.scales[0]
            primary = _features_in_project_crs(
                watersysteem_path,
                layer_name="hydroobject_primair",
                grid=grid,
            )
            secondary = _features_in_project_crs(
                watersysteem_path,
                layer_name="hydroobject_secundair",
                grid=grid,
            )
            primary_mask = _rasterize_mask(primary, grid)
            secondary_mask = _rasterize_mask(secondary, grid)
            burn_depth = _burn_depth_in_stored_units(burn_depth_m, scale=scale)
            optional = _optional_burn_raster(prepared, grid)
            optional_values = optional.values / scale
            burn_values = np.where(
                primary_mask,
                -2 * burn_depth,
                np.where(secondary_mask, -burn_depth, optional_values),
            )
            source_codes = optional.sources.copy()
            source_codes[secondary_mask] = 2
            source_codes[primary_mask] = 1
            waternet = read_waternet(watersysteem_path, grid)
            excluded_targets = None
            waternet_legend: dict[int, str] = {}
            if waternet is not None:
                treatment, network_codes, excluded_targets, waternet_legend, shallow = (
                    waternet
                )
                active = treatment != 0
                network_depths = np.array([0, -2 * burn_depth_m, -burn_depth_m, 0, 0])
                burn_values[active] = network_depths[treatment[active]] / scale
                shallow_cells = treatment == 3
                burn_values[shallow_cells] = -shallow[shallow_cells] / scale
                source_codes[active] = network_codes[active]
                # Excluded HYDAMO routes remove that network's burn, but do not
                # veto an explicitly configured optional correction.
                excluded_burn = treatment == 4
                burn_values[excluded_burn] = optional_values[excluded_burn]
                source_codes[excluded_burn] = optional.sources[excluded_burn]
                del treatment, network_codes, waternet
            source_codes[~np.isfinite(dem_data)] = -1
            legend = {
                0: "Geen inbranding",
                1: "HYDAMO primair",
                2: "HYDAMO secundair",
                **optional.legend,
                **waternet_legend,
            }
            logger.info("Writing winning burn sources to %s", source_path)
            _write_brandbron(
                temporary_source_path, source_codes, grid, legend, burn_signature
            )
            del optional, optional_values, source_codes
            with np.errstate(over="ignore", invalid="ignore"):
                burned_values = dem_data + burn_values
            if np.any(np.isfinite(dem_data) & ~np.isfinite(burned_values)):
                raise ValueError(
                    "Burned DEM values overflow the elevation representation"
                )
            burned_dem = _cast_dem_data(
                burned_values,
                dtype=source.dtypes[0],
                nodata=source.nodata,
            )
            culvert_counts = _burn_counts(
                watersysteem_path, grid, dem_data, burned_dem, burn_signature
            )
            _write_dem(
                temporary_dem_path,
                data=burned_dem,
                profile=_dem_profile(source, grid),
                scales=source.scales,
                offsets=source.offsets,
                landsgrens_version=landsgrens_version,
                burn_signature=burn_signature,
                dem_resampling=dem_resampling,
            )

        logger.info("Rasterizing hydroobject_segment from %s", watersysteem_path)
        segments = _features_in_project_crs(
            watersysteem_path,
            layer_name="hydroobject_segment",
            grid=grid,
            fid_as_index=True,
        )
        segment_data = _segment_raster(segments, grid)
        if excluded_targets is not None:
            segment_data[excluded_targets] = 0
        _write_segment_raster(
            temporary_segment_path,
            data=segment_data,
            grid=grid,
        )
        logger.info("Validating watersysteem rasters for square %s", grid.bounds)
        _validate_rasters(
            temporary_dem_path,
            temporary_segment_path,
            grid=grid,
            coverage_mask=coverage,
        )
        _validate_brandbron(temporary_source_path, grid, burn_signature)
        verify_snapshot(ahn_vrt_path)
        temporary_source_path.replace(source_path)
        temporary_dem_path.replace(dem_path)
        temporary_segment_path.replace(segment_path)
        _write_burn_counts(culvert_counts, dem_path)
    except Exception:
        temporary_dem_path.unlink(missing_ok=True)
        temporary_segment_path.unlink(missing_ok=True)
        temporary_source_path.unlink(missing_ok=True)
        raise

    logger.info("Prepared watersysteem rasters in %s", output_dir)
    return result
