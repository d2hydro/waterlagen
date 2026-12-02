"""Controleer kaartselectie en zelfstandig herhaalbare Runmaker-invoer."""

import importlib
import json
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from threading import Thread
from unittest.mock import Mock
from urllib.request import urlopen

import geopandas as gpd
import pytest
import test_afwateringseenheden_upstream
from shapely.geometry import LineString, Point, box
from test_runscript_browser import app, server_module

from waterlagen._geopandas import read_file
from waterlagen.afwateringseenheden.upstream import analyze


completed_run = test_afwateringseenheden_upstream.completed_run


class _Dialogs:
    def directory(
        self,
        title: str,
        *,
        initialdir: Path | None = None,
        fallback: Path | None = None,
    ) -> Path:
        self.initialdir = initialdir
        if title == "Kies een opgeslagen scenario of uitvoering":
            return self.scenario_source
        return self.run

    def open(self, title: str, pattern: str) -> Path | None:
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

    dialogs.destination = tmp_path / "afvoer.ps1"
    with pytest.raises(ValueError, match=r"als \.bat"):
        kaart("script")
    assert not (tmp_path / "afvoer.doelen.gpkg").exists()
    assert not (tmp_path / "afvoer.classificaties.gpkg").exists()

    dialogs.destination = tmp_path / "afvoer.bat"
    script = kaart("script")
    assert "--bestaande-run" in script["command"]
    assert "--kunstwerkclassificaties" in script["command"]
    assert "--analyse-uitvoer" not in script["command"]
    assert '"%~dp0afvoer.doelen.gpkg"' in dialogs.destination.read_text("utf-8")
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
        tmp_path / f"afvoer.{suffix}.gpkg" for suffix in ("doelen", "classificaties")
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
def test_runscript_overschrijven(completed_run, tmp_path, monkeypatch, clear_classes):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    dialogs.destination = tmp_path / "afvoer.bat"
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

    original = kaart("script")
    assert "--kunstwerkclassificaties" in original["command"]
    assert dialogs.confirmoverwrite is False
    script = dialogs.destination
    goals = tmp_path / "afvoer.doelen.gpkg"
    classes = tmp_path / "afvoer.classificaties.gpkg"
    result = tmp_path / "bovenstrooms-bestaand.gpkg"
    result.write_bytes(b"bestaand resultaat")
    original_contents = {
        path: path.read_bytes() for path in (script, goals, classes, result)
    }

    kaart("goal-rename", doel_id=goal, naam="Tweede")
    if clear_classes:
        kaart("classes-new")
    else:
        draft = kaart("class-edit", object_id=stuw["properties"]["object_id"])
        kaart("class-save", token=draft["token"], classificatie="Doorlaat")

    launcher = importlib.import_module("runscript_tool_tests.upstream_map")
    launch = Mock(
        side_effect=lambda arguments, project, script, output: (
            launcher._AnalysisProcess(script, output, Mock(), BytesIO())
        )
    )
    monkeypatch.setattr(launcher, "_launch_analysis", launch)
    dialogs.allow_overwrite = False
    assert kaart("script", start=True) == {}
    launch.assert_not_called()
    assert all(
        path.name in dialogs.overwrite_detail for path in (script, goals, classes)
    )
    assert ("(verwijderen)" in dialogs.overwrite_detail) == clear_classes
    assert {path: path.read_bytes() for path in original_contents} == original_contents

    dialogs.allow_overwrite = True
    replace = Path.replace

    def reject_script(source, target):
        if target == script:
            raise PermissionError("test: script is in gebruik")
        return replace(source, target)

    with monkeypatch.context() as locked:
        locked.setattr(Path, "replace", reject_script)
        with pytest.raises(PermissionError, match="script is in gebruik"):
            kaart("script", start=True)
    launch.assert_not_called()
    assert {path: path.read_bytes() for path in original_contents} == original_contents

    saved = kaart("script", start=True)
    launch.assert_called_once()
    _, project, saved_script, output = launch.call_args.args
    assert (project, saved_script) == (tmp_path, script)
    assert saved["analysis_id"] == output.stem
    assert read_file(goals, layer="doelen").naam.tolist() == ["Tweede"]
    if clear_classes:
        assert "--kunstwerkclassificaties" not in saved["command"]
        assert not classes.exists()
    else:
        assert "--kunstwerkclassificaties" in saved["command"]
        classified = read_file(classes, layer="kunstwerkclassificaties")
        assert classified.classificatie.tolist() == ["Doorlaat"]
    assert result.read_bytes() == original_contents[result]


def test_afvoergebied_wordt_op_de_kaart_geopend(completed_run, tmp_path, monkeypatch):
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
    log = BytesIO(b"Analyse gestopt: synthetische fout\n")
    monkeypatch.setattr(
        launch,
        "_launch_analysis",
        lambda arguments, project, script, output: launch._AnalysisProcess(
            script, output, process, log
        ),
    )
    saved = kaart("script", start=True)
    job = {"analysis_id": saved["analysis_id"]}
    assert kaart("analysis-status", **job) == {"state": "running"}
    process.poll.return_value = 1
    assert kaart("analysis-status", **job) == {
        "state": "failed",
        "error": "Analyse gestopt: synthetische fout",
    }

    dialogs.source = analyze(
        completed_run,
        tmp_path / "afvoer.doelen.gpkg",
        output=tmp_path / (saved["analysis_id"] + ".gpkg"),
    )
    process.poll.return_value = 0
    data = json.loads(json.dumps(kaart("analysis-status", **job), allow_nan=False))
    assert data.pop("state") == "complete"
    opened = json.loads(json.dumps(kaart("analysis-open"), allow_nan=False))
    assert opened == data
    assert opened["canEdit"] is True
    assert data["path"] == str(dialogs.source)
    assert len(data["areas"]) == 1
    assert data["areas"][0]["properties"]["doel_id"] == goal
    assert data["goals"][0]["properties"] == {"doel_id": goal, "naam": "Doel"}
    assert data["classes"] == [] and data["inputsKnown"]
    area = read_file(dialogs.source, layer="afvoergebied")
    assert data["bounds"] == area.total_bounds.tolist()
    assert data["areas"][0]["geometry"]["type"] == "MultiPolygon"
    assert kaart("selection")["goals"][0][0]["properties"]["doel_id"] == goal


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
    data = application.dispatch("upstream-analysis-open", {})
    assert [g["properties"]["naam"] for g in data["goals"]] == ["Doel A", "Doel B"]
    used, skipped = data["classes"]
    assert used["properties"]["koppelstatus"] == "gekoppeld"
    assert used["geometry"]["coordinates"] == [9.5, 2.5]
    assert skipped["properties"]["koppelstatus"] == "te beoordelen"
    assert skipped["properties"]["passages"] == "[]"
    assert application.dispatch("upstream-selection", {})["goals"] == []

    scenario_root = tmp_path / "resultaten"
    scenario_root.mkdir()
    monkeypatch.setenv("PROCESSED_DATA_DIR", str(scenario_root))
    preview = application.dispatch("upstream-scenario-preview", {})
    assert preview["name"] == "Scenario 1"
    assert (
        Path(preview["path"])
        == scenario_root
        / "bovenstrooms-afvoergebied"
        / "test"
        / "basis"
        / "scenario-1"
        / "001"
    )
    with pytest.raises(ValueError, match="mapnaam"):
        application.dispatch("upstream-scenario-preview", {"name": "../andere-map"})

    assert data["canEdit"]
    assert application.dispatch("upstream-scenario-edit", {"path": data["path"]}) == {
        "loaded": True
    }
    settings = {"name": "114GMW open", "root": str(scenario_root)}
    first = application.dispatch("upstream-scenario-save", settings)
    directory = Path(first["output_directory"])
    assert directory == scenario_root / "114gmw-open" / "001"
    for filename in ("doelen.gpkg", "inlaten-en-doorlaten.gpkg", "afvoergebied.gpkg"):
        assert f'"%~dp0{filename}"' in (directory / "run.bat").read_text(
            encoding="utf-8"
        )
    assert read_file(directory / "doelen.gpkg").naam.tolist() == ["Doel A", "Doel B"]
    assert read_file(
        directory / "inlaten-en-doorlaten.gpkg"
    ).classificatie.tolist() == ["Inlaat", "Inlaat"]
    assert not (directory / "afvoergebied.gpkg").exists()
    reloaded_app = app.RunApplication(tmp_path, dialogs)
    reloaded_app.dispatch("upstream-open", {})
    dialogs.scenario_source = directory.parent
    draft = reloaded_app.dispatch("upstream-scenario-open", {})
    assert draft == {"scenario": {**settings, "edition": "001"}}
    loaded = reloaded_app.dispatch("upstream-selection", {})
    assert [group[0]["properties"]["naam"] for group in loaded["goals"]] == [
        "Doel A",
        "Doel B",
    ]
    assert len(loaded["classes"]) == 2

    second = reloaded_app.dispatch("upstream-scenario-save", settings)
    assert Path(second["output_directory"]).name == "002"
    assert reloaded_app.dispatch("upstream-scenario-preview", settings)[
        "path"
    ].endswith("003")
    dialogs.source = analyze(
        completed_run,
        directory / "doelen.gpkg",
        directory / "inlaten-en-doorlaten.gpkg",
        directory / "afvoergebied.gpkg",
    )
    reopened = application.dispatch("upstream-analysis-open", {})
    assert reopened["title"] == "114GMW open · uitvoering 001"
    assert reopened["scenario"] == {**settings, "edition": "001"}
    dialogs.scenario_source = directory
    assert reloaded_app.dispatch("upstream-scenario-open", {}) == {"result": reopened}
    assert (directory / "afvoergebied.gpkg").is_file()

    # A standalone area has no record of the inputs used.
    dialogs.source = tmp_path / "oud.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)], crs="EPSG:28992").to_file(
        dialogs.source, layer="afvoergebied"
    )
    old = application.dispatch("upstream-analysis-open", {})
    assert len(old["areas"]) == 1
    assert not old["inputsKnown"] and old["classes"] == [] and old["goals"] == []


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

    for path, message in (
        (completed_run / "watersysteem.gpkg", "GeoPackage"),
        (completed_run.parent, "run.json"),
    ):
        dialogs.run = path
        with pytest.raises(ValueError, match=message):
            application.dispatch("upstream-open", {})
        assert application.dispatch("upstream-recent", {})["path"] == str(completed_run)
        selection = application.dispatch(
            "upstream-selection", {"active": saved["active"]}
        )
        assert selection["goals"][0][0]["properties"]["naam"] == "Mijn doel"

    dialogs.run = completed_run
    assert application.dispatch("upstream-open", {})["path"] == str(completed_run)


def test_runmaker_onthoudt_laatste_run_na_herstart(completed_run, tmp_path):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    app.RunApplication(tmp_path, dialogs).dispatch("upstream-open", {})
    assert dialogs.initialdir is None
    reopened = app.RunApplication(tmp_path, dialogs)
    assert reopened.dispatch("upstream-recent", {})["path"] == str(completed_run)
    reopened.dispatch("upstream-open", {})
    assert dialogs.initialdir == completed_run

    without_picker = app.RunApplication(tmp_path, object())
    assert without_picker.dispatch("upstream-open", {"use_recent": True})[
        "path"
    ] == str(completed_run)


def test_runmaker_kan_classificatieattribuut_kiezen(completed_run, tmp_path):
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
    points.to_file(dialogs.source, layer="Wateraanvoersysteem")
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


def test_runmaker_link_opent_analysekaart(tmp_path):
    server = server_module.create_server(lambda action, values: {}, tmp_path)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(server.url, timeout=5) as response:
            start = response.read()
            assert b'href="upstream.html"' in start
            assert b'aria-controls="production-panel"' in start
            assert b'aria-controls="upstream-panel"' in start
            assert b'src="workspace_tabs.js"' in start
            header = start.split(b"</header>", 1)[0]
            assert b'id="rm-update"' in header
            assert b'id="rm-analysis-tools"' in header
            area_start = start.index(b'<section class="area-setup"')
            area = start[area_start:].split(b"</section>", 1)[0]
            assert area.index(b'id="rm-load"') < area.index(b'id="rm-area-title"')
            assert b"Bestaande run laden" in area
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
        with urlopen(server.url + "upstream.html", timeout=5) as response:
            page = response.read()
            assert b'id="open-run"' in page
            assert b'id="choose-run"' in page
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
            assert (
                b'id="analysis-area-toggle"><input id="show-analysis-area" type="checkbox">'
                in page
            )
            assert b'id="result-variant"' not in page
            assert b'id="show-analysis-area"' in page
            assert b'class="legend-stuw"' in page
            assert b'class="legend-gemaal"' in page
            assert b"Aanvoerkaart openen" not in page
            assert b'id="new-goal"' not in page and b'id="add-class"' not in page
            for task in (b"goals", b"classes"):
                assert (
                    b'aria-expanded="false" aria-controls="' + task + b'-task"' in page
                )
                assert b'id="' + task + b'-task" hidden' in page
            assert b"Klik op de kaart om punten toe te voegen." in page
            assert b"Nieuw doel op kaart" not in page
            assert b'id="direction-hint"' not in page
            assert b'id="open-goals"' in page and b'id="open-classes"' in page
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


def test_aanvoerreferentie_is_alleen_kaartlaag(completed_run, tmp_path):
    dialogs = _Dialogs()
    dialogs.run = completed_run
    dialogs.source = tmp_path / "aanvoerreferentie.gpkg"
    areas = gpd.GeoDataFrame(geometry=[box(1, 1, 4, 4)], crs="EPSG:28992")
    directions = gpd.GeoDataFrame(
        geometry=[LineString([(1, 2), (3, 5)])], crs="EPSG:28992"
    )
    areas.to_file(dialogs.source, layer="gebieden")
    directions.to_file(dialogs.source, layer="richting")
    application = app.RunApplication(tmp_path, dialogs)

    def kaart(action: str, **values) -> dict:
        return application.dispatch("upstream-" + action, values)

    kaart("open")
    proposal = kaart("goal-propose", x=7.6, y=2.75)
    active = kaart("goal-save", token=proposal["token"], naam="Punt", segments=[50])[
        "active"
    ]
    before = kaart("selection", active=active)
    options = kaart("reference-open")
    assert options["areas"] == ["gebieden"]
    assert options["directions"] == ["richting"]
    with pytest.raises(ValueError, match="aanvoerscenario"):
        kaart("reference-load", areas="gebieden")
    loaded = kaart(
        "reference-load",
        areas="gebieden",
        directions="richting",
        scenario="Gemiddelde zomer 2010–2013",
    )
    assert loaded["scenario"] == "Gemiddelde zomer 2010–2013"
    assert loaded["source"] == str(dialogs.source)
    assert loaded["areas"][0]["geometry"]["type"] == "Polygon"
    assert loaded["directions"][0]["geometry"]["coordinates"] == [[1, 2], [3, 5]]
    assert kaart("selection", active=active) == before

    dialogs.destination = tmp_path / "referentietest.bat"
    assert str(dialogs.source) not in kaart("script")["command"]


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
    assert "--zonder-basisclassificaties" in empty["command"]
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


def test_runmaker_toont_classificatievelden_en_aantallen(completed_run, tmp_path):
    source = tmp_path / "invoer.gpkg"
    test_afwateringseenheden_upstream._write(
        source,
        "waterlopen",
        {"functie": ["Inlaat"]},
        [LineString([(0, 0), (1, 1)])],
    )
    test_afwateringseenheden_upstream._write(
        source,
        "kunstwerken",
        {"functie": [" inLAAt ", "uitlaat", "Onbekend"]},
        [Point(1, 2), Point(3, 4), Point(5, 6)],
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
