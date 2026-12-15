"""Lossless COG export of decoded DEM heights as Float32 metres."""

from math import ceil
from pathlib import Path
from uuid import uuid4

import numpy as np
import rasterio
from osgeo import gdal
from pyproj import CRS
from pyproj.crs import CompoundCRS
from tqdm.auto import tqdm

from waterlagen._filesystem import replace_file
from waterlagen.logger import get_logger
from waterlagen.raster.gti import MosaicTile, create_gti_file
from waterlagen.raster.vrt import create_cog_file

logger = get_logger(__name__)


def _validate_dem_metadata(path: Path, *, expected_scale: float | None = None) -> None:
    """Check height metadata, including scale preservation and the NAP datum."""
    with gdal.Open(str(path)) as dataset:
        if dataset.RasterCount != 1:
            raise ValueError("DEM must have exactly one height band")
        band = dataset.GetRasterBand(1)
        scale = band.GetScale()
        offset = band.GetOffset()
        if scale is None or not np.isfinite(scale) or scale <= 0:
            raise ValueError("DEM must declare a finite positive scale")
        if expected_scale is not None and scale != expected_scale:
            raise ValueError("DEM scale differs from the expected height scale")
        if offset is not None and not np.isfinite(offset):
            raise ValueError("DEM offset must be finite")
        if band.GetUnitType() != "m":
            raise ValueError("DEM must declare unit 'm' for decoded heights")
        crs = CRS.from_wkt(dataset.GetProjection())
        if not crs.is_compound or crs.sub_crs_list[-1] != CRS.from_epsg(5709):
            raise ValueError("DEM CRS must include NAP height (EPSG:5709)")


def nap_label_path(tile: Path) -> Path:
    """Return the NAP height label beside a stored DEM tile."""
    return tile.with_suffix(".nap.vrt")


def _nap_height_crs(crs: CRS) -> CRS:
    """Add NAP heights to a horizontal CRS; RD becomes RD + NAP (EPSG:7415)."""
    if crs.is_compound:
        return crs
    return CompoundCRS(
        name=f"{crs.name} + NAP height", components=[crs, CRS.from_epsg(5709)]
    )


def _label_nap_height(tile: Path, height_crs: CRS) -> Path:
    """Write a small VRT that labels a tile as NAP heights in metres.

    The label refers to the tile by its file name only, so it keeps working
    when the run folder moves. An unchanged label is left untouched.
    """
    if not tile.is_file():
        raise ValueError("ontbreekt")
    label = nap_label_path(tile)
    # Shorter than the tile's own temporary name, so long run folders still fit.
    temporary = tile.with_name(f".{uuid4().hex[:8]}.nap.vrt")
    try:
        with gdal.Translate(
            str(temporary), str(tile), format="VRT", outputSRS=height_crs.to_wkt()
        ) as dataset:
            dataset.GetRasterBand(1).SetUnitType("m")
        if f'relativeToVRT="1">{tile.name}<' not in temporary.read_text("utf-8"):
            raise ValueError(f"NAP-label verwijst niet relatief naar {tile.name}")
        if label.is_file() and label.read_bytes() == temporary.read_bytes():
            return label
        replace_file(temporary, label)
    except RuntimeError as error:
        raise ValueError(f"onleesbaar ({error})") from error
    finally:
        temporary.unlink(missing_ok=True)
    return label


def _create_dem_gti(target: Path, terrain: list[Path], buildings: list[Path]) -> Path:
    """Publish the DEM mosaic: floor levels over terrain, as NAP heights in metres.

    Parameters
    ----------
    target : pathlib.Path
        ``dem.gti.gpkg``; it is replaced only after all tiles are checked.
    terrain, buildings : list of pathlib.Path
        Stored terrain and floor-level tiles on the project grid. A valid floor
        level wins over the terrain, also when it is lower; its NoData cells
        keep the terrain.

    Returns
    -------
    pathlib.Path
        The mosaic, with the stored dtype, scale, offset and NoData of the tiles.
    """
    with rasterio.open(terrain[0]) as source:
        expected_scale = source.scales[0]
        height_crs = _nap_height_crs(CRS.from_wkt(source.crs.to_wkt()))
    # Tiles stay in the horizontal CRS. A GTI in RD + NAP would warp tiles in
    # RD and, with PROJ grids, shift every height by the geoid (about -0.44 m),
    # so each tile gets a label that only assigns RD + NAP.
    labels = {}
    problems = []
    for tile in [*terrain, *buildings]:
        try:
            labels[tile] = _label_nap_height(tile, height_crs)
            _validate_dem_metadata(labels[tile], expected_scale=expected_scale)
        except ValueError as error:
            problems.append(f"{tile}: {error}")
    if problems:
        message = "\n".join(
            [f"Tegelmozaïek {target.name} niet gepubliceerd:", *problems]
        )
        logger.error(message)
        raise ValueError(message)
    logger.info("Writing DEM mosaic (unit m, NAP datum) to %s", target)
    create_gti_file(
        target,
        [MosaicTile(labels[tile], priority=0) for tile in terrain]
        + [MosaicTile(labels[tile], priority=1) for tile in buildings],
        unit="m",
    )
    _validate_dem_metadata(target, expected_scale=expected_scale)
    return target


def elevation_bounds_m(path: Path) -> tuple[float, float] | None:
    """Find physical limits for the flat end colours of the elevation RAT."""
    with rasterio.open(path) as source:
        scale, offset = source.scales[0], source.offsets[0]
        if source.dtypes == ("int16",):
            limits = np.iinfo("int16")
            return limits.min * scale + offset, limits.max * scale + offset

        # Float storage limits are too far apart for QGIS to interpolate the
        # legend accurately. Scan only actual valid elevations.
        minimum, maximum = float("inf"), float("-inf")
        for _, window in source.block_windows(1):
            values = source.read(1, window=window, masked=True).compressed()
            finite = values[np.isfinite(values)]
            if finite.size:
                minimum = min(minimum, float(finite.min()))
                maximum = max(maximum, float(finite.max()))
        if minimum <= maximum:
            return minimum * scale + offset, maximum * scale + offset
    return None


def validate_float_dem(source_path: Path, float_path: Path) -> None:
    """Check the float grid, validity mask and decoded values block by block.

    Parameters
    ----------
    source_path, float_path : pathlib.Path
        Stored DEM and its Float32 export. Values may differ only by Float32
        rounding; the float raster must have identity scale and offset and
        declare unit ``m`` for the decoded heights.
    """
    with rasterio.open(source_path) as source, rasterio.open(float_path) as target:
        if (source.shape, source.transform, source.crs) != (
            target.shape,
            target.transform,
            target.crs,
        ) or (target.dtypes, target.scales, target.offsets) != (
            ("float32",),
            (1.0,),
            (0.0,),
        ):
            raise ValueError("Float DEM grid, dtype or scale/offset differs")
        if target.nodata is None or not np.isnan(target.nodata):
            raise ValueError("Float DEM must declare NaN NoData")
        if target.units != ("m",):
            raise ValueError("Float DEM must declare unit 'm'")
        block_height, block_width = source.block_shapes[0]
        block_count = ceil(source.height / block_height) * ceil(
            source.width / block_width
        )
        for _, window in tqdm(
            source.block_windows(1),
            total=block_count,
            desc=f"Controle {float_path.name}",
            unit="blok",
        ):
            stored = source.read(1, window=window, masked=True)
            decoded = target.read(1, window=window, masked=True)
            invalid = np.ma.getmaskarray(stored) | ~np.isfinite(stored.data)
            if not np.array_equal(invalid, np.ma.getmaskarray(decoded)):
                raise ValueError("Float DEM validity mask differs")
            expected = (
                stored.data[~invalid].astype("float64") * source.scales[0]
                + source.offsets[0]
            ).astype("float32")
            if not np.isfinite(expected).all() or not np.array_equal(
                decoded.data[~invalid], expected
            ):
                raise ValueError("Float DEM values differ from decoded stored heights")


def create_float_dem(
    source_path: Path,
    target_path: Path,
    *,
    rat: gdal.RasterAttributeTable | None = None,
) -> Path:
    """Create a Float32 COG from a stored DEM without altering the source.

    Parameters
    ----------
    source_path, target_path : pathlib.Path
        Validated stored DEM and destination. Scale and offset are applied to
        valid values; NoData becomes NaN. Existing output is replaced only after
        full validation. Overviews are rebuilt from decoded elevations.
    rat : osgeo.gdal.RasterAttributeTable, optional
        Shared elevation table to embed in the COG.

    Returns
    -------
    pathlib.Path
        Validated Float32 COG, compressed with ZSTD and floating-point prediction.
    """
    target_path.parent.mkdir(parents=True, exist_ok=True)
    vrt_path = target_path.with_suffix(".tmp.vrt")
    staged = target_path.with_name(f"{target_path.stem}.publish.tif")
    dataset = None
    preserve_staged = False
    try:
        logger.info("Decoding stored DEM heights to Float32: %s", target_path)
        dataset = gdal.Translate(
            str(vrt_path),
            str(source_path),
            format="VRT",
            outputType=gdal.GDT_Float32,
            unscale=True,
            noData=float("nan"),
        )
        if dataset is None:
            raise RuntimeError("Could not create decoded DEM VRT")
        band = dataset.GetRasterBand(1)
        band.SetScale(1.0)
        band.SetOffset(0.0)
        band.SetUnitType("m")
        band = None
        dataset = None
        create_cog_file(
            vrt_path,
            staged,
            overwrite=True,
            overview_resampling="average",
            floating_point_predictor=True,
            regenerate_overviews=True,
            raster_attribute_table=rat,
        )
        validate_float_dem(source_path, staged)
        replace_file(staged, target_path)
    except PermissionError:
        preserve_staged = True
        logger.error("Float export retained for recovery: %s", staged)
        raise
    finally:
        dataset = None
        vrt_path.unlink(missing_ok=True)
        if not preserve_staged:
            staged.unlink(missing_ok=True)
    return target_path
