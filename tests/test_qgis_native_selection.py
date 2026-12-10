"""Controleer native stuwselectie met een echte QGIS-canvas en rendercache."""

import os
import subprocess
from pathlib import Path

import afwateringseenheden
import pytest
from afwateringseenheden.qgis_project import _qgis_command

_WRITER_DIR = Path(afwateringseenheden.__file__).resolve().parent


def test_native_stuwselectie_ververst_de_lagen_en_blijft_bij_wisselen(tmp_path):
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["WATERLAGEN_QGIS_WRITER_DIR"] = str(_WRITER_DIR)
    try:
        command = _qgis_command(env)
    except RuntimeError as error:
        pytest.skip(str(error))
    probe = subprocess.run(
        command,
        input=b"from qgis.core import QgsApplication\n",
        env=env,
        cwd=tmp_path,
        capture_output=True,
        check=False,
        timeout=15,
    )
    if probe.returncode:
        pytest.skip("Geen bruikbare lokale PyQGIS-installatie.")

    result = subprocess.run(
        command,
        input=_CHECK.encode("utf-8"),
        env=env,
        cwd=tmp_path,
        capture_output=True,
        check=False,
        timeout=35,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert b"NATIVE PASS" in result.stdout


_CHECK = r"""
import os
import sys
from qgis.core import (
    QgsApplication, QgsCoordinateReferenceSystem, QgsFeature, QgsFillSymbol,
    QgsGeometry, QgsLineSymbol, QgsMarkerSymbol, QgsPointXY,
    QgsProject, QgsRectangle, QgsSingleSymbolRenderer, QgsVectorLayer,
)
from qgis.gui import QgsLayerTreeMapCanvasBridge, QgsMapCanvas
from qgis.PyQt.QtTest import QTest

sys.path.insert(0, os.environ["WATERLAGEN_QGIS_WRITER_DIR"])
from _discharge_project_selection import _renderer, _add_selection_field, _membership_filter, bind_result
from _discharge_project_writer import _draw_points_in_front

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
project.setCrs(QgsCoordinateReferenceSystem("EPSG:28992"))
root = project.layerTreeRoot()
scenarios = root.addGroup("Scenarios")
first, second = scenarios.addGroup("Zomer"), scenarios.addGroup("Winter")
selector = QgsVectorLayer("Point?crs=epsg:28992&field=selectie_id:integer", "Kies", "memory")
selector.setRenderer(QgsSingleSymbolRenderer(
    QgsMarkerSymbol.createSimple({"color": "#ee0044", "outline_style": "no", "size": "5"})
))
selector.setCustomProperty("waterlagen/rol", "stuwselectie")
_add_selection_field(selector)
project.addMapLayer(selector, False)
base = root.addGroup("Watersysteem")
structures = QgsVectorLayer("Point?crs=epsg:28992", "Kunstwerken", "memory")
structures.setCustomProperty("waterlagen/rol", "kunstwerken")
structures.setRenderer(QgsSingleSymbolRenderer(
    QgsMarkerSymbol.createSimple({"color": "#8811ee", "outline_style": "no", "size": "5"})
))
project.addMapLayer(structures, False)
structure_node = base.addLayer(structures)
comparison = root.addGroup("Vergelijking")
comparison.addLayer(selector)
comparison.setItemVisibilityChecked(False)
background = root.addGroup("Achtergrond")

def add(layer, attributes, wkt):
    feature = QgsFeature(layer.fields())
    feature.setAttributes(attributes)
    feature.setGeometry(QgsGeometry.fromWkt(wkt))
    assert layer.dataProvider().addFeatures([feature])[0]

add(selector, [1], "POINT(20 20)")
add(selector, [2], "POINT(80 20)")
add(structures, [], "POINT(50 20)")
waterline = QgsVectorLayer("LineString?crs=epsg:28992", "Waterlopen", "memory")
add(waterline, [], "LINESTRING(0 20,100 20)")
waterline.setRenderer(QgsSingleSymbolRenderer(
    QgsLineSymbol.createSimple({"line_color": "#0044ee", "line_width": "2"})
))
project.addMapLayer(waterline, False)
base.addLayer(waterline)
backdrop = waterline.clone()
project.addMapLayer(backdrop, False)
background.addLayer(backdrop)
ids = {feature["selectie_id"]: feature.id() for feature in selector.getFeatures()}
for group in [first, second]:
    group.addLayer(selector)
    flow = waterline.clone()
    flow.setName("Scenarioafvoer")
    flow.setRenderer(QgsSingleSymbolRenderer(
        QgsLineSymbol.createSimple({"line_color": "#008844", "line_width": "2"})
    ))
    project.addMapLayer(flow, False)
    group.addLayer(flow)
    supply = QgsVectorLayer("Point?crs=epsg:28992", "Inlaten", "memory")
    add(supply, [], "POINT(65 20)")
    supply.setCustomProperty("waterlagen/rol", "kunstwerkdebieten")
    supply.setRenderer(QgsSingleSymbolRenderer(
        QgsMarkerSymbol.createSimple({"color": "#ee8800", "outline_style": "no", "size": "5"})
    ))
    project.addMapLayer(supply, False)
    group.addLayer(supply)
    layer = QgsVectorLayer("Polygon?crs=epsg:28992&field=doelen:string", group.name(), "memory")
    add(layer, [",1,"], "POLYGON((5 5,45 5,45 45,5 45,5 5))")
    add(layer, [",2,"], "POLYGON((55 5,95 5,95 45,55 45,55 5))")
    _renderer(
        layer, QgsFillSymbol.createSimple({"color": "#00cc77", "outline_style": "no"}),
        _membership_filter(selector, "doelen"),
    )
    project.addMapLayer(layer, False)
    group.addLayer(layer)
    bind_result(layer, selector)

scenarios.setIsMutuallyExclusive(True, 0)
_draw_points_in_front(root)
assert not root.hasCustomLayerOrder()
canvas = QgsMapCanvas()
canvas.resize(800, 500)
canvas.setProject(project)
canvas.setDestinationCrs(project.crs())
canvas.setCachingEnabled(True)
canvas.setParallelRenderingEnabled(True)
bridge = QgsLayerTreeMapCanvasBridge(root, canvas)
canvas.show()
canvas.setExtent(QgsRectangle(0, 0, 100, 50))
bridge.setCanvasLayers()
canvas.refresh()

def pixel(x, y):
    QTest.qWait(20)
    canvas.waitWhileRendering()
    app.processEvents()
    points = canvas.mapSettings().mapToPixel().transform(QgsPointXY(x, y))
    return canvas.viewport().grab().toImage().pixelColor(round(points.x()), round(points.y()))

def painted(x):
    color = pixel(x, 32)
    return color.green() > 150 and color.red() < 30 and color.blue() < 160

assert not painted(25) and not painted(75)
assert pixel(50, 20).name() == "#8811ee"
assert pixel(20, 20).name() == "#ee0044"
assert pixel(65, 20).name() == "#ee8800"
structure_node.setItemVisibilityChecked(False)
assert pixel(50, 20).name() == "#008844"
structure_node.setItemVisibilityChecked(True)
assert pixel(50, 20).name() == "#8811ee"
selector.selectByIds([ids[1]])
assert painted(25) and not painted(75)
second.setItemVisibilityChecked(True)
assert painted(25) and not painted(75)
assert selector in canvas.layers() and selector.selectedFeatureIds() == [ids[1]]
assert pixel(20, 20).name() == "#ffff00", pixel(20, 20).name()
scenarios.setItemVisibilityChecked(False)
base.setItemVisibilityChecked(False)
assert pixel(20, 20).name() == "#0044ee"
assert canvas.layers() == [backdrop]
comparison.setItemVisibilityChecked(True)
background.setItemVisibilityChecked(False)
assert pixel(20, 20).name() == "#ffff00", pixel(20, 20).name()
assert selector in canvas.layers() and selector.selectedFeatureIds() == [ids[1]]
comparison.setItemVisibilityChecked(False)
app.processEvents()
assert canvas.layers() == []
scenarios.setItemVisibilityChecked(True)
base.setItemVisibilityChecked(True)
selector.selectByIds([ids[2]])
assert not painted(25) and painted(75)
selector.selectByIds([ids[1], ids[2]])
assert not painted(25) and not painted(75)
selector.removeSelection()
assert not painted(25) and not painted(75)
print("NATIVE PASS", flush=True)
os._exit(0)
"""
