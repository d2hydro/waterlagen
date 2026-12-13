"""Exercise the Runmaker scenario delivery on a small, completed drainage network."""

import json
import os
from pathlib import Path
from unittest.mock import Mock
from xml.etree import ElementTree
from zipfile import ZipFile

import geopandas as gpd
import test_afwateringseenheden_upstream
from afwateringseenheden import qgis_project
from afwateringseenheden.analysis_plan import run_plan
from afwateringseenheden.management_input import create_management_input
from shapely.geometry import Point
from test_management_input import _write_points
from test_runscript_browser import app

completed_run = test_afwateringseenheden_upstream.completed_run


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
    dialogs = Mock()
    dialogs.save.return_value = tmp_path / "rekenen.bat"
    application = app.RunApplication(Path.cwd(), dialogs)
    state = {
        "name": "proef",
        "basis": str(basis_dir),
        "source": str(distribution),
        "points": [{"klass": "inlaat"}],
        "groups": [],
        "wvSaved": True,
        "discharge": {
            "root": str(output),
            "replay": [],
            "accept": True,
            "references": False,
            "zip": True,
        },
        "analyses": {
            "upstream": True,
            "upstreamTargets": str(goals),
            "goalLayer": "invoerpunten",
            "inlets": "allebei",
            "withSub": True,
            "withLines": True,
        },
        "scenarios": [
            {
                "code": code,
                "calc": True,
                "load": {"type": "vast", "mmd": load},
                "factor": 100,
            }
            for code, load in (("laag", 1), ("hoog", 8))
        ],
    }
    application.dispatch(
        "drainage-design-save", {"run": state, "production": {}, "when": "analyse"}
    )
    plan = next(tmp_path.glob("afvoeranalyse-*.json"))
    tasks = json.loads(plan.read_text(encoding="utf-8"))["stappen"]
    assert [step[0] for step in tasks] == [
        "bovenstrooms",
        "bovenstrooms",
        "afvoerkaart",
        "afvoerkaart",
        "afvoerkaart-leveren",
    ]
    run_plan(plan)
    delivery = tasks[-1]
    with ZipFile(delivery[1]) as archive:
        xml = ElementTree.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )
    groups = {node.get("name") for node in xml.iter("layer-tree-group")}
    assert {"laag", "hoog"} <= groups
    assert "--inlaten-open" not in delivery
    assert "--inlaten-dicht" not in delivery
    assert "Afstroomgebieden bij eigen punten" in groups
    assert "03 Afvoergebied met inlaten open of dicht" not in groups

    results = {}
    for inlet_state in ("open", "dicht"):
        flag = f"--afstroomgebieden-{inlet_state}"
        source = Path(delivery[delivery.index(flag) + 1])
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
    env["RUNMAKER_PROJECT"] = str(delivery[1])
    qgis_project._run_qgis(
        qgis_project._qgis_command(env), env, tmp_path, _CHECK.encode("utf-8")
    )

    destination = tmp_path / "ontvanger"
    with ZipFile(delivery[delivery.index("--zip") + 1]) as archive:
        archive.extractall(destination)
    basis_dir.rename(tmp_path / "basis-verplaatst")
    output.rename(tmp_path / "resultaten-verplaatst")
    distribution.rename(tmp_path / "invoer-verplaatst.gpkg")
    goals.rename(tmp_path / "punten-verplaatst.gpkg")
    env["RUNMAKER_PROJECT"] = str(destination / Path(delivery[1]).name)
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
        if layer.providerType() == "ogr":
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
