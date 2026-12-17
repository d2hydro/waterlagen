"""Toets de uitleg bij opgeslagen afvoeruitkomsten in het QGIS-project."""

import os
from pathlib import Path

import afwateringseenheden
import geopandas as gpd
import pandas as pd
import pyogrio
from afwateringseenheden import qgis_project
from shapely.geometry import LineString, Point


def test_kaart_behoudt_bijdragen_en_volgt_alleen_onzekere_aanvoer(tmp_path, pyqgis):
    area = tmp_path / "afvoerkaart.gpkg"
    control = tmp_path / "controle.gpkg"
    # Lus 1 is via segment 10 bereikbaar, lus 2 via 20. Alleen 10 draagt
    # onzekerheid over bij de samenkomst. Achter segment 13 is het debiet bekend.
    segments = [1, 2, 10, 11, 12, 13, 14, 20]
    lines = gpd.GeoDataFrame(
        {
            "segment_id": segments,
            "status": ["berekend" if n == 13 else "ondergrens" for n in segments],
        },
        geometry=[LineString([(n, 0), (n, 1)]) for n in segments],
        crs=28992,
    )
    pyogrio.write_dataframe(lines, area, layer="debieten")
    sample = lines.iloc[:2].copy()
    sample["q_m3s"] = [0.0, 0.2]
    sample["q_lokaal_m3s"] = [0.0, float("nan")]
    sample["q_lokaal_bekend_m3s"] = [0.0, 0.2]
    pyogrio.write_dataframe(sample, tmp_path / "deels.gpkg", layer="debieten")
    pyogrio.write_dataframe(
        pd.DataFrame(
            {"van_segment": [10, 20, 11, 11, 13], "naar_segment": [11, 11, 12, 13, 14]}
        ),
        control,
        layer="actieve_passages",
    )
    pyogrio.write_dataframe(
        pd.DataFrame(
            {
                "bestemming": ["lusverdeling_onzeker"] * 2,
                "segment_id": [1, 2],
                "q_bekend_m3s": [0.2, 0.1],
                "q_onzeker": [False, False],
            }
        ),
        control,
        layer="balansposten",
    )
    rows = []
    coordinates = []

    def notice(segment, reason, message, amount, distribution="", xy=None):
        rows.append(
            {
                "segment_id": segment,
                "reden": reason,
                "melding": message,
                "q_in_m3s": amount,
                "verdeling": distribution,
            }
        )
        coordinates.append(Point(xy if xy is not None else (segment, 1)))

    loop_reason = "Interne regel of beschikbare afvoer maakt de doorvoer naar de enige uitgang onzeker."
    for loop, outlet in ((1, 10), (2, 20)):
        notice(
            loop,
            loop_reason,
            f"Segment {loop} → {outlet}, aanvoer 0.2 m³/s. {loop_reason}",
            0.2,
        )
    for segment, parent in ((11, 10), (12, 11), (14, 13)):
        notice(
            segment,
            "Gedeeltelijk bekende aanvoer bij samenkomst",
            f"Segment {segment} voert minstens 0.2 m³/s af. Onzekere aanvoer via {parent}.",
            0.2,
        )

    equal_reason = "Geen bruikbare verdeelregel. Gelijke verdeling aangenomen (50/50)."
    for segment, targets, amount in (
        (3, "7, 8", 0.1),
        (4, "7, 8", 0.2),
        (5, "8, 9", 0.3),
    ):
        notice(
            segment,
            equal_reason,
            f"Segment {segment} → {targets}, aanvoer {amount} m³/s.",
            amount,
            xy=(0, 0),
        )
    notice(
        6,
        "Lus zonder verdeelregel. Nettoaanvoer gelijk verdeeld over de open uitgangen.",
        "Segment 6 → 7, 8, aanvoer 0.5 m³/s.",
        0.5,
        "1/2 per uitgaande waterloop (0.25 m³/s bekend).",
        (0, 0),
    )
    pyogrio.write_dataframe(
        gpd.GeoDataFrame(rows, geometry=coordinates, crs=28992),
        control,
        layer="meldingen",
    )
    pyogrio.write_dataframe(
        gpd.GeoDataFrame(
            {
                "lusgroep": [7, 8],
                "koppelstatus": ["te beoordelen", "toegepast"],
                "reden": ["Twee routes", "Bekende route"],
            },
            geometry=[Point(7, 1), Point(8, 1)],
            crs=28992,
        ),
        control,
        layer="lusafvoer",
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
    writers = Path(afwateringseenheden.__file__).resolve().parent
    env.update(
        QT_QPA_PLATFORM="offscreen",
        PYTHONUTF8="1",
        WATERLAGEN_QGIS_WRITER_DIR=str(writers),
    )
    qgis_project._run_qgis(
        qgis_project._qgis_command(env), env, tmp_path, _CHECK.encode("utf-8")
    )


_CHECK = r"""
import os
import sys
from pathlib import Path

from qgis.core import QgsApplication, QgsCoordinateReferenceSystem, QgsProject
sys.path.insert(0, os.environ["WATERLAGEN_QGIS_WRITER_DIR"])
from qgis.core import QgsGeometry, QgsVectorLayer, QgsVariantUtils
from _discharge_project_findings import source_check, unresolved_reason
from _discharge_project_layers import _managed_outlet_passages, _result_issue, attention_layer, control_layers, equal_assumption_layer
from _discharge_project_styles import _discharge_fields
from _discharge_project_layers import style_point_rules
from base64 import b64decode
from xml.etree import ElementTree

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
points = QgsVectorLayer("Point?crs=EPSG:28992", "regels", "memory")
style_point_rules(points, '"regel"', {"m³/s gevraagd"})
cup, = points.renderer().rootRule().children()
svg = ElementTree.fromstring(b64decode(cup.symbol().symbolLayer(0).path().removeprefix("base64:")))
circle, mark = svg
assert circle.get("fill") == "#1f6fb2"
assert mark.get("d") == "M6 6L7.5 19H16.5L18 6"
assert mark.get("fill") == "none" and mark.get("stroke") == "white"
flow = QgsVectorLayer(str(Path("deels.gpkg").resolve()) + "|layername=debieten", "Afvoer", "ogr")
assert flow.isValid()
_discharge_fields(flow)
shown = [f.name() for i, f in enumerate(flow.fields()) if flow.editorWidgetSetup(i).type() != "Hidden"]
assert shown[:2] == ["q_m3s", "q_lokaal_m3s"] and "q_lokaal_bekend_m3s" in shown, shown
partial = next(f for f in flow.getFeatures() if f["segment_id"] == 2)
assert QgsVariantUtils.isNull(partial["q_lokaal_m3s"]) and partial["q_lokaal_bekend_m3s"] == 0.2
point = QgsGeometry.fromWkt("POINT (10 20)")
row = {"functie": "externe aanvoer", "waarde": 0.15, "eenheid": "m³/s"}
audit = [({"brongeometrie_wkt": point.asWkt()}, {"soort":"debiet", "waarde":0.15,
          "reden":"Geen eenduidige ontvangende regionale aansluiting aangetoond."}, "")]
search = "Geen kunstwerk binnen 1,41 m gevonden in HyDAMO of BGT."
classified = [({"beoordelingsreden": search}, point)]
reason = unresolved_reason(row, point, "", classified, audit)
assert reason == search and source_check(reason, row)[0] == "Ligging", reason
assert source_check("Controleer de beschikbare levering.", row)[0] == "Externe aanvoer"
relation = {"verdeelgroepid":"groep", "naarverdeelpuntid":"p", "verdeelregelid":"regel", "toestand":"open", "q_m3s":0}
link = {"verdeelpuntid":"p", "code":"A", "aansluiting":"begin", "segment_id":42}
structure = {"kunstwerkcode":"A", "koppelstatus":"gekoppeld", "passages":"[[41,42],[41,43],[45,44]]"}
def managed(r, l=link, s=structure):
    return _managed_outlet_passages([(r, None)], [(l, None)], [(s, None)])
for state in ["open", "dicht", "begrensd"]:
    assert managed({**relation, "toestand":state}) == {("A",41):{42}}
assert not managed({**relation, "verdeelregelid":None, "toestand":"niet actief"})
assert not managed({**relation, "naarverdeelpuntid":"ander-punt"})
assert not managed(relation, {**link,"aansluiting":"einde"})
assert not managed(relation, s={**structure,"koppelstatus":"te beoordelen"})
assert not _managed_outlet_passages([], [], [])
row = {"segment_id": 41, "reden": "Alle uitgaande passages gesloten"}
kind, reason, _ = _result_issue(row, None, blocked={43, 42})
assert kind == "Onverdeelde afvoer op segment" and "naar segmenten 42, 43" in reason
_, reason, _ = _result_issue(row, None)
assert reason == "Voor de resterende afvoer op segment 41 is geen open verbinding vastgelegd."
scenario = {"area": str(Path("afvoerkaart.gpkg").resolve())}
attachment = Path("kaart.gpkg")
crs = QgsCoordinateReferenceSystem("EPSG:28992")
layers, notices = control_layers(project, attachment, "voorbeeld", scenario, crs, [])
controls = dict(layers)
junctions = {row["code"]: row["reden"] for row in controls["controle-samenkomst"].getFeatures()}
assert "lus 1 (uitgang 10)" in junctions["11"] and "lus 2" not in junctions["11"], junctions
assert "lus 1 (uitgang 10)" in junctions["12"] and "lus 2" not in junctions["12"], junctions
assert "lus" not in junctions["14"], junctions
issues = {row["code"]: row["reden"] for row in controls["controle-afvoer"].getFeatures()}
assert "enige open uitgang naar segment 10" in issues["1"], issues
assert "enige open uitgang naar segment 20" in issues["2"], issues
layer = equal_assumption_layer(project, attachment, "voorbeeld", scenario, crs, notices)
assumptions = {row["code"]: row for row in layer.getFeatures()}
assert set(assumptions) == {"3, 4", "5", "6"}, list(assumptions)
merged = assumptions["3, 4"]
assert merged["aanvoer"] == "Segment 3 levert 0,1000 m³/s. Segment 4 levert 0,2000 m³/s.", merged.attributes()
assert len(merged["bronmelding"].splitlines()) == 2 and "7, 8" in merged["bronmelding"]
assert merged["reden"] == "Zonder verdeelregel krijgt elke uitgaande tak 50% van de aanvoer."
assert assumptions["6"]["label"] == "50% per lusuitgang"

attention = attention_layer(project, attachment, "voorbeeld", scenario, crs)
assert attention.featureCount() == 4
assert not attention.hasScaleBasedVisibility()
loop, equal = attention.renderer().rootRule().children()
assert loop.label() == "Lus met onzekere stroomroute (1)" and loop.active()
assert equal.label() == "Gelijke verdeling aangenomen (3)" and not equal.active()
assert equal.isScaleOK(60000) and not equal.isScaleOK(60002)
assert loop.isScaleOK(429000)
assert {f["code"] for f in attention.getFeatures()} == {"7","3, 4","5","6"}

from qgis.PyQt.QtCore import QSize
from qgis.core import QgsExpressionContext, QgsExpressionContextScope, QgsSymbolLayerUtils
from _discharge_project_styles import _CONTROL_MARKS, control_marker

def size_at(symbol, scale, canvas_mm):
    scope = QgsExpressionContextScope()
    if scale is not None:
        scope.setVariable("map_scale", scale)
        scope.setVariable("map_extent_height", scale * canvas_mm / 1000)
        scope.setVariable("map_extent_width", scale * canvas_mm / 1000 * 1.8)
    context = QgsExpressionContext()
    context.appendScope(scope)
    value, ok = symbol.dataDefinedSize().valueAsDouble(context)
    assert ok
    return value

swatches = {}
for kind in _CONTROL_MARKS:
    symbol = control_marker(kind)
    assert abs(size_at(symbol, None, 0) - symbol.size()) < 1e-8
    laptop = size_at(symbol, 325000, 132)
    desktop = size_at(symbol, 325000, 238)
    detail = size_at(symbol, 26000, 238)
    assert 2.4 < laptop == desktop < detail, (kind, laptop, desktop, detail)
    image = QgsSymbolLayerUtils.symbolPreviewPixmap(symbol, QSize(22, 22)).toImage()
    pixels = tuple(image.pixel(x, y) for y in range(image.height()) for x in range(image.width()))
    assert len(set(pixels)) > 2 and pixels not in swatches, (kind, swatches.get(pixels))
    swatches[pixels] = kind
for control_layer, kind in (
    (controls["controle-samenkomst"], "Aanvoer deels onbekend"),
    (layer, "Automatisch gelijk verdeelde afvoer"),
):
    expected = control_marker(kind)
    assert control_layer.renderer().symbol().symbolLayer(0).path() == expected.symbolLayer(0).path()
os._exit(0)
"""
