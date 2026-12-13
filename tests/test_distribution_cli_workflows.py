import json
import sys
from contextlib import closing
from sqlite3 import connect

import pytest
from afwateringseenheden.distribution_cli import create_example_distribution, main
from afwateringseenheden.management_input import managed_input


@pytest.fixture
def run_cli(monkeypatch):
    def run(*arguments):
        monkeypatch.setattr(sys, "argv", ["waterverdeling", *arguments])
        main()

    return run


@pytest.mark.parametrize(
    ("action", "counts"), [("leeg", (0, 0)), ("voorbeeld", (1, 3))]
)
def test_waterverdeling_maakt_en_controleert_bewerkbaar_beheerbestand(
    tmp_path, capsys, run_cli, action, counts
):
    target = tmp_path / "waterverdeling.gpkg"
    run_cli(action, str(target))
    assert capsys.readouterr().out.strip() == str(target)
    run_cli("controleer", str(target))
    summary, *load_messages = capsys.readouterr().out.splitlines()
    points, rules = counts
    assert f"{points} punten" in summary
    assert f"{rules} puntafspraken" in summary
    assert "0 groepsaansluitingen" in summary
    assert {line.partition(":")[0] for line in load_messages} == {
        "zomer_droog",
        "zomer",
        "winter",
    }
    assert all("--afvoerraster of --mm-per-dag" in line for line in load_messages)
    data = managed_input(target)
    assert data.scenarios.afvoerfactor_pct.to_dict() == {
        "zomer_droog": 5.0,
        "zomer": 100.0,
        "winter": 100.0,
    }
    if action == "voorbeeld":
        assert {rule.scenario: rule.value for rule in data.point_rules} == {
            "zomer_droog": 0.0,
            "zomer": 50.0,
            "winter": 90.0,
        }

    original = target.read_bytes()
    with pytest.raises(SystemExit) as error:
        run_cli(action, str(target))
    assert error.value.code == 2
    assert "waterverdeling.gpkg" in capsys.readouterr().err
    assert target.read_bytes() == original
    assert list(tmp_path.iterdir()) == [target]


def test_controleer_historisch_bestand_noemt_het_ontbrekende_scenarioraster(
    tmp_path, capsys, run_cli
):
    source = create_example_distribution(tmp_path / "historisch.gpkg")
    with closing(connect(source)) as db, db:
        db.execute(
            "UPDATE scenario SET belastingtype = 'raster', mm_per_dag = NULL, "
            "rasterpad = 'belasting.tif' WHERE code = 'half'"
        )

    run_cli("controleer", str(source))

    summary, *loads = capsys.readouterr().out.splitlines()
    assert "1 punten, 0 groepen, 0 relaties" in summary
    assert "2 regels" in summary
    assert "dicht: belasting ingevuld." in loads
    assert f"half: Raster ontbreekt: {tmp_path / 'belasting.tif'}" in loads


def test_migreer_cli_hernoemt_scenario_en_geeft_belastingadvies(
    tmp_path, capsys, run_cli
):
    source = create_example_distribution(tmp_path / "historisch.gpkg")
    target = tmp_path / "beheer.gpkg"
    run_cli(
        "migreer",
        str(target),
        "--bron",
        str(source),
        "--scenario",
        "dicht=droog",
        "--scenario",
        "half",
    )

    report = target.with_suffix(".migratie.json")
    output = capsys.readouterr().out
    assert f"Beheerbestand: {target}" in output
    assert f"Migratiecontrole: {report}" in output
    assert "--mm-per-dag 8.64" in output
    assert json.loads(report.read_text(encoding="utf-8"))["scenarios"] == {
        "dicht": "droog",
        "half": "half",
    }
    data = managed_input(target)
    assert data.scenarios.scenarioid.to_dict() == {
        "droog": "scenario-1",
        "half": "scenario-2",
    }
    assert {rule.scenario: rule.value for rule in data.point_rules} == {
        "droog": 0.0,
        "half": 50.0,
    }


@pytest.mark.parametrize(
    ("action", "options", "message"),
    [
        ("controleer", ["--scenario", "dicht"], "alleen bij migreer"),
        ("migreer", [], "migreer vereist --bron"),
        (
            "migreer",
            ["--bron", "oud.gpkg", "--scenario", "dicht=droog", "--scenario", "dicht"],
            "historische scenarionaam eenmaal",
        ),
        (
            "migreer",
            ["--bron", "oud.gpkg", "--aansluiting", "OUD="],
            "OUD=NIEUW",
        ),
        (
            "migreer",
            ["--bron", "oud.gpkg", "--vervang-puntregel", "P1= "],
            "CODE=REDEN",
        ),
    ],
)
def test_ongeldige_migratieopties_worden_voor_bestandsverwerking_gemeld(
    tmp_path, capsys, run_cli, action, options, message
):
    with pytest.raises(SystemExit) as error:
        run_cli(action, str(tmp_path / "beheer.gpkg"), *options)
    assert error.value.code == 2
    assert message in capsys.readouterr().err
    assert not list(tmp_path.iterdir())
