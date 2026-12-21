"""Toets opdrachtcontract, rapporten en de offline HydroDEM-publicatie."""

import json
import os
from datetime import date
from pathlib import Path
from shutil import copytree

import pytest
from publication_fixtures import PublicationProductions
from wswo_lagen.publicatie import maak_publicatie, verifieer_publicatie
from wswo_lagen.publicatie_cli import main


def _toml_inline(data: object) -> str:
    if isinstance(data, dict):
        return (
            "{"
            + ", ".join(
                f"{json.dumps(key)} = {_toml_inline(value)}"
                for key, value in data.items()
            )
            + "}"
        )
    if isinstance(data, list):
        return "[" + ", ".join(_toml_inline(value) for value in data) + "]"
    return json.dumps(data, ensure_ascii=False)


def export_hydrodem_fixture(production: PublicationProductions, data: Path) -> None:
    """Kopieer een echte offline run en bewijs naar de bevestigde voorbeeldpaden."""
    target = data / "processed_data/dem/nederland/run01"
    copytree(production.runs["dem"], target)
    store = production.store
    assert (
        store.source_archive_dir is not None
        and store.software_reference_dir is not None
    )
    copytree(store.source_archive_dir, data / "archief")
    copytree(store.software_reference_dir, data / "releases")
    (data / "lvo.datastore").write_text(
        "SOURCE_ARCHIVE_DIR=./archief\nSOFTWARE_REFERENCE_DIR=./releases\n",
        encoding="utf-8",
    )
    config = production.config.model_dump(mode="json", exclude_none=True)
    (data / "publicatie.toml").write_text(
        "\n".join(f"{key} = {_toml_inline(value)}" for key, value in config.items()),
        encoding="utf-8",
    )


def test_export_publication_bundle_fixture(request) -> None:
    target = os.getenv("WATERLAGEN_BUNDLE_PROEFINVOER")
    if not target:
        pytest.skip("Uitvoer uitsluitend bij de losse bundelproef")
    export_hydrodem_fixture(
        request.getfixturevalue("publication_productions"), Path(target)
    )


@pytest.mark.parametrize(
    "arguments",
    [
        ["verifieer-publicatie"],
        ["verifieer-publicatie", "map", "andere-map"],
        ["verifieer-publicatie", "map", "--datastore", "a", "--datastore", "b"],
        ["verifieer-publicatie", "map", "--overwrite"],
        ["verifieer-publicatie", "map", "--config", "config"],
        ["verifieer-publicatie", "map", "--data", "profiel"],
        ["maak-publicatie", "--run", "run"],
        [
            "maak-publicatie",
            "--run",
            "run",
            "--datastore",
            "ds",
            "--config",
            "c",
            "--versie",
            "2026.12.0",
            "--datum",
            "2026-12-14",
            "--datum",
            "2026-12-15",
            "--toelichting",
            "proef",
            "--uitvoer",
            "uitvoer",
        ],
    ],
)
def test_publicatieopdrachten_weigeren_ongeldige_argumenten(arguments, capsys):
    with pytest.raises(SystemExit) as error:
        main(arguments)
    assert error.value.code == 2
    assert "error:" in capsys.readouterr().err


def test_publicatievoorbeelden_werken_met_expliciet_profiel_en_spaties(
    publication_productions, tmp_path, monkeypatch, capsys
) -> None:
    data = tmp_path / "WSWO data"
    export_hydrodem_fixture(publication_productions, data)
    monkeypatch.chdir(tmp_path)
    home = tmp_path / "gebruiker"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv(
        "WATERLAGEN_DATASTORE", str(tmp_path / "niet-bereikbaar.datastore")
    )
    relative = Path("WSWO data")
    run = relative / "processed_data/dem/nederland/run01"
    store = relative / "lvo.datastore"
    config = relative / "publicatie.toml"
    output = relative / "publicaties"
    default = maak_publicatie(
        run=run,
        datastore=store,
        config=config,
        versie="2026.12.0",
        toelichting="Eerste landelijke uitgifte",
        uitvoer=output,
    )
    assert default.package is not None, default.report
    metadata = json.loads((default.package / "METADATA.jsonld").read_bytes())
    assert date.today().isoformat() in json.dumps(metadata)
    command = [
        "maak-publicatie",
        "--run",
        str(run),
        "--datastore",
        str(store),
        "--config",
        str(config),
        "--versie",
        "2026.12.1",
        "--datum",
        "2026-12-14",
        "--toelichting",
        "Correctie van de legenda",
        "--uitvoer",
        str(output),
    ]
    assert main(command) == 0
    corrected = output / "hydrodem/2026.12.1"
    assert len(list(corrected.iterdir())) == 16
    assert "14-12-2026" in (corrected / "README.md").read_text(encoding="utf-8")
    assert main(command) == 1
    assert "Versie bestaat al" in capsys.readouterr().out

    package = output / "hydrodem/2026.12.0"
    assert main(["verifieer-publicatie", str(package)]) == 0
    public = capsys.readouterr().out
    assert "niet controleerbaar" in public and "Herstel:" in public
    assert main(["verifieer-publicatie", str(package), "--datastore", str(store)]) == 0
    internal = verifieer_publicatie(package, datastore=store)
    assert {"bronbestand", "releasebestand"} <= {
        finding.code
        for finding in internal.report.findings
        if finding.status == "geldig"
    }
    assert (
        main(
            [
                "verifieer-publicatie",
                str(package),
                "--datastore",
                "onleesbaar.datastore",
            ]
        )
        == 1
    )
    assert "Datastorebestand ontbreekt" in capsys.readouterr().out

    for datum, toelichting in (("2026-02-31", "Proef"), ("2026-12-14", " ")):
        failed = maak_publicatie(
            run=run,
            datastore=store,
            config=config,
            versie="2026.12.2",
            datum=datum,
            toelichting=toelichting,
            uitvoer=output,
        )
        assert failed.report.verdict == "geblokkeerd" and failed.package is None
        assert failed.json_report.is_file() and failed.html_report.is_file()
    assert not (output / "hydrodem/2026.12.2").exists()
    attempts = sorted((home / "Waterlagen/publicatiecontroles").iterdir())
    assert len(attempts) == 9
    assert all(
        {p.name for p in attempt.iterdir()}
        == {"publicatiecontrole.html", "publicatiecontrole.json"}
        for attempt in attempts
    )


@pytest.mark.parametrize("pending_transfer", [False, True])
def test_pending_regulation_allows_transfer_without_release(
    publication_productions, tmp_path, monkeypatch, pending_transfer
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    export_hydrodem_fixture(publication_productions, tmp_path)
    config = publication_productions.config.model_dump(mode="json", exclude_none=True)
    if pending_transfer:
        config["publisher"]["decision"] = {
            "status": "unconfirmed",
            "allow_transfer": True,
        }
    config["datasets"]["dem"]["regulation"] = {
        "defer_assessment": True,
        "decision": {"status": "unconfirmed"},
    }
    profile = tmp_path / "publicatie.toml"
    profile.write_text(
        "\n".join(f"{key} = {_toml_inline(value)}" for key, value in config.items()),
        encoding="utf-8",
    )
    result = maak_publicatie(
        run=tmp_path / "processed_data/dem/nederland/run01",
        datastore=tmp_path / "lvo.datastore",
        config=profile,
        versie="2026.12.0",
        toelichting="Overdracht",
        uitvoer=tmp_path / "overdracht",
    )
    package = result.package
    assert package is not None, result.report
    assert not result.report.published
    evidence = json.loads((package / "PROVENANCE.json").read_bytes())
    assert evidence["applicability"]["hvd_applies"] is None
    assert evidence["applicability"]["legislation_applies"] is None
    for report in (result.report, verifieer_publicatie(package).report):
        assert report.verdict == "waarschuwing"
        assert any(item.code == "wetgeving-hvd" for item in report.findings)
        codes = {item.code for item in report.findings}
        assert ("overdracht" in codes) == pending_transfer
