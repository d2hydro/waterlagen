"""Reproduce AHN-04 review findings using local terrain sheets only."""

import json
import os

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely import box
from test_ahn_tegelkeuze import write_tile

from waterlagen._production import ProductionRun
from waterlagen._sources import SourcePreparation
from waterlagen.ahn import download, productie
from waterlagen.ahn.gti import LAYER, read_snapshot, verify_snapshot
from waterlagen.ahn.productie import prepare_ahn
from waterlagen.ahn.provenance import AHNPublicationSelection, AHNSelection, AHNSheet
from waterlagen.datastore import DataStore
from waterlagen.raster.vrt import create_vrt_file
from wswo_lagen.dem import productie as dem


def _pdok_sheet(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=2,
        height=2,
        count=1,
        dtype="int16",
        nodata=-32768,
        crs=28992,
        transform=from_origin(100000, 430000, 0.5, 0.5),
    ) as target:
        target.scales = (0.01,)
        target.write(np.full((2, 2), 500, dtype=np.int16), 1)
    return path


def _pdok_catalogue(store, sheet):
    geometry = box(100000, 429999, 100001, 430000)
    cache = store.ahn_cache()
    cache.mkdir(parents=True, exist_ok=True)
    catalogue = gpd.GeoDataFrame(
        {"tile_id": [sheet.stem], "url": ["https://example.invalid/tile"]},
        geometry=[geometry],
        crs=28992,
    )
    catalogue.to_file(cache / "ahn_dtm_05_index.gpkg", layer="tiles")
    return geometry


def test_hydrodem_python_api_uses_gti_for_existing_ahn_vrt(tmp_path, monkeypatch):
    monkeypatch.setattr(DataStore, "ahn_cache", lambda self: tmp_path / "cache")
    sheet = _pdok_sheet(tmp_path / "M_01AA1.tif")
    legacy = create_vrt_file(tmp_path / "dtm_05.vrt", files=[sheet])

    class GridCheckReached(Exception):
        pass

    def check_grid(terrain, tile):
        assert terrain.driver == "GTI"
        np.testing.assert_array_equal(terrain.read(1), np.full((2, 2), 500))
        raise GridCheckReached

    monkeypatch.setattr(dem, "_validate_grid", check_grid)
    monkeypatch.setattr(
        download, "http_get", lambda *a, **k: pytest.fail("netwerkverzoek")
    )
    with pytest.raises(GridCheckReached):
        dem.bouw_dem_tiles(
            tmp_path / "uitvoer",
            ahn_vrt_path=legacy,
            landuse_tiles=[sheet],
            workers=1,
            building_workers=1,
        )


def test_prepare_ahn_rejects_sheet_changed_after_pinning(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    sheet = _pdok_sheet(store.ahn_tiles(4) / "M_01AA1.tif")
    geometry = _pdok_catalogue(store, sheet)
    monkeypatch.setattr(
        download, "http_get", lambda *a, **k: pytest.fail("netwerkverzoek")
    )
    run_path = tmp_path / "run"
    run_path.mkdir()
    run = ProductionRun(run_path, {})
    original_record_source = ProductionRun.record_source

    def record_and_replace(self, name, provenance):
        original_record_source(self, name, provenance)
        before = sheet.stat()
        with rasterio.open(sheet, "r+") as target:
            target.write(np.full((2, 2), 600, dtype=np.int16), 1)
        os.utime(sheet, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))

    monkeypatch.setattr(ProductionRun, "record_source", record_and_replace)
    with pytest.raises(ValueError, match="AHN-bronbestand.*gewijzigd"):
        index = prepare_ahn(
            store,
            geometry,
            run_path / "ahn.vrt",
            SourcePreparation(offline=True),
            run=run,
        )
        assert verify_snapshot(index) == index
        with rasterio.open(index) as terrain:
            print(f"Geaccepteerde hoogte na pinning is {terrain.read(1)[0, 0]} cm")


def test_fixed_pdok_reuses_previously_valid_masked_sheet(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    sheet = _pdok_sheet(store.ahn_tiles(4) / "M_01AA1.tif")
    mask = np.array([[255, 0], [255, 255]], dtype=np.uint8)
    with rasterio.open(sheet, "r+") as target:
        target.write_mask(mask)
    geometry = _pdok_catalogue(store, sheet)
    monkeypatch.setattr(
        download, "http_get", lambda *a, **k: pytest.fail("netwerkverzoek")
    )

    legacy = create_vrt_file(tmp_path / "pdok-referentie.vrt", files=[sheet])
    with rasterio.open(legacy) as terrain:
        np.testing.assert_array_equal(terrain.read_masks(1), mask)
        previous = terrain.read(1, masked=True).tolist()
    production = prepare_ahn(
        store, geometry, tmp_path / "ahn.vrt", SourcePreparation(offline=True)
    )
    with rasterio.open(production) as terrain:
        assert terrain.driver == "GTI"
        assert terrain.read(1, masked=True).tolist() == previous


def test_retry_rejects_aux_metadata_changed_after_pinning(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    sheet = store.ahn_tiles(4) / "M_01AA1.tif"
    sheet.parent.mkdir(parents=True)
    with rasterio.open(
        sheet,
        "w",
        driver="GTiff",
        width=2,
        height=2,
        count=1,
        dtype="int16",
        nodata=-32768,
        crs=28992,
        transform=from_origin(100000, 430000, 0.5, 0.5),
    ) as raster:
        raster.scales = (0.01,)
        raster.write(np.full((2, 2), 500, dtype=np.int16), 1)
    geometry = box(100000, 429999, 100001, 430000)
    gpd.GeoDataFrame(
        {"tile_id": [sheet.stem], "url": ["https://example.invalid/tile"]},
        geometry=[geometry],
        crs=28992,
    ).to_file(store.ahn_cache() / "ahn_dtm_05_index.gpkg", layer="tiles")
    monkeypatch.setattr(
        download, "http_get", lambda *a, **k: pytest.fail("netwerkverzoek")
    )
    run_path = tmp_path / "run"
    run_path.mkdir()
    path = run_path / "ahn.vrt"
    metadata = run_path / "run.json"
    auxiliary = sheet.with_suffix(".tif.aux.xml")
    run = ProductionRun(run_path, {})
    original_record_source = ProductionRun.record_source
    original_stat = sheet.stat()

    def record_then_change_offset(self, name, provenance):
        original_record_source(self, name, provenance)
        auxiliary.write_text(
            '<PAMDataset><PAMRasterBand band="1"><Scale>0.01</Scale>'
            "<Offset>1</Offset></PAMRasterBand></PAMDataset>",
            encoding="utf-8",
        )

    with rasterio.open(sheet) as raster:
        assert raster.scales == (0.01,)
        assert raster.offsets == (0.0,)
    with monkeypatch.context() as patch:
        patch.setattr(ProductionRun, "record_source", record_then_change_offset)
        with pytest.raises(
            ValueError, match=r"AHN-bronbestand gewijzigd: .*\.aux\.xml"
        ):
            prepare_ahn(store, geometry, path, SourcePreparation(offline=True), run=run)
    assert metadata.is_file()
    assert not list(run_path.glob("*.gti.gpkg*"))
    assert sheet.stat().st_mtime_ns == original_stat.st_mtime_ns
    with rasterio.open(sheet) as raster:
        assert raster.scales == (0.01,)
        assert raster.offsets == (1.0,)

    resumed = ProductionRun(run_path, json.loads(metadata.read_text(encoding="utf-8")))
    with pytest.raises(ValueError, match=r"AHN-bronbestand gewijzigd: .*\.aux\.xml"):
        index = prepare_ahn(
            store, geometry, path, SourcePreparation(offline=True), run=resumed
        )
        assert verify_snapshot(index) == index
        with rasterio.open(index) as terrain:
            raw = terrain.read(1)[0, 0]
            actual_m = raw * terrain.scales[0] + terrain.offsets[0]
            print(f"Hervatting accepteert {actual_m:g} m i.p.v. 5 m.")


def test_new_run_renormalizes_after_pam_offset_changes(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    first = write_tile(tmp_path / "M_01AA1.tif", 0, [250, 250], scale=0.02)
    second = write_tile(tmp_path / "M_01AA2.tif", 1, [500, 500])
    auxiliary = first.with_suffix(".tif.aux.xml")
    overview = first.with_suffix(".tif.ovr")

    def select_current_sources(*args, **kwargs):
        sheets = [
            AHNSheet.from_file(
                path, location=path.stem, name=path.stem, download_url=None
            )
            for path in (first, second)
        ]
        return AHNSelection(
            publications=[AHNPublicationSelection.from_index(4, sheets)]
        )

    monkeypatch.setattr(productie, "prepare_ahn_selection", select_current_sources)

    def prepare_run(name):
        path = tmp_path / name
        path.mkdir()
        run = ProductionRun(path, {})
        index = prepare_ahn(
            store,
            box(0, 0, 2, 1),
            path / "ahn.vrt",
            SourcePreparation(offline=True),
            include_version_raster=True,
            run=run,
        )
        assert verify_snapshot(index) == index
        with rasterio.open(index) as terrain:
            metres = terrain.read(1)[0] * terrain.scales[0] + terrain.offsets[0]
        rendered = (
            gpd.read_file(index, layer=LAYER)
            .set_index("name")
            .at[first.stem, "source_path"]
        )
        return index, type(first)(rendered), metres

    old_index, old_rendered, old_metres = prepare_run("original")
    np.testing.assert_array_equal(old_metres, [5, 5, 5, 5])
    before = first.stat()
    auxiliary.write_text(
        '<PAMDataset><PAMRasterBand band="1"><Scale>0.02</Scale>'
        "<Offset>1</Offset></PAMRasterBand></PAMDataset>",
        encoding="utf-8",
    )
    assert first.stat().st_mtime_ns == before.st_mtime_ns
    with rasterio.open(first) as raster:
        assert raster.scales == (0.02,) and raster.offsets == (1.0,)
    with pytest.raises(ValueError, match=r"AHN-bronbestand gewijzigd: .*\.aux\.xml"):
        verify_snapshot(old_index)

    _, new_rendered, new_metres = prepare_run("new")
    np.testing.assert_array_equal(new_metres, [6, 6, 5, 5])
    assert new_rendered != old_rendered
    manifest = json.loads(
        new_rendered.with_suffix(".tif.inputs.json").read_text(encoding="utf-8")
    )
    assert manifest["pam"]["path"] == str(auxiliary)
    assert manifest["overzicht"] == {"path": str(overview), "exists": False}


@pytest.mark.parametrize("snapshot_available", [True, False])
def test_legacy_run_requires_proof_for_unrecorded_sidecars(
    tmp_path, monkeypatch, snapshot_available
):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    sheet = _pdok_sheet(store.ahn_tiles(4) / "M_01AA1.tif")
    geometry = _pdok_catalogue(store, sheet)
    monkeypatch.setattr(
        download, "http_get", lambda *a, **k: pytest.fail("netwerkverzoek")
    )
    path = tmp_path / "run"
    path.mkdir()
    args = (store, geometry, path / "ahn.vrt", SourcePreparation(offline=True))
    run = ProductionRun(path, {})
    index = prepare_ahn(*args, run=run)
    metadata = json.loads((path / "run.json").read_text(encoding="utf-8"))
    old_sheet = metadata["source_provenance"]["ahn"]["publications"][0]["sheets"][0]
    assert old_sheet.pop("pam_identity")["exists"] is False
    assert old_sheet.pop("overview_identity")["exists"] is False
    resumed = ProductionRun(path, metadata)
    overview = sheet.with_suffix(".tif.ovr")

    if snapshot_available:
        assert prepare_ahn(*args, run=resumed) == index
        assert read_snapshot(index)["sources"][str(overview)]["exists"] is False
        overview.write_bytes(b"new overview")
        with pytest.raises(ValueError, match=r"AHN-bronbestand gewijzigd: .*\.ovr"):
            prepare_ahn(*args, run=resumed)
    else:
        index.unlink()
        index.with_suffix(".gpkg.inputs.json").unlink()
        overview.write_bytes(b"new overview")
        with pytest.raises(
            ValueError, match="Onvolledige AHN-bronregistratie.*nieuwe --run-id"
        ):
            prepare_ahn(*args, run=resumed)
        assert not index.exists()
