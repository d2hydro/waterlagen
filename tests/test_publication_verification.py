import json
import os
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from datetime import date
from html import escape
from importlib import import_module
from pathlib import Path
from shutil import copytree

import pytest
from publication_fixtures import PublicationProductions, copy_publication_inputs
from publication_fixtures import assemble_test_publication as _assemble
from publication_fixtures import publication_contents as _contents
from test_publication_package import _assemble_without_run
from waterlagen._filesystem import sha256_file
from waterlagen.datastore import DataStore
from wswo_lagen import _publication_paths, publication_verification
from wswo_lagen.publication_config import Decision, PublicationConfig, Publisher
from wswo_lagen.publication_package import assemble_publication
from wswo_lagen.publication_report import PublicationResult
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


def _export_examples(work: Path, reports: Path) -> None:
    requested = os.getenv("WATERLAGEN_PUBLICATIEVOORBEELDEN")
    if not requested:
        return
    output = Path(requested).resolve()
    if output.is_relative_to(work.resolve()):
        raise ValueError(
            "Kies voor de voorbeelden een map buiten de tijdelijke pytest-uitvoer."
        )
    output.mkdir(parents=True, exist_ok=False)
    copytree(work / "uitgifte", output / "pakketten")
    copytree(work / "pogingen", output / "controles" / "samenstellen")
    copytree(reports, output / "controles" / "verificeren")
    print(f"Voorbeeldpakketten: {output / 'pakketten'}")
    print(f"Controlerapporten: {output / 'controles'}")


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
    production = copy_publication_inputs(publication_productions, tmp_path / "p")
    packages = {}
    counts = {"functioneel_landgebruik": 13, "dem": 16, "inwoners": 8, "autos": 8}
    for dataset, count in counts.items():
        result = _assemble(production, dataset, tmp_path)
        assert result.package is not None, result.report
        packages[dataset] = result.package
        assert len(list(result.package.iterdir())) == count
        expected = "waarschuwing" if dataset == "functioneel_landgebruik" else "geldig"
        assert result.report.published and result.report.verdict == expected
    snapshots = {path: _contents(path) for path in packages.values()}
    repeat = _assemble(production, "dem", tmp_path)
    assert repeat.package is None and repeat.report.verdict == "geblokkeerd"
    assert repeat.report.findings[-1].code == "promotie"
    assert all(path.is_file() for path in (repeat.json_report, repeat.html_report))
    assert _contents(packages["dem"]) == snapshots[packages["dem"]]
    inputs = json.loads((production.runs["inwoners"] / "run.json").read_bytes())
    digest = inputs["software_provenance"]["inputs"]["cbs_inputs/bag"]
    profile_a = _profile(production, tmp_path / "archief-a")
    profile_b = _profile(production, tmp_path / "archief-b")
    moved = tmp_path / "verplaatst-bewijs"
    profile_a.parent.rename(moved)
    assert not profile_a.exists()
    profile_a = moved / profile_a.name

    # De verifier werkt met de pakketten en kopieën van het interne bewijs.
    store = production.store
    unavailable = tmp_path / "weggelegd"
    unavailable.mkdir()
    for location in (
        store.processed_data_dir,
        store.source_data_dir,
        store.source_archive_dir,
        store.software_reference_dir,
        production.root / "beoordelingen.json",
    ):
        assert location is not None
        location.rename(unavailable / location.name)
        assert not location.exists()
    assert not (production.root / "brondata").exists()
    assert all(not path.exists() for path in production.runs.values())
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
        resolved = original_reference_reader(store, reference)
        assert not store.source_data_dir.exists()
        assert resolved.is_relative_to(store.source_archive_dir)
        return resolved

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
    _export_examples(tmp_path, reports)
    assert all(path.is_dir() for path in publication_productions.runs.values())
    reference_archive = publication_productions.store.source_archive_dir
    assert reference_archive is not None
    assert sha256_file(reference_archive / digest[:2] / digest) == digest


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


@pytest.fixture
def dem_package(publication_productions, reference_publication):
    return reference_publication("dem").package, publication_productions


def test_pub09_r1_missing_release_indicates_affected_reused_step(dem_package, tmp_path):
    package, productions = dem_package
    profile = _profile(productions, tmp_path / "intern")
    release = profile.parent / "releases" / "wheels" / "wswo-lagen" / "2026.1.2"
    reports = tmp_path / "controle"
    complete = verify_publication(
        package, datastore_profile=profile, reports_root=reports
    )
    assert complete.report.verdict == "geldig"
    assert any(
        finding.code == "releasebestand"
        and finding.status == "geldig"
        and "dem/functioneel_landgebruik" in finding.message
        and "wswo-lagen 2026.1.2" in finding.message
        for finding in complete.report.findings
    )
    next(release.glob("*.whl")).unlink()

    result = verify_publication(
        package, datastore_profile=profile, reports_root=tmp_path / "controle"
    )

    assert result.report.verdict == "geblokkeerd"
    missing = [
        finding.message
        for finding in result.report.findings
        if finding.code == "releasebestand" and finding.status == "ontbrekend"
    ]
    assert any("dem/functioneel_landgebruik" in message for message in missing), missing

    replacement = productions.store.model_copy(
        update={"software_reference_dir": profile.parent / "releases"}
    )
    assembled = _assemble(
        replace(productions, store=replacement), "dem", tmp_path / "nieuwe-poging"
    )
    assert assembled.report.verdict == "geblokkeerd"
    assert assembled.package is None
    assert assembled.html_report.is_file() and assembled.json_report.is_file()
    assert any(
        "dem/functioneel_landgebruik" in finding.message
        and "wswo-lagen 2026.1.2" in finding.message
        for finding in assembled.report.findings
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows-laagmap is hoofdletterongevoelig")
def test_pub09_r1_recognizes_wrong_layer_in_windows_directory(dem_package, tmp_path):
    package, _ = dem_package
    wrong_layer = tmp_path / "verplaatst" / "INWONERS" / package.name
    copytree(package, wrong_layer)
    assert wrong_layer.samefile(wrong_layer.parent.with_name("inwoners") / package.name)

    result = verify_publication(wrong_layer, reports_root=tmp_path / "controle")

    assert result.report.verdict == "geblokkeerd", result.report.model_dump_json()
    assert any(
        finding.code == "pakketidentiteit" and finding.status == "afwijkend"
        for finding in result.report.findings
    )

    for correct_name in ("HyDroDEM", "ontvangen"):
        moved = tmp_path / "verplaatst" / correct_name / package.name
        copytree(package, moved)
        allowed = verify_publication(moved, reports_root=tmp_path / "controle")
        assert allowed.report.verdict == "geldig", allowed.report


def test_pub09_r1_non_directory_ancestor_still_gets_both_reports(tmp_path: Path):
    regular_file = tmp_path / "bestand.json"
    regular_file.write_text("{}", encoding="utf-8")
    reports = tmp_path / "controle"

    result = verify_publication(regular_file / "uitgifte", reports_root=reports)

    assert result.report.verdict == "geblokkeerd"
    assert result.html_report.is_file()
    assert json.loads(result.json_report.read_bytes())["verdict"] == "geblokkeerd"
    assert regular_file.read_bytes() == b"{}"


def test_pub09_r1_assembly_reports_a_non_directory_run_ancestor(tmp_path: Path):
    regular_file = tmp_path / "bestand.json"
    regular_file.write_text("{}", encoding="utf-8")
    reports = tmp_path / "controle"
    output = tmp_path / "publicaties"
    config = PublicationConfig(
        publisher=Publisher(
            name="Landelijke Voorziening Overstromingsinformatie",
            abbreviation="LVO",
            decision=Decision(status="unconfirmed"),
        ),
        credits=(),
        datasets={},
    )

    result = assemble_publication(
        regular_file / "run",
        DataStore(_env_file=(), data_dir=tmp_path / "datastore"),
        config,
        output,
        version="2026.12.0",
        issued=date(2026, 12, 15),
        version_notes="Proef.",
        reports_root=reports,
    )

    assert result.report.verdict == "geblokkeerd"
    assert result.html_report.is_file()
    assert json.loads(result.json_report.read_bytes())["verdict"] == "geblokkeerd"
    assert not output.exists()
    assert regular_file.read_bytes() == b"{}"


@pytest.mark.parametrize("operation", ["verificatie", "samenstelling"])
@pytest.mark.parametrize("problem", ["voorouder", "onder-bestand", "onbewijsbaar"])
def test_pub09_r1_non_directory_ancestor_requires_safe_report_location(
    tmp_path, monkeypatch, operation, problem
):
    root = tmp_path / "doel"
    root.mkdir()
    regular_file = root / "bestand.json"
    regular_file.write_text("{}", encoding="utf-8")
    protected = regular_file / "eerste" / "tweede"
    reports = tmp_path / "controle"
    expected_error = OSError
    if problem == "voorouder":
        reports = root
        expected_error = ValueError
    elif problem == "onder-bestand":
        reports = regular_file / "controle"
    else:
        original_resolve = Path.resolve

        def denied(path, *, strict=False):
            if path == regular_file:
                raise PermissionError("Grens onleesbaar")
            return original_resolve(path, strict=strict)

        monkeypatch.setattr(Path, "resolve", denied)

    with pytest.raises(expected_error):
        if operation == "verificatie":
            verify_publication(protected, reports_root=reports)
        else:
            _assemble_without_run(protected, reports, tmp_path)
    assert list(root.iterdir()) == [regular_file]
    assert regular_file.read_bytes() == b"{}"
    assert not (tmp_path / "controle").exists()
    assert not (tmp_path / "uitgifte").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows-padbepaling")
@pytest.mark.parametrize("operation", ["samenstellen", "verificatie"])
@pytest.mark.parametrize(
    "suffix",
    ["run", "run.", "run ", "tussen./run"],
    ids=["zonder-afsluiting", "punt", "spatie", "punt-in-tussenmap"],
)
def test_pub09_r2_regular_file_ancestor_with_separate_reports(
    tmp_path: Path, operation: str, suffix: str
) -> None:
    # Beide spellingswijzen van de onbereikbare map hebben dezelfde bestandsouder.
    parent = tmp_path / "selectie"
    parent.mkdir()
    file = parent / "bestand.json"
    file.write_bytes(b"{}")
    invalid = file / suffix
    reports = tmp_path / "controle"
    output = tmp_path / "uitgifte"
    config = PublicationConfig(
        publisher=Publisher(
            name="Landelijke Voorziening Overstromingsinformatie",
            abbreviation="LVO",
            decision=Decision(status="unconfirmed"),
        ),
        credits=(),
        datasets={},
    )

    def run(reports_root: Path) -> PublicationResult:
        if operation == "verificatie":
            return verify_publication(invalid, reports_root=reports_root)
        return assemble_publication(
            invalid,
            DataStore(_env_file=(), data_dir=tmp_path / "datastore"),
            config,
            output,
            version="2026.12.0",
            issued=date(2026, 12, 15),
            version_notes="Proef.",
            reports_root=reports_root,
        )

    # Zowel de fysieke voorouder van de invoer als een doel onder het bestand zijn verboden.
    for unsafe in (parent, file / "rapporten"):
        with pytest.raises((OSError, ValueError)):
            run(unsafe)
    assert tuple(parent.iterdir()) == (file,)

    result = run(reports)

    assert result.report.verdict == "geblokkeerd"
    assert not result.report.published
    assert result.html_report.is_file()
    assert result.json_report.is_file()
    assert result.json_report.parent == result.html_report.parent
    assert result.json_report.parent.parent == reports
    payload = json.loads(result.json_report.read_bytes())
    assert payload == result.report.model_dump(mode="json")
    assert "geblokkeerd" in result.html_report.read_text(encoding="utf-8")
    message = "Geen map" if suffix == "run" else "afsluitende punt of spatie"
    assert any(
        message in item.message and item.recovery for item in result.report.findings
    )
    assert not output.exists()
    assert tuple(parent.iterdir()) == (file,)
    assert file.read_bytes() == b"{}"


@pytest.mark.skipif(os.name != "nt", reason="Windows-padbepaling")
@pytest.mark.parametrize("second", ["gescheiden", "overlap", "onbewijsbaar"])
def test_pub09_r2_checks_second_boundary_after_regular_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    file = tmp_path / "bestand.json"
    file.write_bytes(b"{}")
    invalid = file / "selectie."
    normalized = file / "selectie"
    reports = tmp_path / "controle"
    examined = []
    original_boundary = _publication_paths._physical_protection_boundary
    boundary_error = PermissionError("Tweede fysieke grens onleesbaar")

    def boundary(path: Path) -> Path:
        if path in (normalized, invalid):
            examined.append(path)
        if path == invalid:
            if second == "onbewijsbaar":
                raise boundary_error
            if second == "overlap":
                return reports / "pakket"
            return tmp_path / "andere-selectie"
        return original_boundary(path)

    monkeypatch.setattr(_publication_paths, "_physical_protection_boundary", boundary)
    if second == "gescheiden":
        chosen_reports, first_error = _publication_paths.preflight_report_location(
            reports, invalid
        )
        assert chosen_reports == reports
        assert isinstance(first_error, ValueError)
        assert "afsluitende punt of spatie" in str(first_error)
    elif second == "overlap":
        with pytest.raises(ValueError, match="moeten apart staan"):
            _publication_paths.preflight_report_location(reports, invalid)
    else:
        with pytest.raises(ValueError, match="afsluitende punt of spatie") as first:
            _publication_paths.preflight_report_location(reports, invalid)
        assert first.value.__cause__ is boundary_error
    assert examined == [normalized, invalid]
    assert not reports.exists()
    assert file.read_bytes() == b"{}"


def test_edit_during_verification_blocks_the_report(dem_package, tmp_path, monkeypatch):
    example, _ = dem_package
    package = tmp_path / "ontvangen" / example.name
    copytree(example, package)
    check = publication_verification.check_publication_package

    def change_after_checks(directory, **kwargs):
        result = check(directory, **kwargs)
        (package / "README.md").write_text("Bewerkte toelichting", encoding="utf-8")
        return result

    monkeypatch.setattr(
        publication_verification, "check_publication_package", change_after_checks
    )
    result = verify_publication(package, reports_root=tmp_path / "controle")
    assert result.report.verdict == "geblokkeerd"
    assert not result.report.checks_complete
    assert any(
        item.code == "checksums"
        and item.severity == "blokkade"
        and "tijdens verificatie: README.md" in item.message
        for item in result.report.findings
    )
