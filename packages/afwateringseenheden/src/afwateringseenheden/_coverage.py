"""Cached full source raster extents for local AHN mosaics.

Coverage is the union of rectangular TIFF bounds, including all internal
NoData. Source masks and pixel values are never read to determine coverage.
"""

import xml.etree.ElementTree as ET
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np
import rasterio
from rasterio.features import rasterize
from rasterio.warp import transform_bounds
from shapely.geometry import Polygon, box
from shapely.geometry.base import BaseGeometry

from waterlagen._crs import same_crs
from waterlagen._geopandas import read_file
from waterlagen.administratieve_gebieden import read_landsgrens
from waterlagen.ahn.gti import LAYER
from waterlagen.logger import get_logger
from waterlagen.raster.grid import RasterGrid

logger = get_logger(__name__)


def _file_version(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


@lru_cache(maxsize=16)
def _vrt_sources(path: Path, version: tuple[int, int]) -> tuple[Path, ...]:
    """Parse a flat VRT once per file version; no source pixel reads here."""
    root = ET.parse(path).getroot()
    band = root.find("./VRTRasterBand[@band='1']")
    if band is None or root.get("subClass") or band.get("subClass"):
        raise ValueError("Coverage requires a flat SimpleSource/ComplexSource VRT")
    sources = []
    for element in band:
        if not element.tag.endswith("Source"):
            continue
        if element.tag not in {"SimpleSource", "ComplexSource"}:
            raise ValueError(f"Unsupported VRT coverage source: {element.tag}")
        filename = element.find("SourceFilename")
        if filename is None or not filename.text:
            raise ValueError("VRT coverage requires SourceFilename")
        source_path = Path(filename.text)
        if filename.get("relativeToVRT") == "1":
            source_path = path.parent / source_path
        sources.append(source_path.resolve())
    if not sources:
        raise ValueError("VRT has no supported raster sources for coverage")
    return tuple(sources)


@lru_cache(maxsize=256)
def _source_extent(
    path: Path,
    versions: tuple[tuple[int, int], ...],
    crs: str,
) -> Polygon:
    """Read the full raster bounds from metadata, ignoring masks and NoData."""
    logger.info("Reading DEM coverage extent for %s", path.name)
    with rasterio.open(path) as dataset:
        if dataset.driver == "VRT":
            raise ValueError(
                "Nested VRT coverage is not supported; use a flat source mosaic"
            )
        bounds = transform_bounds(dataset.crs, crs, *dataset.bounds)
    return box(*bounds)


def _landsgrens_version(path: Path | None) -> str:
    """Identify the boundary source and masking policy used for cached DEMs."""
    if path is None:
        return "none"
    path = Path(path).resolve()
    source_version = sha256(f"{path}:{_file_version(path)}".encode()).hexdigest()
    return f"area_v2:{source_version}"


@lru_cache(maxsize=16)
def _landsgrens_geometry(path: Path, version: str, crs: str) -> BaseGeometry:
    """Read and reproject landgebied once per file version and worker."""
    logger.info("Reading Nederlandse landsgrens from %s", path)
    landsgrens = read_landsgrens(path=path)
    if landsgrens.crs is None:
        raise ValueError(f"Landsgrens has no CRS: {path}")
    if not same_crs(landsgrens.crs, crs):
        landsgrens = landsgrens.to_crs(crs)
    geometry = landsgrens.geometry.make_valid().union_all()
    if geometry.is_empty or geometry.geom_type not in {"Polygon", "MultiPolygon"}:
        raise ValueError(f"Landsgrens must contain non-empty polygon geometry: {path}")
    return geometry


def _land_area(path: Path, crs: str) -> BaseGeometry:
    return _landsgrens_geometry(path.resolve(), _landsgrens_version(path), crs)


def _coverage_mask(
    source: rasterio.io.DatasetReader,
    grid: RasterGrid,
    landsgrens_path: Path | None = None,
) -> np.ndarray:
    """Union full source raster extents on the exact DEM target grid.

    In-memory caches are invalidated by VRT/source/sidecar mtime and size, and
    target CRS. Extents are rasterized at the requested resolution and alignment.
    No coverage files are written beside input data.
    When supplied, landgebied limits coverage to pixel centres inside Nederland.
    """
    path = Path(source.name).resolve()
    target = box(*grid.bounds)
    extents = []
    if source.driver == "GTI":
        bounds = transform_bounds(grid.crs, source.crs, *grid.bounds)
        sheets = read_file(path, layer=LAYER, bbox=bounds, columns=[])
        if not same_crs(sheets.crs, grid.crs):
            sheets = sheets.to_crs(grid.crs)
        extents = [
            (extent, 1)
            for extent in sheets.geometry
            if extent.intersection(target).area
        ]
    else:
        sources = (
            _vrt_sources(path, _file_version(path))
            if source.driver == "VRT"
            else (path,)
        )
        for path in sources:
            versions = [_file_version(path)]
            for suffix in (".msk", ".aux.xml", ".ovr"):
                sidecar = Path(str(path) + suffix)
                versions.append(_file_version(sidecar) if sidecar.exists() else (0, 0))
            extent = _source_extent(path, tuple(versions), str(grid.crs))
            if extent.intersection(target).area:
                extents.append((extent, 1))
    if not extents:
        return np.zeros((grid.height, grid.width), dtype=bool)
    coverage = rasterize(
        extents,
        out_shape=(grid.height, grid.width),
        transform=grid.transform,
        dtype="uint8",
        fill=0,
    ).astype(bool)
    if landsgrens_path is None:
        return coverage
    landsgrens = _land_area(Path(landsgrens_path), str(grid.crs)).intersection(target)
    # A boundary-only intersection must not rasterize a line as covered cells.
    if landsgrens.area == 0:
        return np.zeros_like(coverage)
    logger.info("Limiting DEM coverage to Nederlandse landsgrens for %s", grid.bounds)
    national_mask = rasterize(
        [(landsgrens, 1)],
        out_shape=coverage.shape,
        transform=grid.transform,
        dtype="uint8",
        fill=0,
        all_touched=False,
    ).astype(bool)
    return coverage & national_mask
