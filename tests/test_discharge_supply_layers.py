"""Toets historische invoer en berekende groepsdebieten in de QGIS-kaart."""

import os
from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from xml.etree import ElementTree
from zipfile import ZipFile

import pyogrio
import pytest
import test_afwateringseenheden_upstream
from afwateringseenheden import discharge_cli, qgis_project
from shapely.geometry import Point
from test_management_input import _dry_group, _write_points

completed_run = test_afwateringseenheden_upstream.completed_run


def _project_tree(project):
    with ZipFile(project) as archive:
        definition = next(name for name in archive.namelist() if name.endswith(".qgs"))
        return ElementTree.fromstring(archive.read(definition))


def _edition(completed_run, destination, distribution=None):
    options = discharge_cli.DischargeOptions(
        completed_run,
        constant=5 * 86400000 / (9 * 0.05),
        distribution=distribution,
        selected="zomer_droog" if distribution else None,
    )
    analysis = discharge_cli.analyse_discharge(options)
    return discharge_cli.write_discharge_scenario(analysis, destination, confirmed=True)


@pytest.mark.skipif(
    os.name != "nt", reason="Toets de lokale Windows-installatie van PyQGIS"
)
def test_aanvoerkaart_toont_invoer_en_resultaten_apart_en_rws_alleen_in_legenda(
    tmp_path, completed_run
):
    try:
        qgis_project._qgis_command({})
    except RuntimeError as error:
        pytest.skip(str(error))
    package = _dry_group(tmp_path, closed=False)
    points = pyogrio.read_dataframe(package, layer="inlaten_doorlaten")
    locations = {
        "A": Point(5.5, 3.5),
        "B": Point(5.5, 1.5),
        "201K": Point(6.5, 3.0),
        "257IA": Point(7.5, 2.5),
    }
    points.set_geometry([locations[code] for code in points.code], inplace=True)
    pyogrio.write_dataframe(points, package, layer="inlaten_doorlaten")
    with closing(connect(package)) as db, db:
        db.execute(
            "UPDATE verdeelgroepen SET regel='m³/s', waarde=1 WHERE aansluiting='Schabbert 257IA'"
        )
        db.execute(
            "UPDATE verdeelgroepen SET regel='Restant', waarde=NULL WHERE aansluiting='RWS'"
        )
    _write_points(
        package,
        [
            {
                "code": "PCT",
                "functie": "verdelen",
                "eenheid": "%",
                "zomer_droog": 40.0,
                "geometry": Point(100, 100),
            },
            {
                "code": "POMP",
                "functie": "externe aanvoer",
                "eenheid": "m³/s",
                "zomer_droog": 0.0,
                "van_waterloop": "bron-50",
                "naar_waterloop": "bron-60",
                "geometry": Point(9.5, 2.5),
            },
        ],
    )
    edition = _edition(completed_run, tmp_path, package)
    project = qgis_project.create_discharge_project(edition / "afvoerkaart.gpkg")
    root = _project_tree(project)
    scenario = root.find(
        "./layer-tree-group/layer-tree-group[@name='01 Scenario’s']/layer-tree-group"
    )
    supply = scenario.find("./layer-tree-group[@name='Aanvoer en waterverdeling']")
    assert [item.get("name") for item in supply if item.tag != "customproperties"] == [
        "Aanvoer en doorvoer bij opgegeven punten (m³/s)",
        "Opgegeven debieten en percentages",
        "Grote Pand",
    ]
    source_node = supply.find(
        "./layer-tree-layer[@name='Opgegeven debieten en percentages']"
    )
    result_node = supply.find(
        "./layer-tree-layer[@name='Aanvoer en doorvoer bij opgegeven punten (m³/s)']"
    )
    assert source_node.get("checked") == "Qt::Unchecked"
    assert result_node.get("checked") == "Qt::Checked"
    group = supply.find("./layer-tree-group[@name='Grote Pand']")
    assert [item.get("name") for item in group.findall("./layer-tree-layer")] == [
        "Locatie Grote Pand",
        "Aanvoer naar Grote Pand",
        "Afvoer vanuit Grote Pand",
        "Waterverdeling (m³/s)",
    ]
    assert all(
        n.get("checked") == "Qt::Checked" for n in group.findall("layer-tree-layer")
    )
    assert (
        scenario.find(
            "./layer-tree-group[@name='Controles en onzekerheden']/layer-tree-group[@name='Aangenomen waterverdeling']/layer-tree-layer[@name='Automatisch gelijk verdeelde afvoer']"
        )
        is not None
    )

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
    env.update(
        QT_QPA_PLATFORM="offscreen",
        PYTHONUTF8="1",
        TEST_PROJECT=str(project),
        TEST_CONTROL=str(edition / "controle.gpkg"),
        TEST_QGIS_WRITERS=str(Path(qgis_project.__file__).parent),
    )
    qgis_project._run_qgis(
        qgis_project._qgis_command(env),
        env,
        tmp_path,
        r"""
import os
from qgis.core import QgsApplication, QgsProject, QgsVariantUtils
app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
assert project.read(os.environ["TEST_PROJECT"])
import sys
sys.path.insert(0, os.environ["TEST_QGIS_WRITERS"])
from qgis.core import QgsGeometry
from _discharge_project_findings import audit_for_scenario, historical_reason, unresolved_reason
from _discharge_project_layers import _merge_issues
point = QgsGeometry.fromWkt("POINT (1 2)")
other = QgsGeometry.fromWkt("POINT (10 2)")
src = {"code": "S1", "waarde": 0.0, "eenheid": "m³/s", "bronkolom": "winter"}
original = {"code": "S1", "scenario": "winter", "verdeelpuntid": "p1", "brongeometrie_wkt": "POINT (1 2)"}
decision = {"code": "S1", "scenario": "vroeger", "bronpuntid": "p1", "waarde": "0", "soort": "debiet", "status": "te beoordelen", "reden": "Beide lozingsroutes kunnen hetzelfde water aanvoeren."}
report = {"scenarios": {"vroeger": "winter"}, "historische_scenarios": [{"code": "vroeger", "scenarioid": "uuid"}], "afsprakencontrole": [decision], "broncontrole_chris": [original]}
scenario = {"id": "uuid", "input_code": "winter"}
entries = audit_for_scenario(report, scenario)["S1"]
assert historical_reason(entries, src, point) == decision["reden"]
assert not historical_reason(entries, {**src, "waarde": None}, point)
assert not historical_reason(entries, {**src, "eenheid": "%"}, point)
assert not historical_reason(entries, src, other)
assert not audit_for_scenario(report, {**scenario, "id": "andere-editie"})
evidence = {"beoordelingsreden": "De waterlopen stromen hier uit elkaar.", "passages": "[]"}
legacy = "Scenario winter: bevestig de gerichte waterloop bij S1."
assert unresolved_reason(src, point, legacy, [(evidence, point)], []) == evidence["beoordelingsreden"]
assert "geen oorzaak" in unresolved_reason(src, point, legacy, [(evidence, other)], [])
first = {"code": "A", "soort": "Restant", "reden": "geen uitlaat", "hoeveelheid": "1 m³/s"}
second = {**first, "code": "B", "hoeveelheid": "2 m³/s"}
result, = _merge_issues([(first, point), (first, point), (second, point)])
assert result[0]["reden"] == "geen uitlaat"
assert result[0]["bronmelding"].count("A · 1 m³/s") == result[0]["bronmelding"].count("B · 2 m³/s") == 1

source, = project.mapLayersByName("Opgegeven debieten en percentages")
results, = project.mapLayersByName("Aanvoer en doorvoer bij opgegeven punten (m³/s)")
from qgis.core import QgsExpressionContext, QgsExpressionContextScope, QgsSymbolLayer
normal, external = results.renderer().rootRule().children()
assert external.label() == "Aanvoer van buiten het model"
assert external.filterExpression() == '"q_uitwisseling_m3s" IS NOT NULL'
assert external.symbol().symbolLayer(1).properties()["name"] == "filled_arrowhead"
ring = normal.symbol()
for scale, expected_size, expected_width in (
    (10000, 6.4, 0.55), (138000, 4.8, 0.415), (400000, 3.2, 0.28)
):
    scope = QgsExpressionContextScope()
    scope.setVariable("map_scale", scale)
    context = QgsExpressionContext()
    context.appendScope(scope)
    size = ring.dataDefinedSize().valueAsDouble(context)
    width = ring.symbolLayer(0).dataDefinedProperties().property(QgsSymbolLayer.PropertyStrokeWidth).valueAsDouble(context)
    assert size[1] and abs(size[0] - expected_size) < 1e-8, size
    assert width[1] and abs(width[0] - expected_width) < 1e-8, width
source_rows = {row["code"]: row for row in source.getFeatures()}
output_rows = {row["code"]: row for row in results.getFeatures()}
assert output_rows["PCT"]["waarde"] == 40
assert source_rows["PCT"]["waarde"] == 40 and source_rows["PCT"]["eenheid"] == "%"
assert QgsVariantUtils.isNull(output_rows["PCT"]["q_berekend_m3s"])
assert output_rows["POMP"]["q_berekend_m3s"] == 0
from qgis.core import QgsExpressionContext, QgsExpressionContextUtils, QgsMapSettings, QgsMapRendererCustomPainterJob
from qgis.PyQt.QtCore import QSize
from qgis.PyQt.QtGui import QImage, QPainter, QColor
for active_layers, expect_diamond in (([source], True), ([results, source], False), ([source], True)):
    settings = QgsMapSettings()
    settings.setLayers(active_layers)
    settings.setDestinationCrs(source.crs())
    settings.setOutputSize(QSize(150, 150))
    bounds = source_rows["POMP"].geometry().boundingBox()
    bounds.grow(0.1)
    settings.setExtent(bounds)
    settings.setFlag(QgsMapSettings.DrawLabeling, False)
    context = QgsExpressionContext()
    context.appendScopes([QgsExpressionContextUtils.globalScope(), QgsExpressionContextUtils.projectScope(project), QgsExpressionContextUtils.mapSettingsScope(settings)])
    settings.setExpressionContext(context)
    image = QImage(150, 150, QImage.Format_ARGB32_Premultiplied)
    image.fill(QColor("white"))
    painter = QPainter(image)
    job = QgsMapRendererCustomPainterJob(settings, painter)
    job.renderSynchronously()
    painter.end()
    has_diamond = any(image.pixelColor(x, y).name() == "#703388" for x in range(60, 90) for y in range(60, 90))
    assert has_diamond == expect_diamond, ("invoerruit", has_diamond, expect_diamond)
    has_arrow = any(image.pixelColor(x, y).name() == "#6525a5" for x in range(40, 100) for y in range(55, 95))
    assert has_arrow == (results in active_layers), ("externe bronpijl", has_arrow, active_layers)
from qgis.core import QgsVectorLayer
center, = project.mapLayersByName("Locatie Grote Pand")
stored_groups = QgsVectorLayer(os.environ["TEST_CONTROL"] + "|layername=verdeelgroepen", "", "ogr")
stored, = stored_groups.getFeatures()
site, = center.getFeatures()
assert site["naam"] == "Grote Pand" and site.geometry().equals(stored.geometry())
assert center.labelsEnabled() and not center.labeling().settings().scaleVisibility
assert center.renderer().symbol().symbolLayer(0).properties()["name"] == "diamond"
outgoing, = project.mapLayersByName("Afvoer vanuit Grote Pand")
assert not any(row["aansluiting"] == "RWS" for row in outgoing.getFeatures())
out_labels = {item.label() for item in outgoing.renderer().legendSymbolItems()}
assert "RWS · 3,00 m³/s" in out_labels
scheme, = project.mapLayersByName("Waterverdeling (m\u00b3/s)")
assert scheme.featureCount() == 4
labels = {item.label() for item in scheme.renderer().legendSymbolItems()}
assert {"RWS \u00b7 3,00 m\u00b3/s", "Aanvoer \u00b7 5,00 m\u00b3/s", "Afvoer \u00b7 5,00 m\u00b3/s"} <= labels
assert not any(row["aansluiting"] == "RWS" for row in scheme.getFeatures())
os._exit(0)
""".encode("utf-8"),
    )

    without_supply = _edition(completed_run, tmp_path)
    simple = qgis_project.create_discharge_project(without_supply / "afvoerkaart.gpkg")
    assert (
        _project_tree(simple).find(
            ".//layer-tree-group[@name='Aanvoer en waterverdeling']"
        )
        is None
    )
