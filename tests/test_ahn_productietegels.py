"""Controleer de publicatiekeuze en de opslag van AHN-tegels."""

from importlib import import_module
from unittest.mock import patch

import geopandas as gpd
import numpy as np
import pytest
import rasterio
import requests
from rasterio.transform import from_origin
from shapely.geometry import box

from waterlagen._sources import SourcePreparation
from waterlagen.ahn import dekking, productie, storage
from waterlagen.datastore import DataStore


@pytest.fixture
def tile(tmp_path):
    path = tmp_path / "bron.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=32,
        height=32,
        count=1,
        dtype="float32",
        crs=28992,
        transform=from_origin(12000, 377016, 0.5, 0.5),
        nodata=-9999,
        tiled=True,
        blockxsize=16,
        blockysize=16,
    ) as ds:
        ds.write(np.ones((32, 32), dtype=np.float32), 1)
    return path


def select_tile(monkeypatch, field, url):
    area = box(12000, 377000, 12016, 377016)
    index = gpd.GeoDataFrame({field: [url]}, geometry=[area], index=["M_01"], crs=28992)
    monkeypatch.setattr(productie, "get_tiles_features", lambda **kwargs: index)
    return area


def serve_tile(monkeypatch, url, tile):
    def get(requested, **kwargs):
        assert requested == url
        response = requests.Response()
        response.status_code = 200
        response._content = tile.read_bytes()
        response.headers["Content-Type"] = "image/tiff"
        return response

    monkeypatch.setattr(import_module("waterlagen.ahn.download"), "http_get", get)


def prepare_version_paths(*args):
    return [sheet.path for sheet in productie._prepare_version(*args).sheets]


def test_custom_ahn6_folder_keeps_ahn4_download_in_ahn4_folder(
    tmp_path, monkeypatch, tile
):
    store = DataStore(_env_file=(), data_dir=tmp_path, ahn6_data_dir=tmp_path / "eigen")
    url = "https://example.invalid/M_01.tif"
    area = select_tile(monkeypatch, "url", url)
    serve_tile(monkeypatch, url, tile)
    paths = prepare_version_paths(store, area, SourcePreparation(), 4)
    assert paths == [store.ahn_tiles(4) / "M_01.tif"]
    assert paths[0].is_file()


def test_reuse_validates_existing_tile_once(tmp_path, monkeypatch, tile):
    store = DataStore(
        _env_file=(), data_dir=tmp_path, ahn_download_dir=tmp_path / "extra"
    )
    area = select_tile(monkeypatch, "url", "https://example.invalid/M_01.tif")
    cached = store.ahn_tiles(4) / "M_01.tif"
    cached.parent.mkdir(parents=True)
    tile.rename(cached)
    with patch.object(
        productie, "_is_reusable_ahn_tile", wraps=productie._is_reusable_ahn_tile
    ) as check:
        assert prepare_version_paths(store, area, SourcePreparation(), 4) == [cached]
    check.assert_called_once_with(cached)


def test_download_uses_actual_publication_url_and_year(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    planned = "AHN6_2025_M_012000_377000"
    name = "AHN6_2026_M_12000_377000"
    actual_url = f"https://example.invalid/published/{name}.TIF"
    area = select_tile(
        monkeypatch, "dtm_05", f"https://example.invalid/planning/{planned}.tif"
    )
    publication = dekking.Publication(
        dekking.time.time(),
        "",
        dekking.Product.AHN6_KM,
        {planned: f"https://example.invalid/planning/{planned}.TIF", name: actual_url},
        {planned: "12000_377000", name: "12000_377000"},
    )
    monkeypatch.setattr(dekking, "refresh", lambda *args, **kwargs: publication)
    monkeypatch.setattr(dekking, "required", lambda *args: {"12000_377000": "blad"})
    left, _, _, top = dekking.kilometer_bounds("12000_377000")
    tile = tmp_path / "kilometer.tif"
    with rasterio.open(
        tile,
        "w",
        driver="GTiff",
        width=2000,
        height=2000,
        count=1,
        dtype="int16",
        crs=28992,
        transform=from_origin(left, top, 0.5, 0.5),
        nodata=-32768,
        compress="deflate",
        tiled=True,
        blockxsize=256,
        blockysize=256,
    ) as raster:
        raster.write(np.ones((2000, 2000), dtype="int16"), 1)
    serve_tile(monkeypatch, actual_url, tile)
    paths = prepare_version_paths(store, area, SourcePreparation(), 6)
    assert paths == [store.ahn_tiles(6) / f"{name}.tif"]
    assert paths[0].is_file()


def test_unpublished_ahn6_stays_unavailable_offline(tmp_path, monkeypatch):
    store = DataStore(data_dir=tmp_path)
    name = "AHN6_2025_M_12000_377000"
    area = select_tile(monkeypatch, "dtm_05", f"https://example.invalid/{name}.tif")
    empty = dekking.Publication(
        dekking.time.time(), "", dekking.Product.AHN6_KM, {}, {}
    )
    monkeypatch.setattr(dekking, "refresh", lambda *args, **kwargs: empty)
    monkeypatch.setattr(dekking, "publication", lambda cache, product: empty)
    assert prepare_version_paths(store, area, SourcePreparation(), 6) == []
    assert prepare_version_paths(store, area, SourcePreparation(offline=True), 6) == []


def test_offline_shared_source_reuses_local_tile(tmp_path, monkeypatch, tile):
    shared = tmp_path / "shared"
    shared.mkdir()
    store = DataStore(
        data_dir=tmp_path, ahn_data_dir=shared, ahn_download_dir=tmp_path / "local"
    )
    area = select_tile(monkeypatch, "url", "https://example.invalid/M_01.tif")
    cached = store.ahn_download_dir / "AHN4/M_01.tif"
    cached.parent.mkdir(parents=True)
    tile.rename(cached)
    assert prepare_version_paths(store, area, SourcePreparation(), 4) == [cached]
    cached.unlink()
    with pytest.raises(FileNotFoundError, match="offline"):
        prepare_version_paths(store, area, SourcePreparation(offline=True), 4)


def test_readonly_inferred_ahn_source_uses_the_default_download_map(
    tmp_path, monkeypatch, tile
):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    source = store.ahn_tiles(4)
    source.mkdir(parents=True)
    monkeypatch.setattr(
        storage, "writable", lambda path: path != source and path.is_dir()
    )
    url = "https://example.invalid/M_01.tif"
    area = select_tile(monkeypatch, "url", url)
    serve_tile(monkeypatch, url, tile)

    expected = store.source_data_dir / "ahn_downloads" / "AHN4/M_01.tif"
    assert prepare_version_paths(store, area, SourcePreparation(), 4) == [expected]
    assert list(source.iterdir()) == []


def test_readonly_shared_root_uses_local_download_if_generation_folder_is_absent(
    tmp_path, monkeypatch, tile
):
    shared = tmp_path / "readonly"
    shared.mkdir()
    store = DataStore(
        data_dir=tmp_path,
        ahn_data_dir=shared,
        ahn_download_dir=tmp_path / "local",
    )
    url = "https://example.invalid/M_01.tif"
    area = select_tile(monkeypatch, "url", url)
    serve_tile(monkeypatch, url, tile)
    from pathlib import Path

    mkdir = Path.mkdir

    def readonly(path, *args, **kwargs):
        if path == shared / "AHN4":
            raise PermissionError(path)
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", readonly)
    expected = store.ahn_download_dir / "AHN4/M_01.tif"
    assert prepare_version_paths(store, area, SourcePreparation(), 4) == [expected]
    assert prepare_version_paths(store, area, SourcePreparation(offline=True), 4) == [
        expected
    ]
    store.ahn_download_dir = None
    default = store.source_data_dir / "ahn_downloads" / "AHN4/M_01.tif"
    assert prepare_version_paths(store, area, SourcePreparation(), 4) == [default]
    assert prepare_version_paths(store, area, SourcePreparation(offline=True), 4) == [
        default
    ]
