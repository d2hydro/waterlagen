"""Koppel de twee selecteerbare kaartlagen met gewone QGIS-expressies."""

from _discharge_project_layers import load
from _discharge_project_selection import _add_selection_field, _selected_feature
from _qgis_project_writer import _structure_marker, _structure_types
from qgis.core import (
    Qgis,
    QgsExpression,
    QgsFillSymbol,
    QgsMapLayerDependency,
    QgsProperty,
    QgsRuleBasedRenderer,
    QgsSymbolLayer,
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


def _style_points(points, areas=None, *, own_points=False):
    renderer = QgsRuleBasedRenderer(QgsRuleBasedRenderer.Rule(None))
    root = renderer.rootRule()
    fields = points.fields().names()
    types = _structure_types(points, "type") or ["punt" if own_points else "stuw"]
    size = QgsProperty.fromExpression(
        "scale_linear(@map_scale, 25000, 100000, 5.4, 3.0)"
    )
    receiver = _receiver(areas) if areas is not None else None
    target = "Punt" if own_points else "Stuw"
    for kind in types:
        symbol_kind = "duiker/sifon/hevel" if kind == "duiker" else kind
        symbol = _structure_marker(symbol_kind, inlet=False, goal=False)
        symbol.setSize(5.4)
        symbol.setDataDefinedSize(size)
        predicate = (
            f"coalesce(nullif(lower(trim(\"type\")), ''), 'punt') = {QgsExpression.quotedString(kind)}"
            if "type" in fields
            else "true"
        )
        root.appendChild(
            QgsRuleBasedRenderer.Rule(
                symbol,
                0,
                100001,
                filterExp=f"({predicate}) AND NOT ({receiver})"
                if receiver
                else predicate,
                label=kind.capitalize(),
            )
        )
        if receiver:
            marker = _structure_marker(symbol_kind, inlet=False, goal=True)
            marker.setDataDefinedSize(size)
            root.appendChild(
                QgsRuleBasedRenderer.Rule(
                    marker,
                    0,
                    100001,
                    filterExp=f"({predicate}) AND ({receiver})",
                    label=f"{target} waar het gekozen deelgebied op afwatert",
                )
            )
    points.setScaleBasedVisibility(True)
    points.setMinimumScale(100001)
    points.setRenderer(renderer)
    display_fields = [
        QgsExpression.quotedColumnRef(field)
        for field in ("code", "kunstwerkcode", "naam", "doel_id")
        if field in fields
    ]
    if display_fields:
        display = (
            f"coalesce({', '.join(display_fields)})"
            if len(display_fields) > 1
            else display_fields[0]
        )
        points.setDisplayExpression(display)
    points.setName(
        "Punt kiezen (met Objecten selecteren)"
        if own_points
        else "Stuw kiezen (met Select Features)"
    )
    _highlight(points, "#ed8b2f")


def selected_name(own_points):
    """Geef de verwijzing voor geselecteerde resultaten."""
    return "het gekozen punt" if own_points else "de gekozen stuw"


def _style_areas(areas, points, *, own_points):
    base = QgsFillSymbol.createSimple(
        {"color": "#d4d4d4", "outline_color": "#787878", "outline_width": "0.2"}
    )
    base.setOpacity(0.30)
    base.symbolLayer(0).setDataDefinedProperty(
        QgsSymbolLayer.Property.FillColor,
        QgsProperty.fromExpression(
            "array_get(array('#d4d4d4', '#c2c2c2', '#e2e2e2', '#b5b5b5'), "
            '"deelgebied_id" % 4)'
        ),
    )
    renderer = QgsRuleBasedRenderer(base)
    root = renderer.rootRule()
    root.children()[0].setLabel("Deelgebied")
    selected = _selected(points, "deelgebied_ids")
    ids = f"string_to_array(array_to_string({selected}, ', '), ', ')"
    chosen = QgsFillSymbol.createSimple(
        {"color": "15,74,132,165", "outline_color": "#103d71", "outline_width": "0.45"}
    )
    root.appendChild(
        QgsRuleBasedRenderer.Rule(
            chosen,
            filterExp=f'array_contains({ids}, to_string("deelgebied_id"))',
            label=f"Deelgebied van {selected_name(own_points)}",
        )
    )
    areas.setRenderer(renderer)
    areas.setDisplayExpression('"deelgebied_id"')
    _highlight(areas, "#0f4a84")


def add_subareas(project, parent, path):
    group = parent.addGroup("Afwateringsdeelgebieden")
    points = load(path, "afwateringspunten")
    areas = load(path, "afwateringsdeelgebieden", "Deelgebieden")
    # Het bronveld blijft ook bij eigen punten met type 'stuw' onderscheiden.
    own_points = "puntenbestand" in points.uniqueValues(
        points.fields().indexFromName("bron")
    )
    for layer in (points, areas):
        _add_selection_field(layer)
        project.addMapLayer(layer, False)
    parent.insertLayer(0, points).setExpanded(True)
    group.addLayer(areas).setExpanded(False)
    _style_points(points, areas, own_points=own_points)
    _style_areas(areas, points, own_points=own_points)
    checks = group.addGroup("Controle")
    for table, title in _CONTROLS.items():
        layer = load(path.with_name("controle.gpkg"), table, title)
        layer.setDisplayExpression('"melding"')
        project.addMapLayer(layer, False)
        checks.addLayer(layer).setExpanded(False)
    checks.setExpanded(False)
    checks.setItemVisibilityChecked(False)
    return points, areas


def link_full_areas(layer, selector, subareas, *, compact=False):
    """Toon de afwateringsgebieden en waterlopen bij dezelfde geselecteerde punten."""
    points, areas = subareas
    source = QgsExpression.quotedString(points.id())
    polygons = QgsExpression.quotedString(areas.id())
    selected = _selected(points, "aanvoersegmenten")
    receivers = f"""aggregate({source}, 'array_agg', "aanvoersegmenten",
        filter:={_receiver(areas)})"""
    keys = f"""array_filter(array_cat({selected},
        if(num_selected({polygons}) > 0, {receivers}, array())),
        @element IS NOT NULL AND @element <> '[]')"""
    if compact:
        goals = QgsExpression.quotedString(selector.id())
        # Het gecompacteerde netwerk bewaart de fid's van de doelen in deze set.
        # Alleen geselecteerde sleutels worden opgezocht in die doelenlaag.
        ids = f"""array_foreach({keys},
            to_string(attribute(get_feature({goals}, 'aanvoersegmenten', @element), 'fid')))"""
        condition = (
            f"""array_intersect(string_to_array(trim("doel_fids"), ','), {ids})"""
        )
    else:
        # Koppel op aanvoersegmenten, ook bij identieke kaartcoördinaten.
        join = QgsVectorLayerJoinInfo()
        join.setJoinLayer(selector)
        join.setJoinFieldName("doel_id")
        join.setTargetFieldName("doel_id")
        join.setJoinFieldNamesSubset(["aanvoersegmenten"])
        join.setPrefix("doel_")
        join.setUsingMemoryCache(True)
        if not layer.addJoin(join):
            raise ValueError(f"Kan {layer.name()} niet aan de gekozen punten koppelen.")
        condition = f"""array_contains({keys}, "doel_aanvoersegmenten")"""

    rule = layer.renderer().rootRule().children()[0]
    rule.setFilterExpression(f"""CASE
        WHEN num_selected({source}) > 0 OR num_selected({polygons}) > 0
        THEN {condition} ELSE false END""")
    if layer.geometryType() == Qgis.GeometryType.Polygon and layer.name().startswith(
        "Afwateringsgebied van "
    ):
        # Eén dekking voor de laag als geheel voorkomt donkerdere overlap.
        rule.setSymbol(
            QgsFillSymbol.createSimple({"color": "#58b4f7", "outline_style": "no"})
        )
        layer.setOpacity(0.45)
    if not layer.setDependencies(
        {QgsMapLayerDependency(other.id()) for other in (selector, points, areas)}
    ):
        raise ValueError(f"Kan {layer.name()} niet aan de selecties koppelen.")
