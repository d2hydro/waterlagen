"""Controleer de uitvoer van een geëxporteerde Runmaker-analyse."""

import json
import os
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock
from xml.etree import ElementTree
from zipfile import ZipFile

import geopandas as gpd
import pyogrio
import pytest
import test_afwateringseenheden_upstream
from afwateringseenheden import qgis_project
from afwateringseenheden.analysis_plan import execute_plan
from afwateringseenheden.management_input import create_management_input
from shapely.geometry import Point
from test_afwateringseenheden_watersysteem import standalone_model as standalone_model
from test_discharge import _raster
from test_management_input import _write_points
from tools.runscript_maken.drainage_design import _commands
from tools.runscript_maken.drainage_runfile import encode_form, read_form
from tools.runscript_maken.run_execution import _input_digest, execute, export_run
from tools.runscript_maken.script import read_commands

completed_run = test_afwateringseenheden_upstream.completed_run


def test_export_maakt_alleen_gekozen_scenarios_en_set(tmp_path, request):
    basis = request.getfixturevalue("standalone_model")
    raster = _raster(tmp_path / "belasting.tif", [[8.64] * 2] * 2)
    state = {
        "name": "proef",
        "basis": str(basis),
        "source": str(tmp_path / "oude-waterverdeling.gpkg"),
        "points": [],
        "groups": [],
        "wvSaved": False,
        "discharge": {
            "root": str(tmp_path / "historische-resultatenmap"),
            "accept": True,
            "shortestLoopRoute": False,
            "references": True,
            "qgis": True,
            "zip": True,
        },
        "analyses": {
            "sets": [
                {
                    "name": "alle_stuwen-winter",
                    "scenario": "winter",
                    "source": "alle-stuwen",
                }
            ],
        },
        "scenarios": [
            {
                "code": "winter",
                "calc": True,
                "load": {"type": "vast", "mmd": 8.64},
                "factor": 5,
            },
            {
                "code": "eigen",
                "calc": True,
                "load": {"type": "kaart", "file": str(raster)},
                "factor": 50,
            },
            {"code": "zomer", "calc": False},
        ],
    }
    root = tmp_path / "resultaten"
    form = {"run": state, "production": {"output_root": str(root)}, "when": "analyse"}
    content = encode_form(form, snapshot=True)
    script = tmp_path / "rekenen.ps1"
    export_run(script, tmp_path, content)
    reopened = read_form(script.with_suffix(".toml"))
    assert reopened["run"]["scenarios"] == state["scenarios"]
    steps = [
        read_commands(command)[0]
        for command in _commands(Mock(project=tmp_path), reopened)
    ]
    assert len(steps) == 3
    _, winter, own = steps
    assert "--mm-per-dag" in winter and "--rasterpercentage" not in winter
    assert own[own.index("--rasterpercentage") + 1] == "50"
    for words in (winter, own):
        assert "--waterverdeling" not in words
        assert "--qgis-project" not in words
        assert "--zonder-kortste-lusroute" in words
        assert "--accepteer-waarschuwingen" in words

    before = basis.read_bytes()
    execute(content, sha256(content).hexdigest(), _input_digest(reopened), Path.cwd())
    run_directory = root / "afwateringseenheden/testgebied/proef"
    directory = run_directory / "stationaire_afvoer"
    assert {path.name for path in directory.iterdir()} == {"winter.gpkg", "eigen.gpkg"}
    assert {
        path.name for path in (run_directory / "afwateringsgebieden").iterdir()
    } == {"alle_stuwen-winter.gpkg"}
    winter_info = pyogrio.read_dataframe(
        directory / "winter.gpkg", layer="scenario"
    ).iloc[0]
    own_info = pyogrio.read_dataframe(directory / "eigen.gpkg", layer="scenario").iloc[
        0
    ]
    assert winter_info.mm_per_dag == pytest.approx(8.64)
    assert own_info.rasterpercentage == 50
    assert not own_info.kortste_lusroute
    assert own_info.meldingen_bevestigd
    assert list(basis.parent.iterdir()) == [basis]
    assert (run_directory / "run.toml").is_file()
    assert (run_directory / "analyse.log").is_file()
    assert not (run_directory / "controle.gpkg").exists()
    assert not (tmp_path / "historische-resultatenmap").exists()
    assert basis.read_bytes() == before


def test_eigen_doelen_blijven_selecteerbaar_in_losse_en_verplaatste_kaart(
    tmp_path, completed_run, pyqgis
):
    basis_dir = completed_run
    env = os.environ.copy()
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
    env.update(QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1")
    distribution = create_management_input(
        tmp_path / "invoer.gpkg", scenarios=("laag", "hoog")
    )
    _write_points(
        distribution,
        [
            {
                "code": "S1",
                "classificatie": "inlaat",
                "functie": "verdelen",
                "eenheid": "%",
                "laag": 0,
                "hoog": 80,
                "van_waterloop": "bron-50",
                "naar_waterloop": "bron-60",
                "geometry": Point(9.5, 2.5),
            }
        ],
    )
    goals = tmp_path / "punten.gpkg"
    goal_ids = {"vrije'plek", "zijtak"}
    gpd.GeoDataFrame(
        {"doel_id": ["vrije'plek", "zijtak"], "segment_id": [60, 40]},
        geometry=[Point(10, 2.5), Point(6.5, 3.8)],
        crs=28992,
    ).to_file(goals, layer="invoerpunten")
    output = tmp_path / "resultaten"
    # Oefen de historische levering met expliciet gekozen analyses.
    point_areas = {}
    steps = []
    for inlet_state in ("open", "dicht"):
        area = (
            basis_dir
            / "bovenstrooms"
            / f"afstroomgebieden-inlaten-{inlet_state}"
            / "afvoergebied.gpkg"
        )
        flags = (
            ["--zonder-inlaten"]
            if inlet_state == "open"
            else [
                "--inlaten",
                str(distribution),
                "--classificatielaag",
                "inlaten_doorlaten",
            ]
        )
        steps.append(
            [
                "bovenstrooms",
                "--bestaande-run",
                str(basis_dir),
                "--waterdoelen",
                str(goals),
                "--puntenlaag",
                "invoerpunten",
                "--uitvoer",
                str(area),
                "--met-deelvlakken",
                "--met-waterlopen",
                "--qgis-project",
                *flags,
            ],
        )
        point_areas[inlet_state] = area
    cards = []
    for code, load in (("laag", 1), ("hoog", 8)):
        steps.append(
            [
                "afvoerkaart",
                "--bestaande-run",
                str(basis_dir),
                "--mm-per-dag",
                str(load),
                "--waterverdeling",
                str(distribution),
                "--kies-scenario",
                code,
                "--scenario",
                code,
                "--scenariomap",
                str(output),
                "--accepteer-waarschuwingen",
            ]
        )
        cards.append(output / code / "afvoerkaart.gpkg")
    project = output / "proef-scenarios.qgz"
    package = output / "proef-scenarios.zip"
    steps.append(
        [
            "afvoerkaart-leveren",
            str(project),
            *map(str, cards),
            "--invoer",
            str(distribution),
            "--afstroomgebieden-open",
            str(point_areas["open"]),
            "--afstroomgebieden-dicht",
            str(point_areas["dicht"]),
            "--zip",
            str(package),
        ]
    )
    execute_plan(steps, None, [])
    with ZipFile(project) as archive:
        xml = ElementTree.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )
    groups = {node.get("name") for node in xml.iter("layer-tree-group")}
    assert {"laag", "hoog"} <= groups
    assert "Afstroomgebieden bij eigen punten" in groups
    assert "03 Afvoergebied met inlaten open of dicht" not in groups

    results = {}
    for inlet_state in ("open", "dicht"):
        source = point_areas[inlet_state]
        assert source.is_file()
        areas = gpd.read_file(source, layer="afvoergebied").set_index("doel_id")
        assert set(areas.index) == goal_ids
        extent = {name: list(shape.bounds) for name, shape in areas.geometry.items()}
        assert extent["vrije'plek"] != extent["zijtak"]
        results[inlet_state] = {
            "project": str(source.with_suffix(".qgz")),
            "extent": extent,
        }
    assert (
        results["open"]["extent"]["vrije'plek"]
        != results["dicht"]["extent"]["vrije'plek"]
    )
    env["RUNMAKER_AREAS"] = json.dumps(results)
    env["RUNMAKER_PROJECT"] = str(project)
    qgis_project._run_qgis(
        qgis_project._qgis_command(env), env, tmp_path, _CHECK.encode("utf-8")
    )

    destination = tmp_path / "ontvanger"
    with ZipFile(package) as archive:
        archive.extractall(destination)
    basis_dir.rename(tmp_path / "basis-verplaatst")
    output.rename(tmp_path / "resultaten-verplaatst")
    distribution.rename(tmp_path / "invoer-verplaatst.gpkg")
    goals.rename(tmp_path / "punten-verplaatst.gpkg")
    env["RUNMAKER_PROJECT"] = str(destination / project.name)
    env["RUNMAKER_PORTABLE"] = "1"
    qgis_project._run_qgis(
        qgis_project._qgis_command(env), env, destination, _CHECK.encode("utf-8")
    )


_CHECK = r"""
import json
import os
from pathlib import Path

from qgis.core import QgsApplication, QgsExpression, QgsExpressionContext, QgsExpressionContextUtils, QgsProject

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
results = json.loads(os.environ["RUNMAKER_AREAS"])
portable = os.environ.get("RUNMAKER_PORTABLE") == "1"

def select_action(project_path, extents):
    assert project.read(project_path)
    group = project.layerTreeRoot().findGroup("Bovenstrooms afvoergebied")
    selector, area, lines, units = [node.layer() for node in group.findLayers()]
    action = selector.actions().defaultAction("Canvas")
    assert action.name() == "Toon afvoergebied"
    assert all(layer.featureCount() == 0 for layer in (area, lines, units))
    context = QgsExpressionContext()
    context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(selector))
    goals = {feature["doel_id"]: feature for feature in selector.getFeatures()}
    assert goals.keys() == extents.keys()
    for goal, feature in goals.items():
        context.setFeature(feature)
        command = QgsExpression.replaceExpressionText(action.command(), context)
        exec(command, {})
        for layer in (area, lines, units):
            assert {item["doel_id"] for item in layer.getFeatures()} == {goal}
        selected, = area.getFeatures()
        extent = selected.geometry().boundingBox()
        assert [extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum()] == extents[goal]
    project.clear()

if not portable:
    for source in results.values():
        select_action(source["project"], source["extent"])

assert project.read(os.environ["RUNMAKER_PROJECT"])
layers = list(project.mapLayers().values())
assert layers
invalid = [layer.name() for layer in layers if not layer.isValid()]
assert not invalid, invalid
if portable:
    for layer in layers:
        if layer.providerType() in {"ogr", "gdal"}:
            assert Path(layer.source().split("|")[0]).resolve().is_relative_to(Path.cwd())

group = project.layerTreeRoot().findGroup("Afstroomgebieden bij eigen punten")
for state, source in results.items():
    branch = group.findGroup(f"Inlaten {state}")
    selector, area, lines, units = [node.layer() for node in branch.findLayers()]
    extents = source["extent"]
    ids = {feature["doel_id"]: feature.id() for feature in selector.getFeatures()}
    assert ids.keys() == extents.keys()
    for goal in (None, *ids):
        selector.selectByIds([] if goal is None else [ids[goal]])
        for layer in (area, lines, units):
            context = QgsExpressionContext()
            context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
            rule, = layer.renderer().rootRule().children()
            predicate = QgsExpression(rule.filterExpression())
            selected = []
            for feature in layer.getFeatures():
                context.setFeature(feature)
                if predicate.evaluate(context):
                    selected.append(feature)
                assert not predicate.hasEvalError(), predicate.evalErrorString()
            assert {feature["doel_id"] for feature in selected} == ({goal} if goal else set())
            if goal is not None and layer is area:
                feature, = selected
                extent = feature.geometry().boundingBox()
                assert [extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum()] == extents[goal]
os._exit(0)
"""
