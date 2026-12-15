"""Exercise both public analysis commands on a small completed offline run."""

import json
import sys

import geopandas as gpd
import pytest
import test_afwateringseenheden_upstream as fixtures
from afwateringseenheden import cli as production_cli
from afwateringseenheden import upstream_cli
from afwateringseenheden.upstream_network import CompletedRun
from afwateringseenheden.upstream_scenario import CONTROL_FILE, read_scenario
from shapely.geometry import Point
from waterlagen._run_logging import production_logging, run_log

completed_run = fixtures.completed_run


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def reject_network(*args, **kwargs):
        raise AssertionError("Analysis must use the completed local run")

    monkeypatch.setattr("requests.sessions.Session.request", reject_network)


@pytest.fixture
def goals(tmp_path):
    path = tmp_path / "waterdoelen.gpkg"
    fixtures._write(
        path,
        "doelen",
        {"doel_id": ["stroomgebied"], "segment_id": [50], "heel_segment": [True]},
        [None],
    )
    return path


@pytest.mark.parametrize("custom_classification", [False, True])
def test_afwateringseenheden_analysis_cli_passes_classification_and_output_options(
    completed_run, goals, tmp_path, monkeypatch, capsys, custom_classification
):
    output = tmp_path / "resultaat.gpkg"
    options = [
        "--bestaande-run",
        str(completed_run),
        "--bovenstrooms-gebied",
        str(goals),
        "--analyse-uitvoer",
        str(output),
    ]
    if custom_classification:
        source = tmp_path / "inlaten.gpkg"
        fixtures._write(
            source,
            "levering",
            {
                "functie": ["Inlaat"],
                "bevestigd": [True],
                "passages": ["[[20, 50]]"],
                "bronrun": [CompletedRun(completed_run).identity],
            },
            [Point(6.5, 2.5)],
        )
        options += [
            "--kunstwerkclassificaties",
            str(source),
            "--classificatielaag",
            "levering",
            "--classificatieveld",
            "functie",
            "--alleen-afvoergebieden",
        ]
    manifest = (completed_run / "run.json").read_bytes()
    monkeypatch.setattr(sys, "argv", ["afwateringseenheden", *options])
    production_cli.cli()
    assert str(output) in capsys.readouterr().out
    layers = set(gpd.list_layers(output).name)
    assert {"afvoergebied", "doelcellen"} <= layers
    assert ("waterlopen" in layers) == (not custom_classification)
    assert ("bijdragen" in layers) == (not custom_classification)
    result = gpd.read_file(output, layer="afvoergebied")
    assert result.doel_id.tolist() == ["stroomgebied"]
    assert result.geometry.area.iloc[0] == pytest.approx(
        6 if custom_classification else 15
    )
    assert (completed_run / "run.json").read_bytes() == manifest


@pytest.mark.parametrize("skip", [False, True])
def test_analysis_cli_inherits_or_skips_saved_inlets(
    completed_run, goals, tmp_path, monkeypatch, skip
):
    fixtures._write(
        completed_run / "inlaten-en-doorlaten.gpkg",
        "kunstwerkclassificaties",
        {"classificatie": ["Inlaat", "Uitlaat"]},
        [Point(6.5, 2.5), Point(9.5, 2.5)],
    )
    fixtures._register_classifications(completed_run)
    original = (completed_run / "inlaten-en-doorlaten.gpkg").read_bytes()
    output = tmp_path / "resultaat.gpkg"
    options = [
        "--bestaande-run",
        str(completed_run),
        "--waterdoelen",
        str(goals),
        "--uitvoer",
        str(output),
    ]
    if skip:
        options.append("--zonder-basisclassificaties")
    monkeypatch.setattr(sys, "argv", ["afwateringseenheden", *options])
    production_cli.cli()
    lines = set(gpd.read_file(output, layer="waterlopen").segment_id)
    assert lines == ({10, 20, 30, 50} if skip else {50})
    assert ("kunstwerkclassificaties" in set(gpd.list_layers(output).name)) == (
        not skip
    )
    assert (completed_run / "inlaten-en-doorlaten.gpkg").read_bytes() == original


@pytest.mark.parametrize("error_type", [OSError, ValueError, KeyError])
def test_analysis_cli_reports_calculation_failure_once(
    tmp_path, monkeypatch, capsys, error_type
):
    # Storage/backend failures can occur after parsing even with valid arguments.
    calls = []

    def fail(*args, **kwargs):
        calls.append((args, kwargs))
        raise error_type("lokale bron niet leesbaar")

    monkeypatch.setattr("afwateringseenheden.upstream.analyze", fail)
    output = tmp_path / "resultaat.gpkg"
    run = tmp_path / "basis"
    source = tmp_path / "doelen.gpkg"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "afwateringseenheden",
            "--bestaande-run",
            str(run),
            "--waterdoelen",
            str(source),
            "--uitvoer",
            str(output),
        ],
    )
    with pytest.raises(SystemExit) as stopped:
        production_cli.cli()
    assert stopped.value.code == 1
    messages = capsys.readouterr()
    assert "Analyse gestopt:" in messages.err
    assert "lokale bron niet leesbaar" in messages.err
    assert "Potentieel bovenstrooms" not in messages.out
    assert calls == [
        (
            (run, source, None, output),
            {
                "classification_layer": None,
                "classification_field": None,
                "inherit_classifications": True,
                "areas_only": False,
            },
        )
    ]
    assert not output.exists()


@pytest.mark.parametrize("entry", [production_cli.cli, upstream_cli.cli])
def test_analysis_commands_reject_conflicting_inlet_options(
    completed_run, goals, tmp_path, monkeypatch, capsys, entry
):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "analyse",
            "--bestaande-run",
            str(completed_run),
            "--waterdoelen",
            str(goals),
            "--inlaten",
            str(tmp_path / "inlaten.gpkg"),
            "--zonder-inlaten",
        ],
    )
    with pytest.raises(SystemExit) as stopped:
        entry()
    assert stopped.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err
    assert not (completed_run / "bovenstrooms").exists()


def test_bovenstrooms_requires_inlet_source_for_custom_classification(
    completed_run, goals, monkeypatch, capsys
):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bovenstrooms",
            "--bestaande-run",
            str(completed_run),
            "--waterdoelen",
            str(goals),
            "--classificatieveld",
            "functie",
        ],
    )
    with pytest.raises(SystemExit) as stopped:
        upstream_cli.cli()
    assert stopped.value.code == 2
    assert "samen met --inlaten" in capsys.readouterr().err
    assert not (completed_run / "bovenstrooms").exists()


@pytest.mark.parametrize("problem", ["missing", "empty"])
def test_bovenstrooms_invalid_goal_file_leaves_no_scenario(
    completed_run, tmp_path, monkeypatch, capsys, caplog, problem
):
    source = tmp_path / "doelen.gpkg"
    if problem == "empty":
        fixtures._write(source, "doelen", {"doel_id": [], "segment_id": []}, [])
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bovenstrooms",
            "--bestaande-run",
            str(completed_run),
            "--waterdoelen",
            str(source),
        ],
    )
    with pytest.raises(SystemExit) as stopped:
        upstream_cli.cli()
    assert stopped.value.code == 1
    messages = capsys.readouterr()
    expected = (
        "waterdoelenbestand bestaat niet"
        if problem == "missing"
        else "Geen bruikbare waterdoelen"
    )
    assert expected in messages.err + caplog.text
    assert "Potentieel bovenstrooms" not in messages.out
    assert not (completed_run / "bovenstrooms").exists()


@pytest.mark.parametrize(
    "problem", ["existing", "reserved", "other-run", "leftover-input"]
)
def test_bovenstrooms_protects_existing_output_and_scenario_inputs(
    completed_run, goals, tmp_path, monkeypatch, capsys, caplog, problem
):
    directory = tmp_path / "scenario"
    directory.mkdir()
    output = directory / "gebied.gpkg"
    expected = "Kies een nieuw uitvoer-GeoPackage"
    if problem == "existing":
        output.write_bytes(b"bestaand resultaat")
    elif problem == "reserved":
        output = directory / "doelen.gpkg"
        expected = "Kies een andere naam"
    elif problem == "other-run":
        (directory / "analyse.json").write_text(
            json.dumps({"bronrun": "andere run", "uitvoerbestand": output.name}),
            encoding="utf-8",
        )
        expected = "Kies een andere scenariomap"
    else:
        (directory / "run.bat").write_text(
            "bestaande scenario-invoer", encoding="utf-8"
        )
        expected = "zonder bestaande scenario-invoer"
    originals = {path: path.read_bytes() for path in directory.iterdir()}
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bovenstrooms",
            "--bestaande-run",
            str(completed_run),
            "--waterdoelen",
            str(goals),
            "--uitvoer",
            str(output),
        ],
    )
    with pytest.raises(SystemExit) as stopped:
        upstream_cli.cli()
    assert stopped.value.code == 1
    assert expected in capsys.readouterr().err + caplog.text
    assert {path: path.read_bytes() for path in directory.iterdir()} == originals


def test_bovenstrooms_without_available_weirs_keeps_control_for_inspection(
    completed_run, monkeypatch, capsys, caplog
):
    weirs = gpd.read_file(completed_run / "hydamo.gpkg", layer="stuw")
    weirs.geometry = [Point(100, 100)]
    weirs.to_file(completed_run / "hydamo.gpkg", layer="stuw", driver="GPKG")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bovenstrooms",
            "--bestaande-run",
            str(completed_run),
            "--waterdoelen",
            "alle-stuwen",
        ],
    )
    with pytest.raises(SystemExit) as stopped:
        upstream_cli.cli()
    assert stopped.value.code == 1
    assert "Geen bruikbare waterdoelen" in capsys.readouterr().err + caplog.text
    directory = completed_run / "bovenstrooms/scenario-1"
    assert (directory / CONTROL_FILE).is_file()
    assert read_scenario(directory)["alle_stuwen"]
    assert not (directory / "afvoergebied.gpkg").exists()


def test_bovenstrooms_reuses_console_log_and_writes_replayable_options(
    completed_run, tmp_path, monkeypatch, capsys
):
    directory = tmp_path / "scenario"
    directory.mkdir()
    output = directory / "gebied.gpkg"
    log = directory / "analyse.log"
    monkeypatch.setenv("WATERLAGEN_CONSOLE_LOG", str(log))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bovenstrooms",
            "--bestaande-run",
            str(completed_run),
            "--waterdoelen",
            "alle-stuwen",
            "--zonder-inlaten",
            "--met-waterlopen",
            "--met-deelvlakken",
            "--uitvoer",
            str(output),
        ],
    )
    with (
        production_logging(namespaces=("afwateringseenheden",)),
        run_log(directory, filename="analyse.log"),
    ):
        upstream_cli.cli(project=tmp_path)
    assert str(output) in capsys.readouterr().out
    assert {"afvoergebied", "doelen", "waterlopen", "bijdragen"} <= set(
        gpd.list_layers(output).name
    )
    info = read_scenario(directory)
    assert info["met_waterlopen"] and info["met_deelvlakken"]
    script = (directory / "run.bat").read_text("utf-8")
    assert (
        "--zonder-inlaten" in script
        and "--met-waterlopen" in script
        and "--met-deelvlakken" in script
    )
    assert "Analyse klaar." in log.read_text("utf-8")
