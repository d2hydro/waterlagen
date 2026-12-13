import io
import math
import os
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Literal

import geopandas as gpd
import numpy as np
import numpy.typing as npt
import rasterio
import requests
from osgeo import gdal
from rasterio.enums import Resampling
from rasterio.io import MemoryFile
from rasterio.windows import Window
from requests.models import Response
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from waterlagen import datastore, settings
from waterlagen._crs import same_crs
from waterlagen._http import get as http_get
from waterlagen.ahn import dekking
from waterlagen.ahn._download_limits import MAX_DOWNLOAD_WORKERS, DownloadBatch
from waterlagen.ahn.api_config import DEFAULT_HTTP_TIMEOUT, AHNService
from waterlagen.logger import get_logger
from waterlagen.raster import vrt as raster_vrt

logger = get_logger(__name__)
gdal.UseExceptions()

# Seconds to wait after the first failed attempt; later waits grow linearly.
RETRY_DELAY_S = 2.0
MAX_RETRY_DELAY_S = 30.0
DEFAULT_ATTEMPTS = 10
CM_NODATA = np.iinfo(np.int16).min
_CONVERSION_ROWS = 1024


class AHNHeightRangeError(ValueError):
    """A valid elevation cannot be stored as Int16 centimetres."""


def _is_zipfile(response: Response) -> bool:
    """Return whether an AHN response is a ZIP archive."""
    content_type = response.headers.get("Content-Type", "").lower()
    response_url = str(getattr(response, "url", "")).lower()
    return "zip" in content_type or response_url.endswith(".zip")


@dataclass(frozen=True)
class _TileFailure:
    """Details of a tile that exhausted all configured download attempts."""

    tile_index: str
    url: str
    reason: str


@dataclass(frozen=True)
class _TileDownload:
    name: str
    url: str
    path: Path
    expected_geometry: BaseGeometry | None


@dataclass(frozen=True)
class _TileResult:
    retried: bool = False
    failure: _TileFailure | None = None


def _validate_retries(retries: int) -> None:
    """Validate the maximum number of total download attempts per tile."""
    if not isinstance(retries, int) or isinstance(retries, bool):
        raise TypeError("retries must be an integer")
    if retries < 0:
        raise ValueError("retries must not be negative")


def _is_valid_ahn_tile(path: Path) -> bool:
    """Return whether path is a readable AHN TIFF with usable raster metadata."""
    path = Path(path)
    if not path.exists():
        return False

    try:
        with rasterio.open(path) as src:
            if src.width <= 0 or src.height <= 0 or src.count < 1:
                return False
            if src.crs is None or src.transform is None:
                return False
            if not src.profile.get("driver") or not src.dtypes[0]:
                return False
            src.read(1)
    except Exception as exc:  # noqa: BLE001 - GDAL/raster validation failures must enter the retry policy
        logger.debug("Invalid AHN TIFF %s: %s", path, exc)
        return False
    return True


def _is_reusable_ahn_tile(
    path: Path, expected_geometry: BaseGeometry | None = None
) -> bool:
    """Return whether an existing tile can be reused without decoding all cells.

    Tiles are only published after a complete validation, so reuse checks the
    metadata and the first and last block. A truncated or damaged file fails
    one of these reads.
    """
    path = Path(path)
    if not path.is_file():
        return False
    try:
        with rasterio.open(path) as src:
            if src.width <= 0 or src.height <= 0 or src.count < 1:
                return False
            if src.crs is None or src.transform is None or not src.dtypes[0]:
                return False
            if expected_geometry is not None:
                _check_kilometer_grid(src, expected_geometry)
            block_height, block_width = src.block_shapes[0]
            height = min(block_height, src.height)
            width = min(block_width, src.width)
            src.read(1, window=Window(0, 0, width, height))
            src.read(
                1,
                window=Window(src.width - width, src.height - height, width, height),
            )
    except Exception as exc:  # noqa: BLE001 - GDAL/raster read failures mean "download again"
        logger.debug("AHN TIFF cannot be reused %s: %s", path, exc)
        return False
    return True


def _check_kilometer_grid(
    raster: rasterio.DatasetReader, expected: BaseGeometry
) -> None:
    is_rd = same_crs(raster.crs, "EPSG:28992") or (
        raster.crs is not None and raster.crs.to_epsg() == 7415
    )
    transform = raster.transform
    if (
        not is_rd
        or raster.count != 1
        or (transform.a, transform.b, transform.d, transform.e) != (0.5, 0, 0, -0.5)
        or tuple(raster.bounds) != expected.bounds
    ):
        raise ValueError(
            "AHN-tegel heeft onjuiste RD-kilometergrenzen of rasterindeling: "
            f"{raster.name}"
        )


def _validate_kilometer(path: Path, expected: BaseGeometry) -> None:
    with rasterio.open(path) as raster:
        _check_kilometer_grid(raster, expected)


def _temporary_tile_path(file_path: Path) -> Path:
    """Create an unused temporary TIFF path beside its final tile path."""
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{file_path.name}.",
        suffix=".tif",
        dir=file_path.parent,
    )
    os.close(fd)
    temporary_path = Path(temporary_name)
    temporary_path.unlink(missing_ok=True)
    return temporary_path


def _tif_bytes_from_response(response: Response, *, tile_index: str) -> bytes:
    """Return a direct TIFF response or the first TIFF member from a ZIP response."""
    if not _is_zipfile(response):
        return response.content

    with zipfile.ZipFile(io.BytesIO(response.content)) as zip_file:
        tif_names = [
            name for name in zip_file.namelist() if name.lower().endswith(".tif")
        ]
        if not tif_names:
            raise ValueError(f"No TIFF found in ZIP response for AHN tile {tile_index}")
        return zip_file.read(tif_names[0])


def _write_ahn_tile(temporary_path: Path, data_bytes: bytes) -> None:
    """Write an AHN response to a temporary TIFF and build its overviews."""
    with MemoryFile(data_bytes) as memfile, memfile.open() as source:
        band = source.read(1, masked=True)
        profile = source.profile.copy()
        source_nodata = source.nodata
        invalid = np.ma.getmaskarray(band) | ~np.isfinite(band.data)
        if source_nodata is not None:
            invalid |= band.data == source_nodata
        data = band.data.astype("float32", copy=False)
        data = data * source.scales[0] + source.offsets[0]
        data[invalid] = np.nan

    nodata: float
    if settings.m_to_cm:
        data, nodata = array_float_m_to_cm_int(data, nodata=None)
        scales = (0.01,)
        profile.update(dtype=np.int16, nodata=nodata)
    else:
        scales = (1.0,)
        nodata = (
            source_nodata
            if source_nodata is not None and math.isfinite(source_nodata)
            else -9999.0
        )
        profile.update(dtype="float32", nodata=nodata)
        data[~np.isfinite(data)] = nodata

    profile.update(compress="deflate", predictor=2, tiled=True)
    with rasterio.open(temporary_path, "w", **profile) as destination:
        raster_cell_size = abs(destination.res[0])
        destination.scales = scales
        destination.write(data, 1)
        factors = [
            int(size / raster_cell_size) for size in [5, 25] if size > raster_cell_size
        ]
        destination.build_overviews(factors, Resampling.average)
        destination.update_tags(ns="rio_overview", resampling="average")


def get_tiles_features(
    ahn_service: AHNService,
    poly_mask: Polygon | None = None,
    select_indices: list[str] | None = None,
    model: Literal["dtm", "dsm"] = "dtm",
    cell_size: Literal["05", "5"] = "05",
    ahn_version: Literal[3, 4, 5, 6] = 4,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
) -> gpd.GeoDataFrame:
    """Fetch the AHN tile index and select tiles by geometry or identifier.

    Parameters
    ----------
    ahn_service : AHNService
        Service providing the tile index.
    poly_mask : Polygon or None, optional
        Select intersecting tiles. Must use the same CRS as the index.
    select_indices : list of str or None, optional
        Tile identifiers to select after applying the optional spatial filter.
    model : {"dtm", "dsm"}, optional
        Terrain or surface model, by default "dtm".
    cell_size : {"05", "5"}, optional
        Raster resolution of 0.5 or 5 metres, by default "05".
    ahn_version : {3, 4, 5, 6}, optional
        AHN version, by default 4.
    timeout : float, optional
        Connection and read inactivity timeout in seconds for the index request.
        Defaults to ``DEFAULT_HTTP_TIMEOUT``. Index requests are not retried.

    Returns
    -------
    geopandas.GeoDataFrame
        Selected tile geometries and download attributes.
    """
    gdf = ahn_service.get_tiles(
        ahn_version=ahn_version, model=model, cell_size=cell_size, timeout=timeout
    )

    # clip gdf
    if poly_mask is not None:
        gdf = gdf[gdf.intersects(poly_mask)]

    # select indices
    if select_indices is not None:
        gdf = gdf.loc[select_indices]

    return gdf


def create_vrt_file(download_dir: Path) -> Path:
    """Mosaic the GeoTIFF tiles in ``download_dir`` as ``<dir>/<dir name>.vrt``.

    Raises
    ------
    FileNotFoundError
        If the directory contains no tiles.
    """
    download_dir = Path(download_dir)
    tiles = sorted(
        path for path in download_dir.glob("*.tif") if not path.name.startswith(".")
    )
    if not tiles:
        raise FileNotFoundError(f"Geen AHN-tegels voor een VRT in {download_dir}")
    return raster_vrt.create_vrt_file(
        download_dir / f"{download_dir.name}.vrt", files=tiles
    )


def array_float_m_to_cm_int(
    data: npt.NDArray[np.floating], nodata: float | None
) -> tuple[npt.NDArray[np.int16], int]:
    """Round heights in metres to the nearest centimetre as Int16.

    Parameters
    ----------
    data : numpy.ndarray
        Heights in metres. Non-finite cells and ``nodata`` become NoData.
    nodata : float or None
        NoData value in ``data``.

    Returns
    -------
    numpy.ndarray, int
        Int16 heights in centimetres and the Int16 NoData value (-32768).

    Raises
    ------
    ValueError
        If a valid height is outside the Int16 range of -327.67 to 327.67 m.
    """
    out = np.full(data.shape, CM_NODATA, dtype=np.int16)
    limit = np.iinfo(np.int16).max
    # Convert in row blocks to keep the float64 copy small for large tiles.
    for start in range(0, data.shape[0], _CONVERSION_ROWS):
        rows = slice(start, start + _CONVERSION_ROWS)
        block = data[rows]
        valid = np.isfinite(block)
        if nodata is not None:
            valid &= block != nodata
        centimetres = np.rint(block[valid].astype(np.float64) * 100)
        if centimetres.size and np.abs(centimetres).max() > limit:
            raise AHNHeightRangeError(
                "AHN-hoogte buiten het Int16-bereik (-327,67 t/m 327,67 m); "
                "zet M_TO_CM=false om in meters op te slaan"
            )
        out[rows][valid] = centimetres.astype(np.int16)
    return out, int(CM_NODATA)


def create_download_dir(
    root_dir: Path,
    model: Literal["dtm", "dsm"] = "dtm",
    cell_size: Literal["05", "5"] = "05",
    ahn_version: Literal[3, 4, 5, 6] = 4,
) -> Path:
    """Create a logic/unique download_dir as sub-directory of root_dir

    Parameters
    ----------
    root_dir : Path
        Root directory to create sub-directory for
    model : Literal[&quot;dtm&quot;, &quot;dsm&quot;], optional
        ahn model-type, by default "dtm"
    cell_size : Literal[&quot;05&quot;, &quot;5&quot;], optional
        ahn cell_size, by default "05"
    ahn_version : Literal[1, 2, 3, 4, 5, 6], optional
        ahn version, by default 4

    Returns
    -------
    Path
        ahn_directory
    """
    root_dir = Path(root_dir)
    download_dir = root_dir / f"AHN{ahn_version}_{model.upper()}_{cell_size}m"
    download_dir.mkdir(exist_ok=True, parents=True)
    return download_dir


def _download_with_retries(
    tile: _TileDownload, retries: int, timeout: float, batch: DownloadBatch
) -> tuple[int, Exception | None]:
    """Download, convert and validate one tile, replacing it only when valid.

    Return the number of attempts and the final error, if any.
    """
    tile_index, url, file_path = tile.name, tile.url, tile.path
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        delay = min(RETRY_DELAY_S * attempt, MAX_RETRY_DELAY_S)
        temporary_path: Path | None = None
        logger.info(
            "Downloading AHN tile %s, attempt %s/%s, from %s to %s",
            tile_index,
            attempt,
            retries,
            url,
            file_path,
        )
        try:
            temporary_path = _temporary_tile_path(file_path)
            with batch.request_slot(url, retry_delay=delay):
                response = http_get(url, timeout=timeout)
                response.raise_for_status()
            data_bytes = _tif_bytes_from_response(response, tile_index=tile_index)
            _write_ahn_tile(temporary_path, data_bytes)
            if not _is_valid_ahn_tile(temporary_path):
                raise ValueError(
                    f"Temporary AHN TIFF validation failed: {temporary_path}"
                )
            if tile.expected_geometry is not None:
                _validate_kilometer(temporary_path, tile.expected_geometry)
            logger.info(
                "Validated temporary AHN tile %s at %s", tile_index, temporary_path
            )
            temporary_path.replace(file_path)
            logger.info(
                "Successfully validated AHN tile %s at %s", tile_index, file_path
            )
            return attempt, None
        except Exception as exc:  # noqa: BLE001 - GDAL/raster validation failures must enter the retry policy
            if isinstance(exc, requests.exceptions.SSLError):
                raise
            last_error = exc
            if isinstance(exc, (AHNHeightRangeError, InterruptedError)):
                return attempt, exc
            if attempt < retries:
                logger.warning(
                    "AHN tile %s, attempt %s/%s from %s to %s failed; retrying: %s",
                    tile_index,
                    attempt,
                    retries,
                    url,
                    file_path,
                    exc,
                )
            else:
                logger.warning(
                    "AHN tile %s, final attempt %s/%s from %s to %s failed: %s",
                    tile_index,
                    attempt,
                    retries,
                    url,
                    file_path,
                    exc,
                )
        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError as cleanup_error:
                    logger.warning(
                        "Could not remove temporary AHN tile %s: %s",
                        temporary_path,
                        cleanup_error,
                    )
        if attempt < retries:
            batch.wait_before_retry(delay)
    return retries, last_error


def _published_ahn6_index(
    poly_mask: Polygon | None,
    select_indices: list[str] | None,
) -> gpd.GeoDataFrame:
    """Use the same published AHN6 filenames as DEM source preparation."""
    product = dekking.Product.AHN6_KM
    publication = dekking.available_publication(
        datastore.ahn_cache(), product, offline=False
    )
    locations = list(publication.by_location)
    if poly_mask is not None:
        locations = [
            location
            for location in locations
            if dekking.tile_geometry(product, location).intersects(poly_mask)
        ]
    if select_indices is not None:
        available = set(locations)
        locations = [dekking.sheet_location(tile) for tile in select_indices]
        if missing := set(locations) - available:
            raise KeyError("AHN6-bladen ontbreken: " + ", ".join(sorted(missing)))
    return dekking.tile_index(publication, locations, 6)


def _download_tile(
    tile: _TileDownload,
    *,
    missing_only: bool,
    retries: int,
    timeout: float,
    batch: DownloadBatch,
) -> _TileResult:
    """Reuse a valid local tile or download its replacement."""
    name, url, path = tile.name, tile.url, tile.path
    invalid_existing_tile = False
    if path.exists():
        if _is_reusable_ahn_tile(path, tile.expected_geometry):
            if missing_only:
                logger.info("Reusing valid AHN tile %s from %s at %s", name, url, path)
                return _TileResult()
        else:
            invalid_existing_tile = True
            logger.warning(
                "Existing AHN tile %s at %s is invalid or incomplete; "
                "removing it before download from %s",
                name,
                path,
                url,
            )
            try:
                path.unlink()
            except OSError as exc:
                reason = f"could not remove invalid existing tile: {exc}"
                logger.error(
                    "Failed AHN tile %s from %s to %s: %s", name, url, path, reason
                )
                return _TileResult(failure=_TileFailure(name, url, reason))

    attempt, error = _download_with_retries(tile, retries, timeout, batch)
    if error is None and attempt:
        return _TileResult(retried=invalid_existing_tile or attempt > 1)

    reason = (
        str(error) if error else f"no download attempts configured (retries={retries})"
    )
    logger.error(
        "Failed AHN tile %s from %s to %s after %s attempts: %s",
        name,
        url,
        path,
        attempt,
        reason,
    )
    return _TileResult(failure=_TileFailure(name, url, reason))


def _download_index_tiles(
    index: gpd.GeoDataFrame,
    destination: Path,
    url_field: str,
    *,
    kilometer: bool,
    missing_only: bool,
    retries: int = DEFAULT_ATTEMPTS,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
) -> None:
    """Fetch selected tiles and report all tiles that could not be completed."""
    if index.empty:
        return
    expected = index.geometry if kilometer else [None] * len(index)
    downloads = [
        _TileDownload(str(name), url, destination / f"{name}.tif", geometry)
        for name, url, geometry in zip(
            index.index, index[url_field], expected, strict=True
        )
    ]

    # TOP rasters are much larger than kilometer sheets. Duplicate target
    # names also need serial execution to retain their index order.
    workers = (
        min(MAX_DOWNLOAD_WORKERS, len(downloads))
        if kilometer and index.index.is_unique
        else 1
    )
    batch = DownloadBatch(workers)
    download = partial(
        _download_tile,
        missing_only=missing_only,
        retries=retries,
        timeout=timeout,
        batch=batch,
    )
    if workers == 1:
        results = [download(tile) for tile in downloads]
    else:
        pool = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="ahn-download"
        )
        try:
            results = list(pool.map(download, downloads))
        finally:
            batch.stop()
            pool.shutdown(cancel_futures=True)

    failures = [result.failure for result in results if result.failure is not None]
    valid_tiles = len(results) - len(failures)
    retried_tiles = sum(result.retried for result in results)
    if failures:
        logger.error(
            "AHN download failed: %s valid, %s retried, %s failed",
            valid_tiles,
            retried_tiles,
            len(failures),
        )
        details = "; ".join(
            f"{failure.tile_index} ({failure.url}): {failure.reason}"
            for failure in failures
        )
        raise RuntimeError(f"AHN download failed for tiles: {details}")

    logger.info(
        "AHN download completed: %s valid, %s retried, 0 failed",
        valid_tiles,
        retried_tiles,
    )


def download_ahn(
    ahn_dir: Path | None = None,
    poly_mask: Polygon | None = None,
    select_indices: list[str] | None = None,
    model: Literal["dtm", "dsm"] = "dtm",
    cell_size: Literal["05", "5"] = "05",
    ahn_version: Literal[3, 4, 5, 6] = 4,
    service: Literal["ahn_pdok", "ahn_nl"] = "ahn_pdok",
    missing_only: bool = True,
    create_vrt: bool = True,
    save_tiles_index: bool = False,
    *,
    tile_index: gpd.GeoDataFrame | None = None,
    tile_directory: Path | None = None,
    retries: int = DEFAULT_ATTEMPTS,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
) -> Path:
    """Download AHN rasters with validated, atomic tile replacement.

    Downloads AHN DTM or DSM rasters on 0.5 m or 5 m resolution. Each
    response is written to a temporary TIFF beside its target, processed,
    closed, reopened, and validated before it atomically replaces the final
    tile. A valid existing tile is reused with ``missing_only=True``. An
    invalid existing tile is removed and downloaded again.

    The standard AHN6 DTM download uses up to four kilometer sheets at once.
    On temporary server overload, requests to that server pause for at least
    the requested ``Retry-After`` delay and resume with fewer parallel requests.

    Parameters
    ----------
    ahn_dir : Path, optional
        Parent directory for an explicit destination. The standard terrain
        product defaults to the configured AHN generation directory.
    poly_mask : Polygon | None, optional
        Mask to select ahn-tiles, by default None
    select_indices : list[str] | None, optional
        Indices to select, by default None
    model : Literal["dtm", "dsm"]
        Maaiveldmodel (dtm) of oppervlaktemodel inclusief objecten (dsm).
    cell_size : Literal["05", "5"]
        Celgrootte van 0,5 of 5 meter. PDOK ondersteunt alleen 0,5 meter.
    ahn_version : int
        AHN-generatie (3, 4, 5 of 6). Gebruik bij PDOK versie 4.
    service : Literal["ahn_pdok", "ahn_nl"], optional
        Switch for using pdok.nl or ahn.nl for downloading ahn_data
    missing_only : bool, optional
        Only download rasters not yet existing in download_dir, by default True
    create_vrt : bool, optional
        Create a vrt-file so all tiles can be opened as one, by default True
    save_tiles_index : bool, optional
        Save the tile index as a GeoPackage in the download-dir, by default False
    tile_index : geopandas.GeoDataFrame, optional
        Prepared index with tile identifiers and service download URLs. Avoids
        an index network request; source data and CRS must match the service.
    retries : int, optional
        Maximum total download attempts for each tile, by default 10. Set to 0
        to make every requested tile fail without an HTTP request.
    timeout : float, optional
        HTTP connection and read inactivity timeout in seconds for the tile
        index and each tile request. Defaults to ``DEFAULT_HTTP_TIMEOUT``;
        this is not a total download time limit.

    Returns
    -------
    Path
        Bij create_vrt=True het pad naar het VRT-mozaïek, anders de map met de gedownloade tegels.
    """

    _validate_retries(retries)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise TypeError("timeout must be a positive number")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and greater than zero")

    # init service
    ahn_service = AHNService(service=service)
    ahn_service._validate_inputs(cell_size=cell_size, ahn_version=ahn_version)
    # The bundled AHN6 publication provides exact kilometer sheet boundaries.
    kilometer = (
        tile_index is None and ahn_version == 6 and model == "dtm" and cell_size == "05"
    )
    if tile_index is not None:
        tiles_gdf = tile_index.copy()
    elif kilometer:
        tiles_gdf = _published_ahn6_index(poly_mask, select_indices)
    else:
        tiles_gdf = get_tiles_features(
            poly_mask=poly_mask,
            select_indices=select_indices,
            ahn_service=ahn_service,
            model=model,
            cell_size=cell_size,
            ahn_version=ahn_version,
            timeout=timeout,
        )

    # make download dir if not existing
    if tile_directory is not None:
        download_dir = tile_directory
    elif ahn_dir is not None:
        download_dir = Path(ahn_dir) / f"{model}_{cell_size}"
    elif model == "dtm" and cell_size == "05":
        download_dir = datastore.ahn_tiles(ahn_version)
    elif ahn_version == 4:
        download_dir = datastore.ahn_dir / f"{model}_{cell_size}"
    else:
        download_dir = create_download_dir(
            datastore.ahn_dir, model, cell_size, ahn_version
        )
    download_dir.mkdir(exist_ok=True, parents=True)

    # save index tiles
    if save_tiles_index:
        tiles_gdf.to_file(download_dir / f"{download_dir.name}.gpkg")

    _download_index_tiles(
        tiles_gdf,
        download_dir,
        ahn_service.download_url_field(
            model=model, cell_size=cell_size, ahn_version=ahn_version
        ),
        kilometer=kilometer,
        missing_only=missing_only,
        retries=retries,
        timeout=timeout,
    )
    if create_vrt:
        tiles = [download_dir / f"{name}.tif" for name in tiles_gdf.index]
        if not tiles:
            raise FileNotFoundError(f"Geen AHN-tegels voor een VRT in {download_dir}")
        return raster_vrt.create_vrt_file(
            download_dir / f"{download_dir.name}.vrt",
            files=tiles,
        )
    else:
        return download_dir


def get_ahn_rasters(*args, **kwargs) -> Path:
    """Compatibility alias for :func:`download_ahn`."""
    return download_ahn(*args, **kwargs)
