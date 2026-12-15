"""Build native QGIS selection and the dependent upstream overlays."""

import json
import sqlite3
from base64 import b64encode
from collections import defaultdict
from contextlib import closing

from _discharge_project_layers import load, records, write_layer
from _discharge_project_styles import style_feature_details
from _qgis_project_writer import weir_face
from qgis.core import (
    Qgis,
    QgsEditorWidgetSetup,
    QgsExpression,
    QgsField,
    QgsFillSymbol,
    QgsLineSymbol,
    QgsMapLayerDependency,
    QgsMarkerSymbol,
    QgsProperty,
    QgsRuleBasedRenderer,
    QgsSingleSymbolRenderer,
    QgsSvgMarkerSymbolLayer,
    QgsSymbolLayer,
    QgsVectorLayerJoinInfo,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import QFile, QIODevice, QMetaType

SELECTOR_TITLE = "Selecteer één stuw op de kaart"
AREA_TITLE = "Bovenstrooms afvoergebied"


def _goal_key(identifier):
    return str(identifier).strip().casefold().removeprefix("nl.wbhcode.")


def _hectares(area):
    return f"{area:,.2f}".translate(str.maketrans(",.", ".,"))


def selector_layer(project, source, structures, native, scenarios):
    """Provide one shared selectable layer across scenarios and comparisons."""
    if structures is None:
        return None
    memberships = native["goals"]
    native_scenarios = native["scenarios"]
    points = []
    for row, geometry in records(structures):
        if str(row.get("kunstwerktype")).strip().casefold() != "stuw":
            continue
        if not row.get("doelsleutel") or geometry.isEmpty():
            continue
        key = _goal_key(row["doelsleutel"])
        stable_id = row.get("nen3610id") or key

        selection = memberships.get(key)
        code = str(row.get("kunstwerkcode") or row["doelsleutel"])
        summaries = {}
        for scenario in scenarios:
            result = (
                native_scenarios.get(scenario["name"], {})
                .get("stats", {})
                .get(str(selection), {})
            )
            area = result.get("oppervlak_ha")
            if area is not None and area > 0:
                summaries[scenario["name"]] = f"{code} · {_hectares(area)} ha"
        if not summaries:
            continue
        points.append(
            (
                {
                    "code": code,
                    "doelsleutel": key,
                    "kunstwerktype": row["kunstwerktype"],
                    "nen3610id": stable_id,
                    "selectie_id": selection,
                    "is_inlaat": row.get("classificatie") == "Inlaat",
                    "resultaten": json.dumps(summaries, ensure_ascii=False),
                },
                geometry,
            )
        )
    if not points:
        return None
    fields = dict.fromkeys(
        ("code", "doelsleutel", "resultaten", "kunstwerktype", "nen3610id"),
        QMetaType.Type.QString,
    )
    fields["selectie_id"] = QMetaType.Type.Int
    fields["is_inlaat"] = QMetaType.Type.Bool
    layer = write_layer(
        project,
        source,
        "stuwselectie",
        SELECTOR_TITLE,
        structures.crs(),
        points,
        Qgis.WkbType.Point,
        fields,
    )
    if any(len(json.loads(row["resultaten"])) < len(scenarios) for row, _ in points):
        layer.setCustomProperty("waterlagen/scenarioafhankelijke_stuwkeuze", True)
    layer.setEditorWidgetSetup(
        layer.fields().indexFromName("resultaten"), QgsEditorWidgetSetup("Hidden", {})
    )
    _add_selection_field(layer)
    layer.setCustomProperty("waterlagen/rol", "stuwselectie")
    project.addMapLayer(layer, False)
    return layer


def _add_selection_field(selector):
    """Mark the selected target only when the user has selected exactly one."""
    source = QgsExpression.quotedString(selector.id())
    index = selector.addExpressionField(
        f"is_selected({source}, @feature) AND num_selected({source}) = 1",
        QgsField("enige_selectie", QMetaType.Type.Bool),
    )
    selector.setEditorWidgetSetup(index, QgsEditorWidgetSetup("Hidden", {}))


def _selected_feature(selector):
    # Literal arguments let QGIS prepare this lookup once per render expression.
    source = QgsExpression.quotedString(selector.id())
    return f"get_feature({source}, 'enige_selectie', true)"


def _selection_filter(selector, predicate):
    source = QgsExpression.quotedString(selector.id())
    # QGIS can skip the overlay when no single target needs to be drawn.
    return f"CASE WHEN num_selected({source}) = 1 THEN ({predicate}) ELSE false END"


def _membership_filter(selector, column):
    field = QgsExpression.quotedColumnRef(column)
    token = f"attribute({_selected_feature(selector)}, 'selectie_id')"
    return _selection_filter(selector, f"strpos({field}, ',' || {token} || ',') > 0")


def _renderer(layer, symbol, expression, *, label="Voor de gekozen stuw"):
    renderer = QgsRuleBasedRenderer(symbol)
    rule = renderer.rootRule().children()[0]
    rule.setFilterExpression(expression)
    rule.setLabel(label)
    layer.setRenderer(renderer)


def _set_dependency(layer, selector):
    if not layer.setDependencies({QgsMapLayerDependency(selector.id())}):
        raise ValueError(
            f"Kan {layer.name()} niet laten volgen op de selectie in {selector.name()}."
        )


def _label_anchors(membership, unit_centres, targets):
    nearest = {}
    for segment, tokens in membership.items():
        centre = unit_centres.get(segment)
        if centre is None:
            continue
        x, y = centre
        for token in tokens.strip(",").split(","):
            target = targets.get(token)
            if target is None:
                continue
            distance = (x - target[0]) ** 2 + (y - target[1]) ** 2
            previous = nearest.get(token)
            if previous is None or distance < previous[0]:
                nearest[token] = distance, segment
    by_segment = defaultdict(list)
    for token, (_, segment) in nearest.items():
        by_segment[segment].append(token)
    return {
        segment: "," + ",".join(tokens) + "," for segment, tokens in by_segment.items()
    }


def membership_layer(project, attached, scenarios, selector, units):
    """Attach the compact per-segment memberships without copying geometries."""
    aliases = {}
    memberships = []
    segment_ids = set()
    unit_centres = {
        str(row["segment_id"]): (centre.x(), centre.y())
        for row, geometry in records(units)
        if row.get("segment_id") is not None and not geometry.isEmpty()
        for centre in (geometry.boundingBox().center(),)
    }
    targets = {
        str(row["selectie_id"]): (point.x(), point.y())
        for row, geometry in records(selector)
        if row.get("selectie_id") is not None and not geometry.isEmpty()
        for point in (geometry.asPoint(),)
    }
    for index, (code, scenario) in enumerate(scenarios.items()):
        aliases[code] = f"scenario_{index}", f"label_{index}"
        membership = scenario["membership"]
        segment_ids.update(membership)
        memberships.extend(
            (membership, _label_anchors(membership, unit_centres, targets))
        )

    fields = [field for pair in aliases.values() for field in pair]
    combinations = {}
    segment_links = []
    for segment in sorted(segment_ids, key=int):
        values = tuple(membership.get(segment) for membership in memberships)
        combination_id = combinations.setdefault(values, len(combinations) + 1)
        segment_links.append((int(segment), combination_id))

    _write_memberships(attached, fields, combinations, segment_links)
    layer = load(attached, "stuwselectie_segmenten", "Stuwselectie")
    layer.setReadOnly(True)
    # This relation is read by the overlays and has no node in the layer panel.
    project.addMapLayer(layer, False)
    return layer, aliases


def _write_memberships(path, fields, combinations, segment_links):
    column_types = "".join(f", {field} TEXT" for field in fields)
    select_columns = "".join(f", combinatie.{field}" for field in fields)
    placeholders = ", ".join("?" for _ in range(len(fields) + 1))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN")
        db.execute(
            f"""CREATE TABLE stuwselectie_combinaties (
                combinatie_id INTEGER PRIMARY KEY{column_types}
            )"""
        )
        db.execute(
            """CREATE TABLE stuwselectie_segment_koppeling (
                fid INTEGER PRIMARY KEY,
                segment_id INTEGER NOT NULL UNIQUE,
                combinatie_id INTEGER NOT NULL REFERENCES stuwselectie_combinaties
            )"""
        )
        db.executemany(
            f"INSERT INTO stuwselectie_combinaties VALUES ({placeholders})",
            (
                (combination_id, *values)
                for values, combination_id in combinations.items()
            ),
        )
        db.executemany(
            """INSERT INTO stuwselectie_segment_koppeling (segment_id, combinatie_id)
               VALUES (?, ?)""",
            segment_links,
        )
        # Keep the OGR layer name and fields used by the QGIS project joins.
        db.execute(
            f"""CREATE VIEW stuwselectie_segmenten AS
                SELECT segment.fid, segment.segment_id{select_columns}
                FROM stuwselectie_segment_koppeling AS segment
                JOIN stuwselectie_combinaties AS combinatie USING (combinatie_id)"""
        )
        db.execute(
            """INSERT INTO gpkg_contents (table_name, data_type, identifier)
               VALUES ('stuwselectie_segmenten', 'attributes', 'stuwselectie_segmenten')"""
        )


def _member_overlay(source, name, table, columns):
    layer = source.clone()
    layer.setName(name)
    layer.setReadOnly(True)
    layer.setLabelsEnabled(False)
    join = QgsVectorLayerJoinInfo()
    join.setJoinLayer(table)
    join.setJoinFieldName("segment_id")
    join.setTargetFieldName("segment_id")
    join.setJoinFieldNamesSubset(columns)
    join.setPrefix("keuze_")
    join.setUsingMemoryCache(True)
    if not layer.addJoin(join):
        raise ValueError(f"Kan segmentlidmaatschap niet aan {name} koppelen.")
    return layer


def scenario_results(selector, memberships, units, flow, scenario):
    """Build the read-only result overlays for a selectable scenario."""
    table, aliases = memberships
    columns = aliases.get(scenario["name"])
    if columns is None:
        return
    column, label_column = columns
    lines = _member_overlay(flow, "Bovenstroomse waterlopen", table, [column])
    line_symbol = QgsLineSymbol.createSimple(
        {"line_color": "#008477", "line_width": "1.25"}
    )
    specs = [("stuwwaterlopen", lines, line_symbol)]
    if units is not None:
        area = _member_overlay(units, AREA_TITLE, table, [column, label_column])
        area_symbol = QgsFillSymbol.createSimple(
            {
                "color": "27,158,150,74",
                "outline_style": "no",
            }
        )
        result_units = _member_overlay(
            units, "Bovenstroomse afwateringseenheden", table, [column]
        )
        unit_symbol = QgsFillSymbol.createSimple(
            {
                "color": "0,0,0,0",
                "outline_color": "16,126,126,210",
                "outline_width": "0.20",
            }
        )
        specs = [
            ("stuwgebied", area, area_symbol),
            *specs,
            ("stuweenheden", result_units, unit_symbol),
        ]

    predicate = _membership_filter(selector, f"keuze_{column}")
    for role, layer, symbol in specs:
        _renderer(layer, symbol, predicate)
        if role == "stuwgebied":
            _label_area(layer, selector, scenario["name"], label_column)
        yield role, layer


def _label_area(layer, selector, scenario, label_column):
    scenario_key = QgsExpression.quotedString(scenario)
    selected = _selected_feature(selector)
    anchor = _membership_filter(selector, f"keuze_{label_column}")
    summary = f"map_get(from_json(attribute({selected}, 'resultaten')), {scenario_key})"
    label = f"CASE WHEN ({anchor}) THEN {summary} END"
    style_feature_details(
        layer, label, "[% " + summary + " %]", through_scale=None, important=True
    )
    label_settings = layer.labeling().settings()
    label_settings.geometryGeneratorEnabled = True
    # Generate the label point only for the anchor, before QGIS places labels.
    label_settings.geometryGenerator = (
        f"CASE WHEN ({anchor}) THEN geometry({selected}) END"
    )
    label_settings.geometryGeneratorType = Qgis.GeometryType.Point
    label_settings.placement = Qgis.LabelPlacement.OrderedPositionsAroundPoint
    label_settings.dist = 4
    layer.setLabeling(QgsVectorLayerSimpleLabeling(label_settings))


def comparison_result(source_path, selector, state):
    """Follow the exact chosen target in one independent reference area layer."""
    layer = load(
        source_path, "afvoergebied", f"Bovenstrooms gebied met inlaten {state}"
    )
    if layer is None:
        return None
    columns = layer.fields().names()
    identifiers = []
    if "nen3610id" in columns:
        identifiers.append(
            """nullif(regexp_replace(lower(trim("nen3610id")), '^nl[.]wbhcode[.]', ''), '')"""
        )
    if "doel_id" in columns:
        identifiers.append("""'doel:' || lower(to_string("doel_id"))""")
    if not identifiers:
        return None
    expression = (
        identifiers[0]
        if len(identifiers) == 1
        else f"coalesce({', '.join(identifiers)})"
    )
    layer.addExpressionField(
        expression, QgsField("waterlagen_doelsleutel", QMetaType.Type.QString)
    )
    layer.setReadOnly(True)
    closed = state == "dicht"
    style = {
        "color": "221,140,51,55" if closed else "64,154,199,50",
        "outline_color": "#af4d12" if closed else "#07558f",
        "outline_width": "0.62",
        "outline_style": "solid" if closed else "dash",
    }
    key = f"attribute({_selected_feature(selector)}, 'doelsleutel')"
    predicate = _selection_filter(selector, f'"waterlagen_doelsleutel" = {key}')
    _renderer(layer, QgsFillSymbol.createSimple(style), predicate)
    code = (
        '"kunstwerkcode"' if "kunstwerkcode" in columns else '"waterlagen_doelsleutel"'
    )
    label_expression = (
        f"CASE WHEN {predicate} THEN 'Inlaten {state} · ' || {code} || ' · ' "
        """|| format_number(area($geometry) / 10000, 2, 'nl') || ' ha' END"""
    )
    style_feature_details(
        layer,
        label_expression,
        "[% " + label_expression + " %]",
        through_scale=None,
        important=True,
    )
    label_settings = layer.labeling().settings()
    label_settings.geometryGeneratorEnabled = True
    label_settings.geometryGenerator = "point_on_surface($geometry)"
    label_settings.geometryGeneratorType = Qgis.GeometryType.Point
    label_settings.placement = Qgis.LabelPlacement.OverPoint
    label_settings.yOffset = 4 if closed else -4
    layer.setLabeling(QgsVectorLayerSimpleLabeling(label_settings))
    return layer


def point_area_layers(path):
    """Toon de opgeslagen resultaten voor het gekozen eigen doel."""
    selector = load(path, "doelen", "Selecteer een afwateringsdoel", read_only=True)
    area = load(path, "afvoergebied", "Afvoergebied bij gekozen doel", read_only=True)
    for layer in (selector, area):
        if layer is None or "doel_id" not in layer.fields().names():
            raise ValueError(
                f"{path}: doelen en afvoergebied met doel_id zijn vereist."
            )

    selector.setReadOnly(True)
    selector.setDisplayExpression('"doel_id"')
    selector.setRenderer(
        QgsSingleSymbolRenderer(
            QgsMarkerSymbol.createSimple(
                {
                    "name": "circle",
                    "color": "#245885",
                    "outline_color": "white",
                    "size": "4",
                }
            )
        )
    )
    _add_selection_field(selector)
    key = f"attribute({_selected_feature(selector)}, 'doel_id')"
    predicate = _selection_filter(selector, f'to_string("doel_id") = to_string({key})')
    layers = []
    for table, layer, title, symbol in (
        (
            "afvoergebied",
            area,
            area.name(),
            QgsFillSymbol.createSimple(
                {
                    "color": "74,147,192,76",
                    "outline_color": "#1a5987",
                    "outline_width": "0.55",
                }
            ),
        ),
        (
            "waterlopen",
            None,
            "Waterlopen bij gekozen doel",
            QgsLineSymbol.createSimple({"line_color": "#176678", "line_width": "0.9"}),
        ),
        (
            "bijdragen",
            None,
            "Afwateringseenheden bij gekozen doel",
            QgsFillSymbol.createSimple(
                {
                    "color": "106,156,182,32",
                    "outline_color": "#436879",
                    "outline_width": "0.2",
                }
            ),
        ),
    ):
        result = (
            layer if layer is not None else load(path, table, title, read_only=True)
        )
        if result is None:
            continue
        if "doel_id" not in result.fields().names():
            raise ValueError(f"{path}/{table}: veld doel_id ontbreekt.")
        result.setReadOnly(True)
        _renderer(result, symbol, predicate, label="Voor het gekozen doel")
        layers.append((f"afstroom-{table}", result))
    return selector, layers


def bind_result(layer, selector):
    """Invalidate the result cache whenever the shared selector repaints."""
    _set_dependency(layer, selector)


def _selector_marker(inlet, reference_only):
    overview, regional, detail = (5.0, 6.0, 8.0) if inlet else (3.4, 4.9, 6.9)
    face = weir_face("#FFD253" if inlet else "#FFFFFF", "#146346")
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">{face}</svg>'
    embedded = "base64:" + b64encode(svg.encode()).decode("ascii")
    symbol = QgsMarkerSymbol([QgsSvgMarkerSymbolLayer(embedded, regional)])
    size = (
        f"CASE WHEN @map_scale <= 100000 THEN scale_linear(@map_scale,26000,100000,{detail},{regional}) "
        f"ELSE scale_linear(@map_scale,100000,250000,{regional},{overview}) END"
    )
    if reference_only:
        size = f"if({reference_only}, {3.0 if inlet else 2.15}, {size})"
    symbol.setDataDefinedSize(QgsProperty.fromExpression(size))
    return symbol


def _visible_layers(ids):
    names = ", ".join(QgsExpression.quotedString(value) for value in ids)
    return f"array_intersect(@map_layer_ids, array({names}))" if names else "false"


def configure_selector(selector, groups, project):
    """Style selectable weirs and show the result for the visible scenario."""
    cases = []
    result_ids = []
    for group in groups:
        name = QgsExpression.quotedString(group.name())
        nodes = [n for n in group.findLayers() if n.layerId() != selector.id()]
        cases.append(f"WHEN {_visible_layers(n.layerId() for n in nodes)} THEN {name}")
        result_ids.extend(
            n.layerId()
            for n in nodes
            if n.layer().customProperty("waterlagen/rol")
            in {"stuwgebied", "stuwwaterlopen", "stuweenheden"}
        )
    active = "CASE " + " ".join(cases) + " END"
    refs = [
        n.layerId()
        for n in project.layerTreeRoot().findLayers()
        if str(n.layer().customProperty("waterlagen/rol", "")).startswith(
            "vergelijking-"
        )
    ]
    reference_only = (
        f"{_visible_layers(refs)} AND NOT {_visible_layers(result_ids)}" if refs else ""
    )
    ordinary = _selector_marker(False, reference_only)
    inlet = _selector_marker(True, reference_only)
    ring = QgsMarkerSymbol.createSimple(
        {
            "name": "circle",
            "color": "0,0,0,0",
            "outline_color": "#005DCC",
            "outline_width": "0.68",
            "size": "7.32",
        }
    )
    # The stroke extends half its width on either side: outer diameter 8 mm.
    selected = ring.clone()
    available = None
    if selector.customProperty("waterlagen/scenarioafhankelijke_stuwkeuze", False):
        available = (
            f'({active}) IS NULL OR map_exist(from_json("resultaten"), {active})'
        )
        selected.symbolLayer(0).setDataDefinedProperty(
            QgsSymbolLayer.Property.LayerEnabled, QgsProperty.fromExpression(available)
        )
    for source, condition in ((ordinary, 'NOT "is_inlaat"'), (inlet, '"is_inlaat"')):
        face = source.symbolLayer(0).clone()
        if available:
            condition = f"({available}) AND ({condition})"
        face.setDataDefinedProperty(
            QgsSymbolLayer.Property.LayerEnabled, QgsProperty.fromExpression(condition)
        )
        selected.appendSymbolLayer(face)
    # QGIS shows the default SVG next to the layer name. Each map feature uses its weir SVG.
    icon = QFile(":/images/themes/default/mActionSelectRectangle.svg")
    if not icon.open(QIODevice.ReadOnly):
        raise RuntimeError("Het QGIS-selectieicoon ontbreekt.")
    icon_svg = "base64:" + b64encode(bytes(icon.readAll())).decode("ascii")
    icon.close()
    marker = QgsSvgMarkerSymbolLayer(icon_svg, 8)
    inlet_path = QgsExpression.quotedString(inlet.symbolLayer(0).path())
    ordinary_path = QgsExpression.quotedString(ordinary.symbolLayer(0).path())
    marker.setDataDefinedProperty(
        QgsSymbolLayer.Property.Name,
        QgsProperty.fromExpression(f'if("is_inlaat", {inlet_path}, {ordinary_path})'),
    )
    marker.setDataDefinedProperty(
        QgsSymbolLayer.Property.Size,
        QgsProperty.fromExpression(
            f'if("is_inlaat", {inlet.dataDefinedSize().expressionString()}, '
            f"{ordinary.dataDefinedSize().expressionString()})"
        ),
    )
    if available:
        marker.setDataDefinedProperty(
            QgsSymbolLayer.Property.LayerEnabled, QgsProperty.fromExpression(available)
        )
    selector.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol([marker])))
    props = selector.selectionProperties()
    props.setSelectionRenderingMode(Qgis.SelectionRenderingMode.CustomSymbol)
    props.setSelectionSymbol(selected)
    source = QgsExpression.quotedString(selector.id())
    first_visible = (
        f"aggregate({source}, 'min', $id, filter:=is_selected({source}, @feature) "
        "AND intersects($geometry, @map_extent))"
    )
    selection = f"CASE WHEN is_selected() AND num_selected() > 1 AND $id = {first_visible} THEN 'Kies één stuw' END"
    style_feature_details(selector, selection, "", through_scale=None, important=True)
    selector.setMapTipsEnabled(False)
    metadata = selector.metadata()
    metadata.setAbstract(
        "Kies Objecten selecteren in de werkbalk en klik op een stuw. "
        "Wit is een stuw, geel een inlaatstuw. De gekozen stuw heeft een blauwe ring."
    )
    selector.setMetadata(metadata)
    selector.setDisplayExpression('"code"')
