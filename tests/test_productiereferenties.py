import json
import shutil
import zipfile
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from functools import partial
from multiprocessing import get_context
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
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
from waterlagen._downloads import FileDownload
from waterlagen._geopandas import read_file
from waterlagen._production import _file_identity
from waterlagen._sources import prepare_cached
from waterlagen.administratieve_gebieden.download import (
    CBS_WIJK_BUURTKAART_2025_MEMBER,
    CBS_WIJK_BUURTKAART_2025_URL,
    wijk_buurtkaart_2025_path,
)
from waterlagen.ahn import dekking
from waterlagen.ahn import productie as ahn_productie
from waterlagen.ahn.gti import LAYER, gti_path, verify_snapshot
from waterlagen.areas import area_from_bounds
from waterlagen.cbs import buurtgegevens_2025_path
from waterlagen.datastore import DataStore
from waterlagen.raster.vrt import create_vrt_file
from waterlagen.source_provenance import (
    SourceFile,
    prepare_public_source_files,
    resolve_source_file,
    sha256_file,
)
from wswo_lagen.autos.productie import main as produce_autos
from wswo_lagen.dem.workflow import main as produce_dem
from wswo_lagen.functioneel_landgebruik import parallel as landuse_parallel
from wswo_lagen.functioneel_landgebruik import productie as landuse
from wswo_lagen.inwoners.productie import main as produce_inwoners
from wswo_lagen.quality import verify_quality_for_publication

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
    for path in (landuse_run, wider_landuse, dem_run, wider_dem):
        quality = verify_quality_for_publication(path)
        main_raster = path / (
            "dem.tif" if quality.dataset == "dem" else "functioneel_landgebruik.tif"
        )
        with rasterio.open(main_raster) as raster:
            assert quality.measurement.total.cells == raster.width * raster.height
        if quality.dataset == "dem":
            assert quality.measurement.same_dem_coverage is True
            assert quality.measurement.open_water is not None
            assert quality.measurement.other_land is not None
    landuse_metadata = json.loads(
        (landuse_run / "run.json").read_text(encoding="utf-8")
    )
    landuse_sources = landuse_metadata["source_files"]
    dem_metadata = json.loads((dem_run / "run.json").read_text(encoding="utf-8"))
    dem_sources = dem_metadata["source_files"]
    landuse_step = landuse_metadata["software_provenance"]
    dem_step = dem_metadata["software_provenance"]
    assert dem_step["dependencies"]["functioneel_landgebruik"] == landuse_step
    assert landuse_step["dependencies"]["bgt_gpkg"] is None
    assert (
        landuse_step["dependencies"]["bag_zoekindex"]["inputs"]["bag"]
        == landuse_sources["landuse_inputs"]["bag_gpkg"]["reference"]["sha256"]
    )
    assert landuse_sources["landuse_selection"]["classification"]["reference"][
        "sha256"
    ] == sha256_file(landuse_run / "landgebruik_met_code.csv")
    assert (
        dem_sources["landuse_upstream"]["landuse_inputs/bag_gpkg"]
        == landuse_sources["landuse_inputs"]["bag_gpkg"]
    )
    landuse_inputs = landuse_sources["landuse_inputs"]
    for role in (
        "bag_gpkg",
        "bgt_gpkg",
        "brp_gpkg",
        "drinking_water_gpkg",
        "gemalen_gpkg",
        "rwzi_gpkg",
    ):
        assert landuse_inputs[role]["problem"] == "unknown_conversion"
    assert landuse_inputs["top10nl_gpkg"]["problem"] is None
    assert (
        landuse_inputs["buitendijks_gpkg"]["parents"]["conversion"]["operation"]
        == "conversion"
    )
    assert dem_sources["ahn_mosaic"]["mosaic"]["reference"]["sha256"] == sha256_file(
        terrain
    )
    assert dem_sources["ahn_mosaic"]["mosaic"]["problem"] is None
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


def test_inwoners_en_autos(reference_dirs, tmp_path, monkeypatch):
    source, expected = reference_dirs
    # Gebruik voor beide CBS-producten alle VBO's in dezelfde volledige buurt.
    store = _store(source, tmp_path / "cbs")
    store.bag_file = source / "bag" / "bag-oud-rochdale.gpkg"
    area = area_from_bounds(WSWO_AREA)
    stats = buurtgegevens_2025_path(store.cbs_dir)
    statline = json.loads(stats.read_bytes())
    statline["metadata"] = {"report_year": 2025, "table_identifier": "86165NED"}
    stats.write_text(json.dumps(statline), encoding="utf-8")
    wijkkaart = wijk_buurtkaart_2025_path(store.administratieve_gebieden_dir)
    zip_path = tmp_path / "cbs.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.write(wijkkaart, CBS_WIJK_BUURTKAART_2025_MEMBER)
    zip_hash = sha256_file(zip_path)
    original_hash = sha256_file(wijkkaart)
    wijkkaart.unlink()
    store.source_metadata_file = tmp_path / "source_metadata.json"
    store.source_metadata_file.write_text(
        json.dumps(
            {
                "source:Wijk- en Buurtkaart": {
                    "license": "Fixturelicentie",
                    "rights": "Interne archivering toegestaan",
                    "archive_allowed": True,
                },
            }
        ),
        encoding="utf-8",
    )
    store.source_archive_dir = tmp_path / "arc"
    calls = []

    def download(*, url, target_path, **_):
        assert url == CBS_WIJK_BUURTKAART_2025_URL
        temporary = target_path.with_suffix(".zip.tmp")
        shutil.copyfile(zip_path, temporary)
        calls.append(url)
        return FileDownload(url, temporary, temporary.stat().st_size, True)

    monkeypatch.setattr("waterlagen._downloads.stream_download_to_temp", download)
    inwoners = produce_inwoners(store, area=area, run_id="referentie")
    autos = produce_autos(store, area=area, run_id="referentie", offline=True)
    assert calls == [CBS_WIJK_BUURTKAART_2025_URL]
    inwoners_quality = verify_quality_for_publication(inwoners.parent).measurement
    autos_quality = verify_quality_for_publication(autos.parent).measurement
    assert inwoners_quality.methods["inwoners_obv_woonvbo"].reference == 760
    assert inwoners_quality.methods["inwoners_obv_huishoudens"].result == pytest.approx(
        526 * 760 / 480
    )
    assert autos_quality.methods["personenautos"].reference == 322
    relevant = []
    for product in (inwoners, autos):
        metadata = json.loads((product.parent / "run.json").read_text(encoding="utf-8"))
        records = metadata["source_files"]
        software = metadata["software_provenance"]
        assert software["dependencies"]["vbo_buurt"]["outputs"][
            "bag_vbo.gpkg"
        ] == sha256_file(store.bag_vbo_path)
        assert set(software["software"]["packages"]) == {"waterlagen", "wswo-lagen"}
        record = SourceFile.model_validate(records["cbs_inputs"]["buurtkaart"])
        relevant.append(record)
        assert record.reference.sha256 == original_hash
        conversion = record.parents["acquisition"]
        assert conversion.operation == "conversion"
        download_proof = conversion.parents["input_1"]
        assert download_proof.operation == "download"
        assert download_proof.origin.download_url == CBS_WIJK_BUURTKAART_2025_URL
        assert download_proof.origin.downloaded_at is not None
        assert download_proof.reference.sha256 == zip_hash
        assert (
            resolve_source_file(store, download_proof.reference).read_bytes()
            == zip_path.read_bytes()
        )
        assert (
            records["vbo_buurt"]["bag_vbo"]["parents"]["buurtkaart"]
            == records["cbs_inputs"]["buurtkaart"]
        )
    assert relevant[0] == relevant[1]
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


def test_cached_cbs_requires_original_conversion_evidence(tmp_path, monkeypatch):
    def reject_request(*args, **kwargs):
        pytest.fail("De offline controle mag geen HTTP-verzoek doen.")

    monkeypatch.setattr("requests.sessions.Session.request", reject_request)
    bundle = Path("tests/fixtures/productiereferenties/brondata.zip")
    source_dir = tmp_path / "s"
    with zipfile.ZipFile(bundle) as archive:
        archive.extractall(source_dir)

    register = tmp_path / "register.json"
    store = DataStore(
        _env_file=(),
        source_data_dir=source_dir,
        processed_data_dir=tmp_path / "out",
        source_archive_dir=tmp_path / "arc",
        source_metadata_file=register,
        bag_file=source_dir / "bag" / "bag-oud-rochdale.gpkg",
    )
    inputs = {
        "bag": store.bag_file,
        "buurtkaart": wijk_buurtkaart_2025_path(store.administratieve_gebieden_dir),
        "cbs": buurtgegevens_2025_path(store.cbs_dir),
    }
    for path in inputs.values():
        assert path.is_file()
        assert not path.with_name(path.name + ".source.json").exists()
    register.write_text(
        json.dumps(
            {
                sha256_file(path): {
                    "source": name,
                    "supplier": "Fixtureleverancier",
                    "version": "2025",
                    "original_filename": path.name,
                    "license": "Fixturelicentie",
                    "rights": "Interne archivering toegestaan",
                    "archive_allowed": True,
                }
                for name, path in inputs.items()
            }
        ),
        encoding="utf-8",
    )
    result = produce_inwoners(
        store,
        area=area_from_bounds((111420, 515250, 111560, 515360)),
        run_id="r",
        offline=True,
    )
    metadata = json.loads((result.parent / "run.json").read_text(encoding="utf-8"))
    groups = {
        group: {
            name: SourceFile.model_validate(record) for name, record in records.items()
        }
        for group, records in metadata["source_files"].items()
    }
    for name in ("buurtkaart", "cbs"):
        entry = groups["cbs_inputs"][name]
        print(f"{name}: {entry.operation=} {entry.problem=} {list(entry.parents)=}")
    with pytest.raises(ValueError, match="bewijs van eerdere verwerking"):
        prepare_public_source_files(store, groups)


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


def test_afwateringseenheden_resumes_legacy_pdok_with_source_provenance(
    reference_dirs, tmp_path, monkeypatch
):
    pytest.importorskip("pcraster")
    source, expected = reference_dirs
    area = area_from_bounds(DRAINAGE_AREA)
    store = _store(source, tmp_path / "out")
    archive = store.bgt_dir / area.value / "bgt_kunstwerkdeel.zip"
    archive.parent.mkdir(parents=True)
    shutil.copyfile(source / "bgt" / "regio-kunstwerkdeel.zip", archive)
    _save_manifest(archive, "bgt_kunstwerkdeel_archive", DRAINAGE_COVERAGE)
    monkeypatch.setattr(drainage, "DEFAULT_TILE_SIZE_M", 200)
    monkeypatch.setattr(drainage, "_DEFAULT_TILE_BUFFER_M", 40)
    options = dict(area=area, workers=1, run_id="legacy", offline=True)
    result = drainage.main(store, **options, ahn_version=4)

    run = result.parent
    metadata_file = run / "run.json"
    payload = json.loads(metadata_file.read_text(encoding="utf-8"))
    provenance = payload["source_provenance"]["ahn"]
    [publication] = provenance["publications"]
    [sheet] = publication["sheets"]
    assert (publication["generation"], sheet["name"]) == (4, "M_19BZ1")
    source_raster = store.ahn_tiles(4) / "M_19BZ1.tif"
    assert sheet["file_identity"] == _file_identity(source_raster)
    assert sheet["mask_identity"] == _file_identity(
        source_raster.with_suffix(".tif.msk")
    )
    del sheet["pam_identity"], sheet["overview_identity"]

    # Recreate the historical VRT/cache and retain the original source selection.
    vrt = run / "berekening" / "ahn" / "ahn.vrt"
    prepare_cached(
        vrt,
        {source_raster.name: source_raster},
        lambda: create_vrt_file(vrt, files=[source_raster]),
    )
    vrt_bytes = vrt.read_bytes()
    [source_definition] = ElementTree.fromstring(vrt_bytes).iter("SourceFilename")
    assert source_definition.text is not None
    vrt_source = Path(source_definition.text)
    if source_definition.get("relativeToVRT") == "1":
        vrt_source = vrt.parent / vrt_source
    assert vrt_source.resolve() == source_raster.resolve()
    index = gti_path(vrt)
    index.unlink()
    index.with_name(index.name + ".inputs.json").unlink()
    payload["inputs"]["ahn"] = _file_identity(vrt)
    assert payload["inputs"]["ahn"]["sources"] == [sheet["file_identity"]]
    del payload["parameters"]["ahn_version"]
    metadata_file.write_text(json.dumps(payload), encoding="utf-8")

    assert drainage.main(store, **options, resume=True) == result
    assert verify_snapshot(index) == vrt
    assert vrt_bytes == vrt.read_bytes()
    assert _file_identity(source_raster) == sheet["file_identity"]
    assert (
        _file_identity(source_raster.with_suffix(".tif.msk")) == sheet["mask_identity"]
    )
    with rasterio.open(index) as terrain, rasterio.open(vrt) as legacy:
        assert terrain.driver == "GTI"
        assert terrain.shape == legacy.shape and terrain.transform == legacy.transform
        assert terrain.crs == legacy.crs and terrain.dtypes == legacy.dtypes
        assert terrain.scales == legacy.scales and terrain.offsets == legacy.offsets
        assert terrain.nodata == legacy.nodata
        np.testing.assert_array_equal(terrain.read(1), legacy.read(1))
        np.testing.assert_array_equal(terrain.read_masks(1), legacy.read_masks(1))
    sheets = read_file(index, layer=LAYER)
    assert list(sheets.source_path) == [str(source_raster)]
    assert list(sheets.generation) == [4]
    assert (
        json.loads(metadata_file.read_text(encoding="utf-8"))["source_provenance"][
            "ahn"
        ]
        == provenance
    )
    index_identity = _file_identity(index)
    assert drainage.main(store, **options, resume=True) == result
    assert _file_identity(index) == index_identity
    assert_drainage_run(run, expected)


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
