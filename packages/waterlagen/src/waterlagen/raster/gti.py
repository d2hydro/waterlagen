"""Write raster tile mosaics as GDAL tile indexes (GTI) and publish them atomically.

A GTI is a GeoPackage with one footprint per tile. Its layer metadata fix the
mosaic grid and band values, so reading the mosaic does not depend on which
tiles happen to be present. Where tiles overlap, the tile with the highest
value in the priority field is drawn on top; its NoData cells let lower tiles
show through, as in a VRT with later sources taking precedence.
"""

import hashlib
import json
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from math import isclose, isnan
from pathlib import Path
from uuid import uuid4
from xml.etree import ElementTree

import geopandas as gpd
import numpy as np
import pyogrio
import rasterio
from osgeo import gdal, gdal_array, ogr
from rasterio.enums import MaskFlags
from rasterio.errors import RasterioError
from rasterio.windows import Window
from shapely import STRtree, box

from waterlagen._crs import same_crs
from waterlagen._filesystem import replace_file
from waterlagen._production import _file_identity
from waterlagen.logger import get_logger
from waterlagen.raster.grid import RasterGrid

logger = get_logger(__name__)

GTI_SUFFIX = ".gti.gpkg"
TILE_LAYER = "tegels"
LOCATION_FIELD = "location"
PRIORITY_FIELD = "priority"
# Layer metadata domain with an XML GTI description, for band properties that
# have no plain metadata item, such as the band description.
XML_DOMAIN = "xml:GTI"


@dataclass(frozen=True)
class RasterBand:
    """Stored values of a single raster band and their physical meaning."""

    dtype: str
    scale: float
    offset: float
    nodata: float | None
    unit: str | None = None

    @classmethod
    def from_raster(cls, raster: rasterio.io.DatasetReader) -> "RasterBand":
        return cls(
            raster.dtypes[0],
            raster.scales[0],
            raster.offsets[0],
            raster.nodata,
            raster.units[0],
        )


def same_band(first: RasterBand, second: RasterBand) -> bool:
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


def mosaic_grid(grids: Sequence[RasterGrid], crs: str) -> RasterGrid:
    """Return the grid covering all tiles, at the cell size of the first tile."""
    bounds = (
        min(grid.bounds[0] for grid in grids),
        min(grid.bounds[1] for grid in grids),
        max(grid.bounds[2] for grid in grids),
        max(grid.bounds[3] for grid in grids),
    )
    return RasterGrid.from_bounds(bounds, resolution=grids[0].resolution, crs=crs)


def on_grid(tile: RasterGrid, mosaic: RasterGrid) -> bool:
    """Tell whether a tile shares the cell size and cell edges of the mosaic."""
    column, row = ~mosaic.transform * (tile.transform.c, tile.transform.f)
    return tile.resolution == mosaic.resolution and all(
        isclose(value, round(value), abs_tol=1e-7, rel_tol=0) for value in (column, row)
    )


def index_metadata(grid: RasterGrid, band: RasterBand) -> dict[str, str]:
    """Return GTI layer metadata that fix the mosaic grid and its band values."""
    metadata = {
        "GEOTRANSFORM": ",".join(map(str, grid.transform.to_gdal())),
        "XSIZE": str(grid.width),
        "YSIZE": str(grid.height),
        "DATA_TYPE": gdal.GetDataTypeName(
            gdal_array.NumericTypeCodeToGDALTypeCode(np.dtype(band.dtype))
        ),
        "SORT_FIELD": PRIORITY_FIELD,
        "BAND_1_SCALE": str(band.scale),
        "BAND_1_OFFSET": str(band.offset),
    }
    if band.unit:
        metadata["BAND_1_UNITTYPE"] = band.unit
    if band.nodata is not None:
        metadata["NODATA"] = str(band.nodata)
    return metadata


def publish_index(
    target: Path,
    frame: gpd.GeoDataFrame,
    metadata: dict[str, str],
    *,
    layer: str,
    grid: RasterGrid,
    band: RasterBand,
    validate: Callable[[Path], None] | None = None,
    xml: str | None = None,
) -> None:
    """Write a GTI beside its target, check it and then replace the target.

    Parameters
    ----------
    target : pathlib.Path
        Published index; its name must end in ``.gti.gpkg``.
    frame : geopandas.GeoDataFrame
        Tile footprints with location and priority fields.
    metadata : dict of str
        GTI layer metadata, see :func:`index_metadata`.
    layer : str
        Name of the tile layer.
    grid, band : RasterGrid, RasterBand
        Grid, CRS and band values the new index must expose.
    validate : callable, optional
        Additional check of the new, not yet published index.
    xml : str, optional
        XML GTI description stored in the layer metadata domain ``xml:GTI``,
        see :func:`described_index_xml`.

    Raises
    ------
    ValueError
        If the new index deviates. The new index is then removed and an
        existing ``target`` stays unchanged.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    # Write in the target folder so relative tile locations resolve identically.
    # A short name, independent of the target name, keeps the path within the
    # Windows limit wherever the tiles themselves fit.
    temporary = target.with_name(f".{uuid4().hex[:8]}.tmp{GTI_SUFFIX}")
    try:
        pyogrio.write_dataframe(
            frame,
            temporary,
            layer=layer,
            layer_options={"SPATIAL_INDEX": "YES"},
            layer_metadata=metadata,
        )
        if xml is not None:
            with ogr.Open(str(temporary), update=1) as dataset:
                dataset.GetLayerByName(layer).SetMetadata([xml], XML_DOMAIN)
        with rasterio.open(temporary) as result:
            if (
                result.driver != "GTI"
                or result.count != 1
                or (result.height, result.width) != (grid.height, grid.width)
                or result.transform != grid.transform
                or not same_crs(result.crs, grid.crs)
                or not same_band(RasterBand.from_raster(result), band)
            ):
                raise ValueError(f"GTI heeft afwijkende rastermetadata: {target}")
        if validate is not None:
            validate(temporary)
        replace_file(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _index_content(path: Path) -> dict | None:
    """Return what a GTI describes, or None if it cannot be read.

    This is the layer metadata, the XML GTI description, the CRS and every
    footprint with its location and priority, not the file bytes: a
    GeoPackage also stores when it was written.
    """
    try:
        info = pyogrio.read_info(path, layer=TILE_LAYER)
        frame = pyogrio.read_dataframe(path, layer=TILE_LAYER)
        with ogr.Open(str(path)) as dataset:
            xml = dataset.GetLayerByName(TILE_LAYER).GetMetadata(XML_DOMAIN)
    except (
        OSError,
        RuntimeError,
        pyogrio.errors.DataSourceError,
        pyogrio.errors.DataLayerError,
    ):
        return None
    return {
        "metadata": dict(sorted(info["layer_metadata"].items())),
        "xml": list(xml or []),
        "crs": info["crs"],
        "tiles": [
            [str(location), int(priority), geometry.hex()]
            for location, priority, geometry in zip(
                frame[LOCATION_FIELD],
                frame[PRIORITY_FIELD],
                frame.geometry.to_wkb(),
                strict=True,
            )
        ],
    }


def same_index(first: Path, second: Path) -> bool:
    """Tell whether two GTIs list the same tiles on the same grid.

    A missing or unreadable index is never the same.
    """
    content = _index_content(first)
    return content is not None and content == _index_content(second)


def index_identity(path: Path) -> dict[str, object]:
    """Identify a GTI by its content and the size and time of each tile.

    Unlike the file identity, this stays the same when an unchanged index is
    written again, so a validated export of it can be reused.
    """
    path = Path(path).resolve()
    content = _index_content(path)
    if content is None:
        return _file_identity(path)
    return {
        "path": str(path),
        "sha256": hashlib.sha256(
            json.dumps(content, sort_keys=True).encode("utf-8")
        ).hexdigest(),
        "sources": [
            _file_identity(path.parent / location)
            for location, _, _ in content["tiles"]
        ],
    }


def described_index_xml(
    metadata: dict[str, str],
    description: str,
    colormap: dict[int, tuple[int, ...]] | None,
    color_interpretation: str,
) -> str:
    """Describe a GTI as XML, so its band can carry a description.

    GTI layer metadata have no item for the band description. With an XML
    description in the layer, GDAL no longer reads every metadata item, such
    as the sort field, data type and NoData. So the XML repeats the grid and
    every band property of ``metadata``, see :func:`index_metadata`.
    """
    root = ElementTree.Element("GDALTileIndexDataset")
    for tag, key in (
        ("SortField", "SORT_FIELD"),
        ("XSize", "XSIZE"),
        ("YSize", "YSIZE"),
        ("GeoTransform", "GEOTRANSFORM"),
    ):
        ElementTree.SubElement(root, tag).text = metadata[key]
    band = ElementTree.SubElement(
        root, "Band", band="1", dataType=metadata["DATA_TYPE"]
    )
    ElementTree.SubElement(band, "Description").text = description
    for tag, key in (
        ("NoDataValue", "NODATA"),
        ("UnitType", "BAND_1_UNITTYPE"),
        ("Offset", "BAND_1_OFFSET"),
        ("Scale", "BAND_1_SCALE"),
    ):
        if key in metadata:
            ElementTree.SubElement(band, tag).text = metadata[key]
    ElementTree.SubElement(band, "ColorInterp").text = color_interpretation
    if colormap is not None:
        table = ElementTree.SubElement(band, "ColorTable")
        for value in range(max(colormap) + 1):
            red, green, blue, alpha = colormap.get(value, (0, 0, 0, 0))
            ElementTree.SubElement(
                table, "Entry", c1=str(red), c2=str(green), c3=str(blue), c4=str(alpha)
            )
    return ElementTree.tostring(root, encoding="unicode")


@dataclass(frozen=True)
class MosaicTile:
    """A raster tile in a mosaic; a valid cell of the highest priority wins."""

    path: Path
    priority: int = 0


@dataclass(frozen=True)
class _CheckedTile:
    """A readable tile with the facts that must agree across the mosaic."""

    path: Path
    location: str
    priority: int
    grid: RasterGrid
    band: RasterBand
    colormap: dict[int, tuple[int, ...]] | None
    description: str = ""
    color_interpretation: str = "Gray"


def create_gti_file(
    gti_file: Path, tiles: Sequence[MosaicTile], *, unit: str | None = None
) -> Path:
    """Publish a relocatable tile mosaic as a GDAL tile index (GTI).

    Parameters
    ----------
    gti_file : pathlib.Path
        Destination ending in ``.gti.gpkg``. Tiles are referenced relative to
        its folder, so that folder can be moved together with the tiles.
    tiles : sequence of MosaicTile
        All expected tiles: single-band rasters on one grid with the same CRS,
        data type, NoData, scale, offset, unit and colour table. Where tiles
        overlap, a valid cell of the highest priority wins; tiles with equal
        priority may touch but not overlap. Like a VRT, the mosaic takes the
        band description of the first tile.
    unit : str, optional
        Unit to declare for the mosaic, such as ``"m"``. Tiles must declare
        the same unit or none.

    Returns
    -------
    pathlib.Path
        The published index. It is always rewritten; reuse is up to the caller.

    Raises
    ------
    ValueError
        If a tile is missing, unreadable or inconsistent, naming every such
        tile, or if the new index fails its check. An existing index then
        remains unchanged.
    """
    gti_file = Path(gti_file)
    if not gti_file.name.endswith(GTI_SUFFIX):
        raise ValueError(f"Een tegelmozaïek moet eindigen op {GTI_SUFFIX}: {gti_file}")
    if not tiles:
        raise ValueError(f"Tegelmozaïek zonder tegels: {gti_file}")

    # Check every expected tile before anything is written.
    checked: list[_CheckedTile] = []
    problems: list[str] = []
    for tile in tiles:
        try:
            checked.append(_check_tile(tile, gti_file.parent))
        except (OSError, ValueError, RasterioError) as error:
            problems.append(f"{tile.path}: {error}")
    if not problems:
        problems = _inconsistencies(checked, unit)
    if problems:
        message = "\n".join(
            [f"Tegelmozaïek {gti_file.name} niet gepubliceerd:", *problems]
        )
        logger.error(message)
        raise ValueError(message)

    # Fix grid and band values in the index; band count and colour table
    # follow the first tile because BAND_COUNT is left out. A band description
    # needs an XML band definition, as a VRT copies it from its first source.
    reference = checked[0]
    grid = mosaic_grid([tile.grid for tile in checked], reference.grid.crs)
    band = replace(reference.band, unit=unit or reference.band.unit)
    frame = gpd.GeoDataFrame(
        {
            LOCATION_FIELD: [tile.location for tile in checked],
            PRIORITY_FIELD: [tile.priority for tile in checked],
        },
        geometry=[box(*tile.grid.bounds) for tile in checked],
        crs=grid.crs,
    )

    def check_new_index(index: Path) -> None:
        # Locations must lead from the index folder to exactly the checked tiles.
        locations = pyogrio.read_dataframe(
            index, layer=TILE_LAYER, columns=[LOCATION_FIELD], read_geometry=False
        )[LOCATION_FIELD]
        found = {(index.parent / location).resolve() for location in locations}
        if found != {tile.path for tile in checked}:
            raise ValueError(f"GTI verwijst naar andere tegels: {gti_file}")
        with rasterio.open(index) as mosaic:
            colormap = mosaic.colormap(1) if reference.colormap is not None else None
            description = mosaic.descriptions[0] or ""
        if colormap != reference.colormap:
            raise ValueError(f"GTI heeft een afwijkende kleurentabel: {gti_file}")
        if description != reference.description:
            raise ValueError(f"GTI heeft een afwijkende bandomschrijving: {gti_file}")

    metadata = index_metadata(grid, band)
    publish_index(
        gti_file,
        frame,
        metadata,
        layer=TILE_LAYER,
        grid=grid,
        band=band,
        validate=check_new_index,
        xml=described_index_xml(
            metadata,
            reference.description,
            reference.colormap,
            reference.color_interpretation,
        )
        if reference.description
        else None,
    )
    logger.info("Tegelmozaïek gepubliceerd: %s (%s tegels)", gti_file, len(checked))
    return gti_file


def _check_tile(tile: MosaicTile, index_folder: Path) -> _CheckedTile:
    """Open a tile, read its last cell and return the facts to compare."""
    path = Path(tile.path).resolve()
    if not path.is_file():
        raise ValueError("ontbreekt")
    try:
        location = Path(os.path.relpath(path, index_folder.resolve())).as_posix()
    except ValueError as error:
        raise ValueError(f"niet relatief vanaf {index_folder} te verwijzen") from error
    try:
        with rasterio.open(path) as source:
            transform = source.transform
            if (
                source.count != 1
                or source.crs is None
                or not (transform.a > 0 and transform.e == -transform.a)
                or transform.b != 0
                or transform.d != 0
            ):
                raise ValueError("geen enkelbandig noord-boven raster met CRS")
            if set(source.mask_flag_enums[0]) - {MaskFlags.nodata, MaskFlags.all_valid}:
                raise ValueError("eigen masker of alfaband wordt niet ondersteund")
            # Reading the last cell detects a truncated file cheaply.
            source.read(1, window=Window(source.width - 1, source.height - 1, 1, 1))
            try:
                colormap = source.colormap(1)
            except ValueError:
                colormap = None
            return _CheckedTile(
                path,
                location,
                tile.priority,
                RasterGrid(
                    tuple(source.bounds),
                    transform.a,
                    source.crs.to_string(),
                    source.width,
                    source.height,
                    transform,
                ),
                RasterBand.from_raster(source),
                colormap,
                source.descriptions[0] or "",
                gdal.GetColorInterpretationName(source.colorinterp[0].value),
            )
    except RasterioError as error:
        raise ValueError(f"onleesbaar ({error})") from error


def _inconsistencies(tiles: list[_CheckedTile], unit: str | None) -> list[str]:
    """List tiles that do not fit the first tile or overlap at equal priority."""
    reference = tiles[0]
    grid = mosaic_grid([tile.grid for tile in tiles], reference.grid.crs)
    problems = []
    for tile in tiles:
        tile_unit = tile.band.unit or ""
        if not same_crs(tile.grid.crs, reference.grid.crs):
            # GTI would warp such a tile instead of only labelling it.
            problems.append(f"{tile.path}: ander CRS dan {reference.path.name}")
        elif not on_grid(tile.grid, grid):
            problems.append(f"{tile.path}: ligt niet op het rastergrid")
        elif (tile.band.dtype, tile.band.scale, tile.band.offset) != (
            reference.band.dtype,
            reference.band.scale,
            reference.band.offset,
        ) or not same_nodata(tile.band.nodata, reference.band.nodata):
            problems.append(
                f"{tile.path}: datatype, schaal, offset of NoData wijkt af van "
                f"{reference.path.name}"
            )
        elif tile_unit != (reference.band.unit or "") or (
            unit is not None and tile_unit not in ("", unit)
        ):
            problems.append(f"{tile.path}: eenheid wijkt af")
        elif tile.colormap != reference.colormap:
            problems.append(
                f"{tile.path}: kleurentabel wijkt af van {reference.path.name}"
            )

    footprints = [box(*tile.grid.bounds) for tile in tiles]
    search = STRtree(footprints)
    for number, tile in enumerate(tiles):
        for other in search.query(footprints[number], predicate="intersects"):
            if (
                other > number
                and tiles[other].priority == tile.priority
                and footprints[number].intersection(footprints[other]).area > 0
            ):
                problems.append(
                    f"{tile.path}: overlapt {tiles[other].path.name} "
                    "met dezelfde prioriteit"
                )
    return problems
