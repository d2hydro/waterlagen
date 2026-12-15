"""Migrate supported AHN VRT definitions without changing their GeoTIFFs."""

import json
import re
from collections.abc import Callable
from functools import partial
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
import rasterio
from rasterio.enums import MaskFlags
from rasterio.windows import Window, from_bounds
from shapely import STRtree, box

from waterlagen._geopandas import read_file
from waterlagen._production import _file_identity
from waterlagen._run_lock import cache_lock
from waterlagen.ahn import dekking
from waterlagen.ahn.gti import (
    LAYER,
    HeightBand,
    IndexSheet,
    check_snapshot_sources,
    raster_files,
    read_snapshot,
    save_snapshot,
    snapshot_files,
    validate_grid,
    verify_snapshot,
    write_index,
)
from waterlagen.ahn.provenance import AHNSelection
from waterlagen.raster.grid import RasterGrid
from waterlagen.raster.gti import same_nodata
from waterlagen.raster.hoogtestijl import write_elevation_qml

_SOURCE_TAGS = {"SimpleSource", "ComplexSource"}
_SOURCE_FIELDS = {
    "SourceFilename",
    "SourceBand",
    "SourceProperties",
    "SrcRect",
    "DstRect",
}
_OFFICIAL_TILE = re.compile(
    r"(AHN[45]_M_\d+_\d+|AHN6_\d{4}_M_\d+_\d+|(?:\d{4}_)?M_\d{2}[A-Z]{2}\d)\.tiff?",
    re.IGNORECASE,
)


def has_ahn_sheets(vrt: Path) -> bool:
    """Recognize a local terrain VRT by verifiable AHN filenames or its version map."""
    if vrt.suffix.lower() != ".vrt" or not vrt.is_file():
        return False
    if vrt.stem == "ahn" and vrt.with_name("ahn_versie.vrt").is_file():
        return True
    try:
        root = ET.parse(vrt).getroot()
    except ET.ParseError:
        return False
    names = [Path(source.text or "").name for source in root.iter("SourceFilename")]
    return bool(names) and all(_OFFICIAL_TILE.fullmatch(name) for name in names)


def _migration_error(vrt: Path, reason: str) -> ValueError:
    return ValueError(
        f"AHN-VRT kan niet betrouwbaar worden gemigreerd: {vrt}. {reason}"
    )


def _sources(vrt: Path, *, version_map: bool = False) -> list[ET.Element]:
    root = ET.parse(vrt).getroot()
    bands = root.findall("VRTRasterBand")
    if (
        root.tag != "VRTDataset"
        or root.get("subClass")
        or len(bands) != 1
        or bands[0].get("subClass")
        or root.find("MaskBand") is not None
        or bands[0].find("MaskBand") is not None
    ):
        raise _migration_error(
            vrt, "De rasterweergave bevat een apart masker of een afgeleide band."
        )
    sources = []
    for element in bands[0]:
        if element.tag in {
            "NoDataValue",
            "ColorInterp",
            "Metadata",
            "Scale",
            "Offset",
            "UnitType",
            "Description",
        }:
            continue
        allowed = _SOURCE_FIELDS | ({"LUT"} if version_map else {"NODATA"})
        if (
            element.tag not in _SOURCE_TAGS
            or element.attrib
            or any(field.tag not in allowed for field in element)
            or element.findtext("SourceBand") != "1"
        ):
            raise _migration_error(
                vrt,
                "De bronweergave gebruikt een niet-ondersteund masker, resampling of hoogtebewerking.",
            )
        sources.append(element)
    if not sources:
        raise _migration_error(vrt, "De VRT bevat geen herkenbare bronbladen.")
    return sources


def _source_path(vrt: Path, element: ET.Element) -> Path:
    filename = element.find("SourceFilename")
    if filename is None or not filename.text:
        raise _migration_error(vrt, "Een bronverwijzing ontbreekt.")
    source = Path(filename.text)
    if filename.get("relativeToVRT") == "1":
        source = vrt.parent / source
    if not source.is_absolute() or source.suffix.lower() not in {".tif", ".tiff"}:
        raise _migration_error(
            vrt, f"Geen verwijzing naar een lokaal GeoTIFF-blad: {source}."
        )
    if not source.is_file():
        raise _migration_error(vrt, f"AHN-bronbestand ontbreekt: {source}.")
    return source.resolve()


def _rect(source: ET.Element, key: str) -> Window:
    attributes = source.find(key)
    if attributes is None:
        raise ValueError(f"Bronvenster ontbreekt ({key}).")
    return Window(
        *(float(attributes.attrib[name]) for name in ("xOff", "yOff", "xSize", "ySize"))
    )


def _version_sources(
    vrt: Path,
    sources: list[ET.Element],
    version_lut: Callable[[float, str, int], str],
    band: HeightBand,
    grid: RasterGrid,
) -> list[int] | None:
    version = vrt.with_name("ahn_versie.vrt")
    if not version.is_file() or version == vrt:
        return None
    with rasterio.open(version) as painted:
        if (
            painted.shape != (grid.height, grid.width)
            or painted.transform != grid.transform
            or painted.crs != rasterio.crs.CRS.from_string(grid.crs)
            or painted.dtypes != ("uint8",)
            or painted.nodata != 0
        ):
            raise _migration_error(
                vrt, f"Rastermetadata wijkt af in het versieraster {version}."
            )
    painted_sources = _sources(version, version_map=True)
    by_lut = (
        {
            version_lut(band.nodata, band.dtype, generation): generation
            for generation in (4, 5, 6)
        }
        if band.nodata is not None
        else {}
    )
    result = []
    for terrain, painted in zip(sources, painted_sources, strict=True):
        generation = by_lut.get(painted.findtext("LUT", ""))
        if (
            generation is None
            or terrain.find("NODATA") is not None
            or _source_path(vrt, terrain) != _source_path(version, painted)
            or _rect(terrain, "SrcRect") != _rect(painted, "SrcRect")
            or _rect(terrain, "DstRect") != _rect(painted, "DstRect")
        ):
            raise _migration_error(
                vrt, f"Bladselectie en herkomst komen niet overeen met {version}."
            )
        result.append(generation)
    return result


def _provenance_by_path(
    selection: AHNSelection | None,
) -> dict[Path, tuple[int, str, str]]:
    if selection is None:
        return {}
    return {
        sheet.path: (group.generation, sheet.name, sheet.location)
        for group in selection.publications
        for sheet in group.sheets
    }


def _direct_legacy_pdok_sources(
    selection: AHNSelection, paths: list[Path], version_path: Path
) -> bool:
    """Recognize the original, ordered sources of a fixed PDOK4 VRT."""
    if len(selection.publications) != 1 or version_path.exists():
        return False
    [publication] = selection.publications
    product = dekking.Product.AHN4_TOP
    return (
        publication.generation == 4
        and publication.product == product
        and publication.catalog_url == product.url
        and publication.catalog_checked is None
        and publication.catalog_etag is None
        and len(paths) == len(set(paths))
        and paths == [sheet.path for sheet in publication.sheets]
    )


def _original_path(
    path: Path,
    provenance: dict[Path, tuple[int, str, str]],
    *,
    require_normalized: bool,
) -> Path:
    if path in provenance or not provenance:
        if require_normalized:
            raise ValueError(f"Geen historisch genormaliseerd AHN-blad voor {path}.")
        return path
    manifest = path.with_name(path.name + ".inputs.json")
    if "genormaliseerd" in path.parts and manifest.is_file():
        identities = json.loads(manifest.read_text(encoding="utf-8"))
        original = Path(identities["bron"]["path"]).resolve()
        if original in provenance and all(
            _file_identity(Path(entry["path"])) == entry
            for entry in identities.values()
        ):
            return original
    raise ValueError(f"Geen eenduidige oorspronkelijke bron voor het VRT-blad: {path}.")


def _sheet(
    source: ET.Element,
    path: Path,
    grid: RasterGrid,
    band: HeightBand,
    generation: int,
    name: str,
    location: str,
) -> IndexSheet:
    nodata = source.findtext("NODATA")
    opaque = nodata is None
    tile = IndexSheet.from_file(path, name, location, generation, opaque=opaque)
    validate_grid(tile, grid)
    # A supported legacy source maps one full tile into its native aligned grid.
    x, y = ~grid.transform * (tile.grid.transform.c, tile.grid.transform.f)
    width, height = tile.grid.width, tile.grid.height
    if (
        _rect(source, "SrcRect") != Window(0, 0, width, height)
        or _rect(source, "DstRect") != Window(round(x), round(y), width, height)
        or x < 0
        or y < 0
        or round(x) + width > grid.width
        or round(y) + height > grid.height
    ):
        raise ValueError(
            f"Het VRT-bronvenster wijkt af van het volledige GeoTIFF-raster: {path}."
        )
    if (
        tile.explicit_mask
        or tile.band.dtype != band.dtype
        or (nodata is not None and not same_nodata(float(nodata), tile.band.nodata))
    ):
        raise ValueError(
            f"De VRT-weergave en broncodering of het masker zijn onverenigbaar: {path}."
        )
    return tile


def _validate_overlap(tiles: list[IndexSheet]) -> None:
    footprints = [box(*tile.grid.bounds) for tile in tiles]
    search = STRtree(footprints)
    for number, (tile, footprint) in enumerate(zip(tiles, footprints, strict=True)):
        if tile.opaque:
            continue
        for lower in search.query(footprint, predicate="intersects"):
            if (
                lower < number
                and tiles[lower].generation != tile.generation
                and footprint.intersection(footprints[lower]).area > 0
            ):
                raise ValueError(
                    f"De VRT kan NoData in {tile.path.name} uit een andere AHN-versie aanvullen."
                )


def _compare_samples(vrt: Path, tiles: list[IndexSheet], index: Path) -> None:
    """Spot-check values and masks after structurally validating the full VRT."""
    with rasterio.open(vrt) as saved, rasterio.open(index) as migrated:
        for tile in tiles:
            extent = from_bounds(*tile.grid.bounds, transform=saved.transform)
            for col, row in (
                (extent.col_off, extent.row_off),
                (extent.col_off + extent.width - 1, extent.row_off + extent.height - 1),
            ):
                window = Window(round(col), round(row), 1, 1)
                if not (
                    np.array_equal(
                        saved.read(1, window=window),
                        migrated.read(1, window=window),
                        equal_nan=True,
                    )
                    and np.array_equal(
                        saved.read_masks(1, window=window),
                        migrated.read_masks(1, window=window),
                    )
                ):
                    raise ValueError(
                        f"Ruwe hoogtewaarden of geldigheid wijken af bij {tile.path}."
                    )


def migrate_vrt(
    vrt: Path,
    index: Path,
    *,
    selection: AHNSelection | None,
    generation: int | None,
    version_lut: Callable[[float, str, int], str],
    legacy_identity: dict[str, object] | None = None,
    legacy_pdok_run: bool = False,
) -> Path:
    """Preserve the exact aligned source selection of an existing terrain VRT."""
    older_selection = selection is not None and selection.has_unrecorded_sidecars()
    index.parent.mkdir(parents=True, exist_ok=True)
    with cache_lock(index):
        previous = read_snapshot(index)
        reuse = previous is not None and index.is_file()
        if reuse and not older_selection:
            verify_snapshot(index)
            write_elevation_qml(index)
            return index
        if previous is not None and not reuse:
            check_snapshot_sources(previous["sources"])
        try:
            if selection is not None:
                selection.check_source_files()
            version_path = vrt.with_name("ahn_versie.vrt")
            definitions = snapshot_files(
                [], [*raster_files(vrt), *raster_files(version_path)]
            )
            if older_selection and (
                definitions[str(vrt.absolute())] != legacy_identity
                or any(
                    definitions[str(sidecar.absolute())].get("exists") is not False
                    for definition in (vrt, version_path)
                    for sidecar in raster_files(definition)[1:]
                )
            ):
                raise ValueError(
                    "De historische AHN-VRT en rastermetadata zijn niet verifieerbaar."
                )
            sources = _sources(vrt)
            known = _provenance_by_path(selection)
            paths = [_source_path(vrt, source) for source in sources]
            direct_pdok = (
                legacy_pdok_run
                and older_selection
                and selection is not None
                and _direct_legacy_pdok_sources(selection, paths, version_path)
            )
            originals = (
                paths
                if direct_pdok
                else [
                    _original_path(path, known, require_normalized=older_selection)
                    for path in paths
                ]
            )
            identity = (
                snapshot_files(
                    [],
                    [
                        file
                        for path in dict.fromkeys([*paths, *originals])
                        for file in raster_files(path)
                    ],
                )
                | definitions
            )
            if older_selection:
                for path in paths:
                    for sidecar in raster_files(path)[1:]:
                        if identity[str(sidecar)].get("exists") is not False:
                            raise ValueError(
                                f"Historisch AHN-begeleidend bestand oncontroleerbaar: {sidecar}."
                            )
            if selection is not None:
                identity.update(selection.source_identities())
            if previous is not None:
                if older_selection and (
                    previous["legacy"] != str(vrt.resolve())
                    or any(
                        previous["sources"].get(path) != expected
                        for path, expected in identity.items()
                    )
                ):
                    raise ValueError(
                        "De GTI past niet bij de historische AHN-bronregistratie."
                    )
                if reuse:
                    verify_snapshot(index)
                    if direct_pdok:
                        sheets = read_file(
                            index,
                            layer=LAYER,
                            columns=["source_path", "generation", "priority"],
                            read_geometry=False,
                        ).sort_values("priority")
                        if (
                            list(sheets.source_path) != [str(path) for path in paths]
                            or list(sheets.priority) != list(range(len(paths)))
                            or not sheets.generation.eq(4).all()
                        ):
                            raise ValueError(
                                "De GTI-bladen en de historische PDOK-selectie verschillen."
                            )
                    write_elevation_qml(index)
                    return index
                identity.update(previous["sources"])
            with rasterio.open(vrt) as mosaic:
                if (
                    mosaic.driver != "VRT"
                    or mosaic.crs is None
                    or mosaic.transform.a <= 0
                    or mosaic.transform.e != -mosaic.transform.a
                    or mosaic.transform.b != 0
                    or mosaic.transform.d != 0
                    or set(mosaic.mask_flag_enums[0])
                    - {MaskFlags.nodata, MaskFlags.all_valid}
                ):
                    raise ValueError(
                        "Het oorspronkelijke VRT-rastergrid of masker is niet ondersteund."
                    )
                grid = RasterGrid(
                    tuple(mosaic.bounds),
                    mosaic.transform.a,
                    mosaic.crs.to_string(),
                    mosaic.width,
                    mosaic.height,
                    mosaic.transform,
                )
                band = HeightBand.from_raster(mosaic)
            generations = _version_sources(vrt, sources, version_lut, band, grid)
            used = set()
            used_originals = set()
            tiles = []
            for position, (source, path, original) in enumerate(
                zip(sources, paths, originals, strict=True)
            ):
                detected = next(
                    (
                        product
                        for product in dekking.Product
                        if re.fullmatch(
                            product.filename_pattern, original.stem, re.IGNORECASE
                        )
                    ),
                    None,
                )
                inferred = (
                    int(detected.value[3]) if detected is not None else generation
                )
                from_version_map = (
                    generations[position] if generations is not None else None
                )
                selected, name, location = known.get(
                    original,
                    (from_version_map or inferred or 0, original.stem, original.stem),
                )
                if not selected or (
                    from_version_map is not None and selected != from_version_map
                ):
                    raise ValueError(
                        f"AHN-generatie van het blad is niet eenduidig: {original}."
                    )
                if path in used or original in used_originals:
                    raise ValueError(
                        f"Dezelfde bron komt meer dan eenmaal voor: {path}."
                    )
                if detected is not None and detected.kilometer:
                    location = dekking.sheet_location(name)
                tiles.append(_sheet(source, path, grid, band, selected, name, location))
                used.add(path)
                used_originals.add(original)
            if known and used_originals != known.keys():
                raise ValueError(
                    "De VRT-bladen en de vastgelegde bronselectie verschillen."
                )
            _validate_overlap(tiles)
            write_index(
                index,
                tiles,
                grid,
                band,
                validate=partial(_compare_samples, vrt, tiles),
                source_identities=identity,
            )
            save_snapshot(index, identity, legacy=vrt)
        except (
            ValueError,
            KeyError,
            OSError,
            ET.ParseError,
            rasterio.errors.RasterioError,
        ) as error:
            raise _migration_error(vrt, str(error)) from error
        write_elevation_qml(index)
    return index
