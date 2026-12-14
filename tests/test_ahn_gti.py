"""Verify migrated and newly pinned mosaics through their raster interfaces."""

from pathlib import Path
from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from osgeo import gdal
from rasterio.transform import from_origin
from shapely import box

from afwateringseenheden._coverage import _coverage_mask
from waterlagen._production import ProductionRun, _file_identity
from waterlagen._sources import SourcePreparation
from waterlagen.ahn import productie
from waterlagen.ahn.gti import LAYER, gti_path, verify_snapshot
from waterlagen.datastore import DataStore
from waterlagen.raster.grid import RasterGrid
from waterlagen.settings import settings


def _tile(path, x, values, *, crs=7415, nodata=-32768, masked=False, height=1):
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=len(values),
        height=height,
        count=1,
        dtype="int16",
        nodata=nodata,
        crs=crs,
        tiled=True,
        blockxsize=16,
        blockysize=16,
        transform=from_origin(x, 430000, 0.5, 0.5),
    ) as output:
        output.scales = (0.01,)
        output.offsets = (1.25,)
        output.write(np.asarray([values] * height, dtype=np.int16), 1)
        if masked:
            output.write_mask(np.asarray([[255, 0]], dtype=np.uint8))
    return path.resolve()


def _build_vrt(path, sheets):
    dataset = gdal.BuildVRT(
        str(path),
        [str(tile) for tile in sheets],
        options=gdal.BuildVRTOptions(strict=True),
    )
    dataset.FlushCache()
    dataset = None


def test_migrate_opaque_overlap_with_rd_nap_and_keep_original_bytes(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "elevation_style_min_m", -2.0)
    monkeypatch.setattr(settings, "elevation_style_max_m", 50.0)
    legacy = tmp_path / "ahn.vrt"
    old = _tile(tmp_path / "AHN5_M_100000_430000.tif", 100000, [500, 500, 500, 500])
    new = _tile(tmp_path / "AHN6_2026_M_100000_430000.tif", 100000.5, [600, -32768])
    productie._mosaic(legacy, {old: 5, new: 6})
    old_version = tmp_path / "ahn_versie.vrt"
    files = [legacy, old_version, old, new]
    original = {file: file.read_bytes() for file in files}
    monkeypatch.setattr(
        productie,
        "prepare_ahn_selection",
        lambda *a, **k: pytest.fail("nieuwe bronselectie"),
    )
    store = DataStore(_env_file=(), data_dir=tmp_path)
    args = (
        store,
        box(100000, 429999.5, 100002, 430000),
        legacy,
        SourcePreparation(offline=True),
    )
    target = productie.prepare_ahn(*args, versions=(6, 5), include_version_raster=True)
    with rasterio.open(legacy) as previous, rasterio.open(target) as now:
        assert now.driver == "GTI"
        assert now.crs == previous.crs
        assert now.transform == previous.transform and now.shape == previous.shape
        assert now.scales == previous.scales == (0.01,)
        assert now.offsets == previous.offsets == (1.25,)
        assert now.units == previous.units == ("m",)
        assert now.nodata == previous.nodata == -32768
        assert now.read(1).tolist() == [[500, 600, -32768, 500]]
        np.testing.assert_array_equal(now.read(1), previous.read(1))
        np.testing.assert_array_equal(now.read_masks(1), previous.read_masks(1))
    rows = gpd.read_file(target, layer=LAYER).sort_values("priority")
    assert rows.generation.tolist() == [5, 6]
    assert list(map(Path, rows.source_path)) == [old, new]
    results = productie.export_ahn_versions(target, [old], tmp_path / "result")
    with rasterio.open(old_version) as previous, rasterio.open(results) as now:
        assert now.read(1).tolist() == [[5, 6, 0, 5]]
        np.testing.assert_array_equal(now.read(1), previous.read(1))
    assert verify_snapshot(target) == legacy
    modified = target.stat().st_mtime_ns
    snapshot = target.with_name(f"{target.name}.inputs.json")
    before_snapshot = snapshot.read_bytes()
    style = target.with_suffix(".qml")
    shader = ET.parse(style).find(".//colorrampshader")
    assert shader is not None
    assert shader.attrib["minimumValue"] == "-2.0"
    assert shader.attrib["maximumValue"] == "50.0"
    monkeypatch.setattr(settings, "elevation_style_min_m", 0.0)
    monkeypatch.setattr(settings, "elevation_style_max_m", 40.0)
    assert (
        productie.prepare_ahn(*args, versions=(6, 5), include_version_raster=True)
        == target
    )
    assert target.stat().st_mtime_ns == modified
    assert snapshot.read_bytes() == before_snapshot
    assert verify_snapshot(target) == legacy
    shader = ET.parse(style).find(".//colorrampshader")
    assert shader is not None
    assert shader.attrib["minimumValue"] == "0.0"
    assert shader.attrib["maximumValue"] == "40.0"
    assert {file: file.read_bytes() for file in files} == original
    new.unlink()
    with pytest.raises(ValueError, match="AHN-bronbestand ontbreekt"):
        verify_snapshot(target)


def test_legacy_pdok_gti_distinguishes_sheet_gap_from_nodata(tmp_path):
    legacy = tmp_path / "ahn4.vrt"
    first = _tile(tmp_path / "M_01AA1.tif", 100000, [500, -32768])
    second = _tile(tmp_path / "M_01AA2.tif", 100002, [-9999, 600], nodata=-9999)
    _build_vrt(legacy, [first, second])
    store = DataStore(_env_file=(), data_dir=tmp_path)
    target = productie.local_ahn_mosaic(store, legacy)
    with rasterio.open(legacy) as previous, rasterio.open(target) as current:
        assert current.driver == "GTI" and current.crs == previous.crs
        np.testing.assert_array_equal(current.read(1), previous.read(1))
        np.testing.assert_array_equal(current.read_masks(1), previous.read_masks(1))
        assert current.read_masks(1).tolist() == [[255, 0, 0, 0, 0, 255]]
        grid = RasterGrid.from_bounds(
            tuple(current.bounds), resolution=0.5, crs=current.crs.to_string()
        )
        assert _coverage_mask(current, grid).tolist() == [
            [True, True, False, False, True, True]
        ]


def test_required_coverage_checks_the_realized_footprint_before_pinning(
    tmp_path, monkeypatch
):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    declared = box(100000, 429999, 100004, 430000)
    tile_name = "M_01AA1"
    tiledir = store.ahn_tiles(4)
    tiledir.mkdir(parents=True, exist_ok=True)
    _tile(
        tiledir / f"{tile_name}.tif",
        100000,
        [500, -32768, 500, 500],
        height=2,
    )
    index = gpd.GeoDataFrame(index=[tile_name], geometry=[declared], crs=7415)
    monkeypatch.setattr(productie, "_pdok_tiles", lambda *args: index)
    run = ProductionRun(tmp_path, {})
    target = tmp_path / "ahn.gti.gpkg"
    preparation = SourcePreparation(offline=True)
    with pytest.raises(ValueError, match=r"AHN4 mist benodigde bladen.*latest"):
        productie.prepare_ahn(
            store, declared, target, preparation, run=run, required_coverage=declared
        )
    assert not target.exists()
    assert "ahn" not in run.metadata.get("source_provenance", {})

    land = box(100000, 429999, 100002, 430000)
    assert (
        productie.prepare_ahn(
            store, declared, target, preparation, run=run, required_coverage=land
        )
        == target
    )
    with rasterio.open(target) as terrain:
        assert terrain.read(1)[0].tolist() == [500, -32768, 500, 500]
    with pytest.raises(ValueError, match=r"AHN4 mist benodigde bladen.*latest"):
        productie.prepare_ahn(
            store, declared, target, preparation, run=run, required_coverage=declared
        )


def test_legacy_masks_and_older_generation_fallback_stop_migration(tmp_path):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    older = _tile(tmp_path / "AHN5_M_100000_430000.tif", 100000, [500, 500])
    newer = _tile(tmp_path / "AHN6_2026_M_100000_430000.tif", 100000, [600, -32768])
    legacy = tmp_path / "terrein.vrt"
    _build_vrt(legacy, [older, newer])
    before = _file_identity(legacy)
    with pytest.raises(ValueError, match="andere AHN-versie"):
        productie.prepare_ahn(
            store, box(0, 0, 1, 1), legacy, SourcePreparation(offline=True)
        )
    assert not gti_path(legacy).exists()
    assert _file_identity(legacy) == before

    custom = _tile(tmp_path / "M_01AA1.tif", 100000, [500, 600], masked=True)
    _build_vrt(legacy, [custom])
    before = _file_identity(legacy)
    with pytest.raises(ValueError, match="masker"):
        productie.prepare_ahn(
            store, box(0, 0, 1, 1), legacy, SourcePreparation(offline=True)
        )
    assert not gti_path(legacy).exists()
    assert _file_identity(legacy) == before


def test_explicit_external_terrain_keeps_its_vrt(tmp_path):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    external = _tile(tmp_path / "eigen-hoogtes.tif", 100000, [500, 500])
    vrt = tmp_path / "eigen-terrein.vrt"
    _build_vrt(vrt, [external])
    assert productie.local_ahn_mosaic(store, vrt) == vrt
    assert not store.ahn_cache().exists()


def test_legacy_migration_rejects_a_cropped_reference_and_changed_index(tmp_path):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    source = _tile(tmp_path / "M_01AA1.tif", 100000, [500, 600])
    vrt = tmp_path / "ahn4.vrt"
    _build_vrt(vrt, [source])
    original = vrt.read_bytes()
    tree = ET.parse(vrt)
    tree.find(".//SrcRect").set("xSize", "1")
    tree.write(vrt, encoding="utf-8")
    with pytest.raises(ValueError, match="bronvenster wijkt af"):
        productie.local_ahn_mosaic(store, vrt)
    vrt.write_bytes(original)
    index = productie.local_ahn_mosaic(store, vrt)
    with vrt.open("ab") as stream:
        stream.write(b"\n")
    with pytest.raises(ValueError, match="AHN-bronbestand gewijzigd.*ahn4.vrt"):
        productie.local_ahn_mosaic(store, vrt)
    vrt.write_bytes(original)
    assert productie.local_ahn_mosaic(store, vrt) == index
    with index.open("ab") as stream:
        stream.write(b"changed")
    with pytest.raises(ValueError, match="Vastgelegde AHN-bronindex.*gewijzigd"):
        verify_snapshot(index)


def test_default_drainage_mosaic_pins_the_cache_while_it_updates(tmp_path, monkeypatch):
    from waterlagen.ahn import download

    store = DataStore(_env_file=(), data_dir=tmp_path)
    folder = store.ahn_cache() / "ahn4/dtm_05/top"
    folder.mkdir(parents=True)
    first = _tile(folder / "M_01AA1.tif", 100000, [500, 600])
    second = folder / "M_01AA2.tif"
    footprints = [
        box(100000, 429999.5, 100001, 430000),
        box(100002, 429999.5, 100003, 430000),
    ]
    selected = gpd.GeoDataFrame(
        {"url": ["https://example.invalid/first", "https://example.invalid/second"]},
        geometry=footprints,
        index=[first.stem, second.stem],
        crs=28992,
    )
    selected.reset_index(names="tile_id").to_file(
        store.ahn_cache() / "ahn_dtm_05_index.gpkg", layer="tiles"
    )
    monkeypatch.setattr(download, "http_get", lambda *a, **k: pytest.fail("download"))
    offline = SourcePreparation(offline=True)
    productie.prepare_ahn_selection(store, footprints[0], offline)
    previous = productie.default_ahn_mosaic(store)
    assert productie.default_ahn_mosaic(store) == previous
    with rasterio.open(previous) as live:
        assert live.width == 2
        _tile(second, 100002, [700, 800])
        productie.prepare_ahn_selection(store, footprints[1], offline)
        current = productie.default_ahn_mosaic(store)
        assert current != previous
        assert live.width == 2
        assert live.read(1, masked=True).tolist() == [[6.25, 7.25]]
    with rasterio.open(current) as raster:
        assert raster.read(1, masked=True).tolist() == [
            [6.25, 7.25, None, None, 8.25, 9.25]
        ]

    second.unlink()
    with pytest.raises(ValueError, match="AHN-bronbestand ontbreekt of is gewijzigd"):
        productie.default_ahn_mosaic(store)


def test_source_index_retains_published_rows_during_a_failed_download_batch(
    tmp_path, monkeypatch
):
    from requests import Response

    from waterlagen.ahn import download

    store = DataStore(_env_file=(), data_dir=tmp_path)
    names = ("M_01AA1", "M_01AA2", "M_01AA3")
    geometry = [box(x, 429984, x + 16, 430000) for x in (100000, 100016, 100032)]
    catalogue = gpd.GeoDataFrame(
        {
            "tile_id": names,
            "url": [f"https://example.invalid/{name}" for name in names],
        },
        geometry=geometry,
        crs=28992,
    )
    store.ahn_cache().mkdir(parents=True)
    catalogue.to_file(store.ahn_cache() / "ahn_dtm_05_index.gpkg", layer="tiles")
    original_directory = store.ahn_tiles(4)
    original_directory.mkdir(parents=True)
    first = _tile(
        original_directory / f"{names[0]}.tif",
        100000,
        [500, 600] * 16,
        crs=28992,
        height=32,
    )
    first_bytes = first.read_bytes()
    remote = tmp_path / "remote"
    remote.mkdir()
    payloads = {
        name: _tile(
            remote / f"{name}.tif", x, [700, 800] * 16, crs=28992, height=32
        ).read_bytes()
        for name, x in zip(names[1:], (100016, 100032), strict=True)
    }
    requests = []
    available = {names[1]}

    def request(url, **options):
        sheet = url.rsplit("/", 1)[-1]
        requests.append(sheet)
        response = Response()
        response.url = url
        response.status_code = 200 if sheet in available else 503
        response._content = (
            payloads[sheet] if sheet in available else b"Service unavailable"
        )
        response.headers["Content-Type"] = "image/tiff"
        return response

    monkeypatch.setattr(download, "RETRY_DELAY_S", 0)
    monkeypatch.setattr(download, "http_get", request)
    productie.prepare_ahn_selection(store, geometry[0], SourcePreparation(offline=True))
    cache = store.ahn_cache() / "ahn4_dtm_05_top.gti.gpkg"
    previous = cache.read_bytes()
    entire_area = box(100000, 429984, 100048, 430000)
    with pytest.raises(RuntimeError, match=names[-1]):
        productie.prepare_ahn_selection(store, entire_area, SourcePreparation())
    assert cache.read_bytes() == previous
    assert first.read_bytes() == first_bytes
    assert requests.count(names[1]) == 1
    available.add(names[-1])
    requests.clear()
    productie.prepare_ahn_selection(store, entire_area, SourcePreparation())
    assert requests == [names[-1]]
    assert set(gpd.read_file(cache, layer=LAYER).name) == set(names)
    assert first.read_bytes() == first_bytes
