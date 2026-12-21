import json
import stat
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from shutil import copyfile, copytree

import numpy as np
import pyogrio
import pytest
import rasterio
from publication_fixtures import PublicationProductions
from publication_fixtures import (
    build_resumable_raster_productions as build_resumable_raster_productions,
)
from waterlagen._filesystem import sha256_file
from waterlagen.datastore import DataStore
from wswo_lagen import publication_quality
from wswo_lagen.dem.workflow import main as produce_dem
from wswo_lagen.functioneel_landgebruik.productie import main as produce_landuse
from wswo_lagen.production_evidence import verify_production_evidence
from wswo_lagen.publication_embedding import (
    embed_publication_file,
    validate_embedded_metadata,
)
from wswo_lagen.publication_inventory import LAYER_DIRECTORIES, publication_inventory
from wswo_lagen.publication_metadata import (
    validate_publication_metadata,
    write_publication_metadata,
)
from wswo_lagen.publication_package import assemble_publication
from wswo_lagen.publication_provenance import prepare_publication_inputs
from wswo_lagen.publication_quality import verify_raster_presentation
from wswo_lagen.publication_rights import write_rights_file
from wswo_lagen.publication_verification import verify_publication


def test_pub10_f1_kwaliteitsworker_laat_pakketten_ongewijzigd(
    publication_productions: PublicationProductions, tmp_path: Path, monkeypatch
) -> None:
    production = publication_productions
    original_probe = pyogrio.get_gdal_config_option
    observed = original_probe("GDAL_PAM_ENABLED")
    jobs = []
    worker = publication_quality._verify_quality_in_subprocess

    def observe_worker(directory, report):
        jobs.append(report.dataset)
        worker(directory, report)

    # Aparte GDAL-runtime: de bestaande rasterio/osgeo-scope bereikt pyogrio niet.
    monkeypatch.setattr(pyogrio, "get_gdal_config_option", lambda key: None)
    monkeypatch.setattr(
        publication_quality, "_verify_quality_in_subprocess", observe_worker
    )
    monkeypatch.setenv("PYTHONIOENCODING", "ascii")
    reports = tmp_path / "controles"

    def assemble(dataset):
        return assemble_publication(
            production.runs[dataset],
            production.store,
            production.config,
            tmp_path / "publicaties",
            version="2026.12.0",
            issued=date(2026, 12, 15),
            version_notes="Onafhankelijke kwaliteitscontrole met bronvermeldingen.",
            reports_root=reports,
        )

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(assemble, ("dem", "functioneel_landgebruik")))
    packages = []
    for result, expected_count in zip(results, (16, 13), strict=True):
        assert result.package is not None, result.report
        assert len(list(result.package.iterdir())) == expected_count
        packages.append(result.package)

    modes = {
        path: stat.S_IMODE(path.stat().st_mode)
        for package in packages
        for path in package.iterdir()
    }
    before = {path: sha256_file(path) for path in modes}
    try:
        for path in modes:
            path.chmod(stat.S_IREAD)
        with ThreadPoolExecutor(2) as pool:
            verified = list(
                pool.map(
                    lambda p: verify_publication(p, reports_root=reports), packages
                )
            )
        assert [result.report.verdict for result in verified] == [
            "geldig",
            "waarschuwing",
        ]
        assert {
            file: sha256_file(file)
            for package in packages
            for file in package.iterdir()
        } == before
    finally:
        for path, mode in modes.items():
            path.chmod(mode)
    assert sorted(jobs) == [
        "dem",
        "dem",
        "functioneel_landgebruik",
        "functioneel_landgebruik",
    ]
    assert original_probe("GDAL_PAM_ENABLED") == observed


def test_gti_producties_hervatten_verplaatsen_en_publiceren(
    resumable_raster_productions: PublicationProductions,
    tmp_path: Path,
) -> None:
    production = resumable_raster_productions
    landuse = production.runs["functioneel_landgebruik"]
    dem = production.runs["dem"]
    mosaics = {
        landuse: (
            "functioneel_landgebruik",
            "functioneel_landgebruik_bronnen",
            "functioneel_landgebruik_gebouw_ids",
        ),
        dem: ("dem", "dem_bron"),
    }
    raster_names = {
        "functioneel_landgebruik": (
            "functioneel_landgebruik",
            "functioneel_landgebruik_bronnen",
        ),
        "dem": ("dem", "dem_float", "dem_bron"),
    }
    layer_files = {
        "functioneel_landgebruik": "landgebruik_met_code.csv",
        "dem": "gebouwhoogten.gpkg",
    }
    stable = {
        path: (sha256_file(path), path.stat().st_mtime_ns)
        for run in mosaics
        for path in run.rglob("*")
        if path.is_file()
        and (
            path.suffix in {".tif", ".qml", ".xml"}
            or path.name.endswith(".gti.gpkg")
            or path.name == "gebouw_index.sqlite"
        )
    }
    before = {run: json.loads((run / "run.json").read_bytes()) for run in mosaics}
    presentation = {
        path: stable.pop(path)[0]
        for path in (
            landuse / "functioneel_landgebruik_bronnen.qml",
            landuse / "functioneel_landgebruik_bronnen.tif.aux.xml",
            dem / "dem_bron.qml",
            dem / "dem_bron.tif.aux.xml",
        )
    }
    for path in presentation:
        path.unlink()

    assert (
        produce_landuse(
            production.store, workers=1, run_id=landuse.name, offline=True, resume=True
        ).parent
        == landuse
    )
    assert (
        produce_dem(
            data_store=production.store,
            landuse_run=landuse,
            ahn_vrt=production.terrain,
            workers=1,
            building_workers=1,
            offline=True,
            run_id=dem.name,
            resume=True,
        ).parent
        == dem
    )
    assert {
        path: (sha256_file(path), path.stat().st_mtime_ns) for path in stable
    } == stable
    assert {path: sha256_file(path) for path in presentation} == presentation
    for run in mosaics:
        meta = json.loads((run / "run.json").read_bytes())
        assert meta["mode"] == "resume" and meta["status"] == "complete"
        assert meta["quality_control"]["status"] == "complete"
        assert meta["source_files"] == before[run]["source_files"]
        assert meta["output_hashes"] == before[run]["output_hashes"]

    packages = {}
    common = {
        "controle.gpkg",
        "README.md",
        "RIGHTS.txt",
        "METADATA.jsonld",
        "PROVENANCE.json",
        "SHA256SUMS.txt",
    }
    reports = tmp_path / "controles"
    for dataset in ("functioneel_landgebruik", "dem"):
        run = production.runs[dataset]
        attempt = assemble_publication(
            run,
            production.store,
            production.config,
            tmp_path / "pakketten",
            version="2026.12.0",
            issued=date(2026, 12, 15),
            version_notes="Offline GTI-ketenproef.",
            reports_root=reports,
        )
        package = attempt.package
        assert package is not None, attempt.report
        assert {file.name for file in package.iterdir()} == common | {
            layer_files[dataset]
        } | {
            stem + suffix
            for stem in raster_names[dataset]
            for suffix in (".tif", ".tif.aux.xml", ".qml")
        }
        packages[dataset] = package
        for stem in raster_names[dataset]:
            verify_raster_presentation(run / f"{stem}.tif")
            verify_raster_presentation(package / f"{stem}.tif")

    for run, names in mosaics.items():
        assert not list(run.glob("*.vrt"))
        rasters = {}
        for name in names:
            path = run / f"{name}.gti.gpkg"
            tiles = pyogrio.read_dataframe(path, read_geometry=False)["location"]
            assert len(tiles) and all(tile.startswith("tiles/") for tile in tiles)
            with rasterio.open(path) as source:
                rasters[name] = (source.profile, source.read(1), source.read_masks(1))
        moved = tmp_path / "verplaatst" / run.parent.parent.name
        moved.parent.mkdir(exist_ok=True)
        run.rename(moved)
        assert not run.exists()
        for name, (profile, values, mask) in rasters.items():
            with rasterio.open(moved / f"{name}.gti.gpkg") as source:
                assert source.profile == profile
                np.testing.assert_array_equal(source.read(1), values)
                np.testing.assert_array_equal(source.read_masks(1), mask)

    archive = production.store.source_archive_dir
    releases = production.store.software_reference_dir
    assert archive is not None and releases is not None
    evidence = tmp_path / "bewijs"
    copytree(archive, evidence / "archief")
    copytree(releases, evidence / "releases")
    profile = evidence / ".datastore"
    profile.write_text(
        "SOURCE_ARCHIVE_DIR=archief\nSOFTWARE_REFERENCE_DIR=releases\n",
        encoding="utf-8",
    )
    for dataset, package in packages.items():
        verdict = "geldig" if dataset == "dem" else "waarschuwing"
        public = verify_publication(package, reports_root=reports)
        internal = verify_publication(
            package, datastore_profile=profile, reports_root=reports
        )
        assert public.report.verdict == verdict, public.report
        assert internal.report.verdict == verdict, internal.report
        assert {"bronbestand", "releasebestand"} <= {
            item.code for item in internal.report.findings if item.status == "geldig"
        }


def test_offline_landelijke_publicatieproducties(
    publication_productions: PublicationProductions, tmp_path: Path
) -> None:
    production = publication_productions
    assert set(production.runs) == {
        "functioneel_landgebruik",
        "dem",
        "inwoners",
        "autos",
    }
    checked = {}
    for dataset, run in production.runs.items():
        original_run_hash = sha256_file(run / "run.json")
        inputs = prepare_publication_inputs(
            run,
            production.store,
            production.config,
            version="2026.12.0",
            issued=date(2026, 12, 15),
            version_notes="Offline proefuitgifte van de productiereferenties.",
        )
        assert inputs.rights.dataset == dataset
        assert inputs.production.scope == "nederland"
        by_package = inputs.software.software.packages
        assert by_package["wswo-lagen"].release.version == "2026.1.2"
        assert by_package["waterlagen"].release.version == "2026.1.1"
        assert inputs.rights.sources
        checked[dataset] = inputs
        probe = tmp_path / "proefmetadata" / LAYER_DIRECTORIES[dataset]
        probe.mkdir(parents=True)
        for item in publication_inventory(dataset):
            if item.role == "manifest" or item.name == "RIGHTS.txt":
                continue
            source = run / item.name
            target = probe / item.name
            if item.embeds_metadata:
                embed_publication_file(source, target, inputs.rights)
                validate_embedded_metadata(target, inputs.rights)
            elif item.name.endswith(".tif.aux.xml"):
                continue
            elif item.name == "README.md":
                target.write_text(
                    "# Proefbestand voor metadatacontrole", encoding="utf-8"
                )
            else:
                copyfile(source, target)
        write_rights_file(probe, inputs.rights)
        assert write_publication_metadata(
            probe, inputs
        ) == validate_publication_metadata(probe)
        assert sha256_file(run / "run.json") == original_run_hash

    inwoners = checked["inwoners"]
    autos = checked["autos"]
    assert (
        inwoners.software.dependencies["vbo_buurt"]
        == autos.software.dependencies["vbo_buurt"]
    )
    residents = inwoners.quality.measurement.methods
    assert residents["inwoners_obv_woonvbo"].reference == 760
    assert residents["inwoners_obv_huishoudens"].result == pytest.approx(
        526 * 760 / 480
    )
    assert autos.quality.measurement.methods["personenautos"].reference == 322
    landuse = checked["functioneel_landgebruik"]
    dem = checked["dem"]
    assert dem.software.dependencies["functioneel_landgebruik"] == landuse.software
    assert {source.source for source in dem.rights.sources if source.via_landuse} >= {
        "BGT-uitsnede",
        "OSM-beoordelingen",
        "OpenStreetMap",
    }

    root = tmp_path / "verplaatst"
    archive = production.store.source_archive_dir
    wheel_references = production.store.software_reference_dir
    assert archive is not None and wheel_references is not None
    copytree(archive, root / "archief")
    copytree(wheel_references, root / "releases")
    proof_only = DataStore(
        _env_file=(),
        data_dir=root,
        source_archive_dir=root / "archief",
        software_reference_dir=root / "releases",
    )
    for dataset, run in production.runs.items():
        evidence = verify_production_evidence(
            proof_only, json.loads((run / "run.json").read_bytes())
        )
        assert evidence["source_files"] == checked[dataset].source_files
        assert evidence["software"] == checked[dataset].software.model_dump(mode="json")
