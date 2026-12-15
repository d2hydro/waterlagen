"""Prepare a reusable AHN tile cache and a production-specific GTI.

Tiles are chosen by coverage: the newest generation is used wherever it has
a published tile, older generations only fill the remaining area. Within a
chosen tile, older generations are never used, also not beneath NoData.
"""

import json
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from hashlib import sha256
from math import isclose, isnan
from pathlib import Path
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.features import rasterize
from osgeo import gdal
from rasterio.windows import Window, from_bounds
from shapely import union_all
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry

from waterlagen._crs import same_crs
from waterlagen._geopackage import write_geopackage_layer_atomically
from waterlagen._geopandas import read_file
from waterlagen._production import ProductionRun
from waterlagen._run_lock import cache_lock
from waterlagen._sources import SourcePreparation, cached_software, prepare_cached
from waterlagen.ahn import AHNService, dekking, get_tiles_features
from waterlagen.ahn._tile_validation import (
    TileValidation,
    TileValidationCache,
    open_validation_cache,
)
from waterlagen.ahn.bronindex import index_path, pin_index
from waterlagen.ahn.dekking import AHNVersion as AHNVersion
from waterlagen.ahn.download import (
    CM_NODATA,
    _prepare_cached_tiles,
    _temporary_tile_path,
    array_float_m_to_cm_int,
)
from waterlagen.ahn.gti import (
    LAYER,
    check_snapshot_sources,
    gti_path,
    mosaic_grid,
    raster_files,
    read_snapshot,
    save_snapshot,
    snapshot_files,
    validate_masked_footprints,
    verify_snapshot,
    write_index,
)
from waterlagen.ahn.migratie import has_ahn_sheets, migrate_vrt
from waterlagen.ahn.provenance import (
    AHN_NORMALIZATION_STEP,
    AHN_RASTER_ROLES,
    AHNPublicationSelection,
    AHNSelection,
    AHNSheet,
    ahn_role_prefix,
)
from waterlagen.ahn.storage import TileStorage
from waterlagen.datastore import DataStore
from waterlagen.logger import get_logger
from waterlagen.raster.hoogtestijl import write_elevation_qml
from waterlagen.raster.vrt import create_cog_file, create_vrt_file
from waterlagen.settings import settings
from waterlagen.software_provenance import SoftwareEnvironment, SoftwareStep
from waterlagen.source_provenance import sha256_file

logger = get_logger(__name__)

LATEST_AHN: tuple[AHNVersion, ...] = (6, 5, 4)
# One 0.5 m cell; smaller overlaps are rounding slivers along sheet borders.
MIN_OVERLAP_M2 = 0.25
# Stored height encoding: dtype, scale, offset and NoData.
Encoding = tuple[str, float, float, float | None]
INT16_CM: Encoding = ("int16", 0.01, 0.0, float(CM_NODATA))
FLOAT32_M: Encoding = ("float32", 1.0, 0.0, -9999.0)


def _overlapping(index: gpd.GeoDataFrame, geometry: BaseGeometry) -> gpd.GeoDataFrame:
    """Select index sheets that share more than a sliver of area with geometry."""
    candidates = index.loc[index.intersects(geometry)]
    overlap = candidates.geometry.intersection(geometry).area
    return candidates.loc[overlap > MIN_OVERLAP_M2].copy()


def _pdok_tiles(
    geometry: BaseGeometry,
    preparation: SourcePreparation,
    cache: Path,
) -> gpd.GeoDataFrame:
    """Select tiles from the standard AHN4 index for drainage workflows."""
    index_path = cache / "ahn_dtm_05_index.gpkg"

    def download_index() -> None:
        index = get_tiles_features(
            ahn_service=AHNService(service="ahn_pdok"), ahn_version=4
        )
        index["tile_id"] = index.index.astype(str)
        write_geopackage_layer_atomically(
            index.reset_index(drop=True),
            index_path,
            layer_name="tiles",
        )

    preparation.ensure(index_path, download_index)
    index = read_file(index_path, layer="tiles").set_index("tile_id")
    if not same_crs(index.crs, settings.crs):
        index = index.to_crs(settings.crs)
    return _overlapping(index, geometry)


def _select_latest(
    cache: Path,
    geometry: BaseGeometry,
    preparation: SourcePreparation,
    versions: tuple[AHNVersion, ...],
    *,
    allow_unpublished: bool,
) -> list[tuple[AHNVersion, dekking.Publication, list[str]]]:
    remaining = set(dekking.required(geometry, dekking.Product.AHN6_KM))
    chosen = []
    for version in sorted(set(versions), reverse=True):
        if not remaining:
            break
        publication = dekking.available_publication(
            cache,
            dekking.KILOMETER[version],
            offline=preparation.offline,
            force=preparation.refresh,
        )
        locations = sorted(remaining & publication.by_location.keys())
        if locations:
            chosen.append((version, publication, locations))
            remaining.difference_update(locations)
    if remaining and not allow_unpublished:
        raise ValueError(
            "AHN mist benodigde kilometerbladen: " + ", ".join(sorted(remaining))
        )
    return chosen


def _fixed_publication_coverage(
    cache: Path,
    geometry: BaseGeometry,
    preparation: SourcePreparation,
    version: AHNVersion,
) -> dekking.SheetCoverage:
    """Require the chosen generation at every published location of its sheet type."""
    product = dekking.FIXED[version]
    required = dekking.sheets_for_area(geometry, settings.crs, product)
    products = (
        tuple(dekking.KILOMETER.values())
        if product.kilometer
        else (dekking.Product.AHN4_TOP, dekking.Product.AHN5_TOP)
    )
    coverages = {
        candidate: dekking.coverage(
            cache,
            candidate,
            required,
            offline=preparation.offline,
            force=preparation.refresh,
        )
        for candidate in products
    }
    selected = coverages[product]
    published_locations = {
        location for coverage in coverages.values() for location in coverage.available
    }
    missing = published_locations - set(selected.available)
    if missing:
        raise dekking.missing_sheets_error(
            (required[location] for location in missing), version
        )
    return selected


def _prepare_tiles(
    store: DataStore,
    preparation: SourcePreparation,
    version: AHNVersion,
    selected: gpd.GeoDataFrame,
    *,
    kilometer: bool = False,
) -> list[Path]:
    """Prepare selected sheets in the shared DTM cache."""
    storage = TileStorage(store, version, "dtm_05", "km" if kilometer else "top")
    service = AHNService(
        service="ahn_pdok" if version == 4 and not kilometer else "ahn_nl"
    )
    return _prepare_cached_tiles(
        selected,
        storage,
        preparation,
        service.download_url_field(ahn_version=version),
        kilometer=kilometer,
    )


def _prepare_version(
    store: DataStore,
    geometry: BaseGeometry,
    preparation: SourcePreparation,
    version: AHNVersion,
    *,
    pdok: bool = True,
    fixed_coverage: dekking.SheetCoverage | None = None,
    required_coverage: BaseGeometry | None = None,
) -> AHNPublicationSelection:
    """Prepare a fixed generation using its native TOP or kilometer sheets."""
    if pdok and version == 4:
        return _prepare_pdok_sheets(store, geometry, preparation, required_coverage)
    if required_coverage is not None:
        geometry = required_coverage
    product = dekking.FIXED[version]
    coverage = fixed_coverage or dekking.coverage(
        store.ahn_cache(),
        product,
        dekking.sheets_for_area(geometry, settings.crs, product),
        offline=preparation.offline,
        force=preparation.refresh,
    )
    if required_coverage is not None:
        if coverage.missing:
            raise dekking.missing_sheets_error(coverage.missing.values(), version)
        footprint = union_all(
            [
                dekking.tile_geometry(product, location)
                for location in coverage.available
            ]
        )
        dekking.require_full_coverage(
            dekking.as_rd(required_coverage, settings.crs),
            "EPSG:28992",
            footprint,
            version,
        )
    return _prepare_published_sheets(
        store, preparation, version, coverage.publication, coverage.available
    )


def _prepare_published_sheets(
    store: DataStore,
    preparation: SourcePreparation,
    version: AHNVersion,
    publication: dekking.Publication,
    locations: list[str],
) -> AHNPublicationSelection:
    tiles = dekking.tile_index(publication, locations, version)
    paths = _prepare_tiles(
        store, preparation, version, tiles, kilometer=publication.product.kilometer
    )
    sheets = []
    for location, path in zip(locations, paths, strict=True):
        name = publication.by_location[location]
        sheets.append(
            AHNSheet.from_file(
                path, location=location, name=name, download_url=publication.urls[name]
            )
        )
    return AHNPublicationSelection.from_index(version, sheets, publication)


def _prepare_pdok_sheets(
    store: DataStore,
    geometry: BaseGeometry,
    preparation: SourcePreparation,
    required_coverage: BaseGeometry | None,
) -> AHNPublicationSelection:
    tiles = _pdok_tiles(geometry, preparation, store.ahn_cache())
    if required_coverage is not None:
        dekking.require_full_coverage(
            required_coverage, settings.crs, tiles.geometry.union_all(), 4
        )
    paths = _prepare_tiles(store, preparation, 4, tiles)
    urls = tiles["url"] if "url" in tiles else [None] * len(tiles)
    sheets = [
        AHNSheet.from_file(
            path,
            location=name,
            name=name,
            download_url=url if isinstance(url, str) else None,
        )
        for path, name, url in zip(paths, tiles.index, urls, strict=True)
    ]
    return AHNPublicationSelection.from_index(4, sheets)


def _encoding(raster: rasterio.io.DatasetReader) -> Encoding:
    """Return dtype, scale, offset and NoData of the height band."""
    nodata = raster.nodata
    return (
        raster.dtypes[0],
        float(raster.scales[0]),
        float(raster.offsets[0]),
        None if nodata is None or isnan(nodata) else float(nodata),
    )


def _write_normalized(
    source: Path,
    target: Path,
    encoding: Encoding,
    identities: dict[str, dict[str, object]],
) -> None:
    """Re-encode the heights of ``source``; the shared original stays intact."""
    dtype, scale, offset, nodata = encoding
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = _temporary_tile_path(target)
    try:
        check_snapshot_sources(identities)
        with rasterio.open(source) as src:
            profile = src.profile.copy()
            profile.update(
                driver="GTiff",
                dtype=dtype,
                nodata=nodata,
                compress="deflate",
                predictor=2,
                tiled=True,
                blockxsize=512,
                blockysize=512,
                bigtiff="IF_SAFER",
            )
            with rasterio.open(temporary, "w", **profile) as dst:
                dst.scales, dst.offsets = (scale,), (offset,)
                for row in range(0, src.height, 1024):
                    window = Window(0, row, src.width, min(1024, src.height - row))
                    stored = src.read(1, window=window, masked=True)
                    invalid = np.ma.getmaskarray(stored) | ~np.isfinite(stored.data)
                    if src.nodata is not None:
                        invalid |= stored.data == src.nodata
                    metres = (
                        stored.data.astype("float64") * src.scales[0] + src.offsets[0]
                    )
                    metres[invalid] = np.nan
                    if (dtype, scale, offset) == ("int16", 0.01, 0.0):
                        values, _ = array_float_m_to_cm_int(metres, nodata=None)
                    else:
                        values = ((metres - offset) / scale).astype(dtype)
                        values[~np.isfinite(metres)] = nodata
                    dst.write(values, 1, window=window)
        check_snapshot_sources(identities)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def _normalize_sources(
    store: DataStore,
    sources: dict[Path, AHNVersion],
    originals: dict[str, dict[str, object]] | None = None,
    *,
    validated: dict[Path, TileValidation] | None = None,
    software: SoftwareEnvironment | None = None,
    validation_cache: TileValidationCache | None = None,
) -> dict[Path, AHNVersion]:
    """Give all tiles one height encoding, writing local copies where needed.

    Reuse shared originals whose encoding and NoData are suitable for the mosaic.
    Normalize mixed encodings to Int16 centimetres (scale 0.01), or Float32
    metres when ``M_TO_CM`` is switched off. Local copies retain the source mask
    by storing NoData for invalid cells.
    """
    if originals is None:
        originals = snapshot_files(
            [], [file for path in sources for file in raster_files(path.resolve())]
        )
    check_snapshot_sources(originals)
    if validated is None:
        with open_validation_cache(store.ahn_cache()) as validations:
            validated = {path: validations.validate(path) for path in sources}
    encodings = {
        path: (
            tile.band.dtype,
            tile.band.scale,
            tile.band.offset,
            None
            if tile.band.nodata is None or isnan(tile.band.nodata)
            else tile.band.nodata,
        )
        for path, tile in validated.items()
    }
    invalid_values = {path for path, tile in validated.items() if tile.needs_cleanup}
    common_encodings = set(encodings.values())
    if len(common_encodings) == 1 and all(
        encoding[3] is not None and np.isfinite(encoding[3])
        for encoding in common_encodings
    ):
        target = common_encodings.pop()
    else:
        target = INT16_CM if settings.m_to_cm else FLOAT32_M
    if invalid_values or any(encoding != target for encoding in encodings.values()):
        logger.info(
            "AHN-tegels lokaal omzetten voor gelijke hoogtecodering en geldigheid"
        )
    normalized = {}
    for path, version in sources.items():
        if encodings[path] == target and path not in invalid_values:
            normalized[path] = version
            continue
        inputs = dict(
            zip(AHN_RASTER_ROLES.values(), raster_files(path.resolve()), strict=True)
        )
        identities = {str(file): originals[str(file)] for file in inputs.values()}
        if validation_cache is not None:
            lookup = json.dumps([4, version, target, identities], sort_keys=True)
            lookup_key = sha256(lookup.encode()).hexdigest()
            cached = validation_cache.normalized_path(lookup_key)
            if cached is not None:
                normalized[cached] = version
                continue
        hashes = {
            name: sha256_file(file) if file.is_file() else None
            for name, file in inputs.items()
        }
        # Nieuwe broninhoud krijgt een eigen kopie. Bestaande mozaïeken houden
        # de eerder vastgelegde genormaliseerde rasters.
        key_inputs = json.dumps([4, target, identities, hashes], sort_keys=True)
        cache_key = sha256(key_inputs.encode()).hexdigest()[:16]
        copy = (
            store.ahn_cache()
            / "genormaliseerd"
            / f"AHN{version}"
            / cache_key
            / path.name
        )
        prepare_cached(
            copy,
            inputs,
            partial(_write_normalized, path, copy, target, identities),
            migration_paths={
                name: identities[str(file)] for name, file in inputs.items()
            },
            software=SoftwareStep(
                name=AHN_NORMALIZATION_STEP,
                software=software,
                parameters={
                    "generation": version,
                    "encoding": str(target),
                    "crs": settings.crs,
                },
            )
            if software
            else None,
        )
        copy = copy.resolve()
        if validation_cache is not None:
            validation_cache.record_normalization(lookup_key, copy)
        normalized[copy] = version
    check_snapshot_sources(originals)
    return normalized


def _version_lut(nodata: float, dtype: str, version: int) -> str:
    """Map stored NoData to 0 and every other stored value to ``version``."""
    if np.issubdtype(np.dtype(dtype), np.integer):
        integer = np.iinfo(dtype)
        low, high = float(integer.min), float(integer.max)
        below, above = nodata - 1, nodata + 1
    else:
        floating = np.finfo(dtype)
        low, high = float(floating.min), float(floating.max)
        below = float(np.nextafter(np.float32(nodata), np.float32(-np.inf)))
        above = float(np.nextafter(np.float32(nodata), np.float32(np.inf)))
    points = []
    if nodata > low:
        points += [(low, version), (below, version)]
    points.append((nodata, 0))
    if nodata < high:
        points += [(above, version), (high, version)]
    return ",".join(f"{value!r}:{code}" for value, code in points)


def _child(element: ET.Element, name: str) -> ET.Element:
    """Return a required VRT element; GDAL always writes these."""
    child = element.find(name)
    if child is None:
        raise ValueError(f"VRT mist het element {name}")
    return child


def _mosaic(target: Path, sources: dict[Path, AHNVersion]) -> None:
    """Stack aligned tiles oldest to newest; a newer tile hides older ones.

    Sources are opaque: inside a newer tile, older generations are not used,
    also not where the newer tile has NoData. ``ahn_versie.vrt`` uses the
    same sources and gives the generation per cell, or 0 for NoData.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp.vrt")
    if not sources:
        raise ValueError("AHN-mozaïek vereist bronbestanden")
    encoding = None
    for path in sources:
        with rasterio.open(path) as raster:
            transform = raster.transform
            rd_nap = (
                raster.crs is not None
                and raster.crs.to_epsg() == 7415
                and same_crs(settings.crs, "EPSG:28992")
            )
            if (
                not (rd_nap or same_crs(raster.crs, settings.crs))
                or raster.count != 1
                or (transform.a, transform.b, transform.d, transform.e)
                != (0.5, 0, 0, -0.5)
                or not isclose(
                    transform.c * 2, round(transform.c * 2), rel_tol=0, abs_tol=1e-7
                )
                or not isclose(
                    transform.f * 2, round(transform.f * 2), rel_tol=0, abs_tol=1e-7
                )
                or raster.nodata is None
                or isnan(raster.nodata)
            ):
                raise ValueError(
                    f"AHN-tegel is geen uitgelijnd 0,5 m-raster met NoData: {path}"
                )
            current = _encoding(raster)
            if encoding is not None and encoding != current:
                raise ValueError(
                    f"AHN-tegels gebruiken verschillende hoogtecoderingen: {path}"
                )
            encoding = current
    assert encoding is not None
    dtype, scale, offset, nodata = encoding
    if nodata is None:
        raise ValueError("AHN-tegels hebben geen NoData-waarde")

    try:
        mosaic = gdal.BuildVRT(
            str(temporary),
            [str(path) for path in sources],
            options=gdal.BuildVRTOptions(
                strict=True,
                bandList=[1],
                allowProjectionDifference=True,
                outputSRS=settings.crs,
                srcNodata="None",
                VRTNodata=nodata,
            ),
        )
        band = mosaic.GetRasterBand(1)
        band.SetScale(scale)
        band.SetOffset(offset)
        band.SetUnitType("m")
        band = None
        mosaic = None
        temporary.replace(target)

        # The generation map reuses the opaque sources and maps their values.
        tree = ET.parse(target)
        band_xml = _child(tree.getroot(), "VRTRasterBand")
        band_xml.set("dataType", "Byte")
        for name in ("Scale", "Offset", "UnitType", "Metadata"):
            element = band_xml.find(name)
            if element is not None:
                band_xml.remove(element)
        _child(band_xml, "NoDataValue").text = "0"
        for source in band_xml.findall("ComplexSource") + band_xml.findall(
            "SimpleSource"
        ):
            filename = _child(source, "SourceFilename")
            path = Path(filename.text or "")
            if filename.get("relativeToVRT") == "1":
                path = target.parent / path
            source.tag = "ComplexSource"
            for name in ("NODATA", "ScaleOffset", "ScaleRatio", "LUT"):
                element = source.find(name)
                if element is not None:
                    source.remove(element)
            ET.SubElement(source, "LUT").text = _version_lut(
                nodata, dtype, sources[path.resolve()]
            )
        tree.write(temporary, encoding="utf-8")
        temporary.replace(target.with_name("ahn_versie.vrt"))
    finally:
        temporary.unlink(missing_ok=True)


def prepare_ahn_selection(
    store: DataStore,
    geometry: BaseGeometry,
    preparation: SourcePreparation,
    *,
    versions: tuple[AHNVersion, ...] = (4,),
    pdok_ahn4: bool = True,
    fixed_coverage: dekking.SheetCoverage | None = None,
    required_coverage: BaseGeometry | None = None,
    publication_coverage: bool = False,
) -> AHNSelection:
    """Prepare the original terrain sheets and return their realized selection.

    With multiple generations, require one tile per official kilometer sheet.
    A fixed DEM generation uses the native TOP or kilometer product, with any
    previously checked coverage passed in by the DEM workflow. The standard
    AHN4 drainage selection uses the PDOK index.

    With ``required_coverage``, select only the area requiring full coverage,
    except that the AHN4 PDOK route keeps selecting across ``geometry``.
    With ``publication_coverage``, search within ``geometry`` and require
    coverage only at locations published for the selected sheet type.
    """
    versions = tuple(sorted(set(versions), reverse=True))
    if not versions:
        raise ValueError("Kies ten minste één AHN-versie.")
    if len(versions) > 1:
        rd = dekking.as_rd(
            required_coverage if required_coverage is not None else geometry,
            settings.crs,
        )
        chosen = _select_latest(
            store.ahn_cache(),
            rd,
            preparation,
            versions,
            allow_unpublished=publication_coverage,
        )
        if required_coverage is not None:
            footprint = union_all(
                [
                    box(*dekking.kilometer_bounds(location))
                    for _, _, locations in chosen
                    for location in locations
                ]
            )
            dekking.require_full_coverage(rd, "EPSG:28992", footprint, None)
        selection = AHNSelection(
            publications=[
                _prepare_published_sheets(
                    store, preparation, version, publication, locations
                )
                for version, publication, locations in chosen
            ]
        )
    elif publication_coverage:
        [version] = versions
        coverage = _fixed_publication_coverage(
            store.ahn_cache(), geometry, preparation, version
        )
        selection = AHNSelection(
            publications=[
                _prepare_published_sheets(
                    store,
                    preparation,
                    version,
                    coverage.publication,
                    coverage.available,
                )
            ]
        )
    else:
        selection = AHNSelection(
            publications=[
                _prepare_version(
                    store,
                    geometry,
                    preparation,
                    versions[0],
                    pdok=pdok_ahn4,
                    fixed_coverage=fixed_coverage,
                    required_coverage=required_coverage,
                )
            ]
        )
    if not any(group.sheets for group in selection.publications):
        raise ValueError("Geen gepubliceerde AHN-tegels in het benodigde rekengebied")
    return selection


def _legacy_vrt_identity(
    vrt: Path, run_path: Path, metadata: dict
) -> dict[str, object] | None:
    """Find the VRT identity checked by the previous production workflow."""
    if vrt == run_path / "input" / "ahn.vrt":
        checkpoint = run_path / "dem_inputs.json"
        if checkpoint.is_file():
            inputs = json.loads(checkpoint.read_text(encoding="utf-8")).get(
                "inputs", []
            )
            if inputs:
                return inputs[0]
    return metadata.get("inputs", {}).get("ahn")


def _is_legacy_pdok_run(vrt: Path, run_path: Path, metadata: dict) -> bool:
    """Recognize the persisted drainage route that used the original PDOK4 TIFFs."""
    return (
        vrt == run_path / "berekening" / "ahn" / "ahn.vrt"
        and metadata.get("dataset") == "afwateringseenheden"
        and metadata.get("parameters", {}).get("ahn_version", 4) == 4
    )


def _check_saved_coverage(
    index: Path, area: BaseGeometry, version: AHNVersion | None
) -> None:
    """Check realized tile footprints from the saved GTI, without pixel reads."""
    sheets = read_file(index, layer=LAYER, columns=[])
    if not same_crs(sheets.crs, settings.crs):
        sheets = sheets.to_crs(settings.crs)
    dekking.require_full_coverage(
        area, settings.crs, sheets.geometry.union_all(), version
    )


def prepare_ahn(
    store: DataStore,
    geometry: BaseGeometry,
    target_vrt: Path,
    preparation: SourcePreparation,
    *,
    versions: tuple[AHNVersion, ...] = (4,),
    include_version_raster: bool = False,
    fixed_coverage: dekking.SheetCoverage | None = None,
    run: ProductionRun | None = None,
    required_coverage: BaseGeometry | None = None,
    publication_coverage: bool = False,
) -> Path:
    """Prepare a pinned AHN terrain GTI, migrating a saved VRT at first use.

    ``target_vrt`` retains the historical path argument. The returned path
    names the GTI used for terrain reads. Use ``required_coverage`` for full
    geographic coverage or ``publication_coverage`` to allow locations where
    no generation publishes a sheet of the selected type.
    """
    pdok = not include_version_raster and set(versions) == {4}
    fixed_version = versions[0] if len(versions) == 1 else None
    target = gti_path(target_vrt)
    recorded = run.metadata.get("source_provenance", {}).get("ahn") if run else None
    selection = AHNSelection.model_validate(recorded) if recorded is not None else None
    selected_files = {}
    older_selection = selection is not None and selection.has_unrecorded_sidecars()
    if selection is not None:
        selection.check_source_files()
        if run is not None:
            selected_files = selection.register(run, store)
    legacy_vrt = target_vrt != target and target_vrt.is_file()
    legacy_pdok_run = (
        older_selection
        and pdok
        and run is not None
        and _is_legacy_pdok_run(target_vrt, run.path, run.metadata)
    )
    previous = read_snapshot(target) if run is not None else None
    # A cached historical migration needs the same proof as its first build.
    if (
        previous is not None
        and target.is_file()
        and not (older_selection and legacy_vrt)
    ):
        verify_snapshot(target)
        if selection is not None:
            captured = previous["sources"]
            for path, identity in selection.source_identities().items():
                if captured.get(path) != identity:
                    raise ValueError(f"Vastgelegde AHN-bron wijkt af: {path}.")
            if older_selection and not all(
                str(path) in captured
                for publication in selection.publications
                for sheet in publication.sheets
                for path in raster_files(sheet.path)
            ):
                raise ValueError(
                    f"Onvolledige AHN-bronregistratie voor {target}. Kies een nieuwe --run-id."
                )
        if required_coverage is not None:
            _check_saved_coverage(target, required_coverage, fixed_version)
        write_elevation_qml(target)
        return target
    if legacy_vrt:
        migrated = migrate_vrt(
            target_vrt,
            target,
            selection=selection,
            generation=fixed_version,
            version_lut=_version_lut,
            legacy_identity=(
                _legacy_vrt_identity(target_vrt, run.path, run.metadata)
                if run is not None and older_selection
                else None
            ),
            legacy_pdok_run=legacy_pdok_run,
        )
        if required_coverage is not None:
            _check_saved_coverage(migrated, required_coverage, fixed_version)
        return migrated
    if previous is not None:
        check_snapshot_sources(previous["sources"])
    if older_selection:
        raise ValueError(
            f"Onvolledige AHN-bronregistratie zonder verifieerbaar mozaïek: {target}. "
            "Kies een nieuwe --run-id."
        )

    if selection is None:
        selection = prepare_ahn_selection(
            store,
            geometry,
            preparation,
            versions=versions,
            pdok_ahn4=pdok,
            fixed_coverage=fixed_coverage,
            required_coverage=required_coverage,
            publication_coverage=publication_coverage,
        )
        if run is not None:
            selected_files = selection.register(run, store)
    selected = {
        sheet.path: (group.generation, sheet)
        for group in selection.publications
        for sheet in group.sheets
    }
    if not selected:
        raise ValueError("Geen gepubliceerde AHN-tegels in het benodigde rekengebied")
    sources = {path: generation for path, (generation, _) in selected.items()}
    originals = selection.source_identities()
    check_snapshot_sources(originals)
    with open_validation_cache(store.ahn_cache()) as validations:
        validated = {
            sheet.path: validations.validate(
                sheet.path,
                dekking.kilometer_bounds(sheet.location)
                if group.product.kilometer
                else None,
            )
            for group in selection.publications
            for sheet in group.sheets
        }
        for source_tile in validated.values():
            for source_name, identity in source_tile.identities.items():
                if originals[source_name] != identity:
                    raise ValueError(f"Vastgelegde AHN-bron wijkt af: {source_name}.")
        if (
            run is not None
            and recorded is None
            and required_coverage is None
            and not publication_coverage
        ):
            check_snapshot_sources(originals)
            run.record_source("ahn", selection.model_dump(mode="json"))
            check_snapshot_sources(originals)
        raster_sources = (
            sources
            if pdok
            else _normalize_sources(
                store,
                sources,
                originals,
                validated=validated,
                software=preparation.download_software(),
                # Publicatieherkomst vereist inhoudsbewijs voor bron en afgeleide kopie.
                validation_cache=None if selected_files else validations,
            )
        )
        # The mosaic may use derived copies. Capture their identities from the
        # validation that supplies their metadata, to keep those facts paired.
        identities = originals.copy()
        sheets = []
        for raster_path, (generation, source_sheet) in zip(
            raster_sources, selected.values(), strict=True
        ):
            tile = validated.get(raster_path)
            if tile is None:
                tile = validations.validate(raster_path)
                identities.update(tile.identities)
            sheets.append(
                tile.index_sheet(
                    source_sheet.name,
                    source_sheet.location,
                    generation,
                    download_url=source_sheet.catalog_download_url,
                    opaque=not pdok,
                )
            )
    if run is not None and selected_files:
        # Verbind de genormaliseerde rasters en bijlagen aan hun eigen AHN-kaartblad.
        normalized = {}
        parents = {}
        previous_steps = {}
        for normalized_path, (original, (generation, original_sheet)) in zip(
            raster_sources, selected.items(), strict=True
        ):
            if normalized_path == original:
                continue
            prefix = ahn_role_prefix(generation, original_sheet.name)
            previous_steps[prefix + "normalisatie"] = cached_software(
                normalized_path, migration_paths=True
            )
            original_files = {
                prefix + part: selected_files[prefix + part]
                for part in AHN_RASTER_ROLES
            }
            for file, part in zip(
                raster_files(normalized_path), AHN_RASTER_ROLES, strict=True
            ):
                name = prefix + part
                normalized[name] = file
                parents[name] = original_files
        if normalized:
            run.record_software_dependencies(previous_steps)
            run.record_source_files(
                store,
                "ahn_normalization",
                normalized,
                parents=parents,
                operation="conversion",
                details={
                    name: {
                        "conversion": "AHN-hoogtecodering en geldigheid normaliseren"
                    }
                    for name in normalized
                },
            )
    band = sheets[0].band
    for sheet in sheets:
        if (sheet.band.dtype, sheet.band.scale, sheet.band.offset) != (
            band.dtype,
            band.scale,
            band.offset,
        ):
            raise ValueError(f"Ongelijke AHN-hoogtecodering: {sheet.path}")
    mask_band = any(sheet.explicit_mask for sheet in sheets)
    if mask_band:
        validate_masked_footprints(sheets)
    crs = sheets[0].grid.crs if pdok else settings.crs
    if required_coverage is not None:
        footprint = union_all([box(*sheet.grid.bounds) for sheet in sheets])
        if not same_crs(crs, settings.crs):
            footprint = gpd.GeoSeries([footprint], crs=crs).to_crs(settings.crs).iloc[0]
        dekking.require_full_coverage(
            required_coverage, settings.crs, footprint, fixed_version
        )
    if (
        run is not None
        and recorded is None
        and (required_coverage is not None or publication_coverage)
    ):
        check_snapshot_sources(originals)
        run.record_source("ahn", selection.model_dump(mode="json"))
        check_snapshot_sources(originals)
    if not pdok:
        band = replace(band, unit="m")
    target.parent.mkdir(parents=True, exist_ok=True)
    with cache_lock(target):
        previous = read_snapshot(target)
        if (
            target.is_file()
            and previous is not None
            and previous["sources"] == identities
        ):
            verify_snapshot(target)
            write_elevation_qml(target)
            return target
        write_index(
            target,
            sheets,
            mosaic_grid(sheets, crs),
            band,
            mask_band=mask_band,
            source_identities=identities,
        )
        save_snapshot(target, identities)
        write_elevation_qml(target)
    return target


def default_ahn_mosaic(store: DataStore) -> Path:
    """Use the default AHN4 source index, migrating the datastore's VRT if needed."""
    vrt = store.ahn_vrt()
    if vrt.is_file():
        return _migrate_local_ahn(vrt, store.ahn_cache() / "gemigreerd", generation=4)
    storage = TileStorage(store, 4, "dtm_05", "top")
    index = index_path(storage)
    if index.is_file():
        return pin_index(storage)
    raise FileNotFoundError(f"AHN-bronmozaïek ontbreekt: {index} of {vrt}")


def local_ahn_mosaic(store: DataStore, path: Path) -> Path:
    """Resolve an explicit terrain raster using the datastore's migration cache."""
    return prepare_explicit_ahn(path, lambda: store.ahn_cache() / "gemigreerd")


def prepare_explicit_ahn(path: Path, migration_dir: Path | Callable[[], Path]) -> Path:
    """Migrate a recognized AHN VRT or retain the caller's own terrain raster."""
    if path.suffix.lower() != ".vrt" or not path.is_file():
        return path
    selection = None
    legacy_identity = None
    legacy_pdok_run = False
    expected_run_path = {
        ("input", "ahn.vrt"): path.parent.parent,
        ("berekening", "ahn", "ahn.vrt"): path.parent.parent.parent,
    }
    for parts, run_path in expected_run_path.items():
        if path.parts[-len(parts) :] == parts and (run_path / "run.json").is_file():
            saved = json.loads((run_path / "run.json").read_text(encoding="utf-8"))
            provenance = saved.get("source_provenance", {}).get("ahn", {})
            if provenance.get("kind") == "ahn_selection":
                selection = AHNSelection.model_validate(provenance)
                selection.check_source_files()
                if selection.has_unrecorded_sidecars():
                    legacy_identity = _legacy_vrt_identity(path, run_path, saved)
                    legacy_pdok_run = _is_legacy_pdok_run(path, run_path, saved)
    if selection is None and not has_ahn_sheets(path):
        return path
    directory = migration_dir() if callable(migration_dir) else migration_dir
    return _migrate_local_ahn(
        path,
        directory,
        selection=selection,
        legacy_identity=legacy_identity,
        legacy_pdok_run=legacy_pdok_run,
    )


def _migrate_local_ahn(
    path: Path,
    migration_dir: Path,
    *,
    selection: AHNSelection | None = None,
    generation: int | None = None,
    legacy_identity: dict[str, object] | None = None,
    legacy_pdok_run: bool = False,
) -> Path:
    # A datastore can point to a shared read-only source tree.
    key = sha256(str(path.resolve()).encode()).hexdigest()[:16]
    index = migration_dir / key / gti_path(path).name
    return migrate_vrt(
        path,
        index,
        selection=selection,
        generation=generation,
        version_lut=_version_lut,
        legacy_identity=legacy_identity,
        legacy_pdok_run=legacy_pdok_run,
    )


def rasterize_ahn_generations(
    index: Path, reference: rasterio.io.DatasetReader
) -> np.ndarray:
    """Rasterize selected AHN generations on a core grid in GTI priority order.

    The caller masks out cells without an original terrain height.
    """
    sheets = read_file(index, layer=LAYER, bbox=tuple(reference.bounds))
    values = np.zeros(reference.shape, dtype=np.uint8)
    if not sheets.empty:
        ordered = sheets.sort_values("priority")
        if not ordered["generation"].isin(LATEST_AHN).all():
            raise ValueError(f"Ongeldige AHN-generatie in bronindex: {index}")
        rasterize(
            zip(ordered.geometry, ordered["generation"], strict=True),
            out=values,
            transform=reference.transform,
        )
    return values


def _export_gti_versions(index: Path, tiles: list[Path], folder: Path) -> list[Path]:
    """Rasterize selected sheet generations and clear cells without source height."""
    clipped = []
    with rasterio.open(index) as terrain:
        for number, tile in enumerate(tiles):
            with rasterio.open(tile) as reference:
                window = (
                    from_bounds(*reference.bounds, terrain.transform)
                    .round_offsets()
                    .round_lengths()
                )
                values = rasterize_ahn_generations(index, reference)
                heights = terrain.read(1, window=window, boundless=True, masked=True)
                values[np.ma.getmaskarray(heights)] = 0
                profile = dict(
                    driver="GTiff",
                    count=1,
                    dtype="uint8",
                    nodata=0,
                    width=reference.width,
                    height=reference.height,
                    crs=terrain.crs,
                    transform=reference.transform,
                    compress="deflate",
                )
            target = folder / f"{number}.tif"
            temporary = _temporary_tile_path(target)
            try:
                with rasterio.open(temporary, "w", **profile) as output:
                    output.write(values, 1)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
            clipped.append(target)
    return clipped


def export_ahn_versions(input_vrt: Path, tiles: list[Path], output: Path) -> Path:
    """Export the AHN generation over the same tile footprints as the DEM."""
    tile_dir = output / "input" / "ahn_versie"
    tile_dir.mkdir(parents=True, exist_ok=True)
    if input_vrt.name.endswith(".gti.gpkg"):
        clipped = _export_gti_versions(input_vrt, tiles, tile_dir)
        vrt = create_vrt_file(output / "ahn_versie.vrt", files=clipped)
        return create_cog_file(vrt, output / "ahn_versie.tif", overwrite=True)
    clipped = []
    for number, tile in enumerate(tiles):
        with rasterio.open(tile) as reference:
            left, bottom, right, top = reference.bounds
        target = tile_dir / f"{number}.vrt"
        dataset = gdal.Translate(
            str(target),
            str(input_vrt),
            format="VRT",
            projWin=(left, top, right, bottom),
        )
        dataset.FlushCache()
        dataset = None
        clipped.append(target)
    vrt = create_vrt_file(output / "ahn_versie.vrt", files=clipped)
    return create_cog_file(vrt, output / "ahn_versie.tif", overwrite=True)
