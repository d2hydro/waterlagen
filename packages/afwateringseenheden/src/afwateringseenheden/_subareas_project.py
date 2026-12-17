"""Koppel de twee selecteerbare kaartlagen met gewone QGIS-expressies."""

from _discharge_project_layers import load
from _discharge_project_selection import _add_selection_field, _selected_feature
from _discharge_project_styles import responsive_waterway
from _qgis_project_writer import _structure_marker, _structure_types
from qgis.core import (
    Qgis,
    QgsExpression,
    QgsFillSymbol,
    QgsGeometryGeneratorSymbolLayer,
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


_GOAL_SIZE = """CASE WHEN @map_scale <= 100000
    THEN scale_linear(@map_scale, 25000, 100000, 5.4, 2.6)
    ELSE scale_linear(@map_scale, 100000, 300000, 2.6, 1.6) END"""


def _structure_predicate(kind):
    return (
        "coalesce(nullif(lower(trim(\"type\")), ''), 'punt') = "
        + QgsExpression.quotedString(kind)
    )


def _style_points(points, *, own_points=False):
    renderer = QgsRuleBasedRenderer(QgsRuleBasedRenderer.Rule(None))
    root = renderer.rootRule()
    fields = points.fields().names()
    types = _structure_types(points, "type") or ["punt" if own_points else "stuw"]
    size = QgsProperty.fromExpression(_GOAL_SIZE)
    for kind in types:
        symbol_kind = "duiker/sifon/hevel" if kind == "duiker" else kind
        symbol = _structure_marker(symbol_kind, inlet=False, goal=False)
        symbol.setSize(5.4)
        symbol.setDataDefinedSize(size)
        predicate = _structure_predicate(kind) if "type" in fields else "true"
        root.appendChild(
            QgsRuleBasedRenderer.Rule(
                symbol, filterExp=predicate, label=kind.capitalize()
            )
        )
    points.setScaleBasedVisibility(False)
    points.setCustomProperty("waterlagen/rol", "afwateringsdoelen")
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
    chosen = QgsFillSymbol.createSimple(
        {"color": "15,74,132,165", "outline_color": "#103d71", "outline_width": "0.45"}
    )
    root.appendChild(
        QgsRuleBasedRenderer.Rule(
            chosen,
            filterExp=f'array_contains({_point_area_ids(points)}, to_string("deelgebied_id"))',
            label=f"Deelgebied van {selected_name(own_points)}",
        )
    )
    source = QgsExpression.quotedString(points.id())
    area_id = QgsExpression.quotedString(areas.id())
    kinds = _structure_types(points, "type") or ["punt" if own_points else "stuw"]
    label = "Punt" if own_points else "Stuw"
    for kind in kinds:
        predicate = (
            _structure_predicate(kind) if "type" in points.fields().names() else "true"
        )
        geometry = f"""collect_geometries(aggregate({source}, 'array_agg', $geometry,
            filter:=({predicate}) AND array_contains(
                string_to_array("deelgebied_ids", ', '),
                to_string(attribute(@parent, 'deelgebied_id')))))"""
        marker = _structure_marker(
            "duiker/sifon/hevel" if kind == "duiker" else kind, inlet=False, goal=True
        )
        marker.setDataDefinedSize(QgsProperty.fromExpression(f"({_GOAL_SIZE}) + 1"))
        overlay = QgsGeometryGeneratorSymbolLayer.create(
            {"geometryModifier": geometry, "SymbolType": "Marker"}
        )
        flags = Qgis.SymbolLayerUserFlag.DisableSelectionRecoloring
        overlay.setUserFlags(flags)
        for symbol_layer in marker.symbolLayers():
            symbol_layer.setUserFlags(flags)
        overlay.setSubSymbol(marker)
        root.appendChild(
            QgsRuleBasedRenderer.Rule(
                QgsFillSymbol([overlay]),
                filterExp=f"is_selected({area_id}, @feature)",
                label=f"{label} waar het gekozen deelgebied op afwatert",
            )
        )
    areas.setRenderer(renderer)
    if not areas.setDependencies({QgsMapLayerDependency(points.id())}):
        raise ValueError(f"Kan {areas.name()} niet aan de gekozen punten koppelen.")
    areas.setDisplayExpression('"deelgebied_id"')
    _highlight(areas, "#0f4a84")


def _point_area_ids(points):
    selected = _selected(points, "deelgebied_ids")
    return f"string_to_array(array_to_string({selected}, ', '), ', ')"


def _add_subarea_waterways(project, group, path, model, points, areas):
    membership = load(path, "deelgebied_waterlopen")
    if membership is None:
        return

    waterways = load(model, "hydroobject_segment", "Waterlopen in het deelgebied")
    project.addMapLayer(membership, False)
    project.addMapLayer(waterways, False)

    join = QgsVectorLayerJoinInfo()
    join.setJoinLayer(membership)
    join.setJoinFieldName("segment_id")
    join.setTargetFieldName("segment_id")
    join.setJoinFieldNamesSubset(["deelgebied_id"])
    join.setPrefix("koppeling_")
    join.setUsingMemoryCache(True)
    if not waterways.addJoin(join):
        raise ValueError(
            "Kan de waterlopen niet aan de afwateringsdeelgebieden koppelen."
        )

    outline = responsive_waterway("#ffffff", 1.65, 1.05)
    accent = responsive_waterway("#00978e", 1.15, 0.65)
    outline.appendSymbolLayer(accent.symbolLayer(0).clone())
    renderer = QgsRuleBasedRenderer(outline)
    rule = renderer.rootRule().children()[0]
    rule.setFilterExpression(f"""CASE
        WHEN "koppeling_deelgebied_id" IS NOT NULL THEN
            array_contains({_point_area_ids(points)}, to_string("koppeling_deelgebied_id"))
            OR array_contains({_selected(areas, "deelgebied_id")}, to_string("koppeling_deelgebied_id"))
        ELSE false END""")
    waterways.setRenderer(renderer)
    waterways.setLabelsEnabled(False)
    if not waterways.setDependencies(
        {QgsMapLayerDependency(layer.id()) for layer in (membership, points, areas)}
    ):
        raise ValueError("Kan de waterlopen niet aan de kaartselectie koppelen.")
    # Teken de geselecteerde waterlopen boven de gekleurde vlakken.
    group.insertLayer(0, waterways).setExpanded(False)


def add_subareas(project, parent, path, model):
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
    _style_points(points, own_points=own_points)
    _style_areas(areas, points, own_points=own_points)
    _add_subarea_waterways(project, group, path, model, points, areas)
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
    rule = layer.renderer().rootRule().children()[0]
    if layer.geometryType() == Qgis.GeometryType.Polygon and layer.name().startswith(
        "Afwateringsgebied van "
    ):
        goals = QgsExpression.quotedString(selector.id())
        key = f"attribute({_selected_feature(points)}, 'aanvoersegmenten')"
        target = (
            f"attribute(get_feature({goals}, 'aanvoersegmenten', {key}), 'doel_id')"
        )
        # Alleen de rechterkant varieert met de selectie. OGR kan de gelijkheid
        # zo aan SQLite doorgeven en de index op doel_id benutten.
        rule.setFilterExpression(
            f""""doel_id" = if(num_selected({source}) = 1 AND {key} <> '[]', {target}, NULL)"""
        )
        rule.setSymbol(
            QgsFillSymbol.createSimple({"color": "#58b4f7", "outline_style": "no"})
        )
        layer.setOpacity(0.45)
        if not layer.setDependencies(
            {QgsMapLayerDependency(other.id()) for other in (selector, points)}
        ):
            raise ValueError(f"Kan {layer.name()} niet aan de selecties koppelen.")
        return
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

    rule.setFilterExpression(f"""CASE
        WHEN num_selected({source}) > 0 OR num_selected({polygons}) > 0
        THEN {condition} ELSE false END""")
    if not layer.setDependencies(
        {QgsMapLayerDependency(other.id()) for other in (selector, points, areas)}
    ):
        raise ValueError(f"Kan {layer.name()} niet aan de selecties koppelen.")
