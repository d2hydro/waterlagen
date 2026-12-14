"""Write AHN raster indexes and verify the source selection pinned by a run."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import file_digest
from math import isclose, isnan
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Any

import geopandas as gpd
import numpy as np
import pyogrio
import rasterio
from osgeo import gdal, gdal_array
from rasterio.enums import MaskFlags
from shapely import STRtree, box

from waterlagen._crs import same_crs
from waterlagen._filesystem import replace_file
from waterlagen._production import _file_identity
from waterlagen.logger import get_logger
from waterlagen.raster.grid import RasterGrid

logger = get_logger(__name__)
LAYER = "bladen"
SIDECARS = (".msk", ".aux.xml", ".ovr")


@dataclass(frozen=True)
class HeightBand:
    """Stored raster values and their conversion to metres."""

    dtype: str
    scale: float
    offset: float
    nodata: float | None
    unit: str | None = None

    @classmethod
    def from_raster(cls, raster: rasterio.io.DatasetReader) -> "HeightBand":
        return cls(
            raster.dtypes[0],
            raster.scales[0],
            raster.offsets[0],
            raster.nodata,
            raster.units[0],
        )


@dataclass(frozen=True)
class IndexSheet:
    """A full-resolution TIFF footprint and its place in an AHN mosaic."""

    path: Path
    grid: RasterGrid
    band: HeightBand
    name: str
    rd_location: str
    generation: int
    download_url: str | None = None
    opaque: bool = True
    explicit_mask: bool = False
    file_size: int = 0
    modified_ns: int = 0

    @classmethod
    def from_file(
        cls,
        path: Path,
        name: str,
        rd_location: str,
        generation: int,
        *,
        download_url: str | None = None,
        opaque: bool = True,
    ) -> "IndexSheet":
        path = path.resolve()
        stat = path.stat()
        with rasterio.open(path) as source:
            transform = source.transform
            if (
                source.driver != "GTiff"
                or source.crs is None
                or source.count != 1
                or not (transform.a > 0 and transform.e == -transform.a)
                or transform.b != 0
                or transform.d != 0
            ):
                raise ValueError(
                    f"AHN-bron is geen enkelbandig uitgelijnd GeoTIFF: {path}"
                )
            grid = RasterGrid(
                tuple(source.bounds),
                transform.a,
                source.crs.to_string(),
                source.width,
                source.height,
                transform,
            )
            explicit_mask = bool(
                set(source.mask_flag_enums[0]) - {MaskFlags.nodata, MaskFlags.all_valid}
            )
            return cls(
                path,
                grid,
                HeightBand.from_raster(source),
                name,
                rd_location,
                generation,
                download_url,
                opaque,
                explicit_mask,
                stat.st_size,
                stat.st_mtime_ns,
            )


def gti_path(path: Path) -> Path:
    """Return the index beside a legacy VRT or retain an existing GTI name."""
    if path.name.endswith(".gti.gpkg"):
        return path
    return path.with_suffix(".gti.gpkg")


def _horizontal_match(first: str, second: str) -> bool:
    return same_crs(first, second) or {
        rasterio.crs.CRS.from_string(first).to_epsg(),
        rasterio.crs.CRS.from_string(second).to_epsg(),
    } == {28992, 7415}


def validate_grid(tile: IndexSheet, mosaic: RasterGrid) -> None:
    """Reject geospatial changes that would resample or shift source cells."""
    source = tile.grid
    if not _horizontal_match(source.crs, mosaic.crs):
        raise ValueError(f"AHN-bron heeft een ander raster-CRS: {tile.path}")
    if source.resolution != mosaic.resolution or any(
        not isclose(value, round(value), abs_tol=1e-7, rel_tol=0)
        for value in (~mosaic.transform * (source.transform.c, source.transform.f))
    ):
        raise ValueError(f"AHN-bron ligt niet op het rastergrid: {tile.path}")


def mosaic_grid(sheets: list[IndexSheet], crs: str) -> RasterGrid:
    """Use the full extent of the selected aligned sheets."""
    first = sheets[0].grid
    bounds = (
        min(sheet.grid.bounds[0] for sheet in sheets),
        min(sheet.grid.bounds[1] for sheet in sheets),
        max(sheet.grid.bounds[2] for sheet in sheets),
        max(sheet.grid.bounds[3] for sheet in sheets),
    )
    return RasterGrid.from_bounds(bounds, resolution=first.resolution, crs=crs)


def _raster_location(sheet: IndexSheet, crs: str, unscale: bool) -> str:
    options = []
    if not same_crs(sheet.grid.crs, crs):
        # RD/NAP and RD have the same horizontal grid. Do not warp height values.
        options.append(f"a_srs={crs}")
    if sheet.opaque:
        options.append("a_nodata=none")
    if unscale:
        options.extend(("unscale=true", "ot=Float32"))
    path = sheet.path.as_posix()
    if not options:
        return path
    return f"vrt://{path}?{'&'.join(options)}"


def write_index(
    target: Path,
    sheets: list[IndexSheet],
    grid: RasterGrid,
    band: HeightBand,
    *,
    unscale: bool = False,
    mask_band: bool = False,
    source_identities: dict[str, dict[str, object]] | None = None,
    validate: Callable[[Path], None] | None = None,
) -> None:
    """Validate an AHN GTI GeoPackage and publish it atomically."""
    if not sheets:
        raise ValueError("AHN-mozaïek vereist ten minste één bronblad")
    for sheet in sheets:
        validate_grid(sheet, grid)
    frame = gpd.GeoDataFrame(
        {
            "location": [
                _raster_location(sheet, grid.crs, unscale) for sheet in sheets
            ],
            "source_path": [str(sheet.path) for sheet in sheets],
            "source_crs": [sheet.grid.crs for sheet in sheets],
            "file_size": [sheet.file_size for sheet in sheets],
            "modified_ns": [sheet.modified_ns for sheet in sheets],
            "name": [sheet.name for sheet in sheets],
            "rd_location": [sheet.rd_location for sheet in sheets],
            "generation": [sheet.generation for sheet in sheets],
            "download_url": [sheet.download_url for sheet in sheets],
            "priority": list(range(len(sheets))),
        },
        geometry=[box(*sheet.grid.bounds) for sheet in sheets],
        crs=grid.crs,
    )
    metadata = {
        "GEOTRANSFORM": ",".join(map(str, grid.transform.to_gdal())),
        "XSIZE": str(grid.width),
        "YSIZE": str(grid.height),
        "BAND_COUNT": "1",
        "DATA_TYPE": gdal.GetDataTypeName(
            gdal_array.NumericTypeCodeToGDALTypeCode(np.dtype(band.dtype))
        ),
        "SORT_FIELD": "priority",
        "BAND_1_SCALE": str(band.scale),
        "BAND_1_OFFSET": str(band.offset),
        "COLOR_INTERPRETATION": "Gray",
    }
    if band.unit:
        metadata["BAND_1_UNITTYPE"] = band.unit
    if band.nodata is not None:
        metadata["NODATA"] = str(band.nodata)
    if mask_band:
        metadata["MASK_BAND"] = "YES"
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent, prefix=".ahn-index-") as directory:
        temporary = Path(directory) / target.name
        pyogrio.write_dataframe(
            frame,
            temporary,
            layer=LAYER,
            layer_options={"SPATIAL_INDEX": "YES"},
            layer_metadata=metadata,
        )
        with rasterio.open(temporary) as result:
            if (
                result.driver != "GTI"
                or (result.height, result.width) != (grid.height, grid.width)
                or result.transform != grid.transform
                or not same_crs(result.crs, grid.crs)
                or not same_band(HeightBand.from_raster(result), band)
            ):
                raise ValueError(f"AHN-GTI heeft afwijkende rastermetadata: {target}")
        if validate is not None:
            validate(temporary)
        if source_identities is not None:
            check_snapshot_sources(source_identities)
        replace_file(temporary, target)
    logger.info("AHN-bronindex geschreven: %s (%s bladen)", target, len(sheets))


def same_band(first: HeightBand, second: HeightBand) -> bool:
    """Compare band metadata, including a possible NaN NoData value."""
    return (first.dtype, first.scale, first.offset, first.unit or "") == (
        second.dtype,
        second.scale,
        second.offset,
        second.unit or "",
    ) and same_nodata(first.nodata, second.nodata)


def same_nodata(first: float | None, second: float | None) -> bool:
    return first == second or (
        first is not None and second is not None and isnan(first) and isnan(second)
    )


def raster_files(path: Path) -> list[Path]:
    """Return a TIFF and sidecars that may affect its height data or validity."""
    return [path, *(Path(str(path) + suffix) for suffix in SIDECARS)]


def validate_masked_footprints(sheets: list[IndexSheet]) -> None:
    """Reject overlaps where GTI cannot preserve independent legacy mask semantics."""
    footprints = [box(*sheet.grid.bounds) for sheet in sheets]
    search = STRtree(footprints)
    for number, sheet in enumerate(sheets):
        if not sheet.explicit_mask:
            continue
        footprint = footprints[number]
        if any(
            other != number and footprint.intersection(footprints[other]).area > 0
            for other in search.query(footprint, predicate="intersects")
        ):
            raise ValueError(
                f"AHN-bronblad met een eigen masker overlapt een ander blad: {sheet.path}"
            )


def snapshot_files(
    sheets: list[IndexSheet], extra: list[Path]
) -> dict[str, dict[str, object]]:
    """Capture raster identities for the indexed and original source files."""
    paths = dict.fromkeys(path for tile in sheets for path in raster_files(tile.path))
    paths.update(dict.fromkeys(extra))
    return {str(path.absolute()): _file_identity(path) for path in paths}


def check_snapshot_sources(sources: dict[str, dict[str, object]]) -> None:
    """Check that the captured source and sidecar identities still hold."""
    for path, recorded in sources.items():
        current = _file_identity(Path(path))
        if current != recorded:
            state = "ontbreekt" if current.get("exists") is False else "gewijzigd"
            raise ValueError(
                f"AHN-bronbestand {state}: {path}. Kies een nieuwe --run-id."
            )


def _snapshot_path(index: Path) -> Path:
    return Path(str(index) + ".inputs.json")


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def read_snapshot(index: Path) -> dict[str, Any] | None:
    """Read the proof accompanying a production index, if it exists."""
    manifest = _snapshot_path(index)
    if not manifest.is_file():
        return None
    return json.loads(manifest.read_text(encoding="utf-8"))


def save_snapshot(
    index: Path,
    sources: dict[str, dict[str, object]],
    legacy: Path | None = None,
) -> None:
    """Record the exact inputs and definition of a verified production index."""
    check_snapshot_sources(sources)
    manifest = _snapshot_path(index)
    payload = {
        "sources": sources,
        "index_sha256": _digest(index),
        "legacy": str(legacy.resolve()) if legacy is not None else None,
    }
    with NamedTemporaryFile(dir=index.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        replace_file(temporary, manifest)
    finally:
        temporary.unlink(missing_ok=True)


def verify_snapshot(index: Path) -> Path:
    """Verify a pinned AHN index and return its logical input for run checks."""
    if not index.name.endswith(".gti.gpkg"):
        return index
    snapshot = read_snapshot(index)
    if snapshot is None:
        return index
    check_snapshot_sources(snapshot["sources"])
    if not index.is_file() or snapshot["index_sha256"] != _digest(index):
        raise ValueError(
            f"Vastgelegde AHN-bronindex ontbreekt of is gewijzigd: {index}"
        )
    if snapshot["legacy"] is not None:
        return Path(snapshot["legacy"])
    return index
