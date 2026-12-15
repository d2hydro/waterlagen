import json
import os
import subprocess
import sys
from collections import Counter
from html import escape
from importlib import import_module
from pathlib import Path
from shutil import copytree

import pytest
from publication_fixtures import PublicationProductions
from publication_fixtures import (
    build_publication_productions as build_publication_productions,
)
from test_publication_package import _assemble, _contents
from test_software_provenance import release_fixtures as release_fixtures

from wswo_lagen import publication_verification
from wswo_lagen.publication_verification import verify_publication


def _assert_reports(result, root: Path) -> None:
    report = json.loads(result.json_report.read_bytes())
    page = result.html_report.read_text(encoding="utf-8")
    assert result.report.model_dump(mode="json") == report
    assert result.json_report.parent == result.html_report.parent
    assert result.json_report.parent.parent == root
    assert report["operation"] == "verificeren"
    assert not report["published"]
    assert report["verdict"] in page
    for finding in report["findings"]:
        for field in ("status", "severity", "message", "location", "recovery"):
            if finding[field] is not None:
                assert escape(finding[field]) in page


def _profile(production: PublicationProductions, directory: Path) -> Path:
    archive = production.store.source_archive_dir
    references = production.store.software_reference_dir
    assert archive is not None and references is not None
    copytree(archive, directory / "archief")
    copytree(references, directory / "releases")
    profile = directory / "gekozen.datastore"
    profile.write_text(
        "SOURCE_ARCHIVE_DIR=archief\nSOFTWARE_REFERENCE_DIR=releases\n",
        encoding="utf-8",
    )
    return profile


def _assert_valid_controls(
    packages, profile_a, reports, verified_digests
) -> tuple[Path, bytes]:
    saved_report = None
    for dataset, package in packages.items():
        public = verify_publication(package, reports_root=reports)
        _assert_reports(public, reports)
        assert public.report.verdict == (
            "waarschuwing" if dataset == "functioneel_landgebruik" else "geldig"
        )
        assert {
            entry.code
            for entry in public.report.findings
            if entry.status == "niet controleerbaar"
        } == {"bronbestand", "releasebestand", "authenticiteit"}
        assert not verified_digests
        if dataset == "inwoners":
            saved_report = (public.json_report, public.json_report.read_bytes())
        verified_digests.clear()
        internal = verify_publication(
            package, datastore_profile=profile_a, reports_root=reports
        )
        _assert_reports(internal, reports)
        assert internal.report.verdict == public.report.verdict, internal.report
        assert {"bronbestand", "releasebestand"} <= {
            entry.code for entry in internal.report.findings if entry.status == "geldig"
        }
        assert max(verified_digests.values()) == 1
        verified_digests.clear()
    assert saved_report is not None
    return saved_report


def _assert_internal_failures(package, profile_b, reports, digest) -> None:
    archived = profile_b.parent / "archief" / digest[:2] / digest
    bytes_from_archive = archived.read_bytes()
    archived.unlink()
    absent = verify_publication(
        package, datastore_profile=profile_b, reports_root=reports
    )
    _assert_reports(absent, reports)
    assert absent.report.verdict == "geblokkeerd"
    statuses = {
        entry.message.split(":", 1)[0]: entry.status
        for entry in absent.report.findings
        if entry.code == "bronbestand"
    }
    assert statuses["cbs_inputs/bag"] == "ontbrekend"
    assert statuses["vbo_buurt/cbs_buurt/bag"] == "ontbrekend"
    assert statuses["cbs_inputs/buurtkaart"] == "geldig"
    assert not archived.exists()

    archived.write_bytes(b"afwijkende archiefbytes")
    corrupt = verify_publication(
        package, datastore_profile=profile_b, reports_root=reports
    )
    assert any(
        item.code == "bronbestand" and item.status == "afwijkend"
        for item in corrupt.report.findings
    )
    assert archived.read_bytes() == b"afwijkende archiefbytes"
    archived.write_bytes(bytes_from_archive)
    restored = verify_publication(
        package, datastore_profile=profile_b, reports_root=reports
    )
    assert restored.report.verdict == "geldig"

    wheel = next(
        (profile_b.parent / "releases" / "wheels" / "wswo-lagen" / "2026.1.2").glob(
            "*.whl"
        )
    )
    wheel.write_bytes(wheel.read_bytes() + b"x")
    wrong_release = verify_publication(
        package, datastore_profile=profile_b, reports_root=reports
    )
    assert wrong_release.report.verdict == "geblokkeerd"
    assert any(
        item.code == "releasebestand" and item.status == "afwijkend"
        for item in wrong_release.report.findings
    )


def _assert_missing_profile_is_blocked(package, tmp_path, reports) -> None:
    unavailable_profile = verify_publication(
        package,
        datastore_profile=tmp_path / "onvindbaar.datastore",
        reports_root=reports,
    )
    assert [
        entry.code
        for entry in unavailable_profile.report.findings
        if entry.severity == "blokkade"
    ] == ["datastore"]
    assert unavailable_profile.report.verdict == "geblokkeerd"


def _assert_cold_public_control(package, tmp_path, reports, old_profile) -> None:
    moved = tmp_path / "verplaatst-pakket"
    copytree(package, moved)
    before_moved = _contents(moved)
    unrelated_profile = tmp_path / "oud.datastore"
    unrelated_profile.write_text("SOURCE_ARCHIVE_DIR=onjuist", encoding="utf-8")
    for ambient in (old_profile, unrelated_profile):
        cold = subprocess.run(
            [
                sys.executable,
                "-c",
                "from importlib import import_module; from pathlib import Path; import sys; "
                "from unittest.mock import patch; m = import_module('waterlagen.datastore'); "
                "spy = patch.object(m, 'dotenv_values', side_effect=AssertionError); spy.start(); "
                "from wswo_lagen.publication_verification import verify_publication; "
                "r = verify_publication(Path(sys.argv[1]), reports_root=Path(sys.argv[2])); "
                "assert r.report.verdict == 'geldig', r.report; "
                "assert m._default_datastore is None",
                str(moved),
                str(reports),
            ],
            cwd=tmp_path,
            env=os.environ | {"WATERLAGEN_DATASTORE": str(ambient)},
            check=False,
            capture_output=True,
            text=True,
        )
        assert cold.returncode == 0, cold.stderr
    assert _contents(moved) == before_moved


def _assert_damaged_packages_are_blocked(packages, tmp_path, reports) -> None:
    for name, dataset, remove, alter, expected in (
        (
            "ontbrekend",
            "inwoners",
            "inwoners.parquet",
            None,
            ("inventaris", "ontbrekend"),
        ),
        ("aangepast", "inwoners", None, "inwoners.gpkg", ("checksums", "afwijkend")),
        ("ontbrekende-bijlage", "dem", "dem.qml", None, ("inventaris", "ontbrekend")),
        (
            "aangepaste-bijlage",
            "dem",
            None,
            "dem.tif.aux.xml",
            ("checksums", "afwijkend"),
        ),
        ("2026.12.1", "autos", None, None, ("pakketidentiteit", "afwijkend")),
    ):
        damaged = tmp_path / "afwijkingen" / name
        copytree(packages[dataset], damaged)
        if remove:
            (damaged / remove).unlink()
        if alter:
            with (damaged / alter).open("ab") as stream:
                stream.write(b"x")
        before = _contents(damaged)
        reported = verify_publication(damaged, reports_root=reports)
        _assert_reports(reported, reports)
        assert reported.report.verdict == "geblokkeerd"
        assert expected in {
            (entry.code, entry.status) for entry in reported.report.findings
        }
        assert _contents(damaged) == before


def test_verifies_publications_offline_without_run_or_ambient_profile(
    publication_productions: PublicationProductions,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    production = publication_productions
    packages = {}
    for dataset in production.runs:
        result = _assemble(production, dataset, tmp_path)
        assert result.package is not None, result.report
        packages[dataset] = result.package
    inputs = json.loads((production.runs["inwoners"] / "run.json").read_bytes())
    digest = inputs["software_provenance"]["inputs"]["cbs_inputs/bag"]
    profile_a = _profile(production, tmp_path / "archief-a")
    profile_b = _profile(production, tmp_path / "archief-b")
    processing = production.store.processed_data_dir
    processing.rename(tmp_path / "weggelegde-producties")
    assert all(not path.exists() for path in production.runs.values())
    snapshots = {path: _contents(path) for path in packages.values()}
    reports = tmp_path / "controles"
    old_profile = tmp_path / "verdwenen.datastore"
    monkeypatch.setenv("WATERLAGEN_DATASTORE", str(old_profile))
    monkeypatch.setenv("SOURCE_ARCHIVE_DIR", str(tmp_path / "onjuist-archief"))
    (tmp_path / ".datastore").write_text(
        "SOURCE_ARCHIVE_DIR=ook-onjuist", encoding="utf-8"
    )

    datastore_module = import_module("waterlagen.datastore")
    read_profiles = []
    read = datastore_module.dotenv_values

    def selected_profiles_only(path, *args, **kwargs):
        assert path in {profile_a, profile_b}, path
        read_profiles.append(path)
        return read(path, *args, **kwargs)

    monkeypatch.setattr(datastore_module, "dotenv_values", selected_profiles_only)
    original_reference_reader = publication_verification.resolve_source_file
    verified_digests = Counter()

    def count_reads(store, reference):
        verified_digests[reference.sha256] += 1
        return original_reference_reader(store, reference)

    monkeypatch.setattr(publication_verification, "resolve_source_file", count_reads)
    saved_report = _assert_valid_controls(
        packages, profile_a, reports, verified_digests
    )
    assert read_profiles == [profile_a] * 4

    package = packages["inwoners"]
    _assert_internal_failures(package, profile_b, reports, digest)
    assert read_profiles[-4:] == [profile_b] * 4
    _assert_missing_profile_is_blocked(package, tmp_path, reports)
    public = verify_publication(package, reports_root=reports)
    assert public.report.verdict == "geldig"
    assert saved_report[0].read_bytes() == saved_report[1]
    assert snapshots == {path: _contents(path) for path in packages.values()}

    _assert_cold_public_control(package, tmp_path, reports, old_profile)
    _assert_damaged_packages_are_blocked(packages, tmp_path, reports)


@pytest.mark.parametrize("module_first", [False, True])
def test_default_datastore_exports_keep_the_same_real_instance(
    tmp_path: Path, module_first: bool
) -> None:
    profile = tmp_path / "eigen.datastore"
    profile.write_text("DATA_DIR=gekozen", encoding="utf-8")
    first = (
        "m = import_module('waterlagen.datastore'); from waterlagen import datastore; "
        if module_first
        else "from waterlagen import datastore; m = import_module('waterlagen.datastore'); "
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "from importlib import import_module; from pathlib import Path; import sys; "
            + first
            + "from waterlagen.datastore import DataStore, datastore as existing; "
            + "assert isinstance(datastore, DataStore); assert datastore is m.datastore is existing; "
            + "assert datastore.data_dir == Path(sys.argv[1])",
            str(tmp_path / "gekozen"),
        ],
        cwd=tmp_path,
        env=os.environ | {"WATERLAGEN_DATASTORE": str(profile)},
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
