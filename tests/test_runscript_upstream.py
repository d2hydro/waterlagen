"""Controleer kaartselectie en zelfstandig herhaalbare Runmaker-invoer."""

import importlib
import json
import shlex
import subprocess
import sys
from pathlib import Path
from shutil import copy2
from threading import Thread
from unittest.mock import Mock
from urllib.request import urlopen

import geopandas as gpd
import pytest
import test_afwateringseenheden_upstream
from afwateringseenheden.upstream import analyze
from afwateringseenheden.upstream_classes import assess
from afwateringseenheden.upstream_network import CompletedRun
from afwateringseenheden.upstream_scenario import read_scenario
from shapely.geometry import LineString, Point, Polygon, box
from test_runscript_browser import app, server_module

from waterlagen._geopandas import read_file

completed_run = test_afwateringseenheden_upstream.completed_run


class _Dialogs:
    def directory(
        self,
        title: str,
        *,
        initialdir: Path | None = None,
        fallback: Path | None = None,
    ) -> Path:
        assert title == "Kies een opgeslagen scenario of uitvoering"
        self.scenario_fallback = fallback
        return self.scenario_source

    def open(
        self, title: str, pattern: str, *, initialdir: Path | None = None
    ) -> Path | None:
        if title == "Kies afwateringseenheden.gpkg":
            assert pattern == "afwateringseenheden.gpkg"
            self.initialdir = initialdir
            return getattr(self, "run_file", self.run / "afwateringseenheden.gpkg")
        return self.source

    def save(
        self, title: str, suffix: str, name: str, *, confirmoverwrite: bool = True
    ) -> Path:
        self.confirmoverwrite = confirmoverwrite
        return self.destination

    def confirm(self, title: str, message: str, *, detail: str) -> bool:
        self.overwrite_detail = detail
        return self.allow_overwrite


@pytest.fixture(autouse=True)
def isolated_local_preferences(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "voorkeuren"))


def _segments(lines: list[dict]) -> set[int]:
    return {feature["properties"]["segment_id"] for feature in lines}


def test_scenario_start_met_opgeslagen_inlaatpassage(
    completed_run, tmp_path, monkeypatch
):
    snapshot = completed_run / "inlaten-en-doorlaten.gpkg"
    run = CompletedRun(completed_run)
    points, blocked = assess(
        run,
        gpd.GeoDataFrame(
            {"classificatie": ["Inlaat"]},
            geometry=[Point(2.5, 2.5)],
            crs=run.network.crs,
        ),
    )
    assert blocked == {(10, 20), (10, 30)}
    points.loc[0, "passages"] = "[[10, 20]]"
    points.to_file(snapshot, layer="kunstwerkclassificaties", index=False)
    test_afwateringseenheden_upstream._register_classifications(completed_run)

    dialogs = _Dialogs()
    dialogs.run = completed_run
    application = app.RunApplication(tmp_path, dialogs)
    opened = application.dispatch("upstream-open", {})
    assert opened["basisclassificaties"] == str(snapshot)
    proposal = application.dispatch("upstream-goal-propose", {"x": 4.5, "y": 1.5})
    active = application.dispatch(
        "upstream-goal-save",
        {"token": proposal["token"], "naam": "Uitstroom", "segments": [30]},
    )["active"]
    preview = application.dispatch("upstream-selection", {"active": active})
    assert _segments(preview["lines"]) == {10, 30}
    launcher = importlib.import_module("runscript_tool_tests.upstream_map")
    launch = Mock(return_value=Mock(identifier="berekening"))
    monkeypatch.setattr(launcher, "_launch_analysis", launch)
    saved = application.dispatch(
        "upstream-scenario-save", {"start": True, "include_waterways": True}
    )
    arguments, _, output = launch.call_args.args
    assert Path(saved["path"]).is_file()
    dialogs.scenario_source = output.parent
    reloaded = app.RunApplication(tmp_path, dialogs)
    reloaded.dispatch("upstream-open", {})
    assert "scenario" in reloaded.dispatch("upstream-scenario-open", {})
    draft = reloaded.dispatch("upstream-selection", {"active": active})
    assert _segments(draft["lines"]) == {10, 30}

    def run_cli(arguments):
        result = subprocess.run(
            [sys.executable, "-m", "tools.runscript_maken.upstream_cli", *arguments],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr

    run_cli([*arguments[4:], "--uitvoer", output])
    assert set(read_file(output, layer="waterlopen").segment_id) == {10, 30}
    applied = read_file(output, layer="toegepaste_inlaten")
    assert [json.loads(value) for value in applied.passages] == [[[10, 20]]]
    scenario_snapshot = read_file(output.with_name(snapshot.name))
    assert [json.loads(value) for value in scenario_snapshot.passages] == [[[10, 20]]]

    dialogs.allow_overwrite = True
    assert reloaded.dispatch("upstream-scenario-edit", {"path": str(output)}) == {
        "loaded": True
    }
    editing = reloaded.dispatch("upstream-selection", {"active": active})
    assert _segments(editing["lines"]) == {10, 30}
    saved_again = reloaded.dispatch(
        "upstream-scenario-save", {"include_waterways": True}
    )
    command = shlex.split(saved_again["command"])
    assert command[:4] == ["pixi", "run", "--locked", "bovenstrooms"]
    output_again = Path(saved_again["output_directory"]) / output.name
    assert "--inlaten" in command
    assert Path(command[command.index("--inlaten") + 1]) == output_again.with_name(
        snapshot.name
    )
    snapshot.unlink()
    run_cli(command[4:])
    assert set(read_file(output_again, layer="waterlopen").segment_id) == {10, 30}

    # The same assessed file is an explicit import for a different scenario.
    external_output = tmp_path / "extern" / output.name
    run_cli([*command[4:-1], external_output])
    assert set(read_file(external_output, layer="waterlopen").segment_id) == {30}


def test_scenario_resultaat_opent_zonder_hydamo(completed_run, tmp_path):
    snapshot = completed_run / "inlaten-en-doorlaten.gpkg"
    points, blocked = assess(
        CompletedRun(completed_run),
        gpd.GeoDataFrame(
            {"classificatie": ["Inlaat"], "punt_id": ["stuw-1"]},
            geometry=[Point(9.5, 2.5)],
            crs=test_afwateringseenheden_upstream.CRS,
        ),
    )
    assert blocked == {(50, 60)}
    points.to_file(snapshot, layer="kunstwerkclassificaties", index=False)
    test_afwateringseenheden_upstream._register_classifications(completed_run)

    dialogs = _Dialogs()
    dialogs.run = completed_run
    application = app.RunApplication(tmp_path, dialogs)
    application.dispatch("upstream-open", {})
    proposal = application.dispatch("upstream-goal-propose", {"x": 10.5, "y": 2.5})
    active = application.dispatch(
        "upstream-goal-save",
        {"token": proposal["token"], "naam": "Uitstroom", "segments": [60]},
    )["active"]
    saved = application.dispatch("upstream-scenario-save", {"include_waterways": True})
    dialogs.scenario_source = Path(saved["output_directory"])
    hydamo = completed_run / "hydamo.gpkg"
    hydamo.rename(tmp_path / "verplaatste-hydamo.gpkg")

    reopened = app.RunApplication(tmp_path, dialogs)
    opened = reopened.dispatch("upstream-open", {})
    assert str(hydamo) in opened["source_warning"]
    assert opened["objects"] == []
    assert opened["basisclassificaties"] == str(snapshot)
    assert _segments(opened["lines"]) == {10, 20, 30, 40, 50, 60}
    assert "scenario" in reopened.dispatch("upstream-scenario-open", {})
    draft = reopened.dispatch("upstream-selection", {"active": active})
    assert _segments(draft["lines"]) == {60}
    detail = reopened.dispatch("upstream-class-edit", {"punt_id": "stuw-1"})
    assert detail["downstream_segments"] == [60]
    for action, values in (
        ("weir-goals", {}),
        ("goal-propose", {"object_id": 0}),
        ("classes-open", {}),
        ("class-edit", {"x": 9.5, "y": 2.5}),
        ("class-save", {"token": detail["token"], "classificatie": "Doorlaat"}),
    ):
        with pytest.raises(ValueError, match="HyDAMO-bron van de run ontbreekt"):
            reopened.dispatch(f"upstream-{action}", values)

    arguments = shlex.split(saved["command"])[4:]
    cli = subprocess.run(
        [sys.executable, "-m", "tools.runscript_maken.upstream_cli", *arguments],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert cli.returncode == 0, cli.stdout + cli.stderr
    dialogs.allow_overwrite = True
    assert "scenario" in reopened.dispatch("upstream-scenario-open", {})
    assert read_file(
        dialogs.scenario_source / "afvoergebied.gpkg", layer="waterlopen"
    ).segment_id.tolist() == [60]
    assert _segments(
        reopened.dispatch("upstream-selection", {"active": active})["lines"]
    ) == {60}


def test_uitgelichte_route_stopt_op_eigen_doelcel(completed_run, tmp_path):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    dialogs.source = tmp_path / "doelen.gpkg"
    gpd.GeoDataFrame(
        {"doel_id": ["beek", "beek"], "segment_id": [50, 60]},
        geometry=[Point(7.6, 2.75), None],
        crs="EPSG:28992",
    ).to_file(dialogs.source, layer="doelen")
    application = app.RunApplication(tmp_path, dialogs)
    application.dispatch("upstream-open", {})
    application.dispatch("upstream-goals-open", {})
    result = application.dispatch(
        "upstream-selection", {"active": "beek", "inspect": 50}
    )
    line = next(
        feature
        for feature in result["lines"]
        if feature["properties"]["segment_id"] == 50
    )
    assert line["geometry"]["coordinates"][-1] == [9.5, 2.5]
    assert _segments(result["route"]) == {50}
    assert result["route"][0]["geometry"]["coordinates"][-1] == [7.5, 2.5]


def test_kaartselectie_blijft_herhaalbaar_na_bewerken_van_puntenlaag(
    completed_run, tmp_path
):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    application = app.RunApplication(tmp_path, dialogs)

    def kaart(action: str, **values) -> dict:
        return application.dispatch("upstream-" + action, values)

    opened = kaart("open")
    assert _segments(opened["lines"]) == {10, 20, 30, 40, 50, 60}
    assert {obj["properties"]["kunstwerkcode"] for obj in opened["objects"]} == {
        "S1",
        "G1",
    }

    assert kaart("goal-propose", x=1.5, y=12)["candidates"] == []
    proposal = kaart("goal-propose", x=7.6, y=2.75)
    candidate = next(
        row for row in proposal["candidates"] if row["properties"]["segment_id"] == 50
    )
    assert candidate["geometry"]["coordinates"] == [7.6, 2.75]
    assert candidate["properties"]["cel_x"] == 7.5
    assert kaart("selection")["goals"] == []
    active = kaart("goal-save", token=proposal["token"], naam="Punt", segments=[50])[
        "active"
    ]
    first = kaart("selection", active=active, inspect=10)
    assert _segments(first["lines"]) == {10, 20, 30, 50}
    assert _segments(first["route"]) == {10, 20, 50}

    draft = kaart("class-edit", x=6.5, y=2.5)
    assert [20, 50] in json.loads(draft["point"]["properties"]["kandidaten"])
    assert draft["downstream_segments"] == [40, 50]
    kaart("class-save", token=draft["token"], classificatie="Inlaat")
    closed = kaart("selection", active=active, inspect=10)
    assert json.loads(closed["classes"][0]["properties"]["passages"]) == [
        [20, 40],
        [20, 50],
        [30, 40],
        [30, 50],
    ]
    assert _segments(closed["lines"]) == {50}
    assert closed["route"] is None
    assert kaart("selection", active=active, inspect=20)["route"] is None

    dialogs.destination = tmp_path / "werkbestand.geojson"
    with pytest.raises(ValueError, match=r"extensie \.gpkg"):
        kaart("classes-export")
    assert not dialogs.destination.exists()

    dialogs.destination = tmp_path / "werkbestand.gpkg"
    assert kaart("classes-export") == {"path": str(dialogs.destination)}
    dialogs.source = dialogs.destination
    kaart("classes-new")
    assert _segments(kaart("selection", active=active)["lines"]) == {10, 20, 30, 50}
    assert kaart("classes-open") == {
        "loaded": True,
        "name": dialogs.source.name,
        "path": str(dialogs.source),
    }
    assert _segments(kaart("selection", active=active)["lines"]) == {50}
    dialogs.source = None
    assert kaart("classes-open") == {"loaded": False}
    assert _segments(kaart("selection", active=active)["lines"]) == {50}
    dialogs.source = tmp_path / "werkbestand.gpkg"

    script = kaart(
        "scenario-save", root=str(tmp_path), name="Afvoer", qgis_project=True
    )
    assert "--qgis-project" in script["command"]
    assert read_scenario(Path(script["output_directory"]))["qgis_project"]
    assert "--bestaande-run" in script["command"]
    assert "--waterdoelen" in script["command"]
    assert "--inlaten" in script["command"]
    assert "--uitvoer" in script["command"]
    initial_edition = Path(script["output_directory"])
    batch = Path(script["path"]).read_text("utf-8")
    assert str(initial_edition / "doelen.gpkg") in batch
    assert "%~dp0" not in batch
    points = read_file(dialogs.source, layer="kunstwerkclassificaties")
    draft = kaart("class-edit", punt_id=points.punt_id.iloc[0])
    kaart("class-save", token=draft["token"], classificatie="Doorlaat")
    assert _segments(kaart("selection", active=active)["lines"]) == {10, 20, 30, 50}
    reference_area = gpd.GeoDataFrame(
        {"naam": ["Aanvoergebied A"]}, geometry=[box(1, 1, 2, 2)], crs=points.crs
    )
    reference_area.to_file(dialogs.source, layer="aanvoergebied", driver="GPKG")
    dialogs.destination = dialogs.source
    kaart("classes-export")
    preserved = read_file(dialogs.source, layer="aanvoergebied")
    assert preserved.loc[0, "naam"] == "Aanvoergebied A"
    assert preserved.geometry.iloc[0].equals(reference_area.geometry.iloc[0])
    updated = read_file(dialogs.source, layer="kunstwerkclassificaties")
    assert list(updated.punt_id) == list(points.punt_id)
    assert list(updated.bronklasse) == ["Inlaat"]
    assert list(updated.classificatie) == ["Doorlaat"]

    goals, classes = (
        initial_edition / name for name in ("doelen.gpkg", "inlaten-en-doorlaten.gpkg")
    )
    dialogs.source = goals
    assert kaart("goals-open")["active"] == active
    outputs = [analyze(completed_run, goals, classes) for _ in range(2)]
    assert outputs[0] != outputs[1]
    for output in outputs:
        water = read_file(output, layer="waterlopen")
        assert set(water.segment_id) == _segments(closed["lines"])
        assert water.loc[water.segment_id.eq(50)].geometry.iloc[0].coords[-1] == (
            7.5,
            2.5,
        )
    first, second = [
        read_file(output, layer="afvoergebied").geometry.iloc[0] for output in outputs
    ]
    assert first.equals(second)


@pytest.mark.parametrize("clear_classes", [False, True])
def test_nieuwe_scenarioversie_bewaart_de_vorige(
    completed_run, tmp_path, monkeypatch, clear_classes
):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    application = app.RunApplication(tmp_path, dialogs)

    def kaart(action: str, **values) -> dict:
        return application.dispatch("upstream-" + action, values)

    opened = kaart("open")
    proposal = kaart("goal-propose", x=7.6, y=2.75)
    goal = kaart("goal-save", token=proposal["token"], naam="Eerste", segments=[50])[
        "active"
    ]
    stuw = next(
        obj for obj in opened["objects"] if obj["properties"]["kunstwerkcode"] == "S1"
    )
    draft = kaart("class-edit", object_id=stuw["properties"]["object_id"])
    kaart("class-save", token=draft["token"], classificatie="Inlaat")

    options = {"name": "Afvoer", "root": str(tmp_path)}
    original = kaart("scenario-save", **options)
    first = Path(original["output_directory"])
    result = first / "afvoergebied.gpkg"
    result.write_bytes(b"bestaand resultaat")
    original_contents = {path: path.read_bytes() for path in first.iterdir()}

    kaart("goal-rename", doel_id=goal, naam="Tweede")
    if clear_classes:
        kaart("classes-new")
    else:
        draft = kaart("class-edit", object_id=stuw["properties"]["object_id"])
        kaart("class-save", token=draft["token"], classificatie="Doorlaat")

    launcher = importlib.import_module("runscript_tool_tests.upstream_map")
    launch = Mock(
        side_effect=lambda arguments, project, output: launcher._AnalysisProcess(
            output, Mock(), output.with_name("analyse.log")
        )
    )
    monkeypatch.setattr(launcher, "_launch_analysis", launch)
    replace = Path.replace

    def reject_script(source, target):
        if target.name == "run.bat" and target.parent.name == "afvoer-2":
            raise PermissionError("test: script is in gebruik")
        return replace(source, target)

    with monkeypatch.context() as locked:
        locked.setattr(Path, "replace", reject_script)
        with pytest.raises(PermissionError, match="script is in gebruik"):
            kaart("scenario-save", start=True, **options)
    launch.assert_not_called()
    assert not (first.parent / "afvoer-2").exists()

    saved = kaart("scenario-save", start=True, **options)
    edition = Path(saved["output_directory"])
    assert edition == first.with_name("afvoer-2")
    _, project, output = launch.call_args.args
    assert (project, output) == (tmp_path, edition / "afvoergebied.gpkg")
    assert saved["analysis_id"]
    assert read_file(edition / "doelen.gpkg", layer="doelen").naam.tolist() == [
        "Tweede"
    ]
    classes = edition / "inlaten-en-doorlaten.gpkg"
    if clear_classes:
        assert "--inlaten " not in saved["command"]
        assert not classes.exists()
    else:
        assert "--inlaten" in saved["command"]
        assert read_file(
            classes, layer="kunstwerkclassificaties"
        ).classificatie.tolist() == ["Doorlaat"]
    assert {path: path.read_bytes() for path in first.iterdir()} == original_contents


def test_analyse_start_in_eigen_console(tmp_path, monkeypatch):
    launcher = importlib.import_module("runscript_tool_tests.upstream_map")
    start = Mock()
    monkeypatch.setattr(launcher.subprocess, "Popen", start)
    output = tmp_path / "afvoergebied.gpkg"

    job = launcher._launch_analysis(
        ["pixi", "run", "afwateringseenheden"], tmp_path, output
    )

    (command,), options = start.call_args
    assert command[0] == sys.executable
    assert Path(command[1]).name == "analysis_console.py"
    assert command[2] == str(tmp_path / "analyse.log")
    assert command[3:] == [
        "pixi",
        "run",
        "afwateringseenheden",
        "--uitvoer",
        str(output),
    ]
    assert options == {
        "cwd": tmp_path,
        "creationflags": getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
    }
    assert job.process is start.return_value


def test_analyseconsole_toont_en_bewaart_uitvoer(tmp_path):
    launcher = importlib.import_module("runscript_tool_tests.upstream_map")
    console = Path(launcher.__file__).with_name("analysis_console.py")
    log = tmp_path / "analyse.log"
    command = [
        sys.executable,
        "-c",
        "import sys; print('Doel 1'); print('Fout bij doel 2', file=sys.stderr); sys.exit(7)",
    ]
    process = subprocess.run(
        [sys.executable, str(console), str(log), *command],
        capture_output=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )
    assert process.returncode == 7
    assert process.stdout.splitlines()[1:] == ["Doel 1", "Fout bij doel 2"]
    assert log.read_text(encoding="utf-8") == process.stdout


@pytest.mark.parametrize("qgis_project", [False, True])
def test_analyse_toont_voortgang_fout_log_en_qgis_uitvoer(
    completed_run, tmp_path, monkeypatch, qgis_project
):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    dialogs.destination = tmp_path / "afvoer.bat"
    application = app.RunApplication(tmp_path, dialogs)

    def kaart(action: str, **values) -> dict:
        return application.dispatch("upstream-" + action, values)

    kaart("open")
    proposal = kaart("goal-propose", x=7.6, y=2.75)
    goal = kaart("goal-save", token=proposal["token"], naam="Doel", segments=[50])[
        "active"
    ]
    launch = importlib.import_module("runscript_tool_tests.upstream_map")
    process = Mock()
    process.poll.return_value = None
    monkeypatch.setattr(
        launch,
        "_launch_analysis",
        lambda arguments, project, output: launch._AnalysisProcess(
            output, process, output.with_name("analyse.log")
        ),
    )
    saved = kaart(
        "scenario-save",
        name="Afvoer",
        root=str(tmp_path),
        start=True,
        qgis_project=qgis_project,
    )
    directory = Path(saved["output_directory"])
    (directory / "analyse.log").write_text(
        "Analyse gestopt: synthetische fout\n", encoding="utf-8"
    )
    job = {"analysis_id": saved["analysis_id"]}
    assert kaart("analysis-status", **job) == {"state": "running"}
    progress = {"done": 5, "total": 10, "elapsed": "0:00:17", "remaining": "0:00:14"}
    (directory / "analyse.log").write_text(
        "INFO [voorbereiding] 5/10 doelen verwerkt. Verstreken 0:00:17. "
        "Geschat resterend 0:00:14.\n",
        encoding="utf-8",
    )
    assert kaart("analysis-status", **job) == {"state": "running", "progress": progress}
    (directory / "analyse.log").write_text(
        "Analyse gestopt: synthetische fout\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="bovenstroomse analyse draait nog"):
        application.dispatch("update", {})
    process.poll.return_value = 1
    assert kaart("analysis-status", **job) == {
        "state": "failed",
        "error": "Analyse gestopt: synthetische fout",
        "log": str(directory / "analyse.log"),
    }

    dialogs.source = analyze(
        completed_run,
        directory / "doelen.gpkg",
        output=directory / "afvoergebied.gpkg",
    )
    process.poll.return_value = 0
    data = json.loads(json.dumps(kaart("analysis-status", **job), allow_nan=False))
    assert data.pop("state") == "complete"
    if qgis_project:
        assert data.pop("qgisCreated") is False
        dialogs.source.with_suffix(".qgz").write_bytes(b"QGIS-project")
        assert kaart("analysis-status", **job)["qgisCreated"] is True
    assert data == {"path": str(dialogs.source), "log": str(directory / "analyse.log")}
    assert kaart("selection")["goals"][0][0]["properties"]["doel_id"] == goal
    # Completion does not read result geometry: an opaque result file is enough.
    dialogs.source.write_bytes(b"Resultaatinspectie vindt in QGIS plaats")
    assert kaart("analysis-status", **job)["state"] == "complete"


def test_resultaat_gebruikt_opgeslagen_doelen_en_inlaten(
    completed_run, tmp_path, monkeypatch
):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    application = app.RunApplication(tmp_path, dialogs)
    application.dispatch("upstream-open", {})
    goals = tmp_path / "doelen.gpkg"
    classes = tmp_path / "inlaten.gpkg"
    gpd.GeoDataFrame(
        {"doel_id": ["a", "b"], "naam": ["Doel A", "Doel B"], "segment_id": [50, 60]},
        geometry=gpd.points_from_xy([7.5, 10.5], [2.5, 2.5]),
        crs="EPSG:28992",
    ).to_file(goals, layer="doelen")
    gpd.GeoDataFrame(
        {"classificatie": ["Inlaat", "Inlaat"], "kunstwerkcode": ["S1", "geen object"]},
        geometry=gpd.points_from_xy([9.5, 0.1], [2.5, 0.1]),
        crs="EPSG:28992",
    ).to_file(classes, layer="kunstwerkclassificaties")
    dialogs.source = analyze(completed_run, goals, classes, tmp_path / "resultaat.gpkg")
    assert application.dispatch(
        "upstream-scenario-edit", {"path": str(dialogs.source)}
    ) == {"loaded": True}
    processed = tmp_path / "resultaten"
    legacy_root = processed / "bovenstrooms-afvoergebied" / "test" / "basis"
    legacy_root.mkdir(parents=True)
    monkeypatch.setenv("PROCESSED_DATA_DIR", str(processed))
    scenario_root = completed_run / "bovenstrooms"
    preview = application.dispatch("upstream-scenario-preview", {})
    assert preview["name"] == "Scenario 1"
    assert Path(preview["path"]) == scenario_root / "scenario-1"
    with pytest.raises(ValueError, match="mapnaam"):
        application.dispatch("upstream-scenario-preview", {"name": "../andere-map"})

    settings = {"name": "114GMW open", "root": str(legacy_root)}
    first = application.dispatch("upstream-scenario-save", settings)
    directory = Path(first["output_directory"])
    assert directory == legacy_root / "114gmw-open"
    batch = (directory / "run.bat").read_text(encoding="utf-8")
    for filename in ("doelen.gpkg", "inlaten-en-doorlaten.gpkg", "afvoergebied.gpkg"):
        assert str(directory / filename) in batch
    assert read_file(directory / "doelen.gpkg").naam.tolist() == ["Doel A", "Doel B"]
    assert read_file(
        directory / "inlaten-en-doorlaten.gpkg"
    ).classificatie.tolist() == ["Inlaat", "Inlaat"]
    assert not (directory / "afvoergebied.gpkg").exists()
    reloaded_app = app.RunApplication(tmp_path, dialogs)
    reloaded_app.dispatch("upstream-open", {})
    dialogs.scenario_source = directory
    draft = reloaded_app.dispatch("upstream-scenario-open", {})
    assert dialogs.scenario_fallback == legacy_root
    assert draft == {"scenario": {**settings, "edition": "1"}}
    loaded = reloaded_app.dispatch("upstream-selection", {})
    assert [group[0]["properties"]["naam"] for group in loaded["goals"]] == [
        "Doel A",
        "Doel B",
    ]
    assert len(loaded["classes"]) == 2

    second = reloaded_app.dispatch("upstream-scenario-save", settings)
    assert Path(second["output_directory"]) == legacy_root / "114gmw-open-2"
    preview_next = reloaded_app.dispatch("upstream-scenario-preview", settings)
    assert Path(preview_next["path"]) == legacy_root / "114gmw-open-3"
    default_scenario = reloaded_app.dispatch("upstream-scenario-save", {})
    default_script = scenario_root / "scenario-1" / "run.bat"
    assert Path(default_scenario["path"]) == default_script
    assert default_script.is_file()
    dialogs.source = analyze(
        completed_run,
        directory / "doelen.gpkg",
        directory / "inlaten-en-doorlaten.gpkg",
        directory / "afvoergebied.gpkg",
    )
    dialogs.scenario_source = directory
    dialogs.allow_overwrite = True
    assert reloaded_app.dispatch("upstream-scenario-open", {}) == {
        "scenario": {**settings, "edition": "1"}
    }
    assert dialogs.scenario_fallback == scenario_root
    assert (directory / "afvoergebied.gpkg").is_file()

    legacy_edition = legacy_root / "oude-indeling" / "001"
    legacy_edition.mkdir(parents=True)
    copy2(directory / "afvoergebied.gpkg", legacy_edition / "afvoergebied.gpkg")
    legacy_info = read_scenario(directory)
    del legacy_info["scenariomap"]
    legacy_info.update(scenario="Oude indeling", uitvoering="001")
    (legacy_edition / "analyse.json").write_text(
        json.dumps(legacy_info), encoding="utf-8"
    )
    dialogs.scenario_source = legacy_edition.parent
    with pytest.raises(ValueError, match="inlaten-en-doorlaten.gpkg ontbreekt"):
        reloaded_app.dispatch("upstream-scenario-open", {})
    copy2(
        directory / "inlaten-en-doorlaten.gpkg",
        legacy_edition / "inlaten-en-doorlaten.gpkg",
    )
    legacy_result = reloaded_app.dispatch("upstream-scenario-open", {})["scenario"]
    assert legacy_result == {
        "name": "Oude indeling",
        "root": str(legacy_root),
        "edition": "001",
    }
    legacy_preview = application.dispatch(
        "upstream-scenario-preview", {"name": "Oude indeling", "root": str(legacy_root)}
    )
    assert Path(legacy_preview["path"]) == legacy_root / "oude-indeling-2"


def test_voltooid_scenario_herstelt_alle_classificaties_als_invoer(
    completed_run, tmp_path
):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    application = app.RunApplication(tmp_path, dialogs)
    application.dispatch("upstream-open", {})
    goals = tmp_path / "doelen.gpkg"
    classes = tmp_path / "inlaten.gpkg"
    gpd.GeoDataFrame(
        {"doel_id": ["stuw"], "nen3610id": ["NL.WBHCODE.38.Stuw.1"]},
        geometry=[None],
        crs="EPSG:28992",
    ).to_file(goals, layer="doelen")
    gpd.GeoDataFrame(
        {
            "classificatie": ["Inlaat", "Inlaat", "Doorlaat"],
            "kunstwerkcode": ["S1", "onbekend", "andere tak"],
        },
        geometry=[Point(9.5, 2.5), Point(0.1, 0.1), Point(2.5, 2.5)],
        crs="EPSG:28992",
    ).to_file(classes, layer="kunstwerkclassificaties")
    directory = tmp_path / "scenario-1"
    result = directory / "afvoergebied.gpkg"
    command = [
        sys.executable,
        "-m",
        "tools.runscript_maken.upstream_cli",
        "--bestaande-run",
        str(completed_run),
        "--waterdoelen",
        str(goals),
        "--inlaten",
        str(classes),
        "--uitvoer",
        str(result),
    ]
    completed = subprocess.run(
        command,
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert set(gpd.list_layers(result).name) >= {
        "doelen",
        "afvoergebied",
        "toegepaste_inlaten",
    }
    assert "kunstwerkclassificaties" not in set(gpd.list_layers(result).name)
    assert read_file(result, layer="doelen").kunstwerkcode.tolist() == ["S1"]
    assert read_file(result, layer="afvoergebied").kunstwerkcode.tolist() == ["S1"]

    dialogs.scenario_source = directory
    assert "scenario" in application.dispatch("upstream-scenario-open", {})
    selected = application.dispatch("upstream-selection", {})
    assert sorted(
        point["properties"]["classificatie"] for point in selected["classes"]
    ) == [
        "Doorlaat",
        "Inlaat",
        "Inlaat",
    ]


def test_doel_direct_hernoemen_opslaan_en_verwijderen(completed_run, tmp_path):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    application = app.RunApplication(tmp_path, dialogs)

    def kaart(action: str, **values) -> dict:
        return application.dispatch("upstream-" + action, values)

    kaart("open")
    proposal = kaart("goal-propose", x=7.6, y=2.75)
    active = kaart("goal-save", token=proposal["token"], naam="Doel 1", segments=[50])[
        "active"
    ]
    kaart("goal-rename", doel_id=active, naam="Stuwvak")
    dialogs.destination = tmp_path / "doelen.gpkg"
    assert kaart("goals-export") == {"path": str(dialogs.destination)}
    goals = read_file(dialogs.destination, layer="doelen")
    assert goals.naam.tolist() == ["Stuwvak"]
    assert goals.segment_id.tolist() == [50]
    kaart("goal-remove", doel_id=active)
    assert kaart("selection")["goals"] == []

    dialogs.source = dialogs.destination
    assert kaart("goals-open")["active"] == active
    assert (
        kaart("selection", active=active)["goals"][0][0]["properties"]["naam"]
        == "Stuwvak"
    )


def test_verkeerde_runkeuze_behoudt_actieve_run_en_doel(completed_run, tmp_path):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    application = app.RunApplication(tmp_path, dialogs)
    application.dispatch("upstream-open", {})
    proposal = application.dispatch("upstream-goal-propose", {"x": 7.6, "y": 2.75})
    saved = application.dispatch(
        "upstream-goal-save",
        {"token": proposal["token"], "naam": "Mijn doel", "segments": [50]},
    )

    detached = tmp_path / "afwateringseenheden.gpkg"
    copy2(completed_run / detached.name, detached)
    for path, message in (
        (completed_run / "watersysteem.gpkg", "GeoPackage"),
        (detached, "run.json"),
    ):
        dialogs.run_file = path
        with pytest.raises(ValueError, match=message):
            application.dispatch("upstream-open", {})
        assert application.dispatch("upstream-recent", {})["path"] == str(completed_run)
        selection = application.dispatch(
            "upstream-selection", {"active": saved["active"]}
        )
        assert selection["goals"][0][0]["properties"]["naam"] == "Mijn doel"

    dialogs.run_file = None
    assert application.dispatch("upstream-open", {}) == {}
    assert application.dispatch("upstream-recent", {})["path"] == str(completed_run)

    dialogs.run_file = completed_run / "afwateringseenheden.gpkg"
    assert application.dispatch("upstream-open", {})["path"] == str(completed_run)


def test_runmaker_onthoudt_laatste_run_na_herstart(
    completed_run, tmp_path, monkeypatch
):
    results = tmp_path / "datastore-resultaten"
    default_folder = results / "afwateringseenheden"
    default_folder.mkdir(parents=True)
    launcher = importlib.import_module("runscript_tool_tests.upstream_map")
    monkeypatch.setattr(launcher, "DataStore", lambda: Mock(processed_data_dir=results))
    dialogs = _Dialogs()
    dialogs.run = completed_run
    app.RunApplication(tmp_path, dialogs).dispatch("upstream-open", {})
    assert dialogs.initialdir == default_folder
    reopened = app.RunApplication(tmp_path, dialogs)
    assert reopened.dispatch("upstream-recent", {})["path"] == str(completed_run)
    reopened.dispatch("upstream-open", {})
    assert dialogs.initialdir == completed_run

    without_picker = app.RunApplication(tmp_path, object())
    assert without_picker.dispatch("upstream-open", {"use_recent": True})[
        "path"
    ] == str(completed_run)


@pytest.mark.parametrize("geometry_type", ["Point", "Unknown"])
def test_runmaker_kan_classificatieattribuut_kiezen(
    completed_run, tmp_path, geometry_type
):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    dialogs.source = tmp_path / "levering.gpkg"
    points = gpd.GeoDataFrame(
        {
            "RIBASIM": [" doorLAAT "],
            "LABEL": ["INLAAT"],
            "code": ["S1"],
            "OBJECT": ["Stuw"],
            "CODE_1": ["andere broncode"],
            "GLOBALID": ["eigen-id-leverancier"],
        },
        geometry=gpd.points_from_xy([9.5], [2.5]),
        crs="EPSG:28992",
    )
    points.to_file(
        dialogs.source, layer="Wateraanvoersysteem", geometry_type=geometry_type
    )
    points.iloc[:0].to_file(
        dialogs.source, layer="Andere punten", geometry_type="Point"
    )
    application = app.RunApplication(tmp_path, dialogs)

    def kaart(action: str, **values) -> dict:
        return application.dispatch("upstream-" + action, values)

    kaart("open")
    picker = kaart("classes-open", choose_attribute=True)
    by_name = {layer["name"]: layer["fields"] for layer in picker["layers"]}
    assert set(by_name) == {"Wateraanvoersysteem", "Andere punten"}
    assert {"RIBASIM", "LABEL", "code", "OBJECT", "CODE_1", "GLOBALID"} <= set(
        by_name["Wateraanvoersysteem"]
    )
    assert kaart("selection")["classes"] == []

    args = {"token": picker["token"], "layer": "Wateraanvoersysteem"}
    with pytest.raises(ValueError, match="Inlaat, Doorlaat of Uitlaat"):
        kaart("classes-load", **args, field="code")
    assert kaart("classes-load", **args, field="LABEL")["field"] == "LABEL"
    assert kaart("selection")["classes"][0]["properties"]["classificatie"] == "Inlaat"

    dialogs.destination = tmp_path / "genormaliseerd.gpkg"
    kaart("classes-export")
    exported = read_file(dialogs.destination, layer="kunstwerkclassificaties")
    assert exported.loc[0, "kunstwerkcode"] == "andere broncode"
    assert exported.loc[0, "nen3610id"] == "NL.WBHCODE.38.Stuw.1"
    assert exported.loc[0, "RIBASIM"] == " doorLAAT "
    assert exported.loc[0, "LABEL"] == "INLAAT"
    assert exported.loc[0, "bronlaag"] == "Wateraanvoersysteem"
    assert exported.loc[0, "classificatie"] == exported.loc[0, "bronklasse"] == "Inlaat"


@pytest.mark.parametrize(
    ("layer", "source_kind", "expected_kind"),
    [
        ("sluis", "Sluis", "sluis"),
        ("duikersifonhevel", "Duiker", "duiker/sifon/hevel"),
        ("afsluitmiddel", "Afsluitmiddel", "afsluitmiddel"),
    ],
)
def test_runmaker_koppelt_benoemd_kunstwerk_op_locatie(
    completed_run, tmp_path, layer, source_kind, expected_kind
):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    dialogs.source = tmp_path / "invoer.gpkg"
    dialogs.destination = tmp_path / "uitvoer.gpkg"
    # The source point is on a weir. A structure of the specified type lies 0.2 m away.
    gpd.GeoDataFrame(
        {"nen3610id": ["test-id"], "code": ["20301"]},
        geometry=gpd.points_from_xy([9.7], [2.5]),
        crs="EPSG:28992",
    ).to_file(completed_run / "hydamo.gpkg", layer=layer)
    gpd.GeoDataFrame(
        {
            "bron_type": [source_kind],
            "kunstwerkcode": ["20301"],
            "classificatie": ["Inlaat"],
        },
        geometry=gpd.points_from_xy([9.5], [2.5]),
        crs="EPSG:28992",
    ).to_file(dialogs.source, layer="kunstwerkclassificaties")
    application = app.RunApplication(tmp_path, dialogs)
    application.dispatch("upstream-open", {})
    for path in (dialogs.source, dialogs.destination):
        dialogs.source = path
        application.dispatch("upstream-classes-open", {})
        point = application.dispatch("upstream-selection", {})["classes"][0][
            "properties"
        ]
        assert point["kunstwerktype"] == expected_kind
        assert point["nen3610id"] == "test-id"
        assert point["bron_type"] == source_kind
        assert point["koppelstatus"] == "gekoppeld"
        assert point["beoordelingsreden"] == ""
        assert json.loads(point["passages"]) == [[50, 60]]
        if path != dialogs.destination:
            application.dispatch("upstream-classes-export", {})


@pytest.mark.parametrize("source", ["HyDAMO", "BGT"])
def test_handmatige_bronkoppeling_bewaart_type_id_en_afvoer(
    completed_run, tmp_path, source
):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    dialogs.source = tmp_path / "invoer.gpkg"
    dialogs.destination = tmp_path / "uitvoer.gpkg"
    identifier = (
        "NL.WBHCODE.38.Duikersifonhevel.41" if source == "HyDAMO" else "NL.IMGeo.G.1"
    )
    if source == "HyDAMO":
        path, layer = completed_run / "hydamo.gpkg", "duikersifonhevel"
        attributes = {"nen3610id": [identifier], "code": ["D1"]}
    else:
        path = completed_run / "berekening" / "signaalkaart" / "bgt_duikers.gpkg"
        path.parent.mkdir()
        layer = "bgt_duiker"
        attributes = {"namespace": ["NL.IMGeo"], "lokaalID": ["G.1"]}
    gpd.GeoDataFrame(
        attributes, geometry=[LineString([(6.5, 2.5), (6.6, 2.5)])], crs="EPSG:28992"
    ).to_file(path, layer=layer)
    gpd.GeoDataFrame(
        {
            "punt_id": ["bronpunt"],
            "kunstwerktype": ["stuw"],
            "kunstwerkcode": ["C1"],
            "classificatie": ["Inlaat"],
        },
        geometry=gpd.points_from_xy([6.7], [2.5]),
        crs="EPSG:28992",
    ).to_file(dialogs.source, layer="kunstwerkclassificaties")
    application = app.RunApplication(tmp_path, dialogs)

    def kaart(action, **values):
        return application.dispatch("upstream-" + action, values)

    kaart("open")
    kaart("classes-open")
    draft = kaart("class-edit", punt_id="bronpunt")
    assert draft["point"]["properties"]["passages"] == "[]"
    with pytest.raises(ValueError, match="getoonde object"):
        kaart(
            "class-save",
            token=draft["token"],
            classificatie="Inlaat",
            koppelbron=source,
            koppelid="verkeerd",
        )
    kaart(
        "class-save",
        token=draft["token"],
        classificatie="Inlaat",
        koppelbron=source,
        koppelid=identifier,
    )
    kaart("classes-export")
    dialogs.source = dialogs.destination
    kaart("classes-open")
    point = kaart("selection")["classes"][0]["properties"]
    assert point["bron_type"] == "stuw"
    assert point["bron_kunstwerkcode"] == "C1"
    assert point["kunstwerktype"] == (
        "duiker/sifon/hevel" if source == "HyDAMO" else "duiker"
    )
    assert point["nen3610id" if source == "HyDAMO" else "bgt_id"] == identifier
    assert point["classificatie"] == "Inlaat"
    assert json.loads(point["passages"]) == [[20, 40], [20, 50], [30, 40], [30, 50]]


def test_alle_stuwen_berekenen_bewaart_iedere_stuw_als_eigen_doel(
    completed_run, tmp_path
):
    hydamo = completed_run / "hydamo.gpkg"
    stuwen = gpd.GeoDataFrame(
        {
            "nen3610id": ["NL.WBHCODE.38.Stuw.2", "NL.WBHCODE.38.Stuw.3"],
            "code": ["S2", "S3"],
        },
        geometry=[Point(6.5, 2.5), Point(1.5, 4.5)],
        crs="EPSG:28992",
    )
    stuwen.to_file(hydamo, layer="stuw", mode="a")
    network = completed_run / "watersysteem.gpkg"
    connections = read_file(network, layer="hydroobject_verbinding")
    connections.loc[
        connections.van_segment.eq(50) & connections.naar_segment.eq(20),
        "kunstwerk_bron_id",
    ] = "stuw:38.Stuw.2"
    connections.to_file(network, layer="hydroobject_verbinding")

    dialogs = _Dialogs()
    dialogs.run = completed_run
    application = app.RunApplication(tmp_path, dialogs)
    application.dispatch("upstream-open", {})
    proposal = application.dispatch("upstream-goal-propose", {"x": 7.6, "y": 2.75})
    saved = application.dispatch(
        "upstream-goal-save",
        {"token": proposal["token"], "naam": "Mijn doel", "segments": [50]},
    )
    assert application.dispatch("upstream-weir-goals", {}) == {
        "count": 2,
        "excluded": [{"naam": "S3", "reden": "Geen gekoppelde aanvoertak"}],
    }
    class_draft = application.dispatch("upstream-class-edit", {"x": 2.5, "y": 2.5})
    application.dispatch(
        "upstream-class-save",
        {"token": class_draft["token"], "classificatie": "Inlaat"},
    )
    bulk = application.dispatch(
        "upstream-scenario-save",
        {"name": "Alle stuwen", "root": str(tmp_path), "all_weirs": True},
    )
    assert "pixi run --locked bovenstrooms" in bulk["command"]
    assert "--waterdoelen alle-stuwen" in bulk["command"]
    assert "--inlaten" in bulk["command"]
    assert "Alle beschikbare HyDAMO-stuwen. 2 doelen, 1 overgeslagen." in Path(
        bulk["path"]
    ).read_text(encoding="utf-8")
    selection = application.dispatch("upstream-selection", {"active": saved["active"]})
    assert [group[0]["properties"]["naam"] for group in selection["goals"]] == [
        "Mijn doel"
    ]

    directory = Path(bulk["output_directory"])
    metadata = read_scenario(directory)
    assert metadata["alle_stuwen"]
    assert not (directory / "analyse.json").exists()
    excluded = read_file(directory / "controle.gpkg", layer="overgeslagen_stuwen")
    assert excluded.naam.tolist() == ["S3"]
    assert excluded.reden.tolist() == ["Geen gekoppelde aanvoertak"]
    assert excluded.geometry.geom_type.tolist() == ["Point"]
    goals_path = directory / "doelen.gpkg"
    goals = read_file(goals_path, layer="doelen")
    assert goals.groupby("naam").segment_id.apply(list).to_dict() == {
        "S1": [50],
        "S2": [20, 30],
    }
    classes = directory / "inlaten-en-doorlaten.gpkg"
    output = analyze(
        completed_run,
        goals_path,
        classes,
        output=directory / "afvoergebied.gpkg",
        areas_only=True,
    )
    baseline = analyze(
        completed_run, goals_path, classes, output=tmp_path / "normaal.gpkg"
    )
    areas = read_file(output, layer="afvoergebied")
    regular = read_file(baseline, layer="afvoergebied")
    assert areas.geometry.geom_equals(regular.geometry).all()
    assert areas.doel_id.tolist() == regular.doel_id.tolist()
    assert areas.status.tolist() == regular.status.tolist()
    assert "bijdragen" not in set(gpd.list_layers(output).name)

    dialogs.scenario_source = directory
    dialogs.allow_overwrite = True
    opened = application.dispatch("upstream-scenario-open", {})["scenario"]
    assert "allWeirs" not in opened
    assert set(application.upstream_map.goals) == set(areas.doel_id.astype(str))
    ids = list(application.upstream_map.goals)
    application.dispatch("upstream-goal-remove", {"doel_id": ids[0]})
    application.dispatch(
        "upstream-goal-rename", {"doel_id": ids[1], "naam": "Bewerkte stuw"}
    )
    again = application.dispatch("upstream-scenario-save", {})
    assert not read_scenario(Path(again["output_directory"]))["alle_stuwen"]
    saved_goals = read_file(
        Path(again["output_directory"]) / "doelen.gpkg", layer="doelen"
    )
    assert set(saved_goals.doel_id.astype(str)) == {ids[1]}
    assert saved_goals.naam.unique().tolist() == ["Bewerkte stuw"]
    arguments = shlex.split(again["command"])
    assert arguments[arguments.index("--waterdoelen") + 1] == str(
        Path(again["output_directory"]) / "doelen.gpkg"
    )


def test_afwateringseenheden_tonen_vlakken_en_grenzen_in_kaartuitsnede(
    completed_run, tmp_path
):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    application = app.RunApplication(tmp_path, dialogs)
    application.dispatch("upstream-open", {})

    def units(bounds):
        return application.dispatch(
            "upstream-unit-boundaries", {"bounds": bounds, "metres_per_pixel": 1}
        )

    inside = units([7.2, 2.1, 8.8, 2.9])
    assert inside["lines"] == []
    assert len(inside["polygons"]) == 1
    outline, *holes = inside["polygons"][0]
    assert Polygon(outline, holes).equals(box(7.2, 2.1, 8.8, 2.9))

    crossing = units([8.2, 2.8, 8.8, 3.2])
    assert len(crossing["lines"]) == 1
    assert LineString(crossing["lines"][0]).equals(LineString([(8.2, 3), (8.8, 3)]))
    assert units([99, 99, 101, 101]) == {"lines": [], "polygons": []}


def test_achtergrondtegels_krijgen_coordinaten_in_de_runmakerkaart(
    completed_run, tmp_path
):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    application = app.RunApplication(tmp_path, dialogs)
    application.dispatch("upstream-open", {})
    viewport = {"bounds": [171000, 389000, 176000, 393000], "size": [850, 680]}
    for provider in ("streets", "aerial"):
        response = application.dispatch(
            "upstream-tiles", {"provider": provider, **viewport}
        )
        assert len(response["tiles"]) > 1
        tile = response["tiles"][0]
        high_density = application.dispatch(
            "upstream-tiles",
            {"provider": provider, **viewport, "size": [1700, 1360]},
        )
        assert high_density["tiles"][0]["z"] == tile["z"] + 1
        assert tile["z"] >= 12
        northwest, northeast, southwest = tile["corners"]
        assert northeast[0] > northwest[0]
        assert southwest[1] < northwest[1]
        assert abs(northwest[0] - viewport["bounds"][0]) < 5000
        assert abs(northwest[1] - viewport["bounds"][3]) < 5000


def test_bovenstrooms_runformulier_schrijft_heropenbaar_script(completed_run, tmp_path):
    dialogs = Mock()
    destination = tmp_path / "bovenstrooms met spaties.bat"
    dialogs.save.return_value = destination
    application = app.RunApplication(tmp_path, dialogs)
    goals = tmp_path / "eigen doelen.gpkg"
    gpd.GeoDataFrame(
        {"doel_id": ["stuw"], "segment_id": [50], "heel_segment": [True]},
        geometry=[None],
        crs="EPSG:28992",
    ).to_file(goals, layer="doelen")
    values = {
        "basis": str(completed_run),
        "targets": "file",
        "goals": str(goals),
        "inlets": "none",
        "lines": True,
        "parts": True,
        "qgis": False,
    }
    saved = application.dispatch("upstream-run-save", values)
    assert saved == {"path": str(destination), "started": False}
    dialogs.open.return_value = destination
    reopened = application.dispatch("run_load", {})["upstream"]
    assert all(reopened[key] == value for key, value in values.items())
    module = importlib.import_module("runscript_tool_tests.script")
    args = module.read_batch_commands(destination.read_text(encoding="utf-8"))[0]
    assert args[:4] == ["pixi", "run", "--locked", "bovenstrooms"]
    from afwateringseenheden.upstream_cli import _parser, _run

    output = _run(_parser().parse_args(args[4:]), project=tmp_path)
    assert output.is_file()
    assert not gpd.read_file(output, layer="afvoergebied").empty
    with pytest.raises(ValueError, match="GeoPackage met punten"):
        application.dispatch("upstream-run-save", values | {"goals": ""})


def test_verdeelpunt_maken_en_wijzigen_zonder_bron_te_overschrijven(tmp_path):
    dialogs = Mock()
    application = app.RunApplication(tmp_path, dialogs)
    first, second = tmp_path / "invoer.gpkg", tmp_path / "variant.gpkg"
    dialogs.save.return_value = first
    point = {
        "new": True,
        "code": "IN1",
        "kind": "Inlaat",
        "function": "inlaten",
        "unit": "m³/s",
        "xy": [5.65, 51.5],
        "edits": {"winter": {"value": 0}, "zomer": {"value": 0.5}},
    }
    result = application.dispatch("distribution-points-save", {"changes": [point]})
    row = result["points"][0]
    assert row["xy"] == pytest.approx(point["xy"], abs=1e-6)
    assert row["values"]["zomer_droog"]["value"] is None
    assert row["values"]["winter"]["value"] == 0
    dialogs.open.return_value = first
    assert application.dispatch("distribution-points-open", {}) == result
    dialogs.save.return_value = second
    update = {
        "new": False,
        "code": "IN1",
        "edits": {"zomer": {"value": 0.7, "original": row["values"]["zomer"]}},
    }
    changed = application.dispatch(
        "distribution-points-save", {"path": str(first), "changes": [update]}
    )
    assert changed["points"][0]["values"]["zomer"]["value"] == 0.7
    assert application.dispatch("distribution-points-open", {}) == result
    dialogs.save.return_value = tmp_path / "ongeldig.gpkg"
    with pytest.raises(ValueError, match="bestaat al"):
        application.dispatch(
            "distribution-points-save", {"path": str(first), "changes": [point]}
        )
    assert not dialogs.save.return_value.exists()


def test_runmaker_toont_bovenstrooms_runformulier(tmp_path):
    server = server_module.create_server(lambda action, values: {}, tmp_path)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(server.url, timeout=5) as response:
            start = response.read()
            assert b'id="tab-upstream"' not in start
            assert b'id="tab-production"' not in start
            assert b'<template id="rm-drainage-analysis-control">' in start
            assert b'id="rm-open-upstream"' in start
            assert b'href="upstream.html"' not in start
            assert b'id="up-run-form"' in start
            assert b'aria-controls="upstream-panel"' in start
            assert b'id="rm-back-to-layer-options"' in start
            assert b'<script type="module" src="publication.js">' in start
            header = start.split(b"</header>", 1)[0]
            assert b'id="rm-update"' in header
            assert b'id="rm-analysis-tools"' in header
            area_start = start.index(b'<section class="area-setup"')
            area = start[area_start:].split(b"</section>", 1)[0]
            assert b'id="rm-area-title"' in area
            assert b'id="rm-load"' not in area
            assert b'id="rm-load">Runscript openen' in header
            details_start = start.index(
                b'<section class="extra-panel" id="rm-run-details"'
            )
            details = start[details_start:].split(b"</section>", 1)[0]
            assert b"hidden" in details.split(b">", 1)[0]
            assert start.index(b'id="rm-run-options"') < details_start
            for control in (b"rm-output-browse", b"rm-offline"):
                assert b'id="' + control + b'"' in details
            assert b'id="rm-ahn-result"' not in details
            assert b"AHN-downloadmap" not in start
        with urlopen(server.url + "publication.js", timeout=5) as response:
            script = response.read()
            production = script.partition(b"async function showProduction(")[2]
            production = production.partition(b"\n}")[0]
            assert b'import("./workspace_tabs.js")' in production
        with urlopen(server.url + "upstream.html", timeout=5) as response:
            page = response.read()
            assert b'id="open-run"' in page
            assert b'id="choose-run"' in page
            assert b'id="show-units" type="checkbox">' in page
            assert b'id="calculate-weirs">Alle stuwen berekenen' in page
            assert b'id="result-panel"' not in page
            assert b'id="analysis-actions"' in page
            assert b'id="class-options"' in page
            assert b"Bestand beheren" not in page and b"Alle locaties" not in page
            assert b'id="classes" class="point-list"' in page
            assert b'id="class-file"' in page
            assert b'id="class-open-status"' in page
            assert b'id="class-import"' in page
            assert b'id="editor-home"' in page
            assert b'id="show-flow-direction"' not in page
            assert b'id="map-background-toggle"' in page
            assert b'id="show-map-background" type="checkbox" checked' in page
            assert b'data-icon="satellite"' in page and b'data-icon="map"' in page
            assert b'id="open-scenario"' in page.split(b"</header>", 1)[0]
            assert b"Berekend afvoergebied" not in page
            assert b'id="result-variant"' not in page
            assert b'id="close-result"' not in page
            assert b'class="legend-stuw"' in page
            assert b'class="legend-gemaal"' in page
            assert b"Aanvoerkaart openen" not in page
            assert b'id="new-goal"' not in page and b'id="add-class"' not in page
            for task in (b"goals", b"classes"):
                assert (
                    b'aria-expanded="false" aria-controls="' + task + b'-task"' in page
                )
                assert b'id="' + task + b'-task" hidden' in page
                open_file = page.index(b'id="open-' + task + b'">Bestand openen')
                choose_map = page.index(b'id="choose-' + task + b'-on-map"')
                assert (
                    page.index(b'id="' + task + b'-heading">') < open_file < choose_map
                )
                button = page[choose_map:].split(b"</button>", 1)[0]
                assert button.endswith(b">Kiezen op kaart")
            assert b"1. Afwateringseenheden laden" in page
            assert b"2. Afwateringsdoelen kiezen" in page
            assert b"3. Inlaten, doorlaten en uitlaten (optioneel)" in page
            assert b"Nieuw doel op kaart" not in page
            assert b'id="direction-hint"' not in page
            footer = page.split(b'id="analysis-actions"', 1)[1].split(b"</footer>", 1)[
                0
            ]
            assert b'id="export-goals"' in footer and b'id="export-classes"' in footer
            assert footer.index(b'id="analysis-inputs"') < footer.index(
                b'id="start-script"'
            )
            assert b'aria-describedby="analysis-inputs"' in footer
            assert b'id="inspect"' not in page and b'id="structure-goal"' not in page
            assert b'src="upstream.js"' in page
        with urlopen(server.url + "upstream.js", timeout=5) as response:
            script = response.read()
            assert b'"goal-save"' in script
            assert b"Doel bewaren" not in script and b"Locatie bewaren" not in script
        with urlopen(server.url + "file_icon.js", timeout=5) as response:
            assert b"export function addFileIcon" in response.read()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_scenario_kan_basisclassificatie_wijzigen_en_leeg_opslaan(
    completed_run, tmp_path
):
    basisbestand = completed_run / "inlaten-en-doorlaten.gpkg"
    test_afwateringseenheden_upstream._write(
        basisbestand,
        "kunstwerkclassificaties",
        {"classificatie": [" iNLaAT "], "kunstwerkcode": ["S1"]},
        [Point(9.5, 2.5)],
    )
    test_afwateringseenheden_upstream._register_classifications(completed_run)
    basisinhoud = basisbestand.read_bytes()
    dialogs = _Dialogs()
    dialogs.run = completed_run
    dialogs.allow_overwrite = True
    application = app.RunApplication(tmp_path, dialogs)

    def kaart(action: str, **values) -> dict:
        return application.dispatch("upstream-" + action, values)

    kaart("open")
    proposal = kaart("goal-propose", x=10.4, y=2.5)
    active = kaart(
        "goal-save", token=proposal["token"], naam="Uitstroom", segments=[60]
    )["active"]
    inherited = kaart("selection", active=active)
    assert _segments(inherited["lines"]) == {60}
    [inlet] = inherited["classes"]
    assert inlet["properties"]["classificatie"] == "Inlaat"

    draft = kaart("class-edit", punt_id=inlet["properties"]["punt_id"])
    kaart("class-save", token=draft["token"], classificatie="Uitlaat")
    changed = kaart("selection", active=active)
    assert _segments(changed["lines"]) == {10, 20, 30, 50, 60}
    assert [row["properties"]["classificatie"] for row in changed["classes"]] == [
        "Uitlaat"
    ]

    settings = {"name": "Kunstwerk open", "root": str(tmp_path)}
    saved = kaart("scenario-save", **settings)
    scenario = Path(saved["output_directory"])
    assert read_file(scenario / "inlaten-en-doorlaten.gpkg").classificatie.tolist() == [
        "Uitlaat"
    ]

    kaart("classes-new")
    assert kaart("selection", active=active)["classes"] == []
    empty = kaart("scenario-save", **settings)
    assert "--zonder-inlaten" in empty["command"]
    dialogs.scenario_source = Path(empty["output_directory"])
    script = Path(__file__).resolve().parents[1] / "scripts" / "afwateringseenheden.py"
    output = tmp_path / "bewust-leeg.gpkg"
    process = subprocess.run(
        [
            sys.executable,
            str(script),
            "--bestaande-run",
            str(completed_run),
            "--bovenstrooms-gebied",
            str(dialogs.scenario_source / "doelen.gpkg"),
            "--zonder-basisclassificaties",
            "--analyse-uitvoer",
            str(output),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert process.returncode == 0, process.stdout + process.stderr
    assert set(read_file(output, layer="waterlopen").segment_id) == {10, 20, 30, 50, 60}
    assert "kunstwerkclassificaties" not in gpd.list_layers(output)["name"].tolist()

    reloaded = app.RunApplication(tmp_path, dialogs)
    reloaded.dispatch("upstream-open", {})
    assert len(reloaded.dispatch("upstream-selection", {})["classes"]) == 1
    reloaded.dispatch("upstream-scenario-open", {})
    assert reloaded.dispatch("upstream-selection", {"active": active})["classes"] == []
    assert basisbestand.read_bytes() == basisinhoud


@pytest.mark.parametrize("geometry_type", ["Point", "Unknown"])
def test_runmaker_toont_classificatievelden_en_aantallen(
    completed_run, tmp_path, geometry_type
):
    source = tmp_path / "invoer.gpkg"
    test_afwateringseenheden_upstream._write(
        source,
        "waterlopen",
        {"functie": ["Inlaat"]},
        [LineString([(0, 0), (1, 1)])],
    )
    points = gpd.GeoDataFrame(
        {"functie": [" inLAAt ", "uitlaat", "Onbekend"]},
        geometry=[Point(1, 2), Point(3, 4), Point(5, 6)],
        crs="EPSG:28992",
    )
    points.to_file(
        source, layer="kunstwerken", geometry_type=geometry_type, index=False
    )
    dialogs = _Dialogs()
    dialogs.run = completed_run
    application = app.RunApplication(tmp_path, dialogs)

    inspected = application.dispatch(
        "validate_path",
        {
            "layer": "afwateringseenheden",
            "flag": "inlaten-doorlaten",
            "path": str(source),
        },
    )
    assert inspected["layers"] == [{"name": "kunstwerken", "fields": ["functie"]}]
    summary = application.dispatch(
        "classification_summary",
        {"path": str(source), "layer": "kunstwerken", "field": "functie"},
    )
    assert summary == {
        "counts": {"Inlaat": 1, "Doorlaat": 0, "Uitlaat": 1},
        "invalid": [{"reason": "Onbekende klasse: Onbekend.", "count": 1}],
    }


def test_runmaker_weigert_generieke_laag_met_lijnen(completed_run, tmp_path):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    dialogs.source = tmp_path / "invoer.gpkg"
    gpd.GeoDataFrame(
        {"functie": ["Inlaat", "Uitlaat"]},
        geometry=[Point(1, 2), LineString([(0, 0), (1, 1)])],
        crs="EPSG:28992",
    ).to_file(dialogs.source, layer="levering", geometry_type="Unknown", index=False)
    application = app.RunApplication(tmp_path, dialogs)
    application.dispatch("upstream-open", {})
    picker = application.dispatch("upstream-classes-open", {"choose_attribute": True})
    assert picker["layers"] == [{"name": "levering", "fields": ["functie"]}]
    with pytest.raises(ValueError, match="vereist punten met een geldig CRS"):
        application.dispatch(
            "upstream-classes-load",
            {"token": picker["token"], "layer": "levering", "field": "functie"},
        )
    with pytest.raises(ValueError, match="vereist punten met een geldig CRS"):
        application.dispatch(
            "classification_summary",
            {"path": str(dialogs.source), "layer": "levering", "field": "functie"},
        )
