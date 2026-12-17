"""Toets de afbakening, bediening en selectie van afwateringsdeelgebieden."""

import os
import subprocess
import sys
from collections import defaultdict
from hashlib import sha256
from unittest.mock import Mock
from zipfile import ZipFile

import geopandas as gpd
import pyogrio
import pytest
from afwateringseenheden import WatersysteemResult, qgis_project, write_watersysteem
from afwateringseenheden.extra_goals import split_at_extra_goals
from afwateringseenheden.model import SEGMENTS_LAYER, UNITS_LAYER, append_model_data
from afwateringseenheden.subareas import (
    CONTROL_LAYERS,
    SUBAREAS,
    SUBAREA_FILE,
    WATERWAY_MEMBERSHIP,
    _first_points,
    _layers,
    _overlaps,
    calculate_subareas,
)
from shapely.geometry import LineString, Point, box
from test_afwateringseenheden_watersysteem import _segmenten
from test_runscript_maken import REPOSITORY

from runscript_tool_tests.drainage_design import _commands, _review_model_inputs
from runscript_tool_tests.drainage_results import read_selection
from runscript_tool_tests.drainage_runfile import encode_form, read_form
from runscript_tool_tests.run_execution import _input_digest, execute


@pytest.mark.parametrize(
    ("graph", "stops", "hectares", "expected"),
    [
        (
            {1: {2}, 2: {3}, 3: {4}, 4: set()},
            {1: {"A"}, 2: {"B"}, 3: {"C"}},
            [80, 30, 20, 7],
            {"A": 80, "B": 30, "C": 20},
        ),
        (
            {1: {2}, 2: {3}, 3: {4}, 4: set()},
            {1: {"A"}, 3: {"C"}},
            [80, 30, 20, 7],
            {"A": 80, "C": 50},
        ),
        (
            {1: {3}, 2: {4}, 3: {5}, 4: {5}, 5: set()},
            {1: {"A"}, 2: {"B"}, 5: {"C"}},
            [1, 1, 20, 30, 10],
            {"A": 1, "B": 1, "C": 60},
        ),
        ({1: {2, 3}, 2: {4}, 3: {4}, 4: set()}, {4: {"C"}}, [40, 10, 15, 2], {"C": 67}),
    ],
)
def test_local_areas(graph, stops, hectares, expected):
    receivers, upper, loops = _first_points(graph, stops)
    units = gpd.GeoDataFrame(
        {"segment_id": list(graph)},
        geometry=[
            box(i * 100, 0, i * 100 + 100, ha * 100) for i, ha in enumerate(hectares)
        ],
        crs=28992,
    )
    areas, _, _ = _layers(units, [], receivers, upper, defaultdict(list))
    assert (
        areas.set_index("benedenstroomse_punten").oppervlakte_ha.to_dict() == expected
    )
    assert not loops
    if expected["C"] == 60:
        assert areas.iloc[-1].bovenstroomse_punten == "A, B"
    if expected["C"] == 50:
        assert areas.iloc[-1].bovenstroomse_punten == "A"
        assert areas.bovenstroomse_punten.isna().iloc[0]


@pytest.mark.parametrize("targets", [(), ("A",), ("A", "B")])
def test_loop_exits(targets):
    graph = {1: {2}, 2: {3}, 3: {1, 4, 5}, 4: set(), 5: set()}
    receivers, _, loops = _first_points(
        graph, {i: {name} for i, name in enumerate(targets, 4)}
    )
    assert all(receivers[segment] == targets for segment in (1, 2, 3))
    assert loops == ([] if targets else [[1, 2, 3]])


def _model(folder, extra=None, *, source_weir=False):
    # Veertig hectare vóór de splitsing, 10 en 15 ha op de eigen takken.
    lines = _segmenten(
        ["s", "a", "b", "out-a", "out-b"],
        [
            LineString([(-100, 0), (0, 0)]),
            LineString([(0, 0), (100, 0)]),
            LineString([(0, 0), (0, 100)]),
            LineString([(100, 0), (200, 0)]),
            LineString([(0, 100), (0, 200)]),
        ],
    ).assign(afwateringsdoel=True, brandgeschikt=True)
    links = gpd.GeoDataFrame(
        {
            "van_segment_key": ["s", "s", "a", "b"],
            "naar_segment_key": ["a", "b", "out-a", "out-b"],
            "van_bron_id": ["s", "s", "a", "b"],
            "naar_bron_id": ["a", "b", "out-a", "out-b"],
            "objecttype": [None, None, "stuw", "stuw"],
            "punt_bron_id": [None, None, "stuw:1", "stuw:2"],
            "punt_code": [None, None, "A", "B"],
            "punt_naam": [None, None, "A", "B"],
            "waterbeheercode": [None, None, "38", "38"],
        },
        geometry=[Point(0, 0), Point(0, 0), Point(100, 0), Point(0, 100)],
        crs=28992,
    )
    if source_weir:
        # Twee uitgaande takken vanaf X. De tweede tak heeft geen ontvanger.
        lines.loc[len(lines)] = {
            "segment_key": "extra",
            "bron_id": "extra",
            "afwateringsdoel": True,
            "brandgeschikt": True,
            "geometry": LineString([(-100, 0), (-100, 100)]),
        }
        links.loc[len(links)] = {
            "van_segment_key": "s",
            "naar_segment_key": "extra",
            "van_bron_id": "s",
            "naar_bron_id": "extra",
            "objecttype": "stuw",
            "punt_bron_id": "stuw:3",
            "punt_code": "X",
            "punt_naam": "X",
            "waterbeheercode": "38",
            "geometry": Point(-100, 0),
        }
        lines = gpd.GeoDataFrame(lines, geometry="geometry", crs=28992)
        links = gpd.GeoDataFrame(links, geometry="geometry", crs=28992)
    segments = lines
    if extra is not None:
        segments, links, findings = split_at_extra_goals(lines, links, extra)
        assert findings.empty
    network = write_watersysteem(
        hydroobject_primair=lines,
        hydroobject_secundair=lines.iloc[:0],
        watersysteem=WatersysteemResult(segments, links),
        output_path=folder / "netwerk.gpkg",
    )
    numbered = gpd.read_file(network, layer=SEGMENTS_LAYER)
    units = {
        "s": box(-400, 0, 0, 1000),
        "s.1": box(-400, 0, -140, 1000),
        "s.2": box(-140, 0, 0, 1000),
        "a": box(0, 0, 100, 1000),
        "b": box(100, 0, 250, 1000),
    }
    model = folder / "afwateringseenheden.gpkg"
    rows = numbered.loc[numbered.segment_key.isin(units)]
    gpd.GeoDataFrame(
        rows[["segment_id", "segment_key"]],
        geometry=[units[key] for key in rows.segment_key],
        crs=28992,
    ).to_file(model, layer=UNITS_LAYER)
    append_model_data(
        model,
        network,
        box(-1000, -100, 1000, 2000),
        {
            "area_name": "Testgebied",
            "scope": "testgebied",
            "run_id": "basis",
            "created": "2026-12-15T00:00:00Z",
            "software_version": "1.0.0",
            "inputs": {},
            "source_versions": {},
            "parameters": {
                "crs": "EPSG:28992",
                "resolution_m": 2,
                "max_segment_length_m": 500,
            },
        },
    )
    return model


def test_split_cli_and_controls(tmp_path):
    model = _model(tmp_path)
    original = model.read_bytes()
    command = [
        sys.executable,
        "-m",
        "afwateringseenheden.subareas_cli",
        "--bestaande-run",
        str(tmp_path),
    ]
    invalid = subprocess.run(
        [*command, "--met-stuwen"], capture_output=True, text=True, check=False
    )
    assert invalid.returncode == 2 and "--met-stuwen" in invalid.stderr
    assert not (tmp_path / SUBAREAS).exists()
    subprocess.run(command, check=True)
    assert model.read_bytes() == original
    assert not (tmp_path / "afwateringsgebieden").exists()
    target = tmp_path / SUBAREAS / SUBAREA_FILE
    areas = gpd.read_file(target, layer=SUBAREAS)
    points = gpd.read_file(target, layer="afwateringspunten")
    assert set(dict(pyogrio.list_layers(target))) == {
        SUBAREAS,
        "afwateringspunten",
        WATERWAY_MEMBERSHIP,
    }
    waterways = pyogrio.read_dataframe(target, layer=WATERWAY_MEMBERSHIP)
    assert waterways.set_index("segment_id").deelgebied_id.to_dict() == {
        1: 2,
        2: 1,
        3: 3,
    }
    assert areas.set_index("benedenstroomse_punten").oppervlakte_ha.to_dict() == {
        "A": 10,
        "B": 15,
        "A, B": 40,
    }
    assert areas.geometry.union_all().area / 1e4 == 65
    assert areas.bovenstroomse_punten.isna().all()
    assert points.set_index("code").oppervlakte_ha.to_dict() == {"A": 50, "B": 55}
    assert points.set_index("code").deelgebied_ids.to_dict() == {
        "A": "1, 2",
        "B": "2, 3",
    }
    checks = target.with_name("controle.gpkg")
    assert set(dict(pyogrio.list_layers(checks))) == set(CONTROL_LAYERS)
    assert len(gpd.read_file(checks, layer="gedeelde_deelgebieden")) == 1
    assert gpd.read_file(checks, layer="overlappende_deelgebieden").empty
    areas.at[0, "geometry"] = areas.geometry.iloc[1]
    assert len(_overlaps(areas)) == 1
    with pytest.raises(ValueError, match="nieuw uitvoer"):
        calculate_subareas(model)
    with pytest.raises(ValueError, match="eigen puntenbestand"):
        calculate_subareas(model, layer="punten", output=tmp_path / "test.gpkg")


@pytest.mark.parametrize("x", [-100, -90])
def test_source_point_bounds_shared_area_without_receiving_it(tmp_path, x):
    model = _model(tmp_path)
    source = tmp_path / "punten.gpkg"
    gpd.GeoDataFrame(
        {"code": ["X", "A", "B"]},
        geometry=[Point(x, 0), Point(100, 0), Point(0, 100)],
        crs=28992,
    ).to_file(source, layer="punten")
    result = calculate_subareas(model, source)
    punten = gpd.read_file(result, layer="afwateringspunten")
    gebieden = gpd.read_file(result, layer="afwateringsdeelgebieden")
    shared = gebieden.loc[gebieden.benedenstroomse_punten == "A, B"].iloc[0]
    assert shared.bovenstroomse_punten == "X", shared.bovenstroomse_punten
    assert shared.oppervlakte_ha == 40
    assert gebieden.oppervlakte_ha.sum() == 65
    assert punten.set_index("code").oppervlakte_ha.to_dict() == {
        "X": 0,
        "A": 50,
        "B": 55,
    }
    assert punten.set_index("code").loc["X"].geometry == Point(-100, 0)


def test_obsolete_source_requires_a_new_choice(tmp_path):
    run = {
        "name": "oud",
        "points": [],
        "groups": [],
        "basis": str(_model(tmp_path / "input")),
        "analyses": {
            "sets": [],
            "subareas": {"source": "aanvullen", "path": "oud.gpkg"},
        },
        "scenarios": [],
        "discharge": {},
    }
    form = {"run": run, "production": {"output_root": str(tmp_path)}, "when": "analyse"}
    with pytest.raises(ValueError, match="Alle stuwen of Eigen puntenbestand"):
        _commands(Mock(project=REPOSITORY), form)


def test_weir_at_source_marks_downstream_area(tmp_path):
    model = _model(tmp_path, source_weir=True)
    result = calculate_subareas(model)
    areas = gpd.read_file(result, layer=SUBAREAS)
    shared = areas.loc[areas.benedenstroomse_punten == "A, B"].iloc[0]
    assert shared.bovenstroomse_punten == "X"
    assert shared.oppervlakte_ha == 40
    assert areas.oppervlakte_ha.sum() == 65


def test_extra_goals_and_later_snap(tmp_path):
    model = _model(tmp_path)
    source = tmp_path / "punten.gpkg"
    points = gpd.GeoDataFrame(
        {
            "code": ["C", "D", "E", "F", "G"],
            "type": ["gemaal", "duiker", "stuw", "stuw", "punt"],
        },
        geometry=[
            Point(-35, 2),
            Point(-35, 2.01),
            Point(-50, 0),
            Point(100, 0),
            Point(100, 0),
        ],
        crs=28992,
    )
    points.to_file(source, layer="punten")
    target = calculate_subareas(model, source)
    checks = target.with_name("controle.gpkg")
    assert set(gpd.read_file(checks, layer="ongekoppelde_punten").punt_id) == {"D", "E"}
    assert len(gpd.read_file(checks, layer="dubbele_punten")) == 1
    shifted = gpd.read_file(checks, layer="verschoven_punten").iloc[0]
    assert shifted.geometry == Point(-35, 2)
    assert shifted.langs_waterloop_m == 35 and shifted.afstand_waterloop_m == 2
    assert shifted.gekozen_x == 0
    assert set(gpd.read_file(target, layer="afwateringspunten").code) == {"C", "F", "G"}
    review = _review_model_inputs(
        model,
        {"analyses": {"subareas": {"source": "puntenbestand", "path": str(source)}}},
    )
    assert "35 m" in " ".join(review["sets"])
    assert "Waternetwerk" in " ".join(review["sets"])
    cut = _model(tmp_path / "extra", points.iloc[:1])
    target = calculate_subareas(cut, source)
    result = gpd.read_file(target, layer="afwateringspunten").set_index("code")
    assert "C" in result.index
    assert {"A", "B"}.isdisjoint(result.index)
    assert result.loc["C"].geometry == Point(-35, 0)
    assert result.loc["C"].oppervlakte_ha == 26


def test_distribution_does_not_split_shared_area(tmp_path, monkeypatch):
    from afwateringseenheden.management_input import create_management_input
    from test_management_input import _write_points
    from runscript_tool_tests import drainage_project

    monkeypatch.setattr(drainage_project, "publish_run_project", Mock())
    model = _model(tmp_path / "input")
    distribution = create_management_input(
        tmp_path / "waterverdeling.gpkg", scenarios=("winter",)
    )
    points = [
        {
            "code": name,
            "classificatie": "doorlaat",
            "functie": "verdelen",
            "eenheid": "%",
            "winter": percent,
            "van_waterloop": "s",
            "naar_waterloop": name,
            "geometry": Point(0, 0),
        }
        for name, percent in [("a", 70), ("b", 30)]
    ]
    _write_points(distribution, points)
    run = {
        "name": "verdeling",
        "basis": str(model),
        "source": str(distribution),
        "wvSaved": True,
        "points": [
            {
                "klass": "doorlaat",
                "code": p["code"],
                "vals": {"winter": {"v": p["winter"]}},
            }
            for p in points
        ],
        "groups": [],
        "scenarios": [{"code": "winter", "calc": False}],
        "analyses": {"sets": [], "subareas": {"source": "alle-stuwen"}},
        "discharge": {},
    }
    form = {"run": run, "production": {"output_root": str(tmp_path)}, "when": "analyse"}
    (command,) = _commands(Mock(project=REPOSITORY), form)
    assert "--waterverdeling" not in command and "--kies-scenario" not in command
    content = encode_form(form, snapshot=True)
    execute(content, sha256(content).hexdigest(), _input_digest(form), REPOSITORY)
    target = (
        tmp_path / "afwateringseenheden/testgebied/verdeling" / SUBAREAS / SUBAREA_FILE
    )
    areas = gpd.read_file(target, layer=SUBAREAS)
    assert areas.set_index("benedenstroomse_punten").oppervlakte_ha.to_dict() == {
        "A": 10,
        "B": 15,
        "A, B": 40,
    }


@pytest.mark.parametrize("own_points", [False, True])
@pytest.mark.parametrize("selection", ["*", ["winter", "zomer"]])
def test_one_source_selected_scenarios(tmp_path, monkeypatch, own_points, selection):
    from runscript_tool_tests import drainage_project
    from runscript_tool_tests.drainage_design import area_sets

    monkeypatch.setattr(drainage_project, "publish_run_project", Mock())
    model = _model(tmp_path / "input")
    settings = {
        "name": "doelen",
        "id": "keuze",
        "source": "alle-stuwen",
        "scenario": selection,
        "withLines": True,
    }
    if own_points:
        path = tmp_path / "eigen.gpkg"
        gpd.GeoDataFrame({"code": ["X"]}, geometry=[Point(100, 0)], crs=28992).to_file(
            path, layer="meetpunten"
        )
        settings.update(source="puntenbestand", path=str(path), layer="meetpunten")
    run = {
        "name": "meerdere",
        "basis": str(model),
        "points": [],
        "groups": [],
        "scenarios": [
            {
                "code": code,
                "calc": False,
                "available": code != "alles_open" or selection != "*",
            }
            for code in ("zomer", "winter", "alles_open", "inlaten_dicht")
        ],
        "analyses": {"sets": [settings], "subareas": {"source": "alle-stuwen"}},
        "discharge": {},
    }
    form = {"run": run, "production": {"output_root": str(tmp_path)}, "when": "analyse"}
    with pytest.raises(ValueError, match="Maak eerst|Kies minstens één"):
        area_sets(run | {"scenarios": []})
    selected = area_sets(run)
    assert [s["scenario"] for s in selected] == ["zomer", "winter"]
    assert len({s["id"] for s in selected}) == 2
    assert (
        area_sets(run | {"scenarios": list(reversed(run["scenarios"]))})
        == selected[::-1]
    )
    commands = _commands(Mock(project=REPOSITORY), form)
    assert len(commands) == 3
    assert "--kies-scenario" not in commands[0]
    content = encode_form(form, snapshot=True)
    digest = _input_digest(form)
    execute(content, sha256(content).hexdigest(), digest, REPOSITORY)
    folder = tmp_path / "afwateringseenheden/testgebied/meerdere"
    assert (folder / SUBAREAS / SUBAREA_FILE).is_file()
    assert (
        read_form(folder / "run.toml")["run"]["analyses"]["sets"][0]["scenario"]
        == selection
    )
    files = sorted((folder / "afwateringsgebieden").glob("*.gpkg"))
    assert [p.stem for p in files] == ["doelen-winter", "doelen-zomer"]
    for path in files:
        assert gpd.read_file(path, layer="scenario").scenario.tolist() == [
            path.stem.split("-")[1]
        ]
        assert len(gpd.read_file(path, layer="doelen")) == (1 if own_points else 2)
        assert "waterlopen" in dict(pyogrio.list_layers(path))
    assert read_selection(folder)["status"] == "voltooid"


def test_own_points_reuse_without_active_scenario(tmp_path, monkeypatch):
    from runscript_tool_tests import drainage_project

    monkeypatch.setattr(drainage_project, "publish_run_project", Mock())
    model = _model(tmp_path / "input")
    path = tmp_path / "meetpunten.gpkg"
    points = gpd.GeoDataFrame(
        {"code": ["Z"], "type": ["meetpunt"]}, geometry=[Point(100, 0)], crs=28992
    )
    points.to_file(path, layer="meetpunten")
    run = {
        "name": "vrij",
        "basis": str(model),
        "points": [],
        "groups": [],
        "scenarios": [{"code": "winter", "available": False, "calc": True}],
        "analyses": {
            "sets": [],
            "subareas": {"source": "puntenbestand", "path": str(path)},
        },
        "discharge": {},
    }
    form = {"run": run, "production": {"output_root": str(tmp_path)}, "when": "analyse"}
    content = encode_form(form, snapshot=True)
    inputs = _input_digest(form)
    folder = tmp_path / "afwateringseenheden/testgebied/vrij"
    execute(content, sha256(content).hexdigest(), inputs, REPOSITORY)
    target = folder / SUBAREAS / SUBAREA_FILE
    control = target.with_name("controle.gpkg")
    assert set(gpd.read_file(target, layer="afwateringspunten").code) == {"Z"}
    assert not (folder / "afwateringsgebieden").exists()
    assert not (folder / "stationaire_afvoer").exists()
    before = [file.stat().st_mtime_ns for file in (target, control)]
    execute(content, sha256(content).hexdigest(), inputs, REPOSITORY)
    assert [file.stat().st_mtime_ns for file in (target, control)] == before
    points.assign(code="Y").to_file(path, layer="meetpunten")
    assert read_selection(folder)["status"] == "gewijzigd"
    with pytest.raises(ValueError, match="gekoppelde invoer"):
        execute(content, sha256(content).hexdigest(), inputs, REPOSITORY)


@pytest.mark.parametrize("complete", [False, True])
def test_runmaker_subareas(tmp_path, complete, pyqgis):
    model = _model(tmp_path / "input")
    root = tmp_path / "uitvoer"
    run = {
        "name": "proef",
        "basis": str(model),
        "points": [],
        "groups": [],
        "scenarios": [{"code": code, "calc": False} for code in ("winter", "zomer")]
        if complete
        else [],
        "analyses": {
            "sets": [
                {
                    "name": "alle",
                    "scenario": "*",
                    "source": "alle-stuwen",
                    "withLines": True,
                }
            ]
            if complete
            else [],
            "subareas": {"source": "alle-stuwen"},
        },
        "discharge": {"zip": True},
    }
    form = {"run": run, "production": {"output_root": str(root)}, "when": "analyse"}
    commands = _commands(Mock(project=REPOSITORY), form)
    assert len(commands) == 1 + len(run["scenarios"])
    if complete:
        assert "--met-waterlopen" in commands[1]
        assert "--met-deelvlakken" not in commands[1]
    assert SUBAREAS in commands[0] and "--kies-scenario" not in commands[0]
    content = encode_form(form, snapshot=True)
    execute(content, sha256(content).hexdigest(), _input_digest(form), REPOSITORY)
    folder = root / "afwateringseenheden/testgebied/proef"
    selection = read_selection(folder)
    assert selection["status"] == "voltooid"
    assert len(selection["resultaten"]) == 2 + len(run["scenarios"])
    assert (folder / "afwateringsgebieden").exists() == complete
    for scenario in run["scenarios"]:
        layers = dict(
            pyogrio.list_layers(
                folder / f"afwateringsgebieden/alle-{scenario['code']}.gpkg"
            )
        )
        assert "waterlopen" in layers and "bijdragen" not in layers
    assert read_form(folder / "run.toml")["run"]["scenarios"] == run["scenarios"]
    assert (folder / "proef - Scenarioresultaten.qgz").exists(), (
        folder / "analyse.log"
    ).read_text(encoding="utf-8")
    with ZipFile(folder / "proef - Scenarioresultaten.zip") as archive:
        archive.extractall(tmp_path / "overdracht")
    env = os.environ | {
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONUTF8": "1",
        "RUNMAKER_PROJECT": str(tmp_path / "overdracht/proef - Scenarioresultaten.qgz"),
        "FULL": str(int(complete)),
    }
    for key in (
        "PYTHONHOME",
        "PYTHONPATH",
        "QGIS_PREFIX_PATH",
        "QT_PLUGIN_PATH",
        "GDAL_DATA",
        "GDAL_DRIVER_PATH",
        "PROJ_DATA",
        "PROJ_LIB",
    ):
        env.pop(key, None)
    qgis_project._run_qgis(
        qgis_project._qgis_command(env), env, tmp_path, _QGIS.encode("utf-8")
    )


_QGIS = r"""
import os

from qgis.core import (
    QgsApplication, QgsExpression, QgsExpressionContext, QgsExpressionContextScope,
    QgsExpressionContextUtils, QgsMapSettings, QgsProject,
)

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
assert project.read(os.environ["RUNMAKER_PROJECT"])
root = project.layerTreeRoot()
drainage = next(group for group in root.children() if group.name().endswith(" Afwatering"))
points, = project.mapLayersByName("Stuw kiezen (met Select Features)")
group = drainage.findGroup("Afwateringsdeelgebieden")
assert not group.isExpanded() and group.isVisible()
assert [item.name() for item in group.children()] == [
    "Waterlopen in het deelgebied", "Deelgebieden", "Controle",
]
local_lines = group.children()[0].layer()
areas = group.children()[1].layer()
assert group.children()[0].itemVisibilityChecked()
assert not local_lines.labelsEnabled()
assert not group.children()[1].isExpanded()
controls = group.findGroup("Controle")
assert not controls.itemVisibilityChecked() and len(controls.findLayers()) == 6
assert all(node.layer().isValid() for node in group.findLayers())
assert root.findLayer(points.id()) == drainage.children()[0]
assert drainage.children()[0].isVisible() and drainage.children()[0].isExpanded()
units, = project.mapLayersByName("Afwateringseenheden")
assert root.findLayer(units.id()) == drainage.children()[-1]
assert root.findLayer(units.id()).isVisible()
rules = areas.renderer().rootRule().children()
assert [rule.label() for rule in rules] == [
    "Deelgebied", "Gekozen deelgebied", "Stuw waar het gekozen deelgebied op afwatert",
]
assert [rule.active() for rule in rules] == [False, True, True]
assert root.layerOrder().index(points) < root.layerOrder().index(areas)
base, highlight, receiving = [rule.symbol() for rule in rules]
receiver_expression = QgsExpression(receiving.symbolLayer(0).geometryExpression())
assert not receiver_expression.hasParserError(), receiver_expression.parserErrorString()
assert base.color().name() == "#d4d4d4" and abs(base.opacity() - 0.30) < 0.001
assert highlight.color().getRgb() == (15, 74, 132, 165)
rules = points.renderer().rootRule().children()
assert not points.hasScaleBasedVisibility()
assert [rule.label() for rule in rules] == ["Stuw"]
for rule in rules:
    assert all(rule.isScaleOK(scale) for scale in (10000, 25000, 100000, 265000, 300000, 400000))
    for scale, size in ((10000, 5.4), (25000, 5.4), (100000, 2.6), (300000, 1.6), (400000, 1.6)):
        context = QgsExpressionContext()
        scope = QgsExpressionContextScope()
        scope.setVariable("map_scale", scale)
        context.appendScope(scope)
        expression = QgsExpression(rule.symbol().dataDefinedSize().expressionString())
        assert abs(expression.evaluate(context) - size) < 0.0001
assert areas.selectionProperties().selectionColor() != points.selectionProperties().selectionColor()
complete = os.environ["FULL"] == "1"
full_group = drainage.findGroup("Afwateringsgebieden")
assert bool(full_group) == complete
if complete:
    assert drainage.children()[1:3] == [group, full_group]
    assert not full_group.isExpanded() and not full_group.itemVisibilityChecked()
    assert {item.name() for item in full_group.children()} == {"Winter", "Zomer"}
    assert [item.name() for item in full_group.children() if item.itemVisibilityChecked()] == ["Zomer"]
    assert full_group.isMutuallyExclusive()
    assert all(node.layer().isValid() for node in full_group.findLayers())
    assert not any(node.name() == "Selecteer een afwateringsdoel" for node in root.findLayers())

def matches(layer, field, rule):
    context = QgsExpressionContext()
    context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
    context.appendScope(QgsExpressionContextUtils.mapSettingsScope(QgsMapSettings()))
    expression = QgsExpression(rule.filterExpression())
    assert not expression.hasParserError(), expression.parserErrorString()
    result = set()
    for feature in layer.getFeatures():
        context.setFeature(feature)
        if expression.evaluate(context):
            result.add(feature[field])
        assert not expression.hasEvalError(), expression.evalErrorString()
    return result

def picked(layer, field):
    return matches(layer, field, layer.renderer().rootRule().children()[1 if layer is areas else -1])

def check_full(n, *, waterways_visible=None):
    if not complete:
        return
    layers = project.mapLayersByName("Afwateringsgebied van de gekozen stuw")
    waterways = project.mapLayersByName("Waterlopen van de gekozen stuw")
    assert len(layers) == len(waterways) == 2
    for layer in layers:
        assert len(picked(layer, "doel_id")) == n
        assert layer.opacity() < 1
    for layer in waterways:
        assert bool(picked(layer, "segment_id")) == (bool(n) if waterways_visible is None else waterways_visible)

assert not picked(areas, "deelgebied_id")
assert not picked(local_lines, "segment_id")
check_full(0)
points.selectByIds([feature.id() for feature in points.getFeatures() if feature["code"] == "A"])
assert picked(areas, "deelgebied_id") == {1, 2}
assert picked(local_lines, "segment_id") == {1, 2}
check_full(1)
points.selectByIds([feature.id() for feature in points.getFeatures() if feature["code"] in ("A", "B")])
assert {1, 2} <= picked(areas, "deelgebied_id")
assert picked(local_lines, "segment_id") == {1, 2, 3}
check_full(0, waterways_visible=True)
area, = (feature for feature in areas.getFeatures() if feature["deelgebied_id"] == 2)
areas.selectByIds([area.id()])
receiver_rule = areas.renderer().rootRule().children()[-1]
assert matches(areas, "deelgebied_id", receiver_rule) == {2}
context = QgsExpressionContext()
context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(areas))
context.setFeature(area)
geometry = receiver_expression.evaluate(context)
assert not receiver_expression.hasEvalError(), receiver_expression.evalErrorString()
expected = [
    feature.geometry().asPoint() for feature in points.getFeatures() if feature["code"] in ("A", "B")
]
assert {(point.x(), point.y()) for point in geometry.asMultiPoint()} == {
    (point.x(), point.y()) for point in expected
}
assert picked(areas, "deelgebied_id") == {2}
assert picked(local_lines, "segment_id") == {1}
check_full(0)
points.removeSelection()
assert picked(local_lines, "segment_id") == {1}
check_full(0)
areas.removeSelection()
assert not picked(areas, "deelgebied_id")
assert not picked(local_lines, "segment_id")
check_full(0)
os._exit(0)
"""


def test_grote_waterlopenset_bewaart_exact_de_bijbehorende_doelen(tmp_path):
    source, dest = tmp_path / "set.gpkg", tmp_path / "kaart.gpkg"
    ids = [f"stuw, '{i}'" for i in range(1, 12)]
    goals = gpd.GeoDataFrame(
        {"doel_id": ids}, geometry=[Point(i, 0) for i in range(11)], crs=28992
    )
    pyogrio.write_dataframe(goals, source, layer="doelen")
    assert not qgis_project._compact_waterways(source, dest, "compact")
    geom = LineString([(0, 0), (1, 0)])
    line = gpd.GeoDataFrame(
        {"doel_id": [ids[0]], "segment_id": [0], "bron_id": ["x"]},
        geometry=[geom],
        crs=28992,
    )
    pyogrio.write_dataframe(line, source, layer="waterlopen")
    assert not qgis_project._compact_waterways(source, dest, "compact")
    pairs = [(key, i) for key in ids for i in range(1, 2301)] + [(ids[-1], 2301)]
    lines = gpd.GeoDataFrame(
        pairs,
        columns=["doel_id", "segment_id"],
        geometry=[geom] * len(pairs),
        crs=28992,
    )
    lines["bron_id"] = "y"
    pyogrio.write_dataframe(lines, source, layer="waterlopen", append=True)
    assert qgis_project._compact_waterways(source, dest, "compact")
    data = pyogrio.read_dataframe(dest, layer="compact").set_index("segment_id")
    assert len(data) == 2302 and data.index.is_unique
    assert data.at[0, "doel_fids"] == ",1,"
    assert data.at[2301, "doel_fids"] == ",11,"
    assert ",1," not in data.at[2301, "doel_fids"]
    assert set(map(int, data.at[1, "doel_fids"].strip(",").split(","))) == set(
        range(1, 12)
    )
    assert data.at[0, "bron_id"] == "x" and data.at[0, "geometry"].equals(geom)
    assert pyogrio.read_info(source, layer="waterlopen")["features"] == len(pairs) + 1
