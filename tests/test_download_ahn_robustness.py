import io
import logging
import os
import time
import zipfile
from collections import Counter
from pathlib import Path
from threading import Barrier, Event, Lock

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
import requests
from rasterio.io import MemoryFile
from rasterio.transform import from_origin
from shapely.geometry import box

import waterlagen.ahn.download as ahn_download
from waterlagen._downloads import overload_retry_delay
from waterlagen._sources import SourcePreparation
from waterlagen.ahn import productie
from waterlagen.ahn._download_limits import DownloadBatch
from waterlagen.ahn.api_config import AHNService
from waterlagen.datastore import DataStore


class FakeResponse:
    def __init__(
        self,
        payload: bytes,
        *,
        url: str = "https://example.com/tile.tif",
        content_type: str = "image/tiff",
        error: Exception | None = None,
    ):
        self.content = payload
        self.url = url
        self.headers = {"Content-Type": content_type}
        self.error = error

    def raise_for_status(self) -> None:
        if self.error is not None:
            raise self.error


class FakeAHNService:
    def __init__(self, service: str):
        self.service = service

    def _validate_inputs(self, *, cell_size: str, ahn_version: int) -> None:
        return None

    def download_url_field(
        self,
        *,
        model: str,
        cell_size: str,
        ahn_version: int,
    ) -> str:
        return "download_url"


@pytest.fixture(autouse=True)
def _no_retry_wait(monkeypatch):
    """Record retry pauses instead of sleeping."""
    pauses: list[float] = []
    monkeypatch.setattr(
        DownloadBatch, "wait_before_retry", lambda _, delay: pauses.append(delay)
    )
    return pauses


def _tiff_bytes(
    *, value: float = 1.25, resolution: float = 1.0, left: float = 0
) -> bytes:
    data = np.full((32, 32), value, dtype=np.float32)
    profile = {
        "driver": "GTiff",
        "height": data.shape[0],
        "width": data.shape[1],
        "count": 1,
        "dtype": data.dtype,
        "crs": "EPSG:28992",
        "transform": from_origin(left, 32 * resolution, resolution, resolution),
        "nodata": -9999.0,
    }
    with MemoryFile() as memory_file:
        with memory_file.open(**profile) as destination:
            destination.write(data, 1)
        return memory_file.read()


def _zip_tiff(payload: bytes) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("tile.tif", payload)
    return output.getvalue()


def _write_valid_tiff(path: Path, *, value: float = 1.25) -> None:
    path.write_bytes(_tiff_bytes(value=value))


def _tiles(*tile_indices: str) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "download_url": [
                f"https://example.com/{tile_index}.tif" for tile_index in tile_indices
            ]
        },
        index=list(tile_indices),
    )


def _configure_download(monkeypatch, tiles: pd.DataFrame) -> None:
    monkeypatch.setattr(ahn_download, "AHNService", FakeAHNService)
    monkeypatch.setattr(ahn_download, "get_tiles_features", lambda **kwargs: tiles)


def _tile_path(root: Path, tile_index: str = "tile_1") -> Path:
    return root / "dtm_05" / f"{tile_index}.tif"


def _temporary_tiles(tile_path: Path) -> list[Path]:
    return list(tile_path.parent.glob(f".{tile_path.name}.*.tif"))


def test_missing_tile_is_downloaded_to_a_temporary_tiff(monkeypatch, tmp_path):
    _configure_download(monkeypatch, _tiles("tile_1"))
    payload = _tiff_bytes()
    monkeypatch.setattr(
        ahn_download.requests,
        "get",
        lambda url, *, timeout, verify: FakeResponse(payload, url=url),
    )
    validations: list[Path] = []
    original_validate = ahn_download._is_valid_ahn_tile

    def track_validation(path: Path) -> bool:
        validations.append(Path(path))
        return original_validate(path)

    original_replace = Path.replace

    def track_replace(path: Path, target: Path):
        assert path in validations
        assert path.name.startswith(".tile_1.tif.")
        return original_replace(path, target)

    monkeypatch.setattr(ahn_download, "_is_valid_ahn_tile", track_validation)
    monkeypatch.setattr(Path, "replace", track_replace)

    result = ahn_download.download_ahn(
        ahn_dir=tmp_path,
        create_vrt=False,
        retries=1,
    )

    tile_path = _tile_path(tmp_path)
    assert result == tile_path.parent
    assert ahn_download._is_valid_ahn_tile(tile_path)
    assert _temporary_tiles(tile_path) == []


def test_valid_existing_tile_is_reused_with_missing_only(monkeypatch, tmp_path):
    _configure_download(monkeypatch, _tiles("tile_1"))
    tile_path = _tile_path(tmp_path)
    tile_path.parent.mkdir()
    _write_valid_tiff(tile_path)
    original_payload = tile_path.read_bytes()

    def fail_get(url: str, *, timeout: float, verify: bool):
        raise AssertionError("valid existing tile should not be downloaded")

    monkeypatch.setattr(ahn_download.requests, "get", fail_get)

    ahn_download.download_ahn(ahn_dir=tmp_path, create_vrt=False, retries=1)

    assert tile_path.read_bytes() == original_payload


def test_corrupt_existing_tile_is_removed_and_downloaded_again(
    monkeypatch, tmp_path, caplog
):
    _configure_download(monkeypatch, _tiles("tile_1"))
    tile_path = _tile_path(tmp_path)
    tile_path.parent.mkdir()
    tile_path.write_bytes(b"incomplete")
    payload = _tiff_bytes()
    monkeypatch.setattr(
        ahn_download.requests,
        "get",
        lambda url, *, timeout, verify: FakeResponse(payload, url=url),
    )
    caplog.set_level(logging.WARNING, logger="waterlagen.ahn.download")

    ahn_download.download_ahn(ahn_dir=tmp_path, create_vrt=False, retries=1)

    assert ahn_download._is_valid_ahn_tile(tile_path)
    assert "invalid or incomplete; removing it before download" in caplog.text


def test_corrupt_tiff_response_retries_and_cleans_temporary_files(
    monkeypatch, tmp_path
):
    _configure_download(monkeypatch, _tiles("tile_1"))
    responses = iter([b"not a tiff", _tiff_bytes()])
    calls: list[str] = []

    def fake_get(url: str, *, timeout: float, verify: bool) -> FakeResponse:
        calls.append(url)
        return FakeResponse(next(responses), url=url)

    monkeypatch.setattr(ahn_download.requests, "get", fake_get)

    ahn_download.download_ahn(ahn_dir=tmp_path, create_vrt=False, retries=2)

    tile_path = _tile_path(tmp_path)
    assert len(calls) == 2
    assert ahn_download._is_valid_ahn_tile(tile_path)
    assert _temporary_tiles(tile_path) == []


def test_http_timeout_retries_and_uses_configured_limit(monkeypatch, tmp_path):
    _configure_download(monkeypatch, _tiles("tile_1"))
    timeouts = []

    def fake_get(url: str, *, timeout: float, verify: bool) -> FakeResponse:
        timeouts.append(timeout)
        if len(timeouts) == 1:
            raise requests.Timeout("read timed out")
        return FakeResponse(_tiff_bytes(), url=url)

    monkeypatch.setattr(ahn_download.requests, "get", fake_get)

    ahn_download.download_ahn(
        ahn_dir=tmp_path, create_vrt=False, retries=2, timeout=12.5
    )

    assert timeouts == [12.5, 12.5]
    assert ahn_download._is_valid_ahn_tile(_tile_path(tmp_path))
    assert _temporary_tiles(_tile_path(tmp_path)) == []


@pytest.mark.parametrize("production", [False, True])
def test_kilometer_downloads_share_cooldown_and_reduce_concurrency(
    monkeypatch, tmp_path, production
):
    names = [f"tile_{i}" for i in range(8)]
    tiles = gpd.GeoDataFrame(
        _tiles(*names), geometry=[box(0, 0, 16, 16)] * len(names), crs=28992
    )
    _configure_download(monkeypatch, tiles)
    monkeypatch.setattr(ahn_download, "_published_ahn6_index", lambda *_: tiles)
    monkeypatch.setattr(os, "cpu_count", lambda: 128)
    if hasattr(os, "process_cpu_count"):
        monkeypatch.setattr(os, "process_cpu_count", lambda: 128)
    monkeypatch.setattr(ahn_download, "RETRY_DELAY_S", 0.05)

    calls = Counter()
    guard = Lock()
    first_wave = Barrier(4)
    first_retries = Barrier(2)
    first_overload = Event()
    second_overload = Event()
    active = Counter()
    peak = Counter()
    starts = []
    cooldowns = []
    payload = _tiff_bytes(resolution=0.5)

    back_off = DownloadBatch._back_off

    def record_cooldown(self, host, delay):
        back_off(self, host, delay)
        cooldowns.append(self._server_ready_at[host])
        (first_overload if len(cooldowns) == 1 else second_overload).set()

    def get(url, *, timeout):
        name = Path(url).stem
        with guard:
            calls[name] += 1
            number = len(starts) + 1
            phase = "before" if number <= 4 else "after"
            starts.append(time.monotonic())
            active[phase] += 1
            peak[phase] = max(peak[phase], active[phase])
        try:
            if phase == "before":
                first_wave.wait(timeout=10)
                if name in {"tile_0", "tile_1"}:
                    if name == "tile_1":
                        assert first_overload.wait(timeout=10)
                    response = requests.Response()
                    response.status_code = 429 if name == "tile_0" else 503
                    response.headers["Retry-After"] = "1" if name == "tile_0" else "2"
                    response.url = url
                    return response
                assert second_overload.wait(timeout=10)
            else:
                if number in {5, 6}:
                    first_retries.wait(timeout=10)
                # Keep requests concurrent long enough to measure the reduced limit.
                time.sleep(0.03)
            return FakeResponse(payload, url=url)
        finally:
            with guard:
                active[phase] -= 1

    monkeypatch.setattr(DownloadBatch, "_back_off", record_cooldown)
    monkeypatch.setattr(ahn_download, "http_get", get)
    if production:
        store = DataStore(_env_file=(), data_dir=tmp_path)
        tiles["dtm_05"] = tiles["download_url"]
        result = store.ahn_cache() / "ahn6/dtm_05/km"
        prepared = productie._prepare_tiles(
            store, SourcePreparation(), 6, tiles, kilometer=True
        )
        assert prepared == [result / f"{name}.tif" for name in names]
    else:
        result = ahn_download.download_ahn(
            tile_directory=tmp_path,
            ahn_version=6,
            service="ahn_nl",
            create_vrt=False,
            retries=2,
        )

    assert peak["before"] == 4
    assert peak["after"] == 2
    assert cooldowns[1] > cooldowns[0]
    assert min(starts[4:]) >= cooldowns[1]
    assert calls == {name: 2 if name in {"tile_0", "tile_1"} else 1 for name in names}
    assert {path.stem for path in result.glob("*.tif")} == set(names)


@pytest.mark.parametrize(
    ("header", "expected_delay"),
    [
        ("12", 12),
        ("Thu, 01 Jan 1970 00:00:00 GMT", 2),
        ("invalid", 2),
    ],
)
def test_overload_delay_respects_retry_after_or_falls_back(header, expected_delay):
    response = requests.Response()
    response.status_code = 429
    response.headers["Retry-After"] = header
    error = requests.HTTPError(response=response)
    assert overload_retry_delay(error, fallback=2) == expected_delay


def test_future_http_date_delays_overload_retry():
    response = requests.Response()
    response.status_code = 503
    response.headers["Retry-After"] = "Sat, 31 Dec 2090 00:00:00 GMT"
    assert overload_retry_delay(requests.HTTPError(response=response), fallback=2) > 60


def test_exhausted_http_retries_keep_validated_tiles_for_the_next_download(
    monkeypatch, tmp_path
):
    _configure_download(monkeypatch, _tiles("tile_1", "tile_2"))
    monkeypatch.setattr(ahn_download, "RETRY_DELAY_S", 0.01)
    calls = []
    payload = _tiff_bytes()

    def get(url, *, timeout):
        name = Path(url).stem
        calls.append(name)
        if name == "tile_2":
            response = requests.Response()
            response.status_code = 503
            response.url = url
            return response
        return FakeResponse(payload, url=url)

    monkeypatch.setattr(ahn_download, "http_get", get)
    options = dict(tile_directory=tmp_path, create_vrt=False, retries=2)
    with pytest.raises(RuntimeError, match="tile_2.*503"):
        ahn_download.download_ahn(**options)
    assert calls == ["tile_1", "tile_2", "tile_2"]
    assert {path.name for path in tmp_path.iterdir()} == {"tile_1.tif"}

    def recover(url, *, timeout):
        calls.append(Path(url).stem)
        return FakeResponse(payload, url=url)

    monkeypatch.setattr(ahn_download, "http_get", recover)
    ahn_download.download_ahn(**options)
    assert calls == ["tile_1", "tile_2", "tile_2", "tile_2"]
    assert {path.name for path in tmp_path.iterdir()} == {"tile_1.tif", "tile_2.tif"}


def test_tile_index_request_uses_configured_timeout(monkeypatch):
    timeouts = []

    class IndexResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"kaartbladNr": "tile_1"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]],
                        },
                    }
                ],
            }

    def fake_get(*, url: str, timeout: float, verify: bool) -> IndexResponse:
        timeouts.append(timeout)
        return IndexResponse()

    monkeypatch.setattr(ahn_download.requests, "get", fake_get)

    tiles = ahn_download.get_tiles_features(
        AHNService(service="ahn_pdok"), timeout=12.5
    )

    assert tiles.index.tolist() == ["tile_1"]
    assert timeouts == [12.5]


def test_corrupt_zip_response_retries(monkeypatch, tmp_path):
    _configure_download(monkeypatch, _tiles("tile_1"))
    responses = iter(
        [
            FakeResponse(
                b"not a zip",
                url="https://example.com/tile.zip",
                content_type="application/zip",
            ),
            FakeResponse(_tiff_bytes()),
        ]
    )
    calls = []

    def fake_get(url: str, *, timeout: float, verify: bool) -> FakeResponse:
        calls.append(url)
        return next(responses)

    monkeypatch.setattr(ahn_download.requests, "get", fake_get)

    ahn_download.download_ahn(ahn_dir=tmp_path, create_vrt=False, retries=2)

    assert len(calls) == 2
    assert ahn_download._is_valid_ahn_tile(_tile_path(tmp_path))


def test_overview_error_retries(monkeypatch, tmp_path):
    _configure_download(monkeypatch, _tiles("tile_1"))
    original_write = ahn_download._write_ahn_tile
    calls = 0

    def fail_first_overview(path: Path, payload: bytes) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("overview build failed")
        original_write(path, payload)

    monkeypatch.setattr(ahn_download, "_write_ahn_tile", fail_first_overview)
    monkeypatch.setattr(
        ahn_download.requests,
        "get",
        lambda url, *, timeout, verify: FakeResponse(_tiff_bytes(), url=url),
    )

    ahn_download.download_ahn(ahn_dir=tmp_path, create_vrt=False, retries=2)

    assert calls == 2
    assert ahn_download._is_valid_ahn_tile(_tile_path(tmp_path))


def test_retry_stops_after_maximum_and_reports_all_failed_tiles(monkeypatch, tmp_path):
    _configure_download(monkeypatch, _tiles("tile_1", "tile_2"))
    calls: list[str] = []

    def fake_get(url: str, *, timeout: float, verify: bool) -> FakeResponse:
        calls.append(url)
        return FakeResponse(b"invalid", url=url)

    monkeypatch.setattr(ahn_download.requests, "get", fake_get)

    with pytest.raises(RuntimeError, match="tile_1.*tile_2") as exc_info:
        ahn_download.download_ahn(ahn_dir=tmp_path, create_vrt=False, retries=2)

    assert len(calls) == 4
    assert "https://example.com/tile_1.tif" in str(exc_info.value)
    assert "https://example.com/tile_2.tif" in str(exc_info.value)
    assert _temporary_tiles(_tile_path(tmp_path)) == []
    assert _temporary_tiles(_tile_path(tmp_path, "tile_2")) == []


def test_valid_existing_tile_survives_failed_replacement(monkeypatch, tmp_path):
    _configure_download(monkeypatch, _tiles("tile_1"))
    tile_path = _tile_path(tmp_path)
    tile_path.parent.mkdir()
    _write_valid_tiff(tile_path, value=2.5)
    original_payload = tile_path.read_bytes()
    monkeypatch.setattr(
        ahn_download.requests,
        "get",
        lambda url, *, timeout, verify: FakeResponse(b"invalid", url=url),
    )

    with pytest.raises(RuntimeError, match="tile_1"):
        ahn_download.download_ahn(
            ahn_dir=tmp_path,
            create_vrt=False,
            missing_only=False,
            retries=2,
        )

    assert tile_path.read_bytes() == original_payload
    assert ahn_download._is_valid_ahn_tile(tile_path)


def test_direct_tiff_response_keeps_meter_to_centimeter_conversion(
    monkeypatch, tmp_path
):
    _configure_download(monkeypatch, _tiles("tile_1"))
    monkeypatch.setattr(ahn_download.settings, "m_to_cm", True)
    monkeypatch.setattr(
        ahn_download.requests,
        "get",
        lambda url, *, timeout, verify: FakeResponse(_tiff_bytes(value=1.23), url=url),
    )

    ahn_download.download_ahn(ahn_dir=tmp_path, create_vrt=False, retries=1)

    with rasterio.open(_tile_path(tmp_path)) as source:
        assert source.dtypes[0] == "int16"
        assert source.scales == (0.01,)
        assert source.read(1)[0, 0] == 123


def test_direct_tiff_response_keeps_meter_values_when_conversion_is_disabled(
    monkeypatch,
    tmp_path,
):
    _configure_download(monkeypatch, _tiles("tile_1"))
    monkeypatch.setattr(ahn_download.settings, "m_to_cm", False)
    monkeypatch.setattr(
        ahn_download.requests,
        "get",
        lambda url, *, timeout, verify: FakeResponse(_tiff_bytes(value=1.23), url=url),
    )

    ahn_download.download_ahn(ahn_dir=tmp_path, create_vrt=False, retries=1)

    with rasterio.open(_tile_path(tmp_path)) as source:
        assert source.dtypes[0] == "float32"
        assert source.scales == (1.0,)
        assert source.read(1)[0, 0] == pytest.approx(1.23)


def test_zip_response_with_tiff_is_supported(monkeypatch, tmp_path):
    _configure_download(monkeypatch, _tiles("tile_1"))
    payload = _zip_tiff(_tiff_bytes())
    monkeypatch.setattr(
        ahn_download.requests,
        "get",
        lambda url, *, timeout, verify: FakeResponse(
            payload,
            url="https://example.com/tile.zip",
            content_type="application/zip",
        ),
    )

    ahn_download.download_ahn(ahn_dir=tmp_path, create_vrt=False, retries=1)

    assert ahn_download._is_valid_ahn_tile(_tile_path(tmp_path))


@pytest.mark.parametrize(
    "retries, error", [(True, TypeError), (1.5, TypeError), (-1, ValueError)]
)
def test_download_ahn_validates_retries(monkeypatch, tmp_path, retries, error):
    _configure_download(monkeypatch, _tiles("tile_1"))

    with pytest.raises(error, match="retries"):
        ahn_download.download_ahn(
            ahn_dir=tmp_path,
            create_vrt=False,
            retries=retries,
        )


@pytest.mark.parametrize(
    "timeout, error",
    [
        (True, TypeError),
        ("60", TypeError),
        (0, ValueError),
        (-1, ValueError),
        (float("nan"), ValueError),
    ],
)
def test_download_ahn_validates_timeout(monkeypatch, tmp_path, timeout, error):
    _configure_download(monkeypatch, _tiles("tile_1"))

    with pytest.raises(error, match="timeout"):
        ahn_download.download_ahn(ahn_dir=tmp_path, create_vrt=False, timeout=timeout)


def test_zero_retries_makes_no_http_request(monkeypatch, tmp_path):
    _configure_download(monkeypatch, _tiles("tile_1"))

    def fail_get(url: str, *, timeout: float, verify: bool):
        raise AssertionError("zero retries should not make an HTTP request")

    monkeypatch.setattr(ahn_download.requests, "get", fail_get)

    with pytest.raises(RuntimeError, match="no download attempts configured"):
        ahn_download.download_ahn(ahn_dir=tmp_path, create_vrt=False, retries=0)


def test_logging_contains_tile_url_attempt_and_retry_reason(
    monkeypatch, tmp_path, caplog
):
    _configure_download(monkeypatch, _tiles("tile_1"))
    responses = iter([b"invalid", _tiff_bytes()])
    monkeypatch.setattr(
        ahn_download.requests,
        "get",
        lambda url, *, timeout, verify: FakeResponse(next(responses), url=url),
    )
    caplog.set_level(logging.INFO, logger="waterlagen.ahn.download")

    ahn_download.download_ahn(ahn_dir=tmp_path, create_vrt=False, retries=2)

    assert "tile_1" in caplog.text
    assert "attempt 1/2" in caplog.text
    assert "https://example.com/tile_1.tif" in caplog.text
    assert "retrying" in caplog.text


def test_failed_attempts_wait_increasingly_before_retrying(
    monkeypatch, tmp_path, _no_retry_wait
):
    _configure_download(monkeypatch, _tiles("tile_1"))
    responses = iter([b"invalid", b"invalid", _tiff_bytes()])
    monkeypatch.setattr(
        ahn_download.requests,
        "get",
        lambda url, *, timeout, verify: FakeResponse(next(responses), url=url),
    )

    ahn_download.download_ahn(ahn_dir=tmp_path, create_vrt=False, retries=3)

    assert _no_retry_wait == [
        ahn_download.RETRY_DELAY_S,
        2 * ahn_download.RETRY_DELAY_S,
    ]


def test_out_of_range_tile_is_attempted_once_and_keeps_valid_file(
    tmp_path, monkeypatch, caplog, _no_retry_wait
):
    _configure_download(monkeypatch, _tiles("tile_1"))
    monkeypatch.setattr(ahn_download.settings, "m_to_cm", True)
    existing = _tile_path(tmp_path)
    existing.parent.mkdir()
    _write_valid_tiff(existing)
    before = existing.read_bytes()
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        return FakeResponse(_tiff_bytes(value=400))

    monkeypatch.setattr(ahn_download, "http_get", get)
    with pytest.raises(RuntimeError, match="tile_1.*Int16-bereik"):
        ahn_download.download_ahn(
            ahn_dir=tmp_path, missing_only=False, create_vrt=False, retries=5
        )
    assert len(calls) == 1
    assert not _no_retry_wait
    assert "after 1 attempts" in caplog.text
    assert existing.read_bytes() == before
    assert _temporary_tiles(existing) == []


@pytest.mark.parametrize("m_to_cm", [True, False])
def test_download_honors_internal_mask_and_finite_values(
    tmp_path, monkeypatch, m_to_cm
):
    _configure_download(monkeypatch, _tiles("tile_1"))
    monkeypatch.setattr(ahn_download.settings, "m_to_cm", m_to_cm)
    data = np.full((32, 32), 2.4, dtype="float32")
    data[0, :4] = [-327.67, 327.67, 400, np.inf]
    valid = np.full(data.shape, 255, dtype="uint8")
    valid[0, 2] = 0
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True), MemoryFile() as file:
        with file.open(
            driver="GTiff",
            width=32,
            height=32,
            count=1,
            dtype="float32",
            crs=28992,
            transform=from_origin(0, 32, 0.5, 0.5),
            nodata=-9999,
        ) as raster:
            raster.write(data, 1)
            raster.write_mask(valid)
        payload = file.read()
    monkeypatch.setattr(ahn_download, "http_get", lambda *a, **k: FakeResponse(payload))
    ahn_download.download_ahn(ahn_dir=tmp_path, create_vrt=False, retries=1)
    with rasterio.open(_tile_path(tmp_path)) as raster:
        stored = raster.read(1, masked=True)[0, :4]
        np.testing.assert_allclose(stored[:2] * raster.scales[0], [-327.67, 327.67])
        assert np.ma.getmaskarray(stored).tolist() == [False, False, True, True]


def test_standard_download_uses_datastore_and_mosaics_only_selected_tiles(
    tmp_path, monkeypatch
):
    from waterlagen.datastore import DataStore

    store = DataStore(
        _env_file=(), data_dir=tmp_path, ahn_data_dir=tmp_path / "archive"
    )
    generation = store.ahn_tiles(4)
    generation.mkdir(parents=True)
    _write_valid_tiff(generation / "AHN4_M_1000_1000.tif")
    _write_valid_tiff(generation / "R_01.tif")
    _configure_download(monkeypatch, _tiles("M_01"))
    monkeypatch.setattr(ahn_download, "datastore", store)
    monkeypatch.setattr(
        ahn_download,
        "http_get",
        lambda *a, **k: FakeResponse(_tiff_bytes(resolution=0.5)),
    )
    target = ahn_download.download_ahn(retries=1)
    assert target == store.ahn_vrt()
    with rasterio.open(target) as raster:
        assert {Path(path).name for path in raster.files} == {target.name, "M_01.tif"}


@pytest.mark.parametrize(
    ("version", "model", "cell_size", "layout"),
    [
        (5, "dtm", "05", "top"),
        (5, "dtm", "5", "top"),
        (5, "dsm", "05", "top"),
        (5, "dsm", "5", "top"),
        (6, "dsm", "5", "km"),
    ],
)
def test_default_download_writes_only_the_selected_product(
    tmp_path,
    monkeypatch,
    version,
    model,
    cell_size,
    layout,
):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    _configure_download(monkeypatch, _tiles("M_01"))
    monkeypatch.setattr(ahn_download, "datastore", store)
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        return FakeResponse(_tiff_bytes(resolution=0.5 if cell_size == "05" else 5.0))

    monkeypatch.setattr(ahn_download, "http_get", get)
    options = dict(
        ahn_version=version,
        model=model,
        cell_size=cell_size,
        service="ahn_nl",
        create_vrt=False,
    )
    expected = store.ahn_cache() / f"ahn{version}/{model}_{cell_size}/{layout}"
    assert ahn_download.download_ahn(**options) == expected
    assert ahn_download.download_ahn(**options) == expected
    assert calls == ["https://example.com/M_01.tif"]
    assert [path.name for path in expected.iterdir()] == ["M_01.tif"]
    indexes = list(store.ahn_cache().rglob("*.gpkg"))
    if (model, cell_size) == ("dtm", "05"):
        assert indexes == [store.ahn_cache() / f"ahn{version}_dtm_05_{layout}.gti.gpkg"]
        with rasterio.open(indexes[0]) as index:
            assert index.driver == "GTI"
    else:
        assert indexes == []
    assert {path for path in store.ahn_cache().rglob("*") if path.is_dir()} == {
        expected,
        expected.parent,
        expected.parent.parent,
    }


@pytest.mark.parametrize("m_to_cm", [False, True])
def test_standard_download_combines_local_and_legacy_sheets(
    tmp_path,
    monkeypatch,
    m_to_cm,
):
    from waterlagen.ahn import storage

    shared = tmp_path / "archive"
    shared.mkdir()
    store = DataStore(_env_file=(), data_dir=tmp_path, ahn4_data_dir=shared)
    old = shared / "M_01.tif"
    old.write_bytes(_tiff_bytes(value=2.75, resolution=0.5))
    monkeypatch.setattr(ahn_download, "datastore", store)
    monkeypatch.setattr(ahn_download.settings, "m_to_cm", m_to_cm)
    mkdir = Path.mkdir

    def readonly(path, *args, **kwargs):
        if shared in path.parents:
            raise PermissionError(path)
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", readonly)
    monkeypatch.setattr(
        storage, "writable", lambda path: path != shared and path.is_dir()
    )
    _configure_download(monkeypatch, _tiles("M_01", "M_02"))
    requests = []

    def get(url, **kwargs):
        requests.append(url)
        return FakeResponse(_tiff_bytes(value=8.5, resolution=0.5, left=16))

    monkeypatch.setattr(ahn_download, "http_get", get)
    original = old.read_bytes()
    vrt = ahn_download.download_ahn(retries=1)
    assert vrt == store.ahn_vrt(4)
    with rasterio.open(vrt) as dataset:
        assert dataset.dtypes == (("int16" if m_to_cm else "float32"),)
        assert dataset.scales == ((0.01 if m_to_cm else 1.0),)
        np.testing.assert_allclose(
            dataset.read(1)[0, (0, 32)] * dataset.scales[0], [2.75, 8.5]
        )

    output = ahn_download.download_ahn(retries=1, create_vrt=False)
    assert {path.name for path in output.glob("*.tif")} == {"M_01.tif", "M_02.tif"}
    assert (output / "M_01.tif").read_bytes() == original
    with rasterio.open(output / "M_02.tif") as supplement:
        assert supplement.dtypes == (("int16" if m_to_cm else "float32"),)
    assert requests == ["https://example.com/M_02.tif"]
    assert {path.name for path in shared.iterdir()} == {old.name}
    assert old.read_bytes() == original
