import os
from pathlib import Path

import geopandas as gpd
from afwateringseenheden import qgis_project
from afwateringseenheden.management_input import create_management_input
from shapely.geometry import LineString


def _check_qgis(tmp_path, script, **settings):
    env = os.environ | {"QT_QPA_PLATFORM": "offscreen", "PYTHONUTF8": "1", **settings}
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
        qgis_project._qgis_command(env), env, tmp_path, script.encode("utf-8")
    )


def test_qgis_formulier_accepteert_geldige_verdeelregels(tmp_path, pyqgis):
    distribution = create_management_input(
        tmp_path / "waterverdeling.gpkg",
        scenarios=("zomer", "maatgevend", "droge_winter"),
    )
    scenario = tmp_path / "afvoerkaart.gpkg"
    gpd.GeoDataFrame(
        {"segment_id": [10], "q_m3s": [0.1]},
        geometry=[LineString([(0, 0), (10, 0)])],
        crs=28992,
    ).to_file(scenario, layer="debieten", index=False)
    overview = qgis_project.create_discharge_overview(
        [scenario], tmp_path / "kaart.qgz", distribution=distribution
    )
    _check_qgis(tmp_path, _CHECK_FORM, TEST_PROJECT=str(overview))


def test_stuwsymbolen_volgen_scenarionaam_bij_gelijke_oude_codes(tmp_path, pyqgis):
    _check_qgis(
        tmp_path,
        _CHECK_WEIRS,
        WATERLAGEN_QGIS_WRITER_DIR=str(Path(qgis_project.__file__).resolve().parent),
    )


_CHECK_FORM = r"""
import os
from qgis.core import QgsApplication, QgsExpression, QgsExpressionContext, QgsExpressionContextUtils, QgsFeature, QgsProject

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
assert project.read(os.environ["TEST_PROJECT"])
points, = project.mapLayersByName("Inlaten, doorlaten en uitlaten")
expected = ["eenheid", "zomer", "maatgevend", "droge_winter"]
visible = [col.name for col in points.attributeTableConfig().columns() if not col.hidden]
offset = visible.index("eenheid")
assert visible[offset:offset + 4] == expected

layer, = project.mapLayersByName("Verdeelgroepen")
assert layer.supportsEditing()
index = layer.fields().indexFromName("regel")
config = layer.editorWidgetSetup(index).config()
options = {value for choice in config["map"] for value in choice.values()}
assert {"%", "m\u00b3/s", "max m\u00b3/s", "restant"} <= options, options

context = QgsExpressionContext()
context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
feature = QgsFeature(layer.fields())
constraints = {
    name: QgsExpression(layer.constraintExpression(layer.fields().indexFromName(name)))
    for name in ("regel", "waarde", "prioriteit")
}
for direction, rule, value, priority, expected_failures in (
    ("In", None, None, None, set()),
    ("In", " % ", 50, None, set()),
    ("In", "max m3/s", 2, None, set()),
    ("In", "m\u00b3/s", 0, None, set()),
    (" In ", "Dicht", None, None, set()),
    ("Uit", "Restant", None, None, set()),
    ("Uit", "restant", None, None, set()),
    ("Uit", "max m\u00b3/s", 3, 2, set()),
    ("Uit", " m3/s ", 1, 0, set()),
    ("Uit", None, None, None, set()),
    ("In", "Restant", None, None, {"regel"}),
    ("In", "m\u00b3/s", 1, 0, {"prioriteit"}),
    ("Uit", "%", 110, None, {"waarde"}),
    ("Uit", "%", 25, 1, {"prioriteit"}),
    ("Uit", "max m3/s", -1, None, {"waarde"}),
    ("Uit", "max m3/s", None, None, {"waarde"}),
    ("Uit", "m\u00b3/s", 0, 1, {"prioriteit"}),
    ("Uit", "restant", 3, None, {"waarde"}),
    ("Uit", "geen regel", None, None, {"regel"}),
):
    for name, field_value in zip(
        ("richting", "regel", "waarde", "prioriteit"), (direction, rule, value, priority)
    ):
        feature.setAttribute(name, field_value)
    context.setFeature(feature)
    failures = set()
    for name, expression in constraints.items():
        if not expression.evaluate(context):
            failures.add(name)
        assert not expression.hasEvalError(), expression.evalErrorString()
    assert failures == expected_failures, (direction, rule, value, priority, failures)
os._exit(0)
"""


_CHECK_WEIRS = r"""
import os
import sys
from pathlib import Path
from qgis.core import (
    QgsApplication, QgsExpressionContext, QgsExpressionContextScope, QgsExpressionContextUtils,
    QgsCoordinateReferenceSystem, QgsFeature, QgsGeometry, QgsMapSettings,
    QgsProject, QgsRectangle, QgsSymbolLayer, QgsVectorLayer,
)
from qgis.PyQt.QtCore import QSize

sys.path.insert(0, os.environ["WATERLAGEN_QGIS_WRITER_DIR"])
from _discharge_project_selection import configure_selector, selector_layer
from _discharge_project_styles import responsive_waterway

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
root = project.layerTreeRoot()
structures = QgsVectorLayer(
    "Point?crs=epsg:28992&field=kunstwerktype:string&field=doelsleutel:string&field=kunstwerkcode:string",
    "Kunstwerken", "memory",
)
for number in (1, 2):
    feature = QgsFeature(structures.fields())
    feature.setAttributes(["stuw", f"38.stuw.{number}", f"S{number}"])
    feature.setGeometry(QgsGeometry.fromWkt(f"POINT({number} 2)"))
    assert structures.dataProvider().addFeatures([feature])[0]

names = ["Droge zomer historisch", "Droge zomer herzien"]
native = {
    "goals": {"38.stuw.1": 1, "38.stuw.2": 2},
    "scenarios": {
        names[0]: {"stats": {"1": {"oppervlak_ha": 5}}},
        names[1]: {"stats": {"1": {"oppervlak_ha": 5}, "2": {"oppervlak_ha": 3}}},
    },
}
selector = selector_layer(
    project, Path("kaartlagen.gpkg"), structures, native, [{"name": name} for name in names]
)
groups, flows = [], []
for name in names:
    group = root.addGroup(name)
    group.setCustomProperty("waterlagen/scenario", "zomer_droog")
    group.addLayer(selector)
    layer = QgsVectorLayer("LineString?crs=epsg:28992", f"Debiet {name}", "memory")
    project.addMapLayer(layer, False)
    group.addLayer(layer)
    groups.append(group)
    flows.append(layer)
configure_selector(selector, groups)
enabled = selector.renderer().symbol().symbolLayer(0).dataDefinedProperties().property(
    QgsSymbolLayer.Property.LayerEnabled
)
assert enabled.isActive()
for flow, expected in zip(flows, ({"S1"}, {"S1", "S2"})):
    context = QgsExpressionContext()
    context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(selector))
    visible = QgsExpressionContextScope()
    visible.setVariable("map_layer_ids", [selector.id(), flow.id()])
    context.appendScope(visible)
    shown = set()
    for feature in selector.getFeatures():
        context.setFeature(feature)
        if enabled.valueAsBool(context)[0]:
            shown.add(feature["code"])
    assert shown == expected, (flow.name(), shown)

size = selector.renderer().symbol().symbolLayer(0).dataDefinedProperties().property(
    QgsSymbolLayer.Property.Size
)
width = responsive_waterway("#008477", 1.05, 0.42).dataDefinedWidth()

def evaluate(prop, w, h, metres_per_pixel):
    settings = QgsMapSettings()
    settings.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:28992"))
    settings.setOutputSize(QSize(w, h))
    settings.setOutputDpi(96)
    settings.setExtent(QgsRectangle(140000, 370000, 140000 + w * metres_per_pixel,
                                    370000 + h * metres_per_pixel))
    context = QgsExpressionContext()
    context.appendScope(QgsExpressionContextUtils.mapSettingsScope(settings))
    value, ok = prop.valueAsDouble(context)
    assert ok
    return value

for prop in (size, width):
    overview = evaluate(prop, 1500, 850, 65)
    laptop = evaluate(prop, 950, 550, 65)
    detail = evaluate(prop, 1500, 850, 5)
    assert 0.79 < laptop / overview < 0.82
    assert detail > overview
os._exit(0)
"""
