import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from publication_fixtures import (
    _produce_reference,
    assemble_test_publication,
    publication_contents,
)
from rasterio.warp import transform_bounds
from shapely import from_wkt
from waterlagen._download_conversion import CBS_STATLINE_CONVERSION
from waterlagen.datastore import DataStore
from waterlagen.source_provenance import FileReference, SourceFile, SourceOrigin
from wswo_lagen.publication_inventory import LAYER_DIRECTORIES, publication_inventory
from wswo_lagen.publication_trial import publish_trial_runs
from wswo_lagen.publication_trial_profile import PublicationTrial, cache_trial_wheels
from wswo_lagen.publication_trial_sources import check_trial_sources
from wswo_lagen.publication_verification import verify_publication


@pytest.fixture
def trial():
    return PublicationTrial(
        tag="wswo-lagen-v2026.1.2rc1",
        profile_sha256="a" * 64,
        lock_sha256="b" * 64,
        versions={"waterlagen": "2026.1.1", "wswo-lagen": "2026.1.2rc1"},
    )


def test_vier_regionale_proefpublicaties_en_herhaling(tmp_path, monkeypatch, trial):
    production = _produce_reference(
        tmp_path, monkeypatch, include_cbs=True, trial=trial
    )
    originals = {
        dataset: publication_contents(run) for dataset, run in production.runs.items()
    }
    store = production.store
    root = store.processed_data_dir / "proefpublicaties" / trial.tag
    output = store.processed_data_dir / "uitgifte"
    latest = output / "latest"
    output.mkdir()
    latest.write_bytes(b"bestaande reguliere uitgifte")
    regular_build = assemble_test_publication(
        production, "autos", tmp_path, output=output
    )
    assert regular_build.report.verdict == "geblokkeerd"
    assert any(
        "landelijke productie" in finding.message
        for finding in regular_build.report.findings
    )
    assert publish_trial_runs(store, trial, production.runs) == 0

    packages = {}
    for dataset, run in production.runs.items():
        layer = LAYER_DIRECTORIES[dataset]
        package = root / layer / trial.dataset_version
        packages[dataset] = publication_contents(package)
        assert {file.name for file in package.iterdir()} == {
            entry.name for entry in publication_inventory(dataset)
        }
        proof = json.loads((package / "PROVENANCE.json").read_bytes())
        assert proof["production"]["trial"] == trial.model_dump(mode="json")
        assert proof["production"]["scope"] != "nederland"
        assert (
            proof["software"]["software"]["packages"]["wswo-lagen"]["release"][
                "version"
            ]
            == trial.versions["wswo-lagen"]
        )
        assert "Proefpublicatie" in (package / "README.md").read_text("utf-8")
        assert "Proefdatum" in (package / "RIGHTS.txt").read_text("utf-8")
        assert publication_contents(run) == originals[dataset]

        metadata = json.loads((package / "METADATA.jsonld").read_bytes())
        bounds = from_wkt(metadata["dct:spatial"]["dcat:bbox"]["@value"]).bounds
        if dataset in {"functioneel_landgebruik", "dem"}:
            import rasterio

            with rasterio.open(package / f"{dataset}.tif") as raster:
                expected = transform_bounds(raster.crs, "OGC:CRS84", *raster.bounds)
        else:
            import pyogrio

            info = pyogrio.read_info(
                package / f"{dataset}.gpkg", force_total_bounds=True
            )
            expected = transform_bounds(info["crs"], "OGC:CRS84", *info["total_bounds"])
        assert bounds == pytest.approx(expected)
        assert metadata["dct:accessRights"]["@id"].endswith("/NON_PUBLIC")

        attempts = list((root / "controles" / layer).glob("*/publicatiecontrole.json"))
        assert len(attempts) == 2
        reports = [json.loads(path.read_bytes()) for path in attempts]
        assert all(path.with_suffix(".html").is_file() for path in attempts)
        assert all(
            report["checks_complete"] and not report["published"] for report in reports
        )
        verification = next(
            report for report in reports if report["operation"] == "verificeren"
        )
        assert {"checksums", "kwaliteit", "bronbestand", "releasebestand"} <= {
            finding["code"]
            for finding in verification["findings"]
            if finding["status"] == "geldig"
        }

        regular = verify_publication(
            package, reports_root=tmp_path / "reguliere-controle"
        )
        assert regular.report.verdict == "geblokkeerd"
        assert any(
            "proefpakket" in finding.message for finding in regular.report.findings
        )

    assert publish_trial_runs(store, trial, production.runs) == 0
    for dataset, content in packages.items():
        package = root / LAYER_DIRECTORIES[dataset] / trial.dataset_version
        assert publication_contents(package) == content
        assert publication_contents(production.runs[dataset]) == originals[dataset]
    assert latest.read_bytes() == b"bestaande reguliere uitgifte"

    autos = root / "autos" / trial.dataset_version
    (autos / "SHA256SUMS.txt").write_text("afwijkend", encoding="utf-8")
    assert publish_trial_runs(store, trial, production.runs) == 1
    assert (autos / "SHA256SUMS.txt").read_text("utf-8") == "afwijkend"
    assert latest.read_bytes() == b"bestaande reguliere uitgifte"


def test_tijdelijk_origineel_heeft_een_aparte_controlebevinding(tmp_path):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    store.source_data_dir.mkdir()
    received = store.source_data_dir / "ontvangen.json"
    received.write_bytes(b"afgeleid")
    from waterlagen._filesystem import sha256_file

    original = SourceFile(
        operation="download",
        reference=FileReference(
            datastore_key="source_data_dir",
            relative_path=".ontvangen.tmp",
            sha256="a" * 64,
        ),
    )
    transformed = SourceFile(
        operation="conversion",
        reference=FileReference(
            datastore_key="source_data_dir",
            relative_path=received.name,
            sha256=sha256_file(received),
        ),
        details={"conversion": CBS_STATLINE_CONVERSION},
        parents={"input_1": original},
    )
    groups = {
        "cbs_inputs": {
            "cbs": transformed.model_copy(
                update={
                    "operation": "use",
                    "parents": {"acquisition": transformed},
                }
            )
        }
    }
    validated_conversions = {
        ("cbs_inputs", "cbs", "acquisition"): CBS_STATLINE_CONVERSION
    }
    findings = check_trial_sources(
        store, groups, {}, Path("run"), validated_conversions=validated_conversions
    )
    assert any("niet opnieuw gehasht" in finding.message for finding in findings)
    original.origin = SourceOrigin(archive_allowed=True)
    with pytest.raises(FileNotFoundError, match="bronbestand ontbreekt"):
        check_trial_sources(
            store, groups, {}, Path("run"), validated_conversions=validated_conversions
        )
    original.origin = SourceOrigin()
    (received.parent / ".ontvangen.tmp").write_bytes(b"afwijkende bytes")
    with pytest.raises(ValueError, match="afwijkende SHA-256"):
        check_trial_sources(
            store, groups, {}, Path("run"), validated_conversions=validated_conversions
        )
    assert not (store.source_data_dir / "_source_archive").exists()


def test_wheelbewijs_komt_uit_officiele_cache(monkeypatch, trial, tmp_path):
    from wswo_lagen import publication_trial_profile

    store = DataStore(_env_file=(), data_dir=tmp_path)
    downloads = []

    def reference(datastore, package, version):
        assert datastore is store
        raise FileNotFoundError()

    def cache(datastore, package, version):
        assert datastore is store
        downloads.append((package, version))

    def capture(datastore, *packages):
        assert datastore is store
        assert downloads == list(trial.versions.items())
        return SimpleNamespace(
            packages={name: SimpleNamespace(problem=None) for name in packages},
            bundle=None,
        )

    monkeypatch.setattr(publication_trial_profile, "wheel_reference", reference)
    monkeypatch.setattr(publication_trial_profile, "cache_official_wheel", cache)
    monkeypatch.setattr(publication_trial_profile, "capture_software", capture)
    cache_trial_wheels(store, trial)


def test_ontbrekende_bron_buiten_gevalideerde_bon_blokkeert(
    tmp_path, monkeypatch, trial
):
    production = _produce_reference(
        tmp_path, monkeypatch, include_cbs=True, trial=trial
    )
    run = production.runs["autos"]
    manifest = run / "run.json"
    data = json.loads(manifest.read_bytes())
    source = SourceFile.model_validate(data["source_files"]["cbs_inputs"]["cbs"])
    assert source.reference is not None
    absent_download = (
        source.parents["acquisition"].parents["input_1"].model_copy(deep=True)
    )
    assert absent_download.reference is not None
    absent_download.reference.sha256 = "d" * 64
    absent_download.origin = absent_download.origin.model_copy(
        update={"archive_allowed": None}
    )
    absent_download.problem = None
    unlinked = SourceFile(
        operation="conversion",
        reference=source.reference,
        details={"conversion": CBS_STATLINE_CONVERSION},
        parents={"input_1": absent_download},
    )
    extra_source = SourceFile(
        operation="use",
        reference=source.reference,
        parents={"extra/acquisition": unlinked},
    )
    data["source_files"]["extra"] = {"bron": extra_source.model_dump(mode="json")}
    data["software_provenance"]["inputs"]["extra/bron"] = source.reference.sha256
    manifest.write_text(json.dumps(data), encoding="utf-8")

    exitcode = publish_trial_runs(production.store, trial, {"autos": run})
    root = production.store.processed_data_dir / "proefpublicaties" / trial.tag
    reports = [
        json.loads(path.read_bytes())
        for path in (root / "controles" / "autos").glob("*/publicatiecontrole.json")
    ]
    statuses = [(report["operation"], report["verdict"]) for report in reports]
    absent_findings = [
        finding["message"]
        for report in reports
        for finding in report["findings"]
        if "extra/acquisition/input_1" in finding["message"]
    ]
    assert exitcode != 0, (statuses, absent_findings)


def test_ontbrekende_bron_onder_ongecontroleerd_genest_ontvangstbewijs_blokkeert(
    tmp_path, monkeypatch, trial
):
    from waterlagen.source_provenance import resolve_source_file

    production = _produce_reference(
        tmp_path, monkeypatch, include_cbs=True, trial=trial
    )
    run = production.runs["autos"]
    manifest = run / "run.json"
    data = json.loads(manifest.read_bytes())
    extra_source = SourceFile.model_validate(data["source_files"]["cbs_inputs"]["cbs"])
    assert extra_source.reference is not None
    original = extra_source.parents["acquisition"].parents["input_1"]
    assert original.reference is not None
    assert resolve_source_file(production.store, original.reference).is_file()

    absent_download = original.model_copy(deep=True)
    assert absent_download.reference is not None
    absent_download.reference.sha256 = "e" * 64
    absent_download.origin = absent_download.origin.model_copy(
        update={"archive_allowed": None}
    )
    absent_download.problem = None
    # Het buitenste ontvangstbewijs blijft de hash van de aanwezige ouder staven.
    original.parents["acquisition"] = SourceFile(
        operation="conversion",
        reference=original.reference,
        details={"conversion": CBS_STATLINE_CONVERSION},
        parents={"input_1": absent_download},
    )
    data["source_files"]["extra"] = {"bron": extra_source.model_dump(mode="json")}
    software = data["software_provenance"]
    software["inputs"]["extra/bron"] = extra_source.reference.sha256
    receipt = "cbs_inputs/cbs/ontvangst-1"
    extra_receipt = "extra/bron/ontvangst-1"
    software["dependencies"][extra_receipt] = software["dependencies"][receipt]
    software["dependency_inputs"][extra_receipt] = software["dependency_inputs"][
        receipt
    ]
    software["required_dependencies"].append(extra_receipt)
    manifest.write_text(json.dumps(data), encoding="utf-8")

    exitcode = publish_trial_runs(production.store, trial, {"autos": run})
    root = production.store.processed_data_dir / "proefpublicaties" / trial.tag
    reports = [
        json.loads(path.read_bytes())
        for path in (root / "controles" / "autos").glob("*/publicatiecontrole.json")
    ]
    absent_role = "extra/bron/acquisition/input_1/acquisition/input_1"
    findings = [
        finding["message"]
        for report in reports
        for finding in report["findings"]
        if absent_role in finding["message"]
    ]
    assert exitcode != 0, findings
