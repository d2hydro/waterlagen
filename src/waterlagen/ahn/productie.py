"""Prepare a reusable AHN tile cache and a production-specific VRT.

Tiles are chosen by coverage: the newest generation is used wherever it has
a published tile, older generations only fill the remaining area. Within a
chosen tile, older generations are never used, also not beneath NoData.
"""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from hashlib import sha256
from math import isclose, isnan
from os.path import normcase
from pathlib import Path
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.enums import MaskFlags
from osgeo import gdal
from rasterio.windows import Window
from shapely.geometry.base import BaseGeometry

from waterlagen._crs import same_crs
from waterlagen._geopackage import write_geopackage_layer_atomically
from waterlagen._geopandas import read_file
from waterlagen._production import ProductionRun
from waterlagen._sources import SourcePreparation, prepare_cached
from waterlagen.ahn import AHNService, dekking, download_ahn, get_tiles_features
from waterlagen.ahn.dekking import AHNVersion as AHNVersion
from waterlagen.ahn.download import (
    CM_NODATA,
    _is_reusable_ahn_tile,
    _temporary_tile_path,
    array_float_m_to_cm_int,
)
from waterlagen.ahn.provenance import AHNPublicationSelection, AHNSelection, AHNSheet
from waterlagen.ahn.storage import download_target, reachable_source
from waterlagen.datastore import DataStore
from waterlagen.logger import get_logger
from waterlagen.raster.vrt import create_cog_file, create_vrt_file
from waterlagen.settings import settings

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


def _version_cache(store: DataStore, version: AHNVersion) -> Path:
    """Return the metadata cache for one generation."""
    cache = store.ahn_cache()
    if version != 4:
        cache = cache / f"ahn{version}"
    return cache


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
    if remaining:
        raise ValueError(
            "AHN mist benodigde kilometerbladen: " + ", ".join(sorted(remaining))
        )
    return chosen


def _find_local_tile(
    store: DataStore, directory: Path, version: AHNVersion, name: str
) -> Path | None:
    """Return a reusable tile from the source folder or the local download folder."""
    candidates = (
        directory / f"{name}.tif",
        store.ahn_download_directory / f"AHN{version}" / f"{name}.tif",
    )
    for path in candidates:
        if _is_reusable_ahn_tile(path):
            return path
    return None


def _prepare_tiles(
    store: DataStore,
    preparation: SourcePreparation,
    version: AHNVersion,
    selected: gpd.GeoDataFrame,
    *,
    kilometer: bool = False,
) -> list[Path]:
    """Return reusable tile paths for one generation, downloading missing tiles.

    Local tiles are looked up first, including the local download folder. A
    shared source folder only has to be reachable when tiles are still missing.
    """
    if selected.empty:
        return []
    directory = store.ahn_tiles(version)
    custom = bool(store.ahn_data_dir or getattr(store, f"ahn{version}_data_dir"))

    paths: dict[str, Path] = {}
    pending = []
    for name in selected.index:
        found = _find_local_tile(store, directory, version, name)
        paths[name] = found or directory / f"{name}.tif"
        refresh = (
            preparation.refresh and paths[name].resolve() not in preparation.prepared
        )
        if found is None or refresh:
            pending.append(name)

    if pending:
        if preparation.offline:
            raise FileNotFoundError(
                f"Geldige AHN-tegel ontbreekt in offline modus: {paths[pending[0]]}"
            )
        destination = _download_directory(store, directory, version, custom, pending)
        for name in pending:
            paths[name] = destination / f"{name}.tif"
        _download_tiles(
            store,
            version,
            selected.loc[pending],
            destination,
            preparation,
            kilometer=kilometer,
        )
    preparation.prepared.update(path.resolve() for path in paths.values())
    return list(paths.values())


def _download_directory(
    store: DataStore,
    directory: Path,
    version: AHNVersion,
    custom: bool,
    pending: list[str],
) -> Path:
    """Choose where missing tiles are written; shared folders must be reachable."""
    if not custom:
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except PermissionError:
            pass
        return download_target(store, directory, version, len(pending))
    override = getattr(store, f"ahn{version}_data_dir")
    if store.ahn_data_dir and store.ahn_data_dir.is_dir() and not override:
        try:
            directory.mkdir(exist_ok=True)
        except PermissionError:
            return download_target(store, directory, version, len(pending))
    if not directory.is_dir():
        directory = reachable_source(directory, version)
    return download_target(store, directory, version, len(pending))


def _download_tiles(
    store: DataStore,
    version: AHNVersion,
    tiles: gpd.GeoDataFrame,
    destination: Path,
    preparation: SourcePreparation,
    *,
    kilometer: bool,
) -> None:
    """Download tiles; AHN6 sheets are small and fetched in parallel."""

    def download_batch(names: list[str]) -> None:
        download_ahn(
            ahn_dir=_version_cache(store, version),
            ahn_version=version,
            service="ahn_pdok" if version == 4 and not kilometer else "ahn_nl",
            tile_index=tiles.loc[names],
            tile_directory=destination,
            missing_only=not preparation.refresh,
            create_vrt=False,
        )

    names = list(tiles.index)
    if kilometer and len(names) > 1:
        with ThreadPoolExecutor(max_workers=8) as pool:
            batches = [names[start::8] for start in range(min(8, len(names)))]
            list(pool.map(download_batch, batches))
    else:
        download_batch(names)


def _prepare_version(
    store: DataStore,
    geometry: BaseGeometry,
    preparation: SourcePreparation,
    version: AHNVersion,
    *,
    pdok: bool = True,
    fixed_coverage: dekking.SheetCoverage | None = None,
) -> AHNPublicationSelection:
    """Prepare a fixed generation using its native TOP or kilometer sheets."""
    if pdok and version == 4:
        return _prepare_pdok_sheets(store, geometry, preparation)
    product = dekking.FIXED[version]
    coverage = fixed_coverage or dekking.coverage(
        store.ahn_cache(),
        product,
        dekking.sheets_for_area(geometry, settings.crs, product),
        offline=preparation.offline,
        force=preparation.refresh,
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
    for location, path, expected in zip(locations, paths, tiles.geometry, strict=True):
        if publication.product.kilometer:
            _validate_kilometer(path, expected)
        name = publication.by_location[location]
        sheets.append(
            AHNSheet.from_file(
                path, location=location, name=name, download_url=publication.urls[name]
            )
        )
    return AHNPublicationSelection.from_index(version, sheets, publication)


def _prepare_pdok_sheets(
    store: DataStore, geometry: BaseGeometry, preparation: SourcePreparation
) -> AHNPublicationSelection:
    tiles = _pdok_tiles(geometry, preparation, store.ahn_cache())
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


def _write_normalized(source: Path, target: Path, encoding: Encoding) -> None:
    """Re-encode the heights of ``source``; the shared original stays intact."""
    dtype, scale, offset, nodata = encoding
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = _temporary_tile_path(target)
    try:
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
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def _requires_validity_cleanup(raster: rasterio.io.DatasetReader) -> bool:
    if raster.nodata is None or not np.isfinite(raster.nodata):
        return True
    if set(raster.mask_flag_enums[0]) - {MaskFlags.nodata, MaskFlags.all_valid}:
        return True
    if np.issubdtype(raster.dtypes[0], np.floating):
        for row in range(0, raster.height, 1024):
            window = Window(0, row, raster.width, min(1024, raster.height - row))
            if not np.isfinite(raster.read(1, window=window)).all():
                return True
    return False


def _normalize_sources(
    store: DataStore, sources: dict[Path, AHNVersion]
) -> dict[Path, AHNVersion]:
    """Give all tiles one height encoding, writing local copies where needed.

    Reuse shared originals whose encoding and NoData are suitable for the VRT.
    Normalize mixed encodings to Int16 centimetres (scale 0.01), or Float32
    metres when ``M_TO_CM`` is switched off. Local copies retain the source mask
    by storing NoData for invalid cells.
    """
    encodings = {}
    invalid_values = set()
    for path in sources:
        with rasterio.open(path) as raster:
            encodings[path] = _encoding(raster)
            if _requires_validity_cleanup(raster):
                invalid_values.add(path)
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
        stat = path.stat()
        mask = path.with_suffix(path.suffix + ".msk")
        inputs = {"bron": path}
        if mask.is_file():
            inputs["masker"] = mask
        mask_identity = (
            (mask.stat().st_mtime_ns, mask.stat().st_size)
            if "masker" in inputs
            else None
        )
        source = (
            2,
            normcase(str(path.resolve())),
            stat.st_mtime_ns,
            stat.st_size,
            mask_identity,
            target,
        )
        cache_key = sha256(repr(source).encode()).hexdigest()[:16]
        copy = (
            store.ahn_cache()
            / "genormaliseerd"
            / f"AHN{version}"
            / cache_key
            / path.name
        )
        prepare_cached(copy, inputs, partial(_write_normalized, path, copy, target))
        normalized[copy.resolve()] = version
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


def _validate_kilometer(path: Path, expected: BaseGeometry) -> None:
    with rasterio.open(path) as raster:
        is_rd = same_crs(raster.crs, "EPSG:28992") or (
            raster.crs is not None and raster.crs.to_epsg() == 7415
        )
        if (
            not is_rd
            or raster.count != 1
            or raster.transform.a != 0.5
            or raster.transform.e != -0.5
            or raster.transform.b
            or raster.transform.d
            or tuple(raster.bounds) != expected.bounds
        ):
            raise ValueError(
                f"AHN-tegel heeft onjuiste RD-kilometergrenzen of rasterindeling: {path}"
            )


def prepare_ahn_selection(
    store: DataStore,
    geometry: BaseGeometry,
    preparation: SourcePreparation,
    *,
    versions: tuple[AHNVersion, ...] = (4,),
    pdok_ahn4: bool = True,
    fixed_coverage: dekking.SheetCoverage | None = None,
) -> AHNSelection:
    """Prepare the original terrain sheets and return their realized selection.

    With multiple generations, require one tile per official kilometer sheet.
    A fixed DEM generation uses the native TOP or kilometer product, with any
    previously checked coverage passed in by the DEM workflow. The standard
    AHN4 drainage selection uses the PDOK index.
    """
    versions = tuple(sorted(set(versions), reverse=True))
    if not versions:
        raise ValueError("Kies ten minste één AHN-versie.")
    if len(versions) > 1:
        rd = dekking.as_rd(geometry, settings.crs)
        chosen = _select_latest(store.ahn_cache(), rd, preparation, versions)
        selection = AHNSelection(
            publications=[
                _prepare_published_sheets(
                    store, preparation, version, publication, locations
                )
                for version, publication, locations in chosen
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
                )
            ]
        )
    if not any(group.sheets for group in selection.publications):
        raise ValueError("Geen gepubliceerde AHN-tegels in het benodigde rekengebied")
    return selection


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
) -> Path:
    """Build a terrain VRT and pin its original sheets when preparing a run."""
    pdok = not include_version_raster and set(versions) == {4}
    recorded = run.metadata.get("source_provenance", {}).get("ahn") if run else None
    if recorded is None:
        selection = prepare_ahn_selection(
            store,
            geometry,
            preparation,
            versions=versions,
            pdok_ahn4=pdok,
            fixed_coverage=fixed_coverage,
        )
        if run is not None:
            run.record_source("ahn", selection.model_dump(mode="json"))
    else:
        selection = AHNSelection.model_validate(recorded)
        for group in selection.publications:
            for sheet in group.sheets:
                sheet.check_file()
    sources = {
        sheet.path: group.generation
        for group in selection.publications
        for sheet in group.sheets
    }
    if not sources:
        raise ValueError("Geen gepubliceerde AHN-tegels in het benodigde rekengebied")
    if pdok:
        return prepare_cached(
            target_vrt,
            {path.name: path for path in sources},
            lambda: create_vrt_file(target_vrt, files=list(sources)),
        )
    sources = _normalize_sources(store, sources)
    _mosaic(target_vrt, sources)
    return target_vrt


def export_ahn_versions(input_vrt: Path, tiles: list[Path], output: Path) -> Path:
    """Export the AHN generation over the same tile footprints as the DEM."""
    tile_dir = output / "input" / "ahn_versie"
    tile_dir.mkdir(parents=True, exist_ok=True)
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
