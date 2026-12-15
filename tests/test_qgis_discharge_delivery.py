import os
from pathlib import Path
from zipfile import ZipFile

import geopandas as gpd
import pyogrio
import test_afwateringseenheden_upstream
from afwateringseenheden import discharge_cli, qgis_project
from afwateringseenheden.discharge_delivery import package_project
from shapely.geometry import LineString, Point, box

completed_run = test_afwateringseenheden_upstream.completed_run


def test_klantkaart_behoudt_geselecteerde_waterlopen_en_referentiegebieden(
    tmp_path, completed_run, pyqgis
):
    waters = completed_run / "watersysteem.gpkg"
    connections = gpd.read_file(waters, layer="hydroobject_verbinding")
    is_stuw = connections.kunstwerk_bron_id.notna()
    connections.loc[is_stuw, "objecttype"] = "stuw"
    connections.loc[is_stuw, "kunstwerk_code"] = "S1"
    connections.to_file(waters, layer="hydroobject_verbinding", index=False)

    windows_source = r"C:\Bronbestanden\Daar's beheer\lokale-bron.gpkg"
    waterways = gpd.GeoDataFrame(
        {
            "fid": [21, 33, 39, 54, 72],
            "waterbeheercode": ["38", "38", "38", "9", "38"],
            "bronbestand": [
                str(completed_run / "hydamo.gpkg"),
                windows_source,
                None,
                str(completed_run / "andere-regio.gpkg"),
                str(completed_run / "onvolledige-bron.gpkg"),
            ],
            "bron_id": ["west", "oost", "onbekend", "buiten", "zonder-geometrie"],
        },
        geometry=[
            LineString([(0, 0), (0, 1)]),
            LineString([(2, 0), (2, 1)]),
            LineString([(3, 0), (3, 1)]),
            LineString([(4, 0), (4, 1)]),
            None,
        ],
        crs=28992,
    )
    table = "hydroobject_secundair"
    waterways.to_file(waters, layer=table, index=False)
    waterways.iloc[[0, 3]].to_file(
        waters, layer="hydroobject_secundair_niet_verbonden", index=False
    )

    gpd.GeoDataFrame(
        {
            "van_segment": [10, 20],
            "naar_segment": [30, None],
            "afstand_m": [0.188, 0.35],
            "status": ["verbonden", "te beoordelen"],
            "kandidaten": [None, "30 (0.35 m), 40 (0.60 m)"],
            "reden": ["Eén passende aansluiting.", "Meer dan één kandidaat."],
        },
        geometry=[Point(1, 0), Point(4, 0)],
        crs=28992,
    ).to_file(
        completed_run / "controle.gpkg", layer="waterloop_aansluitingen", index=False
    )

    references = {}
    for state, xmax in (("open", 7), ("dicht", 3)):
        reference = tmp_path / f"{state}.gpkg"
        gpd.GeoDataFrame(
            {
                "nen3610id": ["NL.WBHCODE.38.Stuw.1"],
                "doel_id": ["afvoergebied-stuw"],
                "kunstwerkcode": ["S1"],
            },
            geometry=[box(0, 0, xmax, 1)],
            crs=28992,
        ).to_file(reference, layer="afvoergebied", index=False)
        references[state] = reference

    analysis = discharge_cli.analyse_discharge(
        discharge_cli.DischargeOptions(completed_run, constant=8.64)
    )
    edition = discharge_cli.write_discharge_scenario(analysis, tmp_path, confirmed=True)
    project = qgis_project.create_discharge_overview(
        [edition / "afvoerkaart.gpkg"],
        tmp_path / "overzicht.qgz",
        closed_areas=references["dicht"],
        open_areas=references["open"],
    )
    archive = package_project(project, tmp_path / "klant.zip")
    destination = tmp_path / "klant"
    with ZipFile(archive) as package:
        package.extractall(destination)

    (packed,) = destination.rglob(waters.name)
    selected = pyogrio.read_dataframe(packed, layer=table, fid_as_index=True)
    assert selected.bron_id.to_dict() == {21: "west", 33: "oost", 39: "onbekend"}
    assert len(pyogrio.read_dataframe(waters, layer=table)) == 5

    env = os.environ | {
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONUTF8": "1",
        "TEST_PROJECT": str(destination / project.name),
        "TEST_SOURCE_FOLDER": str(completed_run),
        "WATERLAGEN_QGIS_WRITER_DIR": str(Path(qgis_project.__file__).resolve().parent),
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
        qgis_project._qgis_command(env), env, destination, _CHECK.encode("utf-8")
    )


_CHECK = r"""
import os
import sys
from pathlib import Path
from qgis.PyQt.QtCore import Qt
from qgis.core import (
    QgsApplication, QgsFeatureRequest, QgsLayerTreeModel, QgsProject,
    QgsSymbolLayer, QgsVectorLayer,
)

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
assert project.read(os.environ["TEST_PROJECT"])
root = project.layerTreeRoot()
units_node, = root.findGroup("01 Afwateringseenheden").findLayers()
units = units_node.layer()
assert units.isValid()
edge = units.renderer().symbol().symbolLayer(0)
assert edge.dataDefinedProperties().isActive(QgsSymbolLayer.PropertyStrokeColor)
assert edge.dataDefinedProperties().isActive(QgsSymbolLayer.PropertyStrokeWidth)
legend_model = QgsLayerTreeModel(root)
icon = legend_model.data(legend_model.node2index(units_node), Qt.ItemDataRole.DecorationRole)
preview = icon.pixmap(16, 16).toImage()
assert any(
    pixel.alpha() >= 180 and pixel.lightness() <= 130
    for x in range(preview.width())
    for y in range(preview.height())
    if (pixel := preview.pixelColor(x, y))
)
control_group = root.findGroup("Controle basisrun")
assert control_group and not control_group.itemVisibilityChecked()
control, = control_group.findLayers()
layer = control.layer()
assert layer.isValid() and layer.name() == "Aansluitingen waterlopen"
assert layer.labeling().settings().minimumScale == 10000
assert {category.value() for category in layer.renderer().categories()} == {"verbonden", "te beoordelen"}
assert {feature["van_segment"] for feature in layer.getFeatures()} == {10, 20}
assert Path(layer.source().split("|", 1)[0]).is_relative_to(Path(os.environ["TEST_PROJECT"]).parent)
flow, = project.mapLayersByName("Totale afvoer (m³/s)")
assert flow.isValid() and flow.featureCount() > 0
assert Path(flow.source().split("|", 1)[0]).is_relative_to(Path(os.environ["TEST_PROJECT"]).parent)
raw = flow.fields().indexFromName("q_m3s")
shown = flow.fields().indexFromName("weergave_q_m3s")
assert flow.editorWidgetSetup(raw).type() == "Hidden"
assert flow.attributeAlias(shown) == "Totale afvoer (m³/s)"
feature = next(flow.getFeatures(QgsFeatureRequest().setFilterExpression('"q_m3s" > 0')))
value = feature["q_m3s"]
expected = "< 0,0001" if value < 0.0001 else f"{value:.4f}".replace(".", ",")
assert feature["weergave_q_m3s"] == expected
waterways = root.findGroup("03 Watersysteem").findGroup("Waterlopen")
assert waterways is not None
assert [node.name() for node in waterways.children()] == [
    "hydroobject_segment", "hydroobject_secundair", "hydroobject_secundair_niet_verbonden"
]
for node in waterways.findLayers():
    assert f"watersysteem.gpkg|layername={node.name()}" in node.layer().source()
connected, = project.mapLayersByName("hydroobject_secundair")
assert connected.isValid() and connected.featureCount() == 3
assert {f["bron_id"] for f in connected.getFeatures()} == {"west", "oost", "onbekend"}

for state, area in (("open", 7.0), ("dicht", 3.0)):
    layer, = project.mapLayersByName(f"Afwateringsgebied met inlaten {state}")
    assert layer.isValid() and layer.featureCount() == 1
    feature, = layer.getFeatures()
    assert feature.geometry().area() == area
    assert feature["waterlagen_doelsleutel"] == "38.stuw.1"

# Reproduce the empty provider answer seen for the populated, filtered layer.
sys.path.insert(0, os.environ["WATERLAGEN_QGIS_WRITER_DIR"])
from _discharge_project_writer import _group_waterways, _secondary_waterways

project.clear()
source_folder = Path(os.environ["TEST_SOURCE_FOLDER"])
QgsVectorLayer.uniqueValues = lambda *args: set()
QgsVectorLayer.featureCount = lambda layer: -1

layers = _secondary_waterways(source_folder, {"waterbeheercode": 38})
system = project.layerTreeRoot().addGroup("Watersysteem")
_group_waterways(project, system, None, layers)
waterways = system.findGroup("Waterlopen")
assert {node.name() for node in waterways.findLayers()} == {
    "hydroobject_secundair", "hydroobject_secundair_niet_verbonden"
}
disconnected, = project.mapLayersByName("hydroobject_secundair_niet_verbonden")
assert {f["bron_id"] for f in disconnected.getFeatures()} == {"west"}
connected, = project.mapLayersByName("hydroobject_secundair")
assert {f["bron_id"] for f in connected.getFeatures()} == {"west", "oost", "onbekend"}

project.clear()
system = project.layerTreeRoot().addGroup("Watersysteem")
outside = _secondary_waterways(source_folder, {"waterbeheercode": 99})
assert len(outside) == 2  # Both source tables exist, but their filtered subsets are empty.
_group_waterways(project, system, None, outside)
assert not system.children()
os._exit(0)
"""
