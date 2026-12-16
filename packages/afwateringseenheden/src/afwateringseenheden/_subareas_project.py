"""Koppel de twee selecteerbare kaartlagen met gewone QGIS-expressies."""

from _discharge_project_layers import load
from _discharge_project_selection import _add_selection_field, _selected_feature
from _qgis_project_writer import _structure_marker, _structure_types
from qgis.core import (
    Qgis,
    QgsExpression,
    QgsFillSymbol,
    QgsGroupLayer,
    QgsMapLayerDependency,
    QgsMarkerSymbol,
    QgsRuleBasedRenderer,
    QgsVectorLayerJoinInfo,
)
from qgis.PyQt.QtGui import QColor

_CONTROLS = {
    "gesloten_lussen": "Gesloten lussen",
    "gedeelde_deelgebieden": "Gedeelde afwateringsdeelgebieden",
    "ongekoppelde_punten": "Punten buiten het waternetwerk",
    "verschoven_punten": "Verschoven afwateringspunten",
    "dubbele_punten": "Dubbele afwateringspunten",
    "overlappende_deelgebieden": "Overlappende afwateringsdeelgebieden",
}


def _selected(layer, field):
    source = QgsExpression.quotedString(layer.id())
    one = f"attribute({_selected_feature(layer)}, {QgsExpression.quotedString(field)})"
    column = QgsExpression.quotedColumnRef(field)
    return f"""CASE WHEN num_selected({source}) = 0 THEN array()
        WHEN num_selected({source}) = 1 THEN array(to_string({one}))
        ELSE aggregate({source}, 'array_agg', to_string({column}),
            filter:=is_selected({source}, @feature)) END"""


def _receiver(areas):
    selected = _selected(areas, "deelgebied_id")
    return f"""array_intersect(string_to_array("deelgebied_ids", ', '), {selected})"""


def _highlight(layer, color):
    props = layer.selectionProperties()
    props.setSelectionRenderingMode(Qgis.SelectionRenderingMode.CustomColor)
    props.setSelectionColor(QColor(color))


def _style_points(points, areas):
    renderer = QgsRuleBasedRenderer(QgsRuleBasedRenderer.Rule(None))
    root = renderer.rootRule()
    types = _structure_types(points, "type") or ["punt"]
    # De schaalgrens aan de uitgezoomde kant is exclusief in QGIS.
    for kind in types:
        label = "duiker/sifon/hevel" if kind == "duiker" else kind
        symbol = _structure_marker(label, inlet=False, goal=False)
        predicate = f'lower(trim("type")) = {QgsExpression.quotedString(kind)}'
        root.appendChild(
            QgsRuleBasedRenderer.Rule(
                symbol, 0, 25001, filterExp=predicate, label=kind.capitalize()
            )
        )
        marker = _structure_marker(label, inlet=False, goal=True)
        root.appendChild(
            QgsRuleBasedRenderer.Rule(
                marker,
                0,
                25001,
                filterExp=f"({predicate}) AND ({_receiver(areas)})",
                label=f"Ontvangend punt · {kind}",
            )
        )
    if "stuw" in types:
        block = QgsMarkerSymbol.createSimple(
            {
                "name": "square",
                "color": "#237447",
                "outline_style": "no",
                "size": "1.4",
            }
        )
        root.appendChild(
            QgsRuleBasedRenderer.Rule(
                block,
                25001,
                100001,
                filterExp="lower(trim(\"type\")) = 'stuw'",
                label="Stuw (overzicht)",
            )
        )
    points.setScaleBasedVisibility(True)
    points.setMinimumScale(100001 if "stuw" in types else 25001)
    points.setRenderer(renderer)
    points.setDisplayExpression('"code"')
    _highlight(points, "#ed8b2f")


def _style_areas(areas, points):
    renderer = QgsRuleBasedRenderer(QgsRuleBasedRenderer.Rule(None))
    colors = ("#d4d4d4", "#c2c2c2", "#e2e2e2", "#b5b5b5")
    root = renderer.rootRule()
    for index, color in enumerate(colors):
        symbol = QgsFillSymbol.createSimple(
            {"color": color, "outline_color": "#787878", "outline_width": "0.2"}
        )
        symbol.setOpacity(0.30)
        root.appendChild(
            QgsRuleBasedRenderer.Rule(
                symbol,
                filterExp=f'"deelgebied_id" % {len(colors)} = {index}',
                label=f"Deelgebieden {index + 1}",
            )
        )
    selected = _selected(points, "deelgebied_ids")
    ids = f"string_to_array(array_to_string({selected}, ', '), ', ')"
    chosen = QgsFillSymbol.createSimple(
        {"color": "15,74,132,165", "outline_color": "#103d71", "outline_width": "0.45"}
    )
    root.appendChild(
        QgsRuleBasedRenderer.Rule(
            chosen,
            filterExp=f'array_contains({ids}, to_string("deelgebied_id"))',
            label="Bij geselecteerde punten",
        )
    )
    areas.setRenderer(renderer)
    areas.setDisplayExpression('"deelgebied_id"')
    _highlight(areas, "#0f4a84")


def add_subareas(project, parent, path):
    group = parent.addGroup("Afwateringsdeelgebieden")
    points = load(path, "afwateringspunten", "Afwateringspunten")
    areas = load(path, "afwateringsdeelgebieden", "Afwateringsdeelgebieden")
    for layer in (points, areas):
        _add_selection_field(layer)
        project.addMapLayer(layer, False)
        group.addLayer(layer).setExpanded(False)
    _style_points(points, areas)
    _style_areas(areas, points)
    checks = group.addGroup("Controle")
    for table, title in _CONTROLS.items():
        layer = load(path.with_name("controle.gpkg"), table, title)
        layer.setDisplayExpression('"melding"')
        project.addMapLayer(layer, False)
        checks.addLayer(layer).setExpanded(False)
    checks.setExpanded(False)
    checks.setItemVisibilityChecked(False)
    # Eén rendercache voor beide richtingen, zonder cyclische laagafhankelijkheden.
    options = QgsGroupLayer.LayerOptions(project.transformContext())
    project.addMapLayer(group.convertToGroupLayer(options), False)
    return points, areas


def link_full_areas(layer, selector, subareas):
    """Toon per set de vereniging van de gebieden bij de geselecteerde knopen."""
    points, areas = subareas
    # Twee losliggende knopen kunnen dezelfde coördinaten of code hebben.
    # Koppel op hun aanvoersegmenten in hetzelfde model, niet op het volgnummer.
    join = QgsVectorLayerJoinInfo()
    join.setJoinLayer(selector)
    join.setJoinFieldName("doel_id")
    join.setTargetFieldName("doel_id")
    join.setJoinFieldNamesSubset(["aanvoersegmenten"])
    join.setPrefix("doel_")
    join.setUsingMemoryCache(True)
    if not layer.addJoin(join):
        raise ValueError(f"Kan {layer.name()} niet aan de gekozen punten koppelen.")
    source = QgsExpression.quotedString(points.id())
    polygons = QgsExpression.quotedString(areas.id())
    selected = _selected(points, "aanvoersegmenten")
    receivers = f"""aggregate({source}, 'array_agg', "aanvoersegmenten",
        filter:={_receiver(areas)})"""
    rule = layer.renderer().rootRule().children()[0]
    rule.setFilterExpression(
        f"""({rule.filterExpression()}) OR ("doel_aanvoersegmenten" <> '[]' AND (
            (num_selected({source}) > 0 AND array_contains({selected}, "doel_aanvoersegmenten"))
            OR (num_selected({polygons}) > 0 AND array_contains({receivers}, "doel_aanvoersegmenten"))))"""
    )
    # Eén dekking voor de laag als geheel voorkomt donkerdere overlap.
    rule.setSymbol(
        QgsFillSymbol.createSimple({"color": "#58b4f7", "outline_style": "no"})
    )
    layer.setOpacity(0.45)
    if not layer.setDependencies(
        {QgsMapLayerDependency(other.id()) for other in (selector, points, areas)}
    ):
        raise ValueError(f"Kan {layer.name()} niet aan de selecties koppelen.")
