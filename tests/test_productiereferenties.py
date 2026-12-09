import shutil
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from multiprocessing import get_context
from pathlib import Path

import pytest
import rasterio
import requests
from afwateringseenheden import productie as drainage
from afwateringseenheden.brand_sources import _save_manifest
from productiereferenties import (
    DRAINAGE_AREA,
    DRAINAGE_COVERAGE,
    assert_drainage_run,
    assert_layer,
    assert_raster,
    unpack_reference,
)

from waterlagen import datastore as default_datastore
from waterlagen._geopandas import read_file
from waterlagen.areas import area_from_bounds
from waterlagen.autos.productie import main as produce_autos
from waterlagen.datastore import DataStore
from wswo_lagen.dem.workflow import main as produce_dem
from wswo_lagen.functioneel_landgebruik import parallel as landuse_parallel
from wswo_lagen.functioneel_landgebruik import productie as landuse
from waterlagen.inwoners.productie import main as produce_inwoners

WSWO_AREA = (111420, 515250, 111560, 515360)
WSWO_INTERIOR = (111430, 515230, 111570, 515370)


@pytest.fixture
def reference_dirs(tmp_path, monkeypatch):
    def reject_request(self, method, url, **kwargs):
        pytest.fail(f"Onverwacht netwerkverzoek in offline productie: {method} {url}")

    monkeypatch.setattr(requests.sessions.Session, "request", reject_request)
    profile = tmp_path / "lege-datastore"
    profile.write_text("DATA_DIR=lege-bronnen\n", encoding="utf-8")
    monkeypatch.setenv("WATERLAGEN_DATASTORE", str(profile))
    empty_store = DataStore(_env_file=profile)
    for field in DataStore.model_fields:
        monkeypatch.setattr(default_datastore, field, getattr(empty_store, field))
    # Een eerder gestarte forkserver kan nog het oorspronkelijke profiel hebben.
    monkeypatch.setattr(
        landuse_parallel,
        "ProcessPoolExecutor",
        partial(ProcessPoolExecutor, mp_context=get_context("spawn")),
    )
    return unpack_reference(tmp_path)


def _store(source_data: Path, output: Path) -> DataStore:
    return DataStore(
        _env_file=(), source_data_dir=source_data, processed_data_dir=output
    )


def test_landgebruik_en_hydrodem(reference_dirs, tmp_path, monkeypatch):
    source, expected = reference_dirs
    area = area_from_bounds(WSWO_AREA)
    terrain = source / "ahn" / "dtm_05" / "M_19BZ1.tif"
    products = []
    for size in (200, 400):
        monkeypatch.setattr(landuse, "TEGELGROOTTE_M", size)
        store = _store(source, tmp_path / f"w{size}")
        landuse_raster = landuse.main(
            store, area=area, workers=1, run_id="referentie", offline=True
        )
        dem_raster = produce_dem(
            area=area,
            data_store=store,
            landuse_run=landuse_raster.parent,
            ahn_vrt=terrain,
            workers=1,
            building_workers=1,
            run_id="referentie",
            offline=True,
        )
        products.append((landuse_raster.parent, dem_raster.parent))

    (landuse_run, dem_run), (wider_landuse, wider_dem) = products
    for filename in (
        "functioneel_landgebruik.tif",
        "functioneel_landgebruik_bronnen.tif",
    ):
        assert_raster(landuse_run / filename, expected / "landgebruik" / filename)
        assert_raster(landuse_run / filename, wider_landuse / filename, WSWO_INTERIOR)
    building_ids = "functioneel_landgebruik_gebouw_ids.vrt"
    assert_raster(
        landuse_run / building_ids, expected / "landgebruik" / "gebouw_ids.tif"
    )
    buildings = next((landuse_run / "tiles").rglob("gebouwen.gpkg"))
    with rasterio.open(buildings.with_name("gebouw_ids.tif")) as ids:
        pair = ids.tags()["output_pair"]
    assert_layer(
        buildings,
        expected / "landgebruik" / "gebouwen.gpkg",
        "gebouwen",
        ["gebouw_id"],
        pair=pair,
    )
    liwo = "buitendijks_gebied_uit_liwo"
    assert_layer(
        source / "liwo" / f"{liwo}.gpkg",
        expected / "landgebruik" / f"{liwo}.gpkg",
        liwo,
        ["klasse"],
    )
    for filename in ("ahn_bron.tif", "dem_bron.tif", "dem.tif", "dem_float.tif"):
        assert_raster(dem_run / filename, expected / "dem" / filename)
        assert_raster(dem_run / filename, wider_dem / filename, WSWO_INTERIOR)
    heights = dem_run / "gebouwhoogten.gpkg"
    assert_layer(heights, expected / "dem" / heights.name, "gebouwen", ["gebouw_id"])


def test_inwoners_en_autos(reference_dirs, tmp_path):
    source, expected = reference_dirs
    # Gebruik voor beide CBS-producten alle VBO's in dezelfde volledige buurt.
    store = _store(source, tmp_path / "cbs")
    store.bag_file = source / "bag" / "bag-oud-rochdale.gpkg"
    area = area_from_bounds(WSWO_AREA)
    inwoners = produce_inwoners(store, area=area, run_id="referentie", offline=True)
    autos = produce_autos(store, area=area, run_id="referentie", offline=True)
    for actual, layer, key in (
        (store.bag_vbo_path, "bag_vbo", "identificatie"),
        (store.cbs_buurt_path, "cbs_buurt", "buurtcode"),
        (inwoners, "inwoners", "identificatie"),
        (autos, "autos", "identificatie"),
    ):
        assert_layer(actual, expected / "cbs" / actual.name, layer, [key])
    residents = read_file(inwoners, layer="inwoners")
    cars = read_file(autos, layer="autos")
    assert residents["inwoners_obv_woonvbo"].sum() == pytest.approx(
        760, rel=0, abs=1e-8
    )
    assert residents["inwoners_obv_huishoudens"].sum() == pytest.approx(
        526 * 760 / 480, rel=0, abs=1e-8
    )
    assert cars["personenautos"].sum() == pytest.approx(322, rel=0, abs=1e-8)


def test_afwateringseenheden(reference_dirs, tmp_path, monkeypatch):
    pytest.importorskip("pcraster")
    source, expected = reference_dirs
    area = area_from_bounds(DRAINAGE_AREA)
    products = []
    monkeypatch.setattr(drainage, "DEFAULT_TILE_SIZE_M", 200)
    for buffer in (40, 60):
        monkeypatch.setattr(drainage, "_DEFAULT_TILE_BUFFER_M", buffer)
        store = _store(source, tmp_path / f"a{buffer}")
        archive = store.bgt_dir / area.value / "bgt_kunstwerkdeel.zip"
        if not archive.exists():
            archive.parent.mkdir(parents=True)
            shutil.copyfile(source / "bgt" / "regio-kunstwerkdeel.zip", archive)
            _save_manifest(archive, "bgt_kunstwerkdeel_archive", DRAINAGE_COVERAGE)
        result = drainage.main(
            store, area=area, workers=1, run_id="referentie", offline=True
        )
        products.append(result.parent)

    run, wider_run = products
    assert_drainage_run(run, expected, wider_run)


def test_standaardmaten_productie():
    assert landuse.TEGELGROOTTE_M == 5000
    assert drainage.DEFAULT_TILE_SIZE_M == 10000
    assert drainage._DEFAULT_TILE_BUFFER_M == 2000
