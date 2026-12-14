import json
import shutil
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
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
    assert_dem_run_rasters,
    assert_drainage_run,
    assert_layer,
    assert_raster,
    unpack_reference,
)

from waterlagen import datastore as default_datastore
from waterlagen._geopandas import read_file
from waterlagen._production import _file_identity
from waterlagen.ahn import dekking
from waterlagen.ahn import productie as ahn_productie
from waterlagen.ahn.gti import gti_path, verify_snapshot
from waterlagen.areas import area_from_bounds
from waterlagen.datastore import DataStore
from waterlagen.raster.vrt import create_vrt_file
from wswo_lagen.autos.productie import main as produce_autos
from wswo_lagen.dem.workflow import main as produce_dem
from wswo_lagen.functioneel_landgebruik import parallel as landuse_parallel
from wswo_lagen.functioneel_landgebruik import productie as landuse
from wswo_lagen.inwoners.productie import main as produce_inwoners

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
    assert_dem_run_rasters(dem_run, expected / "dem", wider_dem, WSWO_INTERIOR)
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
    run_options = dict(area=area, workers=1, run_id="referentie", offline=True)
    monkeypatch.setattr(drainage, "DEFAULT_TILE_SIZE_M", 200)
    for buffer in (40, 60):
        monkeypatch.setattr(drainage, "_DEFAULT_TILE_BUFFER_M", buffer)
        store = _store(source, tmp_path / f"a{buffer}")
        archive = store.bgt_dir / area.value / "bgt_kunstwerkdeel.zip"
        if not archive.exists():
            archive.parent.mkdir(parents=True)
            shutil.copyfile(source / "bgt" / "regio-kunstwerkdeel.zip", archive)
            _save_manifest(archive, "bgt_kunstwerkdeel_archive", DRAINAGE_COVERAGE)
        result = drainage.main(store, **run_options, ahn_version=4)
        metadata_path = result.parent / "run.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        assert metadata["parameters"]["ahn_version"] == 4
        publications = metadata["source_provenance"]["ahn"]["publications"]
        assert [publication["generation"] for publication in publications] == [4]
        assert publications[0]["sheets"][0]["name"] == "M_19BZ1"
        if buffer == 40:
            metadata["parameters"].pop("ahn_version")
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            with pytest.raises(ValueError, match="andere instellingen"):
                drainage.main(store, **run_options, resume=True, ahn_version="latest")
            assert drainage.main(store, **run_options, resume=True) == result
            resumed = json.loads(metadata_path.read_text(encoding="utf-8"))
            assert resumed["parameters"]["ahn_version"] == 4
            assert resumed["source_provenance"]["ahn"]["publications"] == publications

            # Reopen the older layout with a VRT and no AHN provenance manifest.
            legacy = result.parent / "berekening" / "ahn" / "ahn.vrt"
            create_vrt_file(legacy, files=[store.ahn_tiles(4) / "M_19BZ1.tif"])
            legacy_bytes = legacy.read_bytes()
            index = gti_path(legacy)
            index.unlink()
            index.with_name(index.name + ".inputs.json").unlink()
            resumed["inputs"]["ahn"] = _file_identity(legacy)
            resumed["parameters"].pop("ahn_version")
            resumed["source_provenance"].pop("ahn")
            metadata_path.write_text(json.dumps(resumed), encoding="utf-8")
            assert drainage.main(store, **run_options, resume=True) == result
            assert verify_snapshot(index) == legacy
            assert legacy.read_bytes() == legacy_bytes
        products.append(result.parent)

    run, wider_run = products
    assert_drainage_run(run, expected, wider_run)


def test_standaardmaten_productie():
    assert landuse.TEGELGROOTTE_M == 5000
    assert drainage.DEFAULT_TILE_SIZE_M == 10000
    assert drainage._DEFAULT_TILE_BUFFER_M == 2000


@pytest.mark.parametrize("version", [None, 6])
def test_drainage_rejects_unpublished_sheet_only_in_two_kilometer_buffer(
    reference_dirs, tmp_path, monkeypatch, version
):
    source, _ = reference_dirs
    store = _store(source, tmp_path / "out")
    area = area_from_bounds(DRAINAGE_AREA)
    north = "111000_515000"
    south = "111000_514000"

    def only_north(cache, product, **options):
        publication = dekking.publication(cache, product)
        name = publication.by_location[north]
        return replace(
            publication,
            urls={name: publication.urls[name]},
            locations={name: north},
        )

    def unexpected(*args, **kwargs):
        pytest.fail("De download of berekening is begonnen vóór de dekkingscontrole.")

    monkeypatch.setattr(drainage, "DEFAULT_TILE_SIZE_M", 200)
    monkeypatch.setattr(
        drainage, "prepare_bgt_signal_source", lambda *_args, **_kw: source / "bgt"
    )
    monkeypatch.setattr(dekking, "available_publication", only_north)
    monkeypatch.setattr(ahn_productie, "_prepare_published_sheets", unexpected)
    monkeypatch.setattr(drainage, "calculate_afwateringseenheden_tiles", unexpected)
    with pytest.raises(ValueError, match=south) as error:
        drainage.main(
            store, area=area, run_id="ontbrekend", offline=True, ahn_version=version
        )
    assert ("--ahn-version latest" in str(error.value)) is (version == 6)
    run = store.processed_data_dir / "afwateringseenheden" / area.value / "ontbrekend"
    metadata = json.loads((run / "run.json").read_text(encoding="utf-8"))
    assert metadata["parameters"]["tile_buffer_m"] == 2000
    assert metadata["parameters"]["ahn_version"] == (version or "latest")
    assert "ahn" not in metadata.get("source_provenance", {})
    assert not (run / "afwateringseenheden.gpkg").exists()
