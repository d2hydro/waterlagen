"""Kies AHN-tegels op dekking en combineer verschillende hoogtecoderingen."""

import hashlib
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from waterlagen._sources import SourcePreparation
from waterlagen.ahn import dekking, productie
from waterlagen.ahn import download as ahn_download
from waterlagen.datastore import DataStore

FIELDS = {4: "url", 5: "AHN5_05M_M", 6: "dtm_05"}


def write_tile(path, left, values, *, dtype="int16", scale=0.01, nodata=-32768):
    """Write one row of 0.5 m cells starting at ``left``, top at y=1."""
    values = np.array([values] * 2, dtype=dtype)
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=values.shape[1],
        height=2,
        count=1,
        dtype=dtype,
        crs=28992,
        nodata=nodata,
        transform=from_origin(left, 1, 0.5, 0.5),
    ) as dst:
        dst.scales = (scale,)
        dst.write(values, 1)
    return path


def write_index(store, version, sheets):
    """Store an offline tile index: ``{name: (xmin, xmax)}`` with y 0..1."""
    cache = store.ahn_cache() if version == 4 else store.ahn_cache() / f"ahn{version}"
    cache.mkdir(parents=True, exist_ok=True)
    gpd.GeoDataFrame(
        {
            "tile_id": list(sheets),
            FIELDS[version]: [f"https://example.invalid/{name}.tif" for name in sheets],
        },
        geometry=[box(xmin, 0, xmax, 1) for xmin, xmax in sheets.values()],
        crs=28992,
    ).to_file(cache / "ahn_dtm_05_index.gpkg", layer="tiles")


def publish_ahn6(monkeypatch, *names):
    published = dekking.Publication(0, "", "", frozenset(names))
    monkeypatch.setattr(dekking, "publication", lambda cache: published)


def read_metres(path):
    with rasterio.open(path) as src:
        data = src.read(1, masked=True).astype("float64") * src.scales[0]
        return data.filled(np.nan)[0]


def test_latest_skips_older_generations_under_full_ahn6_coverage(tmp_path, monkeypatch):
    """Daniel's review: older tiles must not be prepared where AHN6 covers."""
    store = DataStore(_env_file=(), data_dir=tmp_path)
    name = "AHN6_2025_M_0_0"
    write_index(store, 6, {name: (0, 2)})
    write_tile(store.ahn_tiles(6) / f"{name}.tif", 0, [600, -32768, 602, 603])
    publish_ahn6(monkeypatch, name)
    # No AHN4/AHN5 index or tile exists; touching them would fail offline.
    target = productie.prepare_ahn(
        store,
        box(0, 0, 2, 1),
        tmp_path / "run" / "ahn.vrt",
        SourcePreparation(offline=True),
        versions=productie.LATEST_AHN,
        include_version_raster=True,
    )
    np.testing.assert_allclose(read_metres(target), [6.0, np.nan, 6.02, 6.03])


def test_older_generation_only_fills_area_outside_newer_tiles(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    name = "AHN6_2025_M_0_0"
    write_index(store, 6, {name: (0, 1)})
    write_index(store, 5, {"far": (100, 101)})
    write_index(store, 4, {"M_01": (0, 2)})
    write_tile(store.ahn_tiles(6) / f"{name}.tif", 0, [600, -32768])
    write_tile(store.ahn_tiles(4) / "M_01.tif", 0, [400, 401, 402, -32768])
    publish_ahn6(monkeypatch, name)

    target = productie.prepare_ahn(
        store,
        box(0, 0, 2, 1),
        tmp_path / "run" / "ahn.vrt",
        SourcePreparation(offline=True),
        versions=productie.LATEST_AHN,
        include_version_raster=True,
    )
    # The NoData cell inside the AHN6 tile is not filled with AHN4 height 4.01.
    np.testing.assert_allclose(read_metres(target), [6.0, np.nan, 4.02, np.nan])
    with rasterio.open(target.with_name("ahn_versie.vrt")) as versions:
        assert versions.nodata == 0
        np.testing.assert_array_equal(versions.read(1)[0], [6, 0, 4, 0])


def test_mixed_metre_and_centimetre_tiles_form_one_mosaic(tmp_path, monkeypatch):
    """Daniel's review: a shared Float32 tile beside a downloaded Int16 tile."""
    shared = tmp_path / "gedeeld"
    store = DataStore(_env_file=(), data_dir=tmp_path, ahn4_data_dir=shared)
    name = "AHN6_2025_M_1_0"
    write_index(store, 6, {name: (1, 2)})
    write_index(store, 5, {"far": (100, 101)})
    write_index(store, 4, {"M_01": (0, 1)})
    original = write_tile(
        shared / "M_01.tif", 0, [3.0, 3.0], dtype="float32", scale=1.0, nodata=-9999
    )
    before = hashlib.sha256(original.read_bytes()).hexdigest()
    write_tile(store.ahn_tiles(6) / f"{name}.tif", 1, [650, 650])
    publish_ahn6(monkeypatch, name)

    target = productie.prepare_ahn(
        store,
        box(0, 0, 2, 1),
        tmp_path / "run" / "ahn.vrt",
        SourcePreparation(offline=True),
        versions=productie.LATEST_AHN,
        include_version_raster=True,
    )
    np.testing.assert_allclose(read_metres(target), [3.0, 3.0, 6.5, 6.5])
    with rasterio.open(target) as mosaic:
        assert mosaic.dtypes[0] == "int16"
        assert mosaic.scales == (0.01,)
    assert hashlib.sha256(original.read_bytes()).hexdigest() == before


def test_unreachable_shared_folder_uses_local_download(tmp_path, monkeypatch):
    """Daniel's review: a disconnected share must not block local tiles."""
    store = DataStore(
        _env_file=(),
        data_dir=tmp_path,
        ahn4_data_dir=tmp_path / "losgekoppeld",
        ahn_download_dir=tmp_path / "lokaal",
    )
    write_index(store, 4, {"M_01": (0, 2)})
    local = write_tile(tmp_path / "lokaal" / "AHN4" / "M_01.tif", 0, [1, 2, 3, 4])
    monkeypatch.delenv("WATERLAGEN_INTERACTIVE_DOWNLOAD", raising=False)
    paths = productie._prepare_version(
        store, box(0, 0, 2, 1), SourcePreparation(offline=True), 4
    )
    assert paths == [local]


def test_centimetre_conversion_rounds_and_rejects_overflow():
    heights = np.array([[1.239, -0.016, -1.999, np.nan, -9999.0]], dtype="float32")
    stored, nodata = ahn_download.array_float_m_to_cm_int(heights, nodata=-9999.0)
    assert nodata == -32768
    np.testing.assert_array_equal(stored, [[124, -2, -200, -32768, -32768]])
    with pytest.raises(ValueError, match="Int16-bereik"):
        ahn_download.array_float_m_to_cm_int(
            np.array([[327.68]], dtype="float32"), nodata=None
        )


def test_damaged_tile_is_not_reused(tmp_path):
    tile = write_tile(tmp_path / "tegel.tif", 0, list(range(64)))
    assert ahn_download._is_reusable_ahn_tile(tile)
    tile.write_bytes(tile.read_bytes()[:-40])
    assert not ahn_download._is_reusable_ahn_tile(tile)


def test_vrt_of_an_empty_download_folder_reports_missing_tiles(tmp_path):
    with pytest.raises(FileNotFoundError, match="Geen AHN-tegels"):
        ahn_download.create_vrt_file(Path(tmp_path))


def test_ahn_metadata_cache_does_not_follow_the_results_folder(tmp_path):
    shared = {
        "_env_file": (),
        "data_dir": tmp_path,
        "ahn_data_dir": tmp_path / "archief",
    }
    standard = DataStore(**shared)
    elsewhere = DataStore(**shared, processed_data_dir=tmp_path / "andere uitvoer")
    assert standard.ahn_cache() == elsewhere.ahn_cache()
    assert standard.ahn_cache() == standard.source_data_dir / "ahn"
