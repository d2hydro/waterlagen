"""Toets historische invoer en berekende groepsdebieten in de QGIS-kaart."""

import os
from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from xml.etree import ElementTree
from zipfile import ZipFile

import geopandas as gpd
import pyogrio
import test_afwateringseenheden_upstream
from afwateringseenheden import discharge_cli, qgis_project
from shapely.geometry import LineString, Point, box
from test_management_input import _dry_group, _write_points

completed_run = test_afwateringseenheden_upstream.completed_run


def _project_tree(project):
    with ZipFile(project) as archive:
        definition = next(name for name in archive.namelist() if name.endswith(".qgs"))
        return ElementTree.fromstring(archive.read(definition))


def _edition(completed_run, destination, distribution=None):
    options = discharge_cli.DischargeOptions(
        completed_run,
        constant=5 * 86_400_000 / 9,
        distribution=distribution,
        selected="zomer_droog" if distribution else None,
    )
    analysis = discharge_cli.analyse_discharge(options)
    return discharge_cli.write_discharge_scenario(analysis, destination, confirmed=True)


def test_aanvoerkaart_toont_invoer_en_resultaten_apart_en_rws_alleen_in_legenda(
    tmp_path, completed_run, pyqgis
):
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
                "kunstwerktype": "Gemaal beheerregister",
                "functie": "externe aanvoer",
                "eenheid": "m³/s",
                "zomer_droog": 0.0,
                "van_waterloop": "bron-50",
                "naar_waterloop": "bron-60",
                "geometry": Point(9.5, 2.5),
            },
        ],
    )
    signals = completed_run / "signaalkaart.gpkg"
    for table, geom in (
        ("duikers_afwateringsgrens", LineString([(5, 2), (6, 2)])),
        ("duikervlakken_afwateringsgrens", box(5, 2, 6, 3)),
    ):
        features = gpd.GeoDataFrame(
            {"id": ["BGT-1"], "bronhouder": ["38"]}, geometry=[geom], crs=points.crs
        )
        pyogrio.write_dataframe(features, signals, layer=table)
    edition = _edition(completed_run, tmp_path, package)
    control = edition / "controle.gpkg"
    layer = "koppelingen_waterverdeling"
    diagnostic = pyogrio.read_dataframe(control, layer=layer, where="code = 'POMP'")
    diagnostic = diagnostic.assign(
        aansluiting="te beoordelen",
        segment_id=20,
        naar_segment=50,
        reden="Splitsing bij segment 20 blijft vrij. De inlaatregels zijn daar samen niet uitvoerbaar.",
        q_aanvoer_extern_m3s=None,
    )
    pyogrio.write_dataframe(diagnostic, control, layer=layer, append=True)
    project = qgis_project.create_discharge_project(edition / "afvoerkaart.gpkg")
    root = _project_tree(project)
    root_groups = root.findall("./layer-tree-group/layer-tree-group")
    input_group, background_group = root_groups[-2:]
    assert input_group.get("name") == "04 Invoer waterverdeling"
    assert background_group.get("name") == "05 Achtergrondkaarten"
    scenarios_group, units_group, system_group = root_groups[:3]
    signal_group = units_group.find("./layer-tree-group[@name='Signaalkaart']")
    assert units_group.get("name") == "02 Afwatering"
    assert scenarios_group.get("name") == "01 Afvoerkaarten"
    assert system_group.get("name") == "03 Watersysteem"
    (units,) = units_group.findall("layer-tree-layer")
    assert units.get("name") == "Afwateringseenheden"
    assert units.get("checked") == "Qt::Checked"
    assert signal_group.get("name") == "Signaalkaart"
    assert signal_group.get("expanded") == "1"
    assert signal_group.get("checked") == "Qt::Unchecked"
    signal_layers = signal_group.findall("layer-tree-layer")
    assert [node.get("name") for node in signal_layers] == [
        "BGT-duikerlijnen",
        "BGT-duikervlakken",
    ]
    assert all(
        "signaalkaart.gpkg|layername=" in node.get("source") for node in signal_layers
    )
    assert (
        input_group.find("./layer-tree-layer[@name='Inlaten, doorlaten en uitlaten']")
        is not None
    )
    scenario = root.find(
        "./layer-tree-group/layer-tree-group[@name='01 Afvoerkaarten']/layer-tree-group"
    )
    supply = scenario.find("./layer-tree-group[@name='Aanvoer en waterverdeling']")
    assert [item.get("name") for item in supply if item.tag != "customproperties"] == [
        "Grote Pand",
        "Externe aanvoer (m³/s)",
        "Aanvoer en doorvoer bij opgegeven punten (m³/s)",
        "Opgegeven debieten en percentages",
    ]
    source_node = supply.find(
        "./layer-tree-layer[@name='Opgegeven debieten en percentages']"
    )
    result_node = supply.find(
        "./layer-tree-layer[@name='Aanvoer en doorvoer bij opgegeven punten (m³/s)']"
    )
    assert source_node.get("checked") == "Qt::Unchecked"
    assert result_node.get("checked") == "Qt::Checked"
    external_node = supply.find("./layer-tree-layer[@name='Externe aanvoer (m³/s)']")
    assert external_node.get("checked") == "Qt::Checked"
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
from _discharge_project_layers import _merge_issues, _set_point_delivery
from qgis.core import QgsFeature, QgsVariantUtils, QgsVectorLayer
os.environ["WATERLAGEN_QGIS_WRITER_DIR"] = os.environ["TEST_QGIS_WRITERS"]
from _discharge_project_writer import _group_waterways
mixed = QgsVectorLayer("LineString?crs=EPSG:28992&field=bronbestand:string", "hydroobject_segment", "memory")
for path in ("a.gpkg", "b.gpkg", None):
    feature = QgsFeature(mixed.fields())
    feature["bronbestand"] = path
    feature.setGeometry(QgsGeometry.fromWkt("LINESTRING(1 1, 2 2)"))
    assert mixed.dataProvider().addFeatures([feature])[0]
probe = project.layerTreeRoot().addGroup("Toets bronindeling")
_group_waterways(project, probe, mixed, [])
waterways = probe.findGroup("Waterlopen")
assert not waterways.itemVisibilityChecked()
node, = waterways.children()
assert node.name() == "hydroobject_segment"
assert node.itemVisibilityChecked()
values = [feature["bronbestand"] for feature in node.layer().getFeatures()]
assert len(values) == 3 and {"a.gpkg", "b.gpkg"}.issubset(values)
assert sum(QgsVariantUtils.isNull(value) for value in values) == 1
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
legacy_bron = {"stand": "opgegeven"}
_set_point_delivery(legacy_bron, None, 0.4, "Archief", [{"aansluiting": "bron"}], {})
assert legacy_bron["q_berekend_m3s"] == 0.4
assert legacy_bron["debietstatus"] == "Ondergrens"

partial_bron = {"stand": "opgegeven"}
_set_point_delivery(partial_bron, None, 0.4, "Rekenresultaat", [
    {"aansluiting": "bron", "q_totaal_m3s": 0.5, "q_totaal_onzeker": True}
], {})
assert partial_bron["q_berekend_m3s"] == 0.5
assert partial_bron["debietstatus"] == "Ondergrens"

result, = _merge_issues([(first, point), (first, point), (second, point)])
assert result[0]["reden"] == "geen uitlaat"
assert result[0]["bronmelding"].count("A · 1 m³/s") == result[0]["bronmelding"].count("B · 2 m³/s") == 1

source, = project.mapLayersByName("Opgegeven debieten en percentages")
results, = project.mapLayersByName("Aanvoer en doorvoer bij opgegeven punten (m³/s)")
from qgis.core import (
    QgsExpression, QgsExpressionContext, QgsExpressionContextScope,
    QgsFeature, QgsSymbolLayer,
)
units, = project.mapLayersByName("Afwateringseenheden")
assert project.layerTreeRoot().findLayer(units.id()).isVisible()
outline = units.renderer().symbol().symbolLayer(0).dataDefinedProperties()
for scale, fill_range, edge_range in (
    (300000, (3, 3), (24, 24)),
    (50000, (7, 11), (46, 56)),
    (20000, (14, 19), (78, 89)),
    (5000, (32, 32), (155, 155)),
):
    scope = QgsExpressionContextScope()
    scope.setVariable("map_scale", scale)
    ctx = QgsExpressionContext()
    ctx.appendScope(scope)
    fill, ok = outline.property(QgsSymbolLayer.PropertyFillColor).valueAsColor(ctx)
    assert ok and fill_range[0] <= fill.alpha() <= fill_range[1], (scale, fill.getRgb())
    edge, ok = outline.property(QgsSymbolLayer.PropertyStrokeColor).valueAsColor(ctx)
    assert ok and edge_range[0] <= edge.alpha() <= edge_range[1], (scale, edge.getRgb())
direction, = project.mapLayersByName("Stroomrichting")
direction_rule, = direction.renderer().rootRule().children()
expression = QgsExpression(direction_rule.filterExpression())
for scale, length, value, visible in (
    (26000, 100, None, True),
    (26000, 100, 0, True),
    (26000, 100, 0.001, True),
    (26000, 20, None, False),
    (200000, 1800, None, True),
    (200000, 1800, 0, True),
    (200000, 400, None, False),
    (200000, 400, 0, False),
    (200000, 400, 0.1, False),
    (200000, 400, 1, True),
):
    scope = QgsExpressionContextScope()
    scope.setVariable("map_scale", scale)
    context = QgsExpressionContext()
    context.appendScope(scope)
    feature = QgsFeature(direction.fields())
    feature["q_m3s"] = value
    feature.setGeometry(QgsGeometry.fromWkt(f"LINESTRING (0 0, {length} 0)"))
    context.setFeature(feature)
    assert bool(expression.evaluate(context)) == visible, (scale, length, value, expression.evalErrorString())
external, = project.mapLayersByName("Externe aanvoer (m³/s)")
from qgis.core import QgsLayerTreeModel
legend = QgsLayerTreeModel(project.layerTreeRoot())
for layer in (results, external):
    node = project.layerTreeRoot().findLayer(layer.id())
    symbol_node, = legend.layerLegendNodes(node)
    assert symbol_node.isEmbeddedInParent(), layer.name()
    assert layer.renderer().type() == "singleSymbol"
assert external.subsetString() == '"q_uitwisseling_m3s" IS NOT NULL'
assert external.renderer().symbol().symbolLayer(2).properties()["name"] == "filled_arrowhead"
assert '"q_berekend_m3s"' in external.labeling().settings().fieldName
assert '"q_berekend_m3s"' in results.labeling().settings().fieldName
assert external.fields().field("q_berekend_m3s").alias() == "Totale afvoer (m³/s)"
assert "Totale afvoer" in external.mapTipTemplate()
assert "Externe aanvoer" in external.mapTipTemplate()
point, = external.getFeatures()
assert point["code"] == "POMP"
assert point["kunstwerktype"] == "Gemaal beheerregister"
assert point["q_uitwisseling_m3s"] == 0
ring = results.renderer().symbol()
for scale, expected_size in (
    (10000, 6.1), (138000, 4.775), (400000, 3.45)
):
    scope = QgsExpressionContextScope()
    scope.setVariable("map_scale", scale)
    context = QgsExpressionContext()
    context.appendScope(scope)
    size = ring.dataDefinedSize().valueAsDouble(context)
    assert size[1] and abs(size[0] - expected_size) < 1e-8, size
    external_size, ok = external.renderer().symbol().symbolLayer(0).dataDefinedProperties().property(QgsSymbolLayer.PropertySize).valueAsDouble(context)
    assert ok and abs(external_size - {10000: 4.8, 138000: 4.125, 400000: 3.45}[scale]) < 1e-8
    arrow_layer = external.renderer().symbol().symbolLayer(2)
    arrow_size, ok = arrow_layer.dataDefinedProperties().property(QgsSymbolLayer.PropertySize).valueAsDouble(context)
    assert ok and abs(arrow_size - external_size * 3.5 / 4.6) < 0.0001
source_rows = {row["code"]: row for row in source.getFeatures()}
output_rows = {row["code"]: row for row in results.getFeatures()}
assert output_rows["PCT"]["waarde"] == 40
assert source_rows["PCT"]["waarde"] == 40 and source_rows["PCT"]["eenheid"] == "%"
assert QgsVariantUtils.isNull(output_rows["PCT"]["q_berekend_m3s"])
from qgis.core import QgsVectorLayer
links = QgsVectorLayer(os.environ["TEST_CONTROL"] + "|layername=koppelingen_waterverdeling", "", "ogr")
real, = [r for r in links.getFeatures() if r["code"] == "POMP" and r["aansluiting"] == "bron"]
assert point["q_berekend_m3s"] == real["q_totaal_m3s"]
assert output_rows["POMP"]["q_berekend_m3s"] == point["q_berekend_m3s"]
assert output_rows["POMP"]["passages"] == "50 → 60"
assert any(
    feature["code"] == "POMP"
    and feature["reden"] == "Splitsing bij segment 20 blijft vrij."
    for layer in project.mapLayers().values()
    if {"code", "reden"} <= set(layer.fields().names())
    for feature in layer.getFeatures()
)

from qgis.core import QgsExpressionContext, QgsExpressionContextUtils, QgsMapSettings, QgsMapRendererCustomPainterJob
from qgis.PyQt.QtCore import QSize
from qgis.PyQt.QtGui import QImage, QPainter, QColor
for active_layers, expect_diamond, expect_arrow in (
    ([source], True, False),
    ([results, source], False, False),
    ([external, results, source], False, True),
    ([external], False, True),
):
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
    has_arrow = any(image.pixelColor(x, y).name() == "#ef3934" for x in range(40, 100) for y in range(55, 95))
    assert has_arrow == expect_arrow, ("externe bronpijl", has_arrow, active_layers)
from qgis.core import QgsVectorLayer
center, = project.mapLayersByName("Locatie Grote Pand")
stored_groups = QgsVectorLayer(os.environ["TEST_CONTROL"] + "|layername=verdeelgroepen", "", "ogr")
assert "|layername=verdeelgroepen" in center.source(), center.source()
stored, = stored_groups.getFeatures()
site, = center.getFeatures()
assert site["naam"] == "Grote Pand" and site.geometry().equals(stored.geometry())
assert center.labelsEnabled() and not center.labeling().settings().scaleVisibility
assert center.renderer().symbol().symbolLayer(0).color().name() == "#00a846"
incoming, = project.mapLayersByName("Aanvoer naar Grote Pand")
from qgis.core import Qgis
for supply_layer in (results, external, incoming):
    placement = supply_layer.labeling().settings()
    assert placement.placement == Qgis.LabelPlacement.OrderedPositionsAroundPoint
    assert placement.offsetType == Qgis.LabelOffsetType.FromSymbolBounds
    assert placement.dist >= 1
for point_layer in (center, incoming):
    fmt = point_layer.labeling().settings().format()
    assert fmt.font().bold() and not fmt.background().enabled()
    assert fmt.buffer().enabled() and fmt.buffer().color().name() == "#ffffff"
    assert abs(fmt.buffer().size() - 0.65) < 1e-6
assert not project.layerTreeRoot().findLayer(center.id()).parent().isExpanded()
assert project.layerTreeRoot().findLayer(center.id()).isVisible()
assert center.renderer().symbol().symbolLayer(0).properties()["name"] == "diamond"
outgoing, = project.mapLayersByName("Afvoer vanuit Grote Pand")
assert not any(row["aansluiting"] == "RWS" for row in outgoing.getFeatures())
out_labels = {item.label() for item in outgoing.renderer().legendSymbolItems()}
assert "RWS · 3,0000 m³/s" in out_labels
scheme, = project.mapLayersByName("Waterverdeling (m\u00b3/s)")
assert scheme.featureCount() == 4
for heading, color in zip(scheme.renderer().rootRule().children(), ("#176fbc", "#ab4400")):
    for rule in heading.children():
        symbol = rule.symbol()
        if symbol:
            assert symbol.symbolLayer(0).color().name() == "#ffffff"
            assert symbol.symbolLayer(0).width() == 1.25
            assert symbol.symbolLayer(1).color().name() == color
            assert symbol.symbolLayer(1).width() == 0.8
            assert symbol.symbolLayer(1).properties()["line_style"] == "dash"
            from base64 import b64decode
            glyph = symbol.symbolLayer(2).subSymbol().symbolLayer(0)
            assert glyph.layerType() == "SvgMarker"
            svg = b64decode(glyph.path().removeprefix("base64:")).decode()
            assert 'viewBox="0 0 30 15"' in svg and color in svg
            arrow_scope = QgsExpressionContextScope()
            arrow_scope.setVariable("map_scale", 300000)
            arrow_context = QgsExpressionContext()
            arrow_context.appendScope(arrow_scope)
            assert abs(symbol.symbolLayer(2).subSymbol().dataDefinedSize().valueAsDouble(arrow_context)[0] - 4.8) < 1e-8
            from qgis.core import QgsFeature, QgsGeometry, QgsPointXY
            arrow = symbol.symbolLayer(2)
            assert arrow.placements() == Qgis.MarkerLinePlacement.Interval
            assert not symbol.clipFeaturesToExtent()
            assert arrow.intervalUnit() == arrow.offsetAlongLineUnit() == Qgis.RenderUnit.MapUnits
            for length, scale, count in [(4421, 296689, 2), (4421, 64658, 4), (828, 296689, 1)]:
                feature = QgsFeature()
                feature.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(0, 0), QgsPointXY(length, 0)]))
                arrow_context.setFeature(feature)
                arrow_scope.setVariable("map_scale", scale)
                props = arrow.dataDefinedProperties()
                step, ok = props.property(QgsSymbolLayer.PropertyInterval).valueAsDouble(arrow_context)
                offset, ok_offset = props.property(QgsSymbolLayer.PropertyOffsetAlongLine).valueAsDouble(arrow_context)
                assert ok and ok_offset
                if color == "#176fbc":
                    assert step == 2 * length
                    assert abs(offset - length * (0.52 if length > 3500 else 0.68)) < 1e-8
                    assert symbol.symbolLayerCount() == 4
                    extra = symbol.symbolLayer(3).dataDefinedProperties()
                    enabled, ok_enabled = extra.property(QgsSymbolLayer.Property.LayerEnabled).valueAsBool(arrow_context)
                    assert ok_enabled and enabled == (length > 3500)
                    assert abs(extra.property(QgsSymbolLayer.PropertyOffsetAlongLine).valueAsDouble(arrow_context)[0] - 0.83 * length) < 1e-8
                else:
                    assert abs(step - length / count) < 1e-8
                    assert abs(offset - step / 2) < 1e-8
context = QgsExpressionContext()
scope = QgsExpressionContextScope()
scope.setVariable("map_scale", 300000)
context.appendScope(scope)
assert abs(center.renderer().symbol().dataDefinedSize().valueAsDouble(context)[0] - 3.65) < 1e-8
from qgis.core import QgsPalLayerSettings
lab = center.labeling().settings()
assert lab.zIndex == 100 and lab.quadOffset == QgsPalLayerSettings.QuadrantRight
for scale, expected in ((300000, 8.5), (26000, 10.5)):
    scope.setVariable("map_scale", scale)
    assert lab.dataDefinedProperties().property(QgsPalLayerSettings.Size).valueAsDouble(context) == (expected, True)
labels = {item.label() for item in scheme.renderer().legendSymbolItems()}
assert {"RWS \u00b7 3,0000 m\u00b3/s", "Aanvoer \u00b7 5,0000 m\u00b3/s", "Afvoer \u00b7 5,0000 m\u00b3/s"} <= labels
assert not any(row["aansluiting"] == "RWS" for row in scheme.getFeatures())
os._exit(0)
""".encode("utf-8"),
    )

    without_supply = _edition(completed_run, tmp_path)
    simple = qgis_project.create_discharge_project(without_supply / "afvoerkaart.gpkg")
    root_groups = _project_tree(simple).findall("./layer-tree-group/layer-tree-group")
    assert root_groups[-1].get("name") == "04 Achtergrondkaarten"
    assert (
        _project_tree(simple).find(
            ".//layer-tree-group[@name='Aanvoer en waterverdeling']"
        )
        is None
    )
