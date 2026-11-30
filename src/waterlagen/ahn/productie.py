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
from typing import Literal
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import rasterio
from osgeo import gdal
from rasterio.windows import Window
from shapely.geometry.base import BaseGeometry

from waterlagen._crs import same_crs
from waterlagen._geopackage import write_geopackage_layer_atomically
from waterlagen._geopandas import read_file
from waterlagen._sources import SourcePreparation, prepare_cached
from waterlagen.ahn import AHNService, dekking, download_ahn, get_tiles_features
from waterlagen.ahn.api_config import AHN6_DTM_URL
from waterlagen.ahn.download import (
    CM_NODATA,
    _is_reusable_ahn_tile,
    array_float_m_to_cm_int,
)
from waterlagen.ahn.storage import download_target, reachable_source
from waterlagen.datastore import DataStore
from waterlagen.logger import get_logger
from waterlagen.raster.vrt import create_cog_file, create_vrt_file
from waterlagen.settings import settings

logger = get_logger(__name__)

AHNVersion = Literal[4, 5, 6]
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


def _published_tiles(
    store: DataStore,
    geometry: BaseGeometry,
    preparation: SourcePreparation,
    version: AHNVersion,
    cache: Path,
) -> gpd.GeoDataFrame:
    """Select tile URLs for the area and resolve AHN6 against its publication list."""
    service = AHNService(service="ahn_pdok" if version == 4 else "ahn_nl")
    index_path = cache / "ahn_dtm_05_index.gpkg"

    def download_index() -> None:
        cache.mkdir(parents=True, exist_ok=True)
        index = get_tiles_features(ahn_service=service, ahn_version=version)
        index["tile_id"] = index.index.astype(str)
        write_geopackage_layer_atomically(
            index.reset_index(drop=True), index_path, layer_name="tiles"
        )

    policy = preparation
    if version == 6 and not preparation.offline:
        policy = SourcePreparation(refresh=True, prepared=preparation.prepared)
    policy.ensure(index_path, download_index)
    index = read_file(index_path, layer="tiles").set_index("tile_id")
    if not same_crs(index.crs, settings.crs):
        index = index.to_crs(settings.crs)
    selected = _overlapping(index, geometry)
    if version == 4 or selected.empty:
        return selected
    field = service.download_url_field(ahn_version=version)
    if version == 5:
        return selected.loc[selected[field].notna() & selected[field].ne("")]

    published = (
        dekking.publication(store.ahn_cache())
        if preparation.offline
        else dekking.refresh(store.ahn_cache(), lambda _: None)
    )
    markers = cache / "dtm_05"
    tiles = {}
    for sheet, planned_url in selected[field].items():
        has_url = isinstance(planned_url, str) and bool(planned_url)
        planned = Path(urlsplit(planned_url).path).stem if has_url else ""
        location = dekking.sheet_location(planned or str(sheet))
        name = published.by_location.get(location)
        if name:
            url = published.urls.get(name)
            if not url:
                # Older catalogues contain only filenames and use the AHN download directory.
                url = (
                    urljoin(planned_url, name + Path(urlsplit(planned_url).path).suffix)
                    if has_url
                    else AHN6_DTM_URL + name + ".TIF"
                )
        elif not planned:
            continue
        else:
            marker = markers / (planned + ".unpublished")
            if not preparation.offline:
                markers.mkdir(parents=True, exist_ok=True)
                marker.touch()
                continue
            if marker.exists():
                continue
            name, url = planned, planned_url
        tiles[sheet] = (name, url)
    selected = selected.loc[list(tiles)].copy()
    selected.index = [name for name, url in tiles.values()]
    selected[field] = [url for name, url in tiles.values()]
    return selected


def _select_by_coverage(
    store: DataStore,
    geometry: BaseGeometry,
    preparation: SourcePreparation,
    versions: tuple[AHNVersion, ...],
) -> list[tuple[AHNVersion, gpd.GeoDataFrame]]:
    """Choose published tiles newest first; older ones only fill uncovered area.

    Sheet layouts differ between AHN6 and AHN4/5, so the uncovered area is the
    geometric remainder after subtracting the chosen sheets.
    """
    remaining = geometry
    chosen = []
    for version in sorted(set(versions), reverse=True):
        if remaining.is_empty or remaining.area <= MIN_OVERLAP_M2:
            break
        tiles = _published_tiles(
            store, remaining, preparation, version, _version_cache(store, version)
        )
        if tiles.empty:
            continue
        chosen.append((version, tiles))
        remaining = remaining.difference(tiles.geometry.union_all())
    if not remaining.is_empty and remaining.area > MIN_OVERLAP_M2:
        logger.info(
            "Geen gepubliceerde AHN-tegel voor %.0f m2 van het rekengebied",
            remaining.area,
        )
    return chosen


def _find_local_tile(
    store: DataStore, directory: Path, version: AHNVersion, name: str
) -> Path | None:
    """Return a reusable tile from the source folder or the local download folder."""
    candidates = [directory / f"{name}.tif"]
    if store.ahn_download_dir:
        candidates.append(store.ahn_download_dir / f"AHN{version}" / f"{name}.tif")
    for path in candidates:
        if _is_reusable_ahn_tile(path):
            return path
    return None


def _prepare_tiles(
    store: DataStore,
    preparation: SourcePreparation,
    version: AHNVersion,
    selected: gpd.GeoDataFrame,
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
        _download_tiles(store, version, selected.loc[pending], destination, preparation)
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
        return directory
    override = getattr(store, f"ahn{version}_data_dir")
    if store.ahn_data_dir and store.ahn_data_dir.is_dir() and not override:
        try:
            directory.mkdir(exist_ok=True)
        except PermissionError:
            pass
    if not directory.is_dir():
        directory = reachable_source(directory, version)
    return download_target(store, directory, version, len(pending))


def _download_tiles(
    store: DataStore,
    version: AHNVersion,
    tiles: gpd.GeoDataFrame,
    destination: Path,
    preparation: SourcePreparation,
) -> None:
    """Download tiles; AHN6 sheets are small and fetched in parallel."""

    def download_batch(names: list[str]) -> None:
        download_ahn(
            ahn_dir=_version_cache(store, version),
            ahn_version=version,
            service="ahn_pdok" if version == 4 else "ahn_nl",
            tile_index=tiles.loc[names],
            tile_directory=destination,
            missing_only=not preparation.refresh,
            create_vrt=False,
        )

    names = list(tiles.index)
    if version == 6 and len(names) > 1:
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
) -> list[Path]:
    """Return validated tile paths for one AHN generation."""
    selected = _published_tiles(
        store, geometry, preparation, version, _version_cache(store, version)
    )
    return _prepare_tiles(store, preparation, version, selected)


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
    temporary = target.with_name(f".{target.name}.tmp.tif")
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
                    metres = stored.astype("float64") * src.scales[0] + src.offsets[0]
                    metres = metres.filled(np.nan)
                    if (dtype, scale, offset) == ("int16", 0.01, 0.0):
                        values, _ = array_float_m_to_cm_int(metres, nodata=None)
                    else:
                        values = ((metres - offset) / scale).astype(dtype)
                        values[~np.isfinite(metres)] = nodata
                    dst.write(values, 1, window=window)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def _normalize_sources(
    store: DataStore, sources: dict[Path, AHNVersion]
) -> dict[Path, AHNVersion]:
    """Give all tiles one height encoding, writing local copies where needed.

    Shared originals are never changed. With a single encoding nothing is
    copied. Mixed encodings become Int16 in centimetres (scale 0.01), or
    Float32 metres when ``M_TO_CM`` is switched off.
    """
    encodings = {}
    for path in sources:
        with rasterio.open(path) as raster:
            encodings[path] = _encoding(raster)
    if len(set(encodings.values())) <= 1:
        return sources
    target = INT16_CM if settings.m_to_cm else FLOAT32_M
    logger.info("AHN-tegels hebben verschillende hoogtecoderingen; lokaal omzetten")
    normalized = {}
    for path, version in sources.items():
        if encodings[path] == target:
            normalized[path] = version
            continue
        stat = path.stat()
        source = (normcase(str(path.resolve())), stat.st_mtime_ns, stat.st_size, target)
        cache_key = sha256(repr(source).encode()).hexdigest()[:16]
        copy = (
            store.ahn_cache()
            / "genormaliseerd"
            / f"AHN{version}"
            / cache_key
            / path.name
        )
        prepare_cached(
            copy, {"bron": path}, partial(_write_normalized, path, copy, target)
        )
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


def prepare_ahn(
    store: DataStore,
    geometry: BaseGeometry,
    target_vrt: Path,
    preparation: SourcePreparation,
    *,
    versions: tuple[AHNVersion, ...] = (4,),
    include_version_raster: bool = False,
) -> Path:
    """Build the height mosaic from tiles chosen by coverage; default AHN4 only.

    With several versions the newest published tile is used wherever it exists
    (AHN6, then AHN5, then AHN4). Older tiles are only prepared for the area
    that newer tiles leave uncovered. Tiles with different height encodings
    are normalized to local copies.

    ``ahn_versie.vrt`` is written next to the mosaic unless only AHN4 is used
    without ``include_version_raster``; that case keeps a plain cached VRT.
    """
    chosen = _select_by_coverage(store, geometry, preparation, versions)
    sources: dict[Path, AHNVersion] = {}
    for version, tiles in reversed(chosen):
        for path in _prepare_tiles(store, preparation, version, tiles):
            sources[path.resolve()] = version
    if not sources:
        raise ValueError("Geen gepubliceerde AHN-tegels in het benodigde rekengebied")
    sources = _normalize_sources(store, sources)
    if not include_version_raster and versions == (4,):
        return prepare_cached(
            target_vrt,
            {path.name: path for path in sources},
            lambda: create_vrt_file(target_vrt, files=list(sources)),
        )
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
