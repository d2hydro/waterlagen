import gc
import os
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlparse

import pyogrio
from osgeo import gdal
from shapely.geometry import Polygon, box
from shapely.geometry.base import BaseGeometry

from waterlagen._crs import (
    MissingCRSError,
    format_crs,
    read_layer_crs_info,
    same_crs,
)
from waterlagen._download_evidence import install_download
from waterlagen._downloads import (
    DownloadPayloadError,
    FileDownload,
    stream_download_to_temp,
    validate_geopackage,
)
from waterlagen._http import get as http_get
from waterlagen._http import post as http_post
from waterlagen.datastore import get_default_datastore
from waterlagen.logger import get_logger
from waterlagen.settings import settings

logger = get_logger(name=__name__)

ROOT_URL = "https://api.pdok.nl"
DEFAULT_FEATURETYPES = ("waterdeel", "pand")
BGT_PREDEFINED_URL = (
    "https://api.pdok.nl/lv/bgt/download/v1_0/full/predefined/bgt-gmllight-nl-nopbp.zip"
)
DEFAULT_PREDEFINED_ARCHIVE = "bgt-gmllight-nl-nopbp.zip"
DEFAULT_FILENAME = "bgt.gpkg"
GML_OPEN_OPTIONS = [
    "GML_ATTRIBUTES_TO_OGR_FIELDS=YES",
    "EXPOSE_GML_ID=YES",
]

# Deze BGT-vlakken kunnen naast geometrie2d ook een kruinlijn bevatten.
BGT_LAYERS_WITH_KRUINLIJN = {
    "bgt_wegdeel",
    "bgt_ondersteunendwegdeel",
    "bgt_begroeidterreindeel",
    "bgt_onbegroeidterreindeel",
}


@contextmanager
def _gml_surface_source(
    gml_path: Path | str, *, layer_name: str, work_dir: Path
) -> Iterator[tuple[str, list[str]]]:
    """Lees het BGT-vlak, niet de eventueel aanwezige kruinlijn.

    - GDAL ontdekt eerst alle attributen, ook die in latere objecten.
    - Het ontdekte schema wordt alleen voor de geometrie aangepast.
    - Een ZIP-laag wordt tijdelijk uitgepakt; steeds één laag tegelijk.
    """
    if layer_name.lower() not in BGT_LAYERS_WITH_KRUINLIJN:
        yield str(gml_path), GML_OPEN_OPTIONS
        return

    with tempfile.TemporaryDirectory(dir=work_dir) as temporary_dir:
        local_gml = Path(temporary_dir) / "source.gml"
        logger.info("Preparing BGT surface geometry for %s", layer_name)
        source = gdal.VSIFOpenL(str(gml_path), "rb")
        if source is None:
            raise DownloadPayloadError(f"Could not open GML dataset {gml_path}")
        try:
            with local_gml.open("wb") as target:
                while chunk := gdal.VSIFReadL(1, 8 * 1024 * 1024, source):
                    target.write(chunk)
        finally:
            gdal.VSIFCloseL(source)

        with gdal.OpenEx(
            str(local_gml),
            gdal.OF_VECTOR,
            open_options=[*GML_OPEN_OPTIONS, "WRITE_GFS=YES"],
        ):
            pass

        schema_path = local_gml.with_suffix(".gfs")
        schema = ET.parse(schema_path)
        for feature_class in schema.findall("GMLFeatureClass"):
            for tag in ("GeometryElementPath", "GeometryType", "GeomPropertyDefn"):
                for element in feature_class.findall(tag):
                    feature_class.remove(element)
            geometry_path = ET.Element("GeometryElementPath")
            geometry_path.text = "geometrie2d"
            feature_class.insert(2, geometry_path)
        schema.write(schema_path, encoding="utf-8", xml_declaration=False)
        yield str(local_gml), [*GML_OPEN_OPTIONS, f"GFS_TEMPLATE={schema_path}"]


@dataclass(frozen=True)
class BgtCustomDownload:
    """Metadata for a custom BGT request."""

    download_dir: Path
    featuretypes: tuple[str, ...]
    request_id: str | None
    download_url: str | None


@dataclass(frozen=True)
class BgtDownload:
    """Metadata for the predefined national BGT download."""

    source_url: str
    archive_path: Path
    target_path: Path
    downloaded_bytes: int
    layer_count: int
    final_crs: str
    total_size_known: bool
    total_bytes: int | None = None
    content_type: str | None = None


def _target_paths(download_dir: Path, featuretypes: Iterable[str]) -> list[Path]:
    return [download_dir / f"bgt_{featuretype}.gpkg" for featuretype in featuretypes]


def request_download(
    featuretypes: Iterable[str], poly_mask: BaseGeometry | None
) -> str:
    """Make a request for a BGT download. Will respond a download request id that can be used for download

    Parameters
    ----------
    featuretypes : Iterable[str]
        BGT feature-types, e.g. ["waterdeel", "pand"]
    poly_mask : shape | None, optional
        Optional polygon-mask to use as geofilter. If not Polygon, shape-bounding box will be used.
        By default None

    Returns
    -------
    str
        BGT downloadRequestId
    """
    featuretypes = tuple(featuretypes)
    url = f"{ROOT_URL}/lv/bgt/download/v1_0/full/custom"
    body = {
        "featuretypes": featuretypes,
        "format": "citygml",
    }

    # add poly-mask
    if poly_mask is not None:
        if not isinstance(poly_mask, Polygon):
            poly_mask = box(*poly_mask.bounds)
        body["geofilter"] = poly_mask.wkt

    # post download request
    response = http_post(url, json=body)
    response.raise_for_status()

    # return download request-id
    download_request_id = response.json()["downloadRequestId"]
    logger.debug(r"downloadRequestid: {download_request_id}")
    return download_request_id


def poll_downloadstatus(
    download_request_id: str,
    poll_interval_s: int = 5,
) -> str:
    """Poll bgt download status

    Parameters
    ----------
    download_request_id : str
        BGT downloadRequestId as response from`request_bgt_download()`
    poll_interval_s : int, optional
        Interval to poll status (seconds), by default 5

    Returns
    -------
    str
        BGT download URL
    """
    status_url = (
        f"{ROOT_URL}/lv/bgt/download/v1_0/full/custom/{download_request_id}/status"
    )

    waiting = True

    while waiting:
        response = http_get(status_url, timeout=60)
        response.raise_for_status()

        data = response.json()
        status = data["status"]
        if status == "COMPLETED":
            waiting = False
            download_url = f"{ROOT_URL}{data['_links']['download']['href']}"
            logger.debug(f"status: {status}. download_url: {download_url}")
        else:
            logger.debug(f"status: {status}. progress: {data['progress']}")
            time.sleep(poll_interval_s)

    return download_url


def _temp_gpkg_path(target_path: Path) -> Path:
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=".gpkg",
        dir=target_path.parent,
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    tmp_path.unlink(missing_ok=True)
    return tmp_path


def download_to_geopackage(
    download_url: str,
    download_dir: Path,
    crs: int | str = settings.crs,
    *,
    chunk_size: int = 1024 * 1024,
    timeout: int = 30,
) -> Path:
    """Download BGT and safe as GPKG files

    Parameters
    ----------
    download_url : str
        BGT download url
    download_dir : Path
        Download dir
    crs : int | str, optional
        Expected CRS for downloaded BGT layers, by default settings.crs
    chunk_size : int, optional
        Download chunk size in bytes, by default 1 MiB
    timeout : int, optional
        Request timeout in seconds, by default 30

    Returns
    -------
    Path
        download_dir
    """
    # 0) make sure download-dir exists
    download_dir = Path(download_dir)
    download_dir.mkdir(exist_ok=True, parents=True)

    downloaded_file = None
    try:
        downloaded_file = stream_download_to_temp(
            url=download_url,
            target_path=download_dir / "bgt_custom.zip",
            suffix=".zip",
            chunk_size=chunk_size,
            timeout=timeout,
            logger=logger,
            progress=False,
        )
        _convert_bgt_zip_to_separate_geopackages(
            downloaded_file.target_path,
            download_dir,
            expected_crs=crs,
        )
    finally:
        if downloaded_file is not None:
            downloaded_file.target_path.unlink(missing_ok=True)

    return download_dir


def _validate_zip(zip_path: Path) -> list[str]:
    try:
        with zipfile.ZipFile(zip_path) as zf:
            gml_names = [n for n in zf.namelist() if n.lower().endswith(".gml")]
    except zipfile.BadZipFile as exc:
        raise DownloadPayloadError(f"{zip_path} is not a valid ZIP archive") from exc

    if not gml_names:
        raise DownloadPayloadError("Downloaded BGT ZIP contains no GML files")
    return gml_names


def _gml_layer_source_crs(
    gml_path: Path,
    *,
    layer_name: str,
    expected_crs: str | int,
    assign_missing_crs: bool = True,
) -> str:
    info = pyogrio.read_info(gml_path)
    source_crs = info.get("crs")
    expected_label = format_crs(expected_crs)

    if source_crs is None:
        if not assign_missing_crs:
            raise MissingCRSError(
                f"Dataset layer(s) have no CRS: {layer_name}. "
                f"Cannot reproject to {expected_label} without a source CRS."
            )
        logger.warning(f"Layer {layer_name} has no CRS. Assigning {expected_label}.")
        return expected_label

    if not same_crs(source_crs, expected_crs):
        logger.warning(
            f"Layer {layer_name} CRS is {format_crs(source_crs)}, "
            f"expected {expected_label}. Reprojecting layer."
        )

    return source_crs


def _close_gdal_dataset(dataset: object | None) -> None:
    """Flush and close a GDAL dataset before its file is accessed again."""
    if dataset is None:
        return

    flush_cache = getattr(dataset, "FlushCache", None)
    if flush_cache is not None:
        flush_cache()
    close = getattr(dataset, "Close", None)
    if close is not None:
        close()


def _release_geospatial_file_handles() -> None:
    """Prompt GDAL and Python wrappers to release recently closed file handles."""
    gdal.ErrorReset()
    gc.collect()


def _assert_windows_target_replaceable(target_path: Path) -> None:
    """Check whether Windows will allow replacing an existing target file."""
    if sys.platform != "win32":
        return
    if not target_path.exists():
        return

    import ctypes
    from ctypes import wintypes

    delete_access = 0x00010000
    file_share_read = 0x00000001
    file_share_write = 0x00000002
    file_share_delete = 0x00000004
    open_existing = 3
    file_attribute_normal = 0x00000080
    invalid_handle_value = wintypes.HANDLE(-1).value

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.CreateFileW(
        str(target_path),
        delete_access,
        file_share_read | file_share_write | file_share_delete,
        None,
        open_existing,
        file_attribute_normal,
        None,
    )
    if handle == invalid_handle_value:
        error_code = ctypes.get_last_error()
        raise PermissionError(
            error_code,
            "Cannot replace existing GeoPackage because Windows denied delete "
            "access. Close programs or Python sessions that have it open and "
            "try again.",
            str(target_path),
        )

    kernel32.CloseHandle(handle)


def _check_target_replaceable_before_conversion(target_path: Path) -> None:
    """Fail before expensive conversion when the target cannot be replaced."""
    target_path.parent.mkdir(exist_ok=True, parents=True)
    _release_geospatial_file_handles()
    if target_path.exists():
        _assert_windows_target_replaceable(target_path)
        return

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.preflight.",
        suffix=".tmp",
        dir=target_path.parent,
    )
    os.close(fd)
    Path(tmp_name).unlink(missing_ok=True)


def _replace_with_retry(
    source_path: Path,
    target_path: Path,
    *,
    attempts: int = 10,
    delay_s: float = 0.5,
) -> None:
    """Atomically replace a path, retrying transient Windows file locks."""
    for attempt in range(attempts):
        try:
            _release_geospatial_file_handles()
            source_path.replace(target_path)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise PermissionError(
                    f"Could not replace temporary GeoPackage {source_path} "
                    f"with {target_path}. Close programs or Python sessions "
                    "that have either file open and try again."
                ) from None
            logger.warning(
                "Could not replace %s with %s because a process has it open; "
                "retrying (%s/%s)",
                target_path,
                source_path,
                attempt + 1,
                attempts - 1,
            )
            time.sleep(delay_s)


def _translate_gml_layer_to_geopackage(
    gml_path: Path | str,
    target_path: Path,
    *,
    layer_name: str,
    expected_crs: str | int,
    append: bool,
    assign_missing_crs: bool = True,
    source_crs: str | int | None = None,
) -> None:
    if source_crs is None:
        source_crs = _gml_layer_source_crs(
            Path(gml_path),
            layer_name=layer_name,
            expected_crs=expected_crs,
            assign_missing_crs=assign_missing_crs,
        )
    options = gdal.VectorTranslateOptions(
        format="GPKG",
        accessMode="append" if append else None,
        srcSRS=format_crs(source_crs),
        dstSRS=format_crs(expected_crs),
        layerName=layer_name,
        geometryType="CONVERT_TO_LINEAR",
        layerCreationOptions=["PRECISION=NO"],
        transactionSize=100_000,
    )

    source_dataset = None
    dataset = None
    try:
        with (
            gdal.ExceptionMgr(useExceptions=True),
            _gml_surface_source(
                gml_path, layer_name=layer_name, work_dir=target_path.parent
            ) as (source_path, open_options),
        ):
            source_dataset = gdal.OpenEx(
                source_path,
                gdal.OF_VECTOR,
                open_options=open_options,
            )
            if source_dataset is None:
                raise DownloadPayloadError(f"Could not open GML dataset {gml_path}")
            try:
                dataset = gdal.VectorTranslate(
                    str(target_path), source_dataset, options=options
                )
            finally:
                _close_gdal_dataset(source_dataset)
                source_dataset = None
        if dataset is None:
            raise DownloadPayloadError(f"Could not convert {gml_path} to {target_path}")
    finally:
        _close_gdal_dataset(dataset)
        _close_gdal_dataset(source_dataset)
        dataset = None
        source_dataset = None
        _release_geospatial_file_handles()


def _validate_geopackage_spatial_crs(path: Path, *, expected_crs: str | int) -> int:
    try:
        layer_infos = read_layer_crs_info(path)
    except Exception as exc:
        raise DownloadPayloadError(f"{path} is not a valid GeoPackage") from exc
    if not layer_infos:
        raise DownloadPayloadError(f"{path} is not a valid GeoPackage: no layers found")

    expected_label = format_crs(expected_crs)
    for layer_info in layer_infos:
        if not layer_info.is_spatial:
            continue
        if layer_info.crs is None:
            raise MissingCRSError(
                f"Converted layer '{layer_info.layer}' has no CRS; "
                f"expected {expected_label}"
            )
        if not same_crs(layer_info.crs, expected_crs):
            raise ValueError(
                f"Converted layer '{layer_info.layer}' has CRS "
                f"{format_crs(layer_info.crs)}; expected {expected_label}"
            )
    return len(layer_infos)


def _convert_bgt_zip_to_separate_geopackages(
    zip_path: Path,
    download_dir: Path,
    *,
    expected_crs: str | int,
) -> int:
    gml_names = _validate_zip(zip_path)
    layer_count = 0

    with tempfile.TemporaryDirectory(dir=download_dir) as extract_dir:
        extract_root = Path(extract_dir)
        with zipfile.ZipFile(zip_path) as zf:
            for gml_name in gml_names:
                layer_name = Path(gml_name).stem
                gml_path = Path(zf.extract(gml_name, path=extract_root))
                gpkg_out = download_dir / f"{layer_name}.gpkg"
                tmp_gpkg = _temp_gpkg_path(gpkg_out)
                try:
                    logger.debug(f"writing {gpkg_out}")
                    _translate_gml_layer_to_geopackage(
                        gml_path,
                        tmp_gpkg,
                        layer_name=layer_name,
                        expected_crs=expected_crs,
                        append=False,
                        assign_missing_crs=True,
                    )
                    _validate_geopackage_spatial_crs(
                        tmp_gpkg,
                        expected_crs=expected_crs,
                    )
                    _replace_with_retry(tmp_gpkg, gpkg_out)
                    layer_count += 1
                except Exception:
                    try:
                        tmp_gpkg.unlink(missing_ok=True)
                    except PermissionError:
                        logger.warning(
                            "Could not remove temporary GeoPackage %s", tmp_gpkg
                        )
                    raise

    return layer_count


def _convert_bgt_zip_to_geopackage(
    zip_path: Path,
    target_path: Path,
    feature_types: Iterable[str],
    *,
    expected_crs: str | int,
) -> int:
    gml_names = _validate_zip(zip_path)
    logger.info("Reading BGT archive %s", zip_path)
    feature_types = tuple(
        dict.fromkeys(str(feature_type) for feature_type in feature_types)
    )
    gml_names_by_feature_type: dict[str, str] = {}
    for gml_name in gml_names:
        gml_stem = PurePosixPath(gml_name).stem
        if gml_stem.lower().startswith("bgt_"):
            gml_names_by_feature_type.setdefault(gml_stem[4:].lower(), gml_name)
    missing_feature_types = [
        feature_type
        for feature_type in feature_types
        if feature_type.lower() not in gml_names_by_feature_type
    ]
    if missing_feature_types:
        missing_labels = ", ".join(
            f"{feature_type} (expected bgt_{feature_type}.gml)"
            for feature_type in missing_feature_types
        )
        logger.warning(f"BGT ZIP is missing requested feature types: {missing_labels}")

    selected_gml_names = [
        gml_names_by_feature_type[feature_type.lower()]
        for feature_type in feature_types
        if feature_type.lower() in gml_names_by_feature_type
    ]
    if not selected_gml_names:
        raise DownloadPayloadError(
            "Downloaded BGT ZIP contains none of the requested feature types"
        )

    _check_target_replaceable_before_conversion(target_path)

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=".gpkg",
        dir=target_path.parent,
    )
    os.close(fd)
    tmp_gpkg = Path(tmp_name)
    tmp_gpkg.unlink(missing_ok=True)

    try:
        first_layer = True
        for gml_name in selected_gml_names:
            layer_name = PurePosixPath(gml_name).stem
            gml_path = _vsizip_gml_path(zip_path, gml_name)
            logger.info("Reading selected BGT GML %s from %s", gml_name, zip_path)
            logger.info(
                "Converting %s to layer %s in %s",
                gml_name,
                layer_name,
                target_path,
            )
            _translate_gml_layer_to_geopackage(
                gml_path,
                layer_name=layer_name,
                expected_crs=expected_crs,
                target_path=tmp_gpkg,
                append=not first_layer,
                source_crs=expected_crs,
            )
            first_layer = False

        logger.info("Validating final BGT GeoPackage %s", tmp_gpkg)
        layer_count = _validate_geopackage_spatial_crs(
            tmp_gpkg,
            expected_crs=expected_crs,
        )
        _replace_with_retry(tmp_gpkg, target_path)
        return layer_count
    except Exception:
        try:
            tmp_gpkg.unlink(missing_ok=True)
        except PermissionError:
            logger.warning("Could not remove temporary GeoPackage %s", tmp_gpkg)
        raise


def _geopackage_layer_count(path: Path) -> int:
    validate_geopackage(path)
    return len(read_layer_crs_info(path))


def _vsizip_gml_path(zip_path: Path, gml_name: str) -> str:
    """Build a GDAL /vsizip/ path for a GML member inside a ZIP archive."""
    zip_path_label = zip_path.resolve().as_posix()
    gml_name_label = PurePosixPath(gml_name).as_posix()
    return f"/vsizip/{zip_path_label}/{gml_name_label}"


def _archive_name_from_url(url: str) -> str:
    if url == BGT_PREDEFINED_URL:
        return DEFAULT_PREDEFINED_ARCHIVE

    name = PurePosixPath(unquote(urlparse(url).path)).name
    if not name.lower().endswith(".zip"):
        raise ValueError(f"BGT download URL has no ZIP filename: {url}")
    return name


def _download_validated_zip_archive(
    *,
    url: str,
    archive_path: Path,
    description: str,
    chunk_size: int,
    timeout: int,
    progress: bool,
) -> FileDownload:
    downloaded_file = stream_download_to_temp(
        url=url,
        target_path=archive_path,
        suffix=".zip",
        description=description,
        chunk_size=chunk_size,
        timeout=timeout,
        logger=logger,
        progress=progress,
    )
    try:
        _validate_zip(downloaded_file.target_path)
        logger.info("Replacing BGT archive %s", archive_path)
        install_download(downloaded_file.target_path, archive_path, url=url)
        return FileDownload(
            source_url=downloaded_file.source_url,
            target_path=archive_path,
            downloaded_bytes=downloaded_file.downloaded_bytes,
            total_size_known=downloaded_file.total_size_known,
            total_bytes=downloaded_file.total_bytes,
            content_type=downloaded_file.content_type,
        )
    finally:
        downloaded_file.target_path.unlink(missing_ok=True)


def _ensure_bgt_archive(
    *,
    url: str,
    archive_path: Path,
    chunk_size: int,
    timeout: int,
    progress: bool,
) -> FileDownload:
    description = archive_path.name
    if archive_path.exists():
        logger.info("Inspecting existing BGT archive %s", archive_path)
        try:
            _validate_zip(archive_path)
        except DownloadPayloadError as exc:
            logger.info(
                "Existing BGT archive %s is invalid; downloading replacement",
                archive_path,
            )
            logger.debug("Invalid BGT archive %s: %s", archive_path, exc)
        else:
            logger.info("Reusing existing valid BGT archive %s", archive_path)
            return FileDownload(
                source_url=url,
                target_path=archive_path,
                downloaded_bytes=0,
                total_size_known=False,
            )
    else:
        logger.info("BGT archive %s is missing; downloading it", archive_path)

    return _download_validated_zip_archive(
        url=url,
        archive_path=archive_path,
        description=description,
        chunk_size=chunk_size,
        timeout=timeout,
        progress=progress,
    )


def download_bgt(
    download_dir: Path | None = None,
    *,
    featuretypes: Iterable[str] = DEFAULT_FEATURETYPES,
    target_path: Path | None = None,
    overwrite: bool = True,
    url: str = BGT_PREDEFINED_URL,
    progress: bool = True,
    chunk_size: int = 1024 * 1024,
    timeout: int = 30,
) -> BgtDownload:
    """Zet de gekozen objecttypen uit de landelijke BGT-download om naar een GeoPackage.

    Parameters
    ----------
    download_dir : pathlib.Path
        Map voor het landelijke ZIP-bestand en, standaard, het GeoPackage.
    featuretypes : Iterable[str]
        BGT-objecttypen om uit de ZIP naar lagen te converteren.
    target_path : pathlib.Path, optional
        Pad voor het GeoPackage. Zonder pad wordt de standaardnaam in de downloadmap gebruikt.
    overwrite : bool
        Maak het GeoPackage opnieuw. Een geldige ZIP wordt ook dan hergebruikt.
    url : str
        Adres van de landelijke GML Light-ZIP.
    progress : bool
        Toon de voortgang van de download.
    chunk_size : int
        Aantal bytes per downloadblok.
    timeout : int
        HTTP-time-out in seconden.

    Returns
    -------
    BgtDownload
        Het GeoPackage staat in target_path. archive_path verwijst naar de ZIP en layer_count geeft het aantal lagen.
    """
    if download_dir is None:
        download_dir = get_default_datastore().bgt_dir
    download_dir = Path(download_dir)
    download_dir.mkdir(exist_ok=True, parents=True)
    archive_path = download_dir / _archive_name_from_url(url)
    if target_path is None:
        target_path = download_dir / DEFAULT_FILENAME
    else:
        target_path = Path(target_path)
    target_path.parent.mkdir(exist_ok=True, parents=True)

    if target_path.exists() and not overwrite:
        logger.info("Reusing existing BGT GeoPackage %s", target_path)
        layer_count = _geopackage_layer_count(target_path)
        return BgtDownload(
            source_url=url,
            archive_path=archive_path,
            target_path=target_path,
            downloaded_bytes=0,
            layer_count=layer_count,
            final_crs=format_crs(settings.crs),
            total_size_known=False,
        )

    downloaded_file = _ensure_bgt_archive(
        url=url,
        archive_path=archive_path,
        chunk_size=chunk_size,
        timeout=timeout,
        progress=progress,
    )
    layer_count = _convert_bgt_zip_to_geopackage(
        archive_path,
        target_path,
        feature_types=featuretypes,
        expected_crs=settings.crs,
    )
    logger.info("Completed BGT download workflow for %s", target_path)
    return BgtDownload(
        source_url=url,
        archive_path=archive_path,
        target_path=target_path,
        downloaded_bytes=downloaded_file.downloaded_bytes,
        layer_count=layer_count,
        final_crs=format_crs(settings.crs),
        total_size_known=downloaded_file.total_size_known,
        total_bytes=downloaded_file.total_bytes,
        content_type=downloaded_file.content_type,
    )


def bgt_custom_download(
    download_dir: Path | None = None,
    *,
    featuretypes: Iterable[str] = DEFAULT_FEATURETYPES,
    poly_mask: BaseGeometry | None = None,
    overwrite: bool = True,
    poll_interval_s: int = 5,
) -> BgtCustomDownload:
    """Download geselecteerde BGT-objecttypen voor een gebied.

    Parameters
    ----------
    download_dir : pathlib.Path
        Map voor de GeoPackages van de aangevraagde objecttypen.
    featuretypes : Iterable[str]
        BGT-objecttypen om op te vragen, bijvoorbeeld waterdeel en pand.
    poly_mask : BaseGeometry, optional
        Polygoon voor het gebied. Bij andere geometrieën wordt de omsluitende rechthoek gebruikt. Zonder masker geldt geen gebiedsfilter.
    overwrite : bool
        Vraag de objecttypen opnieuw op. Bij False wordt de download overgeslagen als alle verwachte bestanden al bestaan.
    poll_interval_s : int
        Wachttijd in seconden tussen statuscontroles van de aanvraag.

    Returns
    -------
    BgtCustomDownload
        download_dir verwijst naar de uitvoermap. Bij een nieuwe aanvraag bevat het resultaat ook request_id en download_url.
    """
    if download_dir is None:
        download_dir = get_default_datastore().bgt_dir
    featuretypes = tuple(featuretypes)
    download_dir = Path(download_dir)
    download_dir.mkdir(exist_ok=True, parents=True)

    if not overwrite and all(
        path.exists() for path in _target_paths(download_dir, featuretypes)
    ):
        return BgtCustomDownload(
            download_dir=download_dir,
            featuretypes=featuretypes,
            request_id=None,
            download_url=None,
        )

    logger.info("Requesting a BGT download")
    download_request_id = request_download(
        featuretypes=featuretypes, poly_mask=poly_mask
    )

    logger.info("Polling status of BGT download")
    download_url = poll_downloadstatus(
        download_request_id=download_request_id,
        poll_interval_s=poll_interval_s,
    )

    logger.info("Downloading result to GeoPackage")
    download_to_geopackage(download_url=download_url, download_dir=download_dir)

    return BgtCustomDownload(
        download_dir=download_dir,
        featuretypes=featuretypes,
        request_id=download_request_id,
        download_url=download_url,
    )


def get_bgt_features(
    featuretypes: Iterable[str],
    poly_mask: BaseGeometry | None,
    download_dir: Path,
) -> Path:
    """Download BGT features in GeoPackages.

    Use :func:`bgt_custom_download` for new custom BGT downloads.
    """
    return bgt_custom_download(
        featuretypes=featuretypes,
        poly_mask=poly_mask,
        download_dir=download_dir,
    ).download_dir


def bgt_download(*args, **kwargs) -> BgtDownload:
    """Compatibility alias for :func:`download_bgt`."""
    return download_bgt(*args, **kwargs)
