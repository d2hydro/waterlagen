"""Controleer de publicatiekeuze en de opslag van AHN-tegels."""

import os
from importlib import import_module
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import pytest
import rasterio
import requests
from osgeo import gdal
from rasterio.transform import from_origin
from shapely.geometry import box

from waterlagen._cli import production_parser
from waterlagen._sources import SourcePreparation, source_options
from waterlagen.ahn import _tile_validation, dekking, productie, storage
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
    assert paths == [store.ahn_cache() / "ahn4/dtm_05/top/M_01.tif"]
    assert paths[0].is_file()
    assert sorted(path.name for path in store.ahn_cache().iterdir()) == [
        ".ahn-bronindexen.guard",
        "ahn-tegelvalidatie.sqlite3",
        "ahn4",
        "ahn4_dtm_05_top.gti.gpkg",
        "ahn4_dtm_05_top.gti.qml",
        "ahn_dtm_05_index.gpkg",
    ]
    index = store.ahn_cache() / "ahn4_dtm_05_top.gti.gpkg"
    style = ET.parse(index.with_suffix(".qml"))
    shader = style.find(".//rasterrenderer[@band='1']/rastershader/colorrampshader")
    assert shader is not None
    assert shader.attrib["colorRampType"] == "INTERPOLATED"
    assert shader.attrib["clip"] == "0"
    stops = shader.findall("item")
    assert stops[0].attrib["color"] == "#5e4fa2"
    assert stops[-1].attrib["color"] == "#9e0142"


def test_reuse_validates_existing_tile_once(tmp_path, monkeypatch, tile):
    store = DataStore(
        _env_file=(), data_dir=tmp_path, ahn_download_dir=tmp_path / "extra"
    )
    area = select_tile(monkeypatch, "url", "https://example.invalid/M_01.tif")
    cached = store.ahn_tiles(4) / "M_01.tif"
    cached.parent.mkdir(parents=True)
    tile.rename(cached)
    with patch.object(
        _tile_validation, "validate_tile", wraps=_tile_validation.validate_tile
    ) as check:
        assert prepare_version_paths(store, area, SourcePreparation(), 4) == [cached]
        assert prepare_version_paths(store, area, SourcePreparation(), 4) == [cached]
    check.assert_called_once_with(cached, None)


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
    assert paths == [store.ahn_cache() / "ahn6/dtm_05/km" / f"{name}.tif"]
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


@pytest.mark.parametrize("longer_path", [False, True])
def test_refresh_sources_creates_one_revision_of_a_valid_kilometer_tile(
    tmp_path, monkeypatch, tile, longer_path
):
    root = tmp_path / "geborgde-terreinmetingen" if longer_path else tmp_path
    store = DataStore(_env_file=(), data_dir=root)
    bounds = (12000, 377000, 12016, 377016)
    url = "https://example.invalid/M_01.tif"
    selected = gpd.GeoDataFrame(
        {"dtm_05": [url]}, geometry=[box(*bounds)], index=["M_01"], crs=28992
    )
    cached = store.ahn_tiles(6) / "M_01.tif"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(tile.read_bytes())
    with rasterio.open(tile, "r+") as data:
        data.write(np.full((32, 32), 2, dtype=np.float32), 1)

    parser = production_parser("AHN-bronproef")

    def prepare(*flags):
        opts = parser.parse_args(flags)
        return source_options(
            None,
            refresh_sources=opts.refresh_sources,
            offline=opts.offline,
            resume=opts.resume,
            overwrite=opts.overwrite,
        )

    serve_tile(monkeypatch, url, tile)
    download = import_module("waterlagen.ahn.download")
    with patch.object(download, "http_get", wraps=download.http_get) as get:
        assert productie._prepare_tiles(
            store, prepare("--offline"), 6, selected, kilometer=True
        ) == [cached]
        get.assert_not_called()
        refresh = prepare("--refresh-sources")
        [updated] = productie._prepare_tiles(
            store, refresh, 6, selected, kilometer=True
        )
        assert updated != cached and updated.name == cached.name
        assert productie._prepare_tiles(
            store, refresh, 6, selected, kilometer=True
        ) == [updated]
        assert productie._prepare_tiles(
            store, prepare("--offline"), 6, selected, kilometer=True
        ) == [updated]
        assert get.call_count == 1
        assert get.call_args.args == (url,)

    with rasterio.open(cached) as original:
        assert original.read(1)[0, 0] * original.scales[0] == 1
    with rasterio.open(updated) as refreshed:
        assert refreshed.read(1)[0, 0] * refreshed.scales[0] == 2


def test_wrong_kilometer_bounds_cannot_replace_or_reuse_a_cached_tile(
    tmp_path, monkeypatch, tile
):
    store = DataStore(
        _env_file=(), data_dir=tmp_path, ahn_download_dir=tmp_path / "local"
    )
    bounds = (12000, 377000, 12016, 377016)
    url = "https://example.invalid/M_01.tif"
    selected = gpd.GeoDataFrame(
        {"dtm_05": [url]}, geometry=[box(*bounds)], index=["M_01"], crs=28992
    )
    cached = store.ahn_tiles(6) / "M_01.tif"
    cached.parent.mkdir(parents=True)
    correct = tile.read_bytes()
    cached.write_bytes(correct)
    with rasterio.open(tile, "r+") as wrong:
        wrong.transform = from_origin(12016, 377016, 0.5, 0.5)

    serve_tile(monkeypatch, url, tile)
    download = import_module("waterlagen.ahn.download")
    monkeypatch.setattr(download, "RETRY_DELAY_S", 0)
    with pytest.raises(RuntimeError, match="onjuiste RD-kilometergrenzen"):
        productie._prepare_tiles(
            store, SourcePreparation(refresh=True), 6, selected, kilometer=True
        )
    assert cached.read_bytes() == correct
    assert list(cached.parent.iterdir()) == [cached]

    cached.write_bytes(tile.read_bytes())
    local = store.ahn_download_directory / "AHN6/M_01.tif"  # legacy local cache
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_bytes(correct)
    offline = SourcePreparation(offline=True)
    assert productie._prepare_tiles(store, offline, 6, selected, kilometer=True) == [
        local
    ]
    local.unlink()
    with pytest.raises(ValueError, match="offline.*onjuiste RD-kilometergrenzen"):
        productie._prepare_tiles(store, offline, 6, selected, kilometer=True)


@pytest.mark.parametrize(("resolution", "shift"), [(1.0, 0), (0.5, 0.5)])
def test_cached_metadata_without_expected_grid_cannot_approve_wrong_kilometer_grid(
    tmp_path, tile, resolution, shift
):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    bounds = (12000, 377000, 12016, 377016)
    selected = gpd.GeoDataFrame(
        {"dtm_05": ["https://example.invalid/M_01.tif"]},
        geometry=[box(*bounds)],
        index=["M_01"],
        crs=28992,
    )
    cached = store.ahn_tiles(6) / "M_01.tif"
    cached.parent.mkdir(parents=True)
    with rasterio.open(tile) as source:
        size = int(16 / resolution)
        profile = source.profile | {
            "width": size,
            "height": size,
            "transform": from_origin(12000 + shift, 377016, resolution, resolution),
        }
    with rasterio.open(cached, "w", **profile) as raster:
        raster.write(np.ones((size, size), dtype="float32"), 1)

    with _tile_validation.open_validation_cache(store.ahn_cache()) as validations:
        proof = validations.validate(cached)
    assert proof.grid.resolution == resolution
    if not shift:
        assert proof.grid.bounds == bounds

    with patch.object(_tile_validation, "validate_tile") as validate:
        with pytest.raises(ValueError, match="offline.*onjuiste RD-kilometergrenzen"):
            productie._prepare_tiles(
                store, SourcePreparation(offline=True), 6, selected, kilometer=True
            )
        validate.assert_not_called()


def test_readonly_inferred_ahn_source_uses_the_default_download_map(
    tmp_path, monkeypatch, tile
):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    source = store.ahn_cache() / "ahn4/dtm_05/top"
    source.mkdir(parents=True)
    monkeypatch.setattr(
        storage, "writable", lambda path: path != source and path.is_dir()
    )
    url = "https://example.invalid/M_01.tif"
    area = select_tile(monkeypatch, "url", url)
    serve_tile(monkeypatch, url, tile)

    expected = store.source_data_dir / "ahn_downloads/ahn4/dtm_05/top/M_01.tif"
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
    mkdir = Path.mkdir

    def readonly(path, *args, **kwargs):
        if path == shared / "ahn4":
            raise PermissionError(path)
        return mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", readonly)
    expected = store.ahn_download_dir / "ahn4/dtm_05/top/M_01.tif"
    assert prepare_version_paths(store, area, SourcePreparation(), 4) == [expected]
    assert prepare_version_paths(store, area, SourcePreparation(offline=True), 4) == [
        expected
    ]
    store.ahn_download_dir = None
    default = store.ahn_cache() / "ahn4/dtm_05/top/M_01.tif"
    assert prepare_version_paths(store, area, SourcePreparation(), 4) == [default]
    assert prepare_version_paths(store, area, SourcePreparation(offline=True), 4) == [
        default
    ]


def test_refresh_of_readonly_tile_is_reused_from_local_product_folder(
    tmp_path, monkeypatch, tile
):
    shared = tmp_path / "readonly"
    source = shared / "dtm_05/top"
    source.mkdir(parents=True)
    store = DataStore(_env_file=(), data_dir=tmp_path, ahn4_data_dir=shared)
    original = source / "M_01.tif"
    original.write_bytes(tile.read_bytes())
    before = original.read_bytes()
    with rasterio.open(tile, "r+") as data:
        data.write(np.full((32, 32), 2, dtype=np.float32), 1)
    monkeypatch.setattr(
        storage, "writable", lambda path: shared not in path.parents and path.is_dir()
    )
    url = "https://example.invalid/M_01.tif"
    area = select_tile(monkeypatch, "url", url)
    serve_tile(monkeypatch, url, tile)
    download = import_module("waterlagen.ahn.download")
    with patch.object(download, "http_get", wraps=download.http_get) as get:
        refresh = SourcePreparation(refresh=True)
        [updated] = prepare_version_paths(store, area, refresh, 4)
        assert updated.name == original.name
        assert updated.is_relative_to(store.ahn_cache() / "ahn4/dtm_05/top")
        assert prepare_version_paths(store, area, refresh, 4) == [updated]
        assert prepare_version_paths(
            store, area, SourcePreparation(offline=True), 4
        ) == [updated]
        get.assert_called_once()
    assert original.read_bytes() == before
    with rasterio.open(updated) as raster:
        assert raster.read(1)[0, 0] * raster.scales[0] == 2


def test_new_production_reuses_validated_source_without_opening_it(
    tmp_path, monkeypatch, tile
):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    area = select_tile(monkeypatch, "url", "https://example.invalid/M_01.tif")
    cached = store.ahn_tiles(4) / "M_01.tif"
    cached.parent.mkdir(parents=True)
    tile.rename(cached)
    first = productie.prepare_ahn(
        store, area, tmp_path / "eerste" / "ahn.vrt", SourcePreparation()
    )
    real_open = rasterio.open
    path_open = Path.open

    def open_file(path, *args, **kwargs):
        assert path != cached, "AHN-brontegel opnieuw als bestand gelezen"
        return path_open(path, *args, **kwargs)

    def open_raster(path, *args, **kwargs):
        assert Path(path) != cached, "AHN-brontegel opnieuw geopend"
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(rasterio, "open", open_raster)
    monkeypatch.setattr(Path, "open", open_file)
    second = productie.prepare_ahn(
        store,
        area,
        tmp_path / "tweede" / "ahn.vrt",
        SourcePreparation(offline=True),
    )
    assert second != first
    with rasterio.open(first) as previous, rasterio.open(second) as current:
        assert previous.profile == current.profile
        np.testing.assert_array_equal(previous.read(1), current.read(1))


@pytest.mark.parametrize("change", ["size", "mtime", "encoding", "validation_rules"])
def test_changed_tile_identity_or_validation_rule_requires_full_validation(
    tmp_path, monkeypatch, tile, change
):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    area = select_tile(monkeypatch, "url", "https://example.invalid/M_01.tif")
    cached = store.ahn_tiles(4) / "M_01.tif"
    cached.parent.mkdir(parents=True)
    tile.rename(cached)
    assert prepare_version_paths(store, area, SourcePreparation(), 4) == [cached]
    original_stat = cached.stat()

    if change == "size":
        with cached.open("ab") as stream:
            stream.write(b"padding")
        os.utime(cached, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    elif change == "mtime":
        os.utime(
            cached, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns + 10**9)
        )
    elif change == "encoding":
        with rasterio.open(cached, "r+") as raster:
            raster.scales = (2.0,)
    elif change == "validation_rules":
        monkeypatch.setattr(
            _tile_validation,
            "VALIDATION_VERSION",
            _tile_validation.VALIDATION_VERSION + 1,
        )

    with patch.object(
        _tile_validation, "validate_tile", wraps=_tile_validation.validate_tile
    ) as check:
        target = productie.prepare_ahn(
            store, area, tmp_path / "ahn.vrt", SourcePreparation(offline=True)
        )
        assert prepare_version_paths(
            store, area, SourcePreparation(offline=True), 4
        ) == [cached]
    check.assert_called_once_with(cached, None)
    if change == "encoding":
        with rasterio.open(target) as raster:
            assert raster.scales == (2.0,)


@pytest.mark.parametrize("suffix", [".msk", ".aux.xml", ".ovr"])
def test_sidecar_add_change_and_remove_invalidate_proof(
    tmp_path, monkeypatch, tile, suffix
):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    area = select_tile(monkeypatch, "url", "https://example.invalid/M_01.tif")
    cached = store.ahn_tiles(4) / "M_01.tif"
    cached.parent.mkdir(parents=True)
    tile.rename(cached)

    def prepare():
        return prepare_version_paths(store, area, SourcePreparation(offline=True), 4)

    # The PDOK tile selection itself must exist before an offline run.
    assert prepare_version_paths(store, area, SourcePreparation(), 4) == [cached]
    with patch.object(
        _tile_validation, "validate_tile", wraps=_tile_validation.validate_tile
    ) as check:
        assert prepare() == [cached]
        check.assert_not_called()
        stat = cached.stat()
        sidecar = Path(str(cached) + suffix)
        if suffix == ".msk":
            with (
                rasterio.Env(GDAL_TIFF_INTERNAL_MASK=False),
                rasterio.open(cached, "r+") as raster,
            ):
                mask = np.full(raster.shape, 255, dtype="uint8")
                mask[0, 0] = 0
                raster.write_mask(mask)
        elif suffix == ".aux.xml":
            sidecar.write_text(
                '<PAMDataset><PAMRasterBand band="1"><Scale>2</Scale>'
                "</PAMRasterBand></PAMDataset>",
                encoding="utf-8",
            )
        else:
            with gdal.Open(str(cached), gdal.GA_ReadOnly) as raster:
                raster.BuildOverviews("NEAREST", [2])
        os.utime(cached, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        assert sidecar.is_file()
        assert prepare() == [cached]
        assert check.call_count == 1

        sidecar_stat = sidecar.stat()
        os.utime(
            sidecar, ns=(sidecar_stat.st_atime_ns, sidecar_stat.st_mtime_ns + 10**9)
        )
        assert prepare() == [cached]
        assert check.call_count == 2

        sidecar.unlink()
        assert prepare() == [cached]
        assert prepare() == [cached]
        assert check.call_count == 3


def test_corrupt_middle_block_is_never_approved(tmp_path, monkeypatch, tile):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    area = select_tile(monkeypatch, "url", "https://example.invalid/M_01.tif")
    cached = store.ahn_tiles(4) / "M_01.tif"
    cached.parent.mkdir(parents=True)
    with rasterio.open(tile) as source:
        profile = source.profile | {"compress": "deflate"}
        values = source.read(1)
    with rasterio.open(cached, "w", **profile) as raster:
        raster.write(values, 1)
    assert prepare_version_paths(store, area, SourcePreparation(), 4) == [cached]

    with gdal.Open(str(cached)) as raster:
        middle = int(
            raster.GetRasterBand(1).GetMetadataItem("BLOCK_OFFSET_1_0", "TIFF")
        )
    with cached.open("r+b") as stream:
        stream.seek(middle)
        stream.write(b"broken")
    stat = cached.stat()
    os.utime(cached, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10**9))

    # The former first/last probe misses the damaged middle block.
    download = import_module("waterlagen.ahn.download")
    assert download._is_reusable_ahn_tile(cached)
    for _ in range(2):
        with pytest.raises(FileNotFoundError, match="offline"):
            prepare_version_paths(store, area, SourcePreparation(offline=True), 4)
    cached.unlink()
    with pytest.raises(FileNotFoundError, match="offline"):
        prepare_version_paths(store, area, SourcePreparation(offline=True), 4)
