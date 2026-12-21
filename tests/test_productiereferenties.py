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
import pyarrow.parquet as pq
import pyogrio
import pytest
import rasterio
import requests
from afwateringseenheden import productie as drainage
from afwateringseenheden.brand_sources import _save_manifest
from osgeo import gdal
from osgeo_utils.samples.validate_cloud_optimized_geotiff import (
    validate as validate_cog,
)
from productiereferenties import (
    DRAINAGE_AREA,
    DRAINAGE_COVERAGE,
    DRAINAGE_TILE,
    FIXTURES,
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
from waterlagen.ahn.gti import LAYER, gti_path, verify_snapshot
from waterlagen.areas import area_from_bounds
from waterlagen.cbs import buurtgegevens_2025_path
from waterlagen.datastore import DataStore
from waterlagen.raster.vrt import create_vrt_file, validate_raster_attribute_table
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
from wswo_lagen.publication_embedding import (
    embed_publication_file,
    read_embedded_metadata,
    validate_embedded_metadata,
)
from wswo_lagen.publication_inventory import LAYER_DIRECTORIES, publication_inventory
from wswo_lagen.publication_provenance import PublicationProvenance
from wswo_lagen.quality import verify_quality_for_publication
from wswo_lagen.production_chain import validate_landuse_output_roles
from wswo_lagen.publication_provenance import validate_quality_input_links

WSWO_AREA = (111420, 515250, 111560, 515360)
WSWO_INTERIOR = (111430, 515230, 111570, 515370)


def _assert_embedded_publication(run, dataset, tmp_path, expected_files):
    examples = Path(__file__).parents[1] / "docs/reference/voorbeelden/metadata"
    layer = LAYER_DIRECTORIES[dataset]
    rights = PublicationProvenance.model_validate_json(
        (examples / layer / "PROVENANCE.json").read_bytes()
    ).rights
    # Gebruik expliciete UTF-8-tekst in formaatvelden, zonder fictieve bronbesluiten
    # voor de regionale productie aan te maken.
    rights = rights.model_copy(update={"title": rights.title + " · proef"})
    embedded_dir = tmp_path / "embedded-fixtures" / layer
    assets = publication_inventory(dataset)
    names = {asset.name for asset in assets if asset.embeds_metadata}
    assert names == expected_files
    checked = {
        run / asset.name
        for asset in assets
        if asset.embeds_metadata or asset.name.endswith((".qml", ".aux.xml", ".csv"))
    }
    checked |= {run / "run.json", run / "kwaliteit.json"}
    snapshot = {path: (sha256_file(path), path.stat().st_mtime_ns) for path in checked}

    for spec in assets:
        if not spec.embeds_metadata:
            continue
        source = run / spec.name
        output = embed_publication_file(source, embedded_dir / spec.name, rights)
        if source.suffix == ".tif":
            assert sha256_file(output) == snapshot[source][0]
        else:
            assert sha256_file(output) != snapshot[source][0]
        # De publicatiekopie van een TIFF heeft de eigen PAM-bijlage nodig.
        standalone_dir = tmp_path / "standalone" / layer / spec.name
        standalone_dir.mkdir(parents=True)
        alone = standalone_dir / spec.name
        shutil.copyfile(output, alone)
        companions = {alone}
        if alone.suffix == ".tif":
            with pytest.raises(ValueError, match="ontbreekt"):
                read_embedded_metadata(alone)
            pam = alone.with_suffix(".tif.aux.xml")
            shutil.copyfile(output.with_suffix(".tif.aux.xml"), pam)
            companions.add(pam)
        validate_embedded_metadata(alone, rights)
        record = read_embedded_metadata(alone)
        assert record.title == rights.title
        assert record.description == rights.description
        assert record.version == rights.version
        assert record.issued == rights.issued
        assert record.creator == record.publisher == rights.publisher
        assert record.credits == rights.credits
        assert {"methodiek", "software"} <= {
            role for credit in record.credits for role in credit.roles
        }
        assert record.license_uri == rights.license.uri
        assert record.citation == rights.citation
        assert record.metadata_url == rights.version_uri + "METADATA.jsonld"
        assert record.rights_url == rights.version_uri + "RIGHTS.txt"
        assert record.provenance_url == rights.version_uri + "PROVENANCE.json"
        assert {
            (item.source, item.supplier, item.version, item.reference_date)
            for item in record.sources
        } == {
            (item.source, item.supplier, item.version, item.reference_date)
            for item in rights.sources
        }
        if alone.suffix == ".tif":
            with (
                gdal.config_option("GDAL_PAM_ENABLED", "NO"),
                gdal.Open(str(source)) as raster,
            ):
                rat = raster.GetRasterBand(1).GetDefaultRAT().Clone()
            validate_raster_attribute_table(alone, rat, embedded=True)
            assert_raster(alone, source)
            assert validate_cog(str(alone), check_tiled=True, full_check=True)[0] == []
            with rasterio.open(alone) as raster:
                assert raster.tags()["WSWO_PUBLICATION"] == record.model_dump_json()
        elif alone.suffix == ".gpkg":
            assert (
                pyogrio.read_info(alone, layer=0)["dataset_metadata"][
                    "WSWO_PUBLICATION"
                ]
                == record.model_dump_json()
            )
        else:
            assert (
                pq.read_metadata(alone).metadata[b"WSWO_PUBLICATION"].decode("utf-8")
                == record.model_dump_json()
            )
        assert set(standalone_dir.iterdir()) == companions
        with pytest.raises(FileExistsError):
            embed_publication_file(source, output, rights)
        with pytest.raises(ValueError, match="wijkt af"):
            validate_embedded_metadata(
                alone, rights.model_copy(update={"version": "2026.12.1"})
            )
    sidecars = {name + ".aux.xml" for name in expected_files if name.endswith(".tif")}
    assert {path.name for path in embedded_dir.iterdir()} == expected_files | sidecars
    assert {
        path: (sha256_file(path), path.stat().st_mtime_ns) for path in checked
    } == snapshot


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


def _read_published_rat(path: Path, tmp_path: Path):
    with gdal.config_option("GDAL_PAM_ENABLED", "NO"), gdal.Open(str(path)) as dataset:
        rat = dataset.GetRasterBand(1).GetDefaultRAT().Clone()
    validate_raster_attribute_table(path, rat)
    # Read the external table independently of the embedded one.
    plain = tmp_path / f"pam-{path.name}"
    with gdal.GetDriverByName("GTiff").Create(str(plain), 1, 1, 1):
        pass
    shutil.copyfile(
        path.with_name(path.name + ".aux.xml"),
        plain.with_name(plain.name + ".aux.xml"),
    )
    validate_raster_attribute_table(plain, rat)
    assert validate_cog(str(path), check_tiled=True, full_check=True)[0] == []
    with rasterio.open(path) as raster:
        assert raster.overviews(1)
    return rat


def _assert_palette_qml(path: Path, rat):
    palette = ElementTree.parse(path.with_suffix(".qml")).findall(".//paletteEntry")
    assert len(palette) == rat.GetRowCount()
    for row, item in enumerate(palette):
        assert rat.GetValueAsInt(row, 0) == int(item.attrib["value"])
        assert rat.GetValueAsString(row, 1) == item.attrib["label"]
        assert tuple(rat.GetValueAsInt(row, col) for col in range(2, 6)) == (
            *bytes.fromhex(item.attrib["color"][1:]),
            int(item.attrib["alpha"]),
        )


def _assert_publication_legends(landuse_run: Path, dem_run: Path, tmp_path: Path):
    sources_filename = "functioneel_landgebruik_bronnen"
    sources = json.loads((landuse_run / (sources_filename + ".json")).read_bytes())
    for path in (
        landuse_run / "functioneel_landgebruik.tif",
        landuse_run / (sources_filename + ".tif"),
        dem_run / "dem_bron.tif",
    ):
        rat = _read_published_rat(path, tmp_path)
        _assert_palette_qml(path, rat)
        if path.stem == sources_filename:
            assert [rat.GetNameOfCol(col) for col in (6, 7)] == [
                "Source",
                "DonorAllowed",
            ]
            assert rat.GetValueAsString(0, 1) == "Geen bron"
            assert rat.GetValueAsString(0, 6) == ""
            assert rat.GetValueAsInt(0, 7) == 0
            assert rat.GetRowCount() == 13
            for row in range(1, rat.GetRowCount()):
                code = str(rat.GetValueAsInt(row, 0))
                assert rat.GetValueAsString(row, 6) == sources[code]["source_layer"]
                assert rat.GetValueAsInt(row, 7) == sources[code]["donor_allowed"]
        if path.stem == "dem_bron":
            assert [rat.GetValueAsInt(row, 0) for row in range(rat.GetRowCount())] == [
                0,
                4,
                5,
                6,
                20,
                30,
                40,
                50,
            ]
    heights = dem_run / "dem.tif"
    decoded = dem_run / "dem_float.tif"
    height_rat = _read_published_rat(heights, tmp_path)
    _read_published_rat(decoded, tmp_path)
    validate_raster_attribute_table(decoded, height_rat, embedded=True)
    assert (
        heights.with_suffix(".qml").read_bytes()
        == decoded.with_suffix(".qml").read_bytes()
    )
    items = ElementTree.parse(heights.with_suffix(".qml")).findall(".//item")
    stops = {
        height_rat.GetValueAsDouble(row, 1): tuple(
            height_rat.GetValueAsInt(row, col) for col in (3, 5, 7, 9)
        )
        for row in range(height_rat.GetRowCount())
    }
    for item in items:
        assert stops[float(item.attrib["value"])] == (
            *bytes.fromhex(item.attrib["color"][1:]),
            int(item.attrib["alpha"]),
        )
    with rasterio.open(heights) as stored, rasterio.open(decoded) as metres:
        assert stored.units == metres.units == ("m",)
        assert stored.crs.to_epsg() == metres.crs.to_epsg() == 7415
        assert stored.overviews(1) == metres.overviews(1)


def test_landgebruik_en_hydrodem(reference_dirs, tmp_path, monkeypatch):
    source, expected = reference_dirs
    area = area_from_bounds(WSWO_AREA)
    terrain = source / "ahn" / "dtm_05" / "M_19BZ1.tif"
    products = []
    for size in (200, 400):
        monkeypatch.setattr(landuse, "TEGELGROOTTE_M", size)
        store = _store(source, tmp_path / f"w{size}")
        if size == 400:
            store.top10nl_file = store.top10nl_path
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
    _assert_publication_legends(landuse_run, dem_run, tmp_path)
    for path in (landuse_run, wider_landuse, dem_run, wider_dem):
        quality = verify_quality_for_publication(path)
        metadata = json.loads((path / "run.json").read_bytes())
        validate_quality_input_links(quality, metadata["software_provenance"]["inputs"])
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
    validate_landuse_output_roles(dem_sources["landuse_dependency"])
    assert {
        record["details"]["upstream_output"]: record["reference"]["sha256"]
        for record in dem_sources["landuse_dependency"].values()
    } == dem_step["dependency_inputs"]["functioneel_landgebruik"]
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
    assert landuse_inputs["top10nl_gpkg"]["problem"] == "missing_download"
    assert landuse_inputs["top10nl_gpkg"]["details"]["acquisition_mode"] == "download"
    wider_metadata = json.loads((wider_landuse / "run.json").read_bytes())
    local_top10nl = wider_metadata["source_files"]["landuse_inputs"]["top10nl_gpkg"]
    assert local_top10nl["problem"] is None
    assert local_top10nl["details"]["acquisition_mode"] == "local"
    assert local_top10nl["parents"] == {}
    assert local_top10nl["reference"] == landuse_inputs["top10nl_gpkg"]["reference"]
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
    building_ids = "functioneel_landgebruik_gebouw_ids.gti.gpkg"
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

    before_quality = verify_quality_for_publication(dem_run)
    monkeypatch.setattr(landuse.settings, "elevation_style_min_m", -3.0)
    monkeypatch.setattr(landuse.settings, "elevation_style_max_m", 45.0)
    resumed = produce_dem(
        area=area,
        data_store=_store(source, tmp_path / "w200"),
        landuse_run=landuse_run,
        ahn_vrt=terrain,
        workers=1,
        building_workers=1,
        run_id="referentie",
        offline=True,
        resume=True,
    )
    after_quality = verify_quality_for_publication(dem_run)
    assert resumed == dem_run / "dem.tif"
    assert before_quality.measurement == after_quality.measurement
    assert before_quality.products != after_quality.products
    resumed_metadata = json.loads((dem_run / "run.json").read_bytes())
    assert resumed_metadata["source_files"] == dem_sources
    assert (
        resumed_metadata["software_provenance"]["dependencies"]
        == dem_step["dependencies"]
    )
    _assert_embedded_publication(
        landuse_run,
        "functioneel_landgebruik",
        tmp_path,
        {
            "functioneel_landgebruik.tif",
            "functioneel_landgebruik_bronnen.tif",
            "controle.gpkg",
        },
    )
    _assert_embedded_publication(
        dem_run,
        "dem",
        tmp_path,
        {
            "dem.tif",
            "dem_float.tif",
            "dem_bron.tif",
            "gebouwhoogten.gpkg",
            "controle.gpkg",
        },
    )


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
        validate_quality_input_links(
            verify_quality_for_publication(product.parent), software["inputs"]
        )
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
    _assert_embedded_publication(
        inwoners.parent,
        "inwoners",
        tmp_path,
        {"inwoners.gpkg", "inwoners.parquet", "controle.gpkg"},
    )
    _assert_embedded_publication(
        autos.parent,
        "autos",
        tmp_path,
        {"autos.gpkg", "autos.parquet", "controle.gpkg"},
    )


def test_cached_cbs_requires_original_conversion_evidence(tmp_path, monkeypatch):
    def reject_request(*args, **kwargs):
        pytest.fail("De offline controle mag geen HTTP-verzoek doen.")

    monkeypatch.setattr("requests.sessions.Session.request", reject_request)
    bundle = FIXTURES / "brondata.zip"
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
    publication["catalog_checked"] = None
    publication["catalog_etag"] = None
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


def test_drainage_calculates_and_resumes_with_unpublished_kilometer_sheets(
    reference_dirs, tmp_path, monkeypatch
):
    pytest.importorskip("pcraster")
    source, _ = reference_dirs
    store = _store(source, tmp_path / "out")
    area = area_from_bounds(DRAINAGE_AREA)
    north = "111000_515000"
    south = "111000_514000"
    archive = store.bgt_dir / area.value / "bgt_kunstwerkdeel.zip"
    archive.parent.mkdir(parents=True)
    shutil.copyfile(source / "bgt" / "regio-kunstwerkdeel.zip", archive)
    _save_manifest(archive, "bgt_kunstwerkdeel_archive", None)
    original = store.ahn_tiles(4) / "M_19BZ1.tif"
    tile = store.ahn_tiles(5) / f"AHN5_M_{north}.tif"
    tile.parent.mkdir(parents=True)
    with rasterio.open(original) as cropped:
        grid = rasterio.transform.from_origin(111000, 516000, 0.5, 0.5)
        with rasterio.open(
            tile,
            "w",
            **(cropped.profile | {"width": 2000, "height": 2000, "transform": grid}),
        ) as target:
            target.scales = cropped.scales
            target.write(
                np.full((2000, 2000), cropped.nodata, dtype=cropped.dtypes[0]), 1
            )
            window = rasterio.windows.from_bounds(111090, 515000, 111900, 515725, grid)
            target.write(
                cropped.read(1, window=cropped.window(111090, 515000, 111900, 515725)),
                1,
                window=window,
            )

    def only_north_ahn5(cache, product, **options):
        publication = dekking.publication(cache, product)
        locations = (
            {publication.by_location[north]: north}
            if product == dekking.Product.AHN5_KM
            else {}
        )
        return replace(
            publication,
            urls={name: publication.urls[name] for name in locations},
            locations=locations,
        )

    def no_reselection(*args, **kwargs):
        pytest.fail("Hervatten mag de vastgelegde bladen niet opnieuw selecteren.")

    monkeypatch.setattr(drainage, "DEFAULT_TILE_SIZE_M", 200)
    monkeypatch.setattr(dekking, "available_publication", only_north_ahn5)
    real_required = dekking.required

    def observed_search(geometry, product):
        needed = real_required(geometry, product)
        assert north in needed and south in needed
        return needed

    monkeypatch.setattr(dekking, "required", observed_search)
    options = dict(
        area=area,
        run_id="publicatie",
        offline=True,
        workers=1,
    )
    result = drainage.main(store, **options)
    assert not read_file(result, layer="afvoergebiedaanvoergebied").empty
    dem = result.parent / "berekening" / "tegels" / DRAINAGE_TILE / "dem_2m.tif"
    with rasterio.open(dem) as raster:
        no_sheet = raster.window(111700, 514990, 111708, 515000)
        assert raster.read(1, window=no_sheet, masked=True).mask.all()
        published = raster.window(111700, 515100, 111708, 515108)
        assert not raster.read(1, window=published, masked=True).mask.any()
    run_metadata = result.parent / "run.json"
    metadata = json.loads(run_metadata.read_text(encoding="utf-8"))
    assert metadata["parameters"]["tile_buffer_m"] == 2000
    assert metadata["parameters"]["ahn_version"] == "latest"
    provenance = metadata["source_provenance"]["ahn"]
    [publication] = provenance["publications"]
    [sheet] = publication["sheets"]
    assert (publication["generation"], sheet["location"]) == (5, north)

    monkeypatch.setattr(dekking, "available_publication", no_reselection)
    assert drainage.main(store, **options, resume=True) == result
    assert (
        json.loads(run_metadata.read_text(encoding="utf-8"))["source_provenance"]["ahn"]
        == provenance
    )
