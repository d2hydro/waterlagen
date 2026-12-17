"""Style the visible layers in the stationaire afvoerkaart."""

from base64 import b64encode

from qgis.core import (
    Qgis,
    QgsCategorizedSymbolRenderer,
    QgsEditorWidgetSetup,
    QgsExpression,
    QgsFeatureRequest,
    QgsField,
    QgsLineSymbol,
    QgsMarkerLineSymbolLayer,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsProperty,
    QgsRendererCategory,
    QgsRuleBasedRenderer,
    QgsSimpleLineCallout,
    QgsSingleSymbolRenderer,
    QgsSvgMarkerSymbolLayer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import QMetaType
from qgis.PyQt.QtGui import QColor, QFont

_MIN_DISPLAY_FLOW = 0.0001
_FLOW_DISPLAY_PREFIX = "weergave_"


def discharge_expression(value: str) -> str:
    """Format a discharge field for a QGIS label, map tip or results table."""
    return (
        f"CASE WHEN {value} IS NULL THEN NULL "
        f"WHEN {value} > 0 AND {value} < {_MIN_DISPLAY_FLOW} THEN '< 0,0001' "
        f"WHEN {value} < 0 AND {value} > {-_MIN_DISPLAY_FLOW} THEN '> -0,0001' "
        f"ELSE format_number({value}, 4, 'nl') END"
    )


def discharge_number(value: float) -> str:
    """Format a discharge in a legend without exponential notation."""
    if 0 < value < _MIN_DISPLAY_FLOW:
        return "< 0,0001"
    if -_MIN_DISPLAY_FLOW < value < 0:
        return "> -0,0001"
    return f"{value:,.4f}".translate(str.maketrans(",.", ".,"))


def _is_discharge_field(field: QgsField) -> bool:
    return field.type() == QMetaType.Type.Double and field.name().endswith("_m3s")


def format_discharge_fields(layer: QgsVectorLayer) -> None:
    """Show readable result fields while retaining exact numeric source fields."""
    formatted = {}
    has_opgave = {"waarde", "eenheid"}.issubset(layer.fields().names())
    for field in layer.fields():
        name = field.name()
        is_opgave = (
            has_opgave and name == "waarde" and field.type() == QMetaType.Type.Double
        )
        if not (_is_discharge_field(field) or is_opgave):
            continue
        index = layer.fields().indexFromName(name)
        if layer.editorWidgetSetup(index).type() == "Hidden":
            continue
        shown = _FLOW_DISPLAY_PREFIX + name
        column = QgsExpression.quotedColumnRef(name)
        expression = discharge_expression(column)
        if is_opgave:
            expression = f"""if(trim("eenheid") = '%', format_number({column}, 3, 'nl'), {expression})"""
        shown_index = layer.addExpressionField(
            expression, QgsField(shown, QMetaType.Type.QString)
        )
        if shown_index < 0:
            raise ValueError(f"Kan debietveld {name} niet opmaken in {layer.name()}.")
        title = layer.attributeAlias(index) or name
        layer.setFieldAlias(shown_index, title)
        layer.setEditorWidgetSetup(index, QgsEditorWidgetSetup("Hidden", {}))
        formatted[name] = shown
    if not formatted:
        return
    config = layer.attributeTableConfig()
    config.update(layer.fields())
    columns = config.columns()
    display_columns = {c.name: c for c in columns if c.name in formatted.values()}
    ordered = []
    for column in columns:
        if column.name in formatted:
            column.hidden = True
            ordered.append(display_columns[formatted[column.name]])
        if column.name not in display_columns:
            ordered.append(column)
    config.setColumns(ordered)
    layer.setAttributeTableConfig(config)


STRUCTURE_SIZE_FACTOR = 1.08


def responsive_size(expression: str) -> QgsProperty:
    """Houd de maat in millimeters onafhankelijk van de breedte van de kaart."""
    return QgsProperty.fromExpression(expression)


def responsive_waterway(
    color: str, detail: float, overview: float, *, stroke: str = "solid"
) -> QgsLineSymbol:
    """Give waterways a lighter line at overview scales."""
    symbol = QgsLineSymbol.createSimple(
        {"line_color": color, "line_width": str(detail), "line_style": stroke}
    )
    zoom = "log10(clamp(10000, @map_scale, 250000))"
    symbol.setDataDefinedWidth(
        responsive_size(f"scale_linear({zoom}, 4, log10(250000), {detail}, {overview})")
    )
    return symbol


# The outline identifies the family. The inset identifies the finding
# independently of color, including in the small QGIS layer-tree swatch.
_CONTROL_OUTLINES = {
    "invoer": "M6 2H18Q22 2 22 6V18Q22 22 18 22H6Q2 22 2 18V6Q2 2 6 2Z",
    "afvoer": "M9 2H15L22 9V15L15 22H9L2 15V9Z",
    "lus": "M12 2A10 10 0 1 1 12 22A10 10 0 1 1 12 2Z",
    "aanname": "M12 2A10 10 0 1 1 12 22A10 10 0 1 1 12 2Z",
}
_CONTROL_MARKS = {
    "Aansluiting": (
        "invoer",
        "#a94c0d",
        "M9 9L11 7Q14 5 17 8Q19 11 16 13L14 15 M10 9L8 11Q5 13 7 16Q10 19 13 17L15 15 M9 15L15 9",
    ),
    "Gebiedsgrens": ("invoer", "#06756a", "M12 6V8M12 11V13M12 16V18 M5 12H8M16 12H19"),
    "Dubbeltelling": ("invoer", "#a62e29", "M6 9H14V17H6Z M9 6H17V14"),
    "Mogelijke dubbeltelling": (
        "invoer",
        "#a62e29",
        "M6 10V17H14 M9 7H17V13 M9.5 10H11.5M10.5 10V14 M15 17H17",
    ),
    "Stroomrichting": ("invoer", "#a94c0d", "M5 10H18L14 6 M18 14H5L9 18"),
    "Ligging": ("invoer", "#a94c0d", "M12 19L7.5 13A5.2 5.2 0 1 1 16.5 13Z M12 9.5V10"),
    "Externe aanvoer": (
        "invoer",
        "#06756a",
        "M13 6H18V18H13 M5 12H15L11 8 M15 12L11 16",
    ),
    "Ongeldige opgave": ("invoer", "#a62e29", "M6.5 6.5L17.5 17.5 M17.5 6.5L6.5 17.5"),
    "Verdeling": (
        "invoer",
        "#a94c0d",
        "M5 12H10L16 6 M13 6H17V10 M10 12L16 18 M13 18H17V14",
    ),
    "Bestemming onbekend": (
        "afvoer",
        "#9d3b20",
        "M8 9Q8 6.5 12 6.5Q16 6.5 16 9Q16 11 13.5 12Q12 13 12 14 M12 17.5V18",
    ),
    "Bij rijkswater": (
        "afvoer",
        "#06756a",
        "M5 9Q8 6 12 9T19 9 M5 13Q8 10 12 13T19 13 M5 17Q8 14 12 17T19 17",
    ),
    "Onverdeelde afvoer op segment": (
        "afvoer",
        "#a62e29",
        "M6 12H15L11 8 M15 12L11 16 M18 7V17",
    ),
    "Niet alles verdeeld": (
        "afvoer",
        "#9d3b20",
        "M12 6A6 6 0 1 0 18 12H12V6Z M15 6.5L18 9.5",
    ),
    "Lokale afvoer v\u00f3\u00f3r inlaat": (
        "afvoer",
        "#9d3b20",
        "M9 5V13L6 10 M9 13L12 10 M5 16H15 M16 9V19",
    ),
    "Onverdeelde afvoer na begrensde inlaat": (
        "afvoer",
        "#a62e29",
        "M8 7V17 M11 12H18L15 9 M18 12L15 15 M5 10V14",
    ),
    "Inlaat dicht of begrensd": (
        "afvoer",
        "#a62e29",
        "M7 11H17V18H7Z M9 11V8A3 3 0 0 1 15 8V11",
    ),
    "Aanvoer deels onbekend": (
        "afvoer",
        "#9d3b20",
        "M6 6L12 12M6 17L12 12H18L15 9M18 12L15 15",
    ),
    "Lus zonder open uitgang": (
        "lus",
        "#584694",
        "M16.5 7.5A6.4 6.4 0 1 0 17 16 M10 10L14 14 M14 10L10 14",
    ),
    "Afvoer uit lus onzeker": (
        "lus",
        "#584694",
        "M12 6A5 5 0 1 0 12 16 M13 11H19 M16 8L19 11L16 14 M17 17V18",
    ),
    "Lustak zonder bekende bestemming": (
        "lus",
        "#584694",
        "M13 6A5 5 0 1 0 13 16 M12 11L17 16 M18 14V19",
    ),
    "Lussen met onzekere stroomroute": (
        "lus",
        "#584694",
        "M16.8 8.5A6 6 0 1 0 18 12 M17 5.5V9.5H13",
    ),
    "Automatisch gelijk verdeelde afvoer": ("aanname", "#536272", "M7 10H17 M7 14H17"),
}
_DEFAULT_CONTROL_MARK = ("invoer", "#59636f", "M12 6V13 M12 17V18")


def control_marker(kind: str) -> QgsMarkerSymbol:
    """Embed a legible marker with the same pictogram on the map and in the legend."""
    family, color, mark = _CONTROL_MARKS.get(kind, _DEFAULT_CONTROL_MARK)
    outline = _CONTROL_OUTLINES[family]
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<path d="{outline}" fill="{color}" stroke="#fff" stroke-width="1.25"/>'
        f'<path d="{mark}" fill="none" stroke="#fff" stroke-width="1.65" '
        'stroke-linecap="round" stroke-linejoin="round"/></svg>'
    )
    legend_size = 3.8 if family == "aanname" else 4.8
    detail, overview = (4.6, 3.4) if family == "aanname" else (6.2, 4.4)
    symbol = QgsMarkerSymbol(
        [
            QgsSvgMarkerSymbolLayer(
                "base64:" + b64encode(svg.encode("ascii")).decode("ascii"), legend_size
            )
        ]
    )
    symbol.setDataDefinedSize(
        responsive_size(
            f"coalesce(scale_linear(@map_scale, 26000, 250000, {detail}, {overview}), {legend_size})"
        )
    )
    return symbol


def _discharge_fields(layer: QgsVectorLayer) -> None:
    """Show total and local flow first when identifying a watercourse."""
    fields = layer.fields().names()
    first = [name for name in ("q_m3s", "q_lokaal_m3s") if name in fields]
    columns = first + [name for name in fields if name not in first]
    if "q_lokaal_m3s" in first and "q_lokaal_bekend_m3s" in columns:
        missing = QgsFeatureRequest().setFilterExpression('"q_lokaal_m3s" IS NULL')
        missing.setFlags(Qgis.FeatureRequestFlag.NoGeometry).setNoAttributes().setLimit(
            1
        )
        if next(layer.getFeatures(missing), None) is None:
            columns.remove("q_lokaal_bekend_m3s")

    # Identify Results follows provider field order in QGIS 3.40.
    names = [layer.dataProvider().geometryColumnName(), *columns]
    projection = ", ".join(QgsExpression.quotedColumnRef(name) for name in names)
    if not layer.setSubsetString(f'SELECT {projection} FROM "debieten"'):
        raise ValueError(f"Kan de afvoervelden van {layer.name()} niet openen.")

    aliases = {
        "q_m3s": "Totale afvoer (m³/s)",
        "q_lokaal_m3s": "Lokale afvoer (m³/s)",
        "q_lokaal_bekend_m3s": "Lokale afvoer uit cellen met rasterwaarde (m³/s)",
        "oppervlak_ha": "Lokale oppervlakte (ha)",
        "oppervlak_bovenstrooms_ha": "Aanvoerend oppervlak (ha)",
        "zonder_bronterm_ha": "Oppervlakte zonder rasterwaarde (ha)",
    }
    for field, alias in aliases.items():
        index = layer.fields().indexFromName(field)
        if index >= 0:
            layer.setFieldAlias(index, alias)
    fid = layer.fields().indexFromName("fid")
    if fid >= 0:
        layer.setEditorWidgetSetup(fid, QgsEditorWidgetSetup("Hidden", {}))
        table = layer.attributeTableConfig()
        table.update(layer.fields())
        cols = table.columns()
        for col in cols:
            if col.name == "fid":
                col.hidden = True
        table.setColumns(cols)
        layer.setAttributeTableConfig(table)


def style_discharge(layer: QgsVectorLayer) -> None:
    """Style six discharge classes and overlay the lower-bound pattern."""
    _discharge_fields(layer)
    rules = [
        ('"q_m3s" IS NULL', "Onbekend debiet", "#725986", 0.45, "dot"),
        ('"q_m3s" = 0', "Geen afvoer (0 m³/s)", "#697882", 0.32, "dash"),
        (
            '"q_m3s" > 0 AND "q_m3s" < 0.01',
            "Meer dan 0 tot 0,01",
            "#8bc4db",
            0.30,
            "solid",
        ),
        ('"q_m3s" >= 0.01 AND "q_m3s" < 0.1', "0,01 tot 0,1", "#4292bb", 0.42, "solid"),
        ('"q_m3s" >= 0.1 AND "q_m3s" < 1', "0,1 tot 1", "#1671a4", 0.60, "solid"),
        ('"q_m3s" >= 1', "1 of meer", "#083f78", 0.85, "solid"),
    ]
    if "status" in layer.fields().names():
        rules.append(
            (
                "\"status\" = 'ondergrens'",
                "Ondergrens · aanvoer deels onbekend",
                "#f0d7fa",
                0.23,
                "dot",
            )
        )
        status = """if("status" = 'ondergrens', 'minstens ', '')"""
    else:
        status = "''"
    renderer = QgsRuleBasedRenderer(QgsLineSymbol.createSimple({}))
    root = renderer.rootRule()
    root.removeChildAt(0)
    for expression, title, color, width, style in rules:
        line = QgsLineSymbol.createSimple(
            {"line_color": color, "line_style": style, "line_width": str(width)}
        )
        rule = QgsRuleBasedRenderer.Rule(line)
        rule.setLabel(title)
        rule.setFilterExpression(expression)
        root.appendChild(rule)
    layer.setRenderer(renderer)
    total = discharge_expression('"q_m3s"')
    layer.setDisplayExpression(
        f"concat({status}, coalesce(({total}) || ' m³/s', 'Onbekend debiet'))"
    )
    tip = "<b>Totale afvoer</b> · [% " + layer.displayExpression() + " %]"
    if "q_lokaal_m3s" in layer.fields().names():
        local = discharge_expression('"q_lokaal_m3s"')
        tip += f"<br>Lokale afvoer · [% coalesce(({local}) || ' m³/s', 'Onbekend') %]"
    layer.setMapTipTemplate(tip)


def style_flow_direction(layer: QgsVectorLayer) -> None:
    """Show network direction for all discharge classes at readable map scales."""
    _discharge_fields(layer)
    arrow = QgsMarkerLineSymbolLayer(True)
    arrow.setPlacements(Qgis.MarkerLinePlacement.CentralPoint)
    symbol = marker("filled_arrowhead", "#15375c", 2.5, outline_width="0.18")
    symbol.setDataDefinedSize(
        QgsProperty.fromExpression(
            "scale_linear(clamp(25000,@map_scale,250000),25000,250000,2.4,1.7)"
        )
    )
    arrow.setSubSymbol(symbol)
    renderer = QgsRuleBasedRenderer(QgsLineSymbol([arrow]))
    rule = renderer.rootRule().children()[0]
    rule.setLabel("Richting van de waterloop")
    rule.setFilterExpression(
        "length($geometry) >= min(300,@map_scale * 0.003) AND "
        '(@map_scale <= 100000 OR coalesce("q_m3s", 0) >= 1 '
        'OR (coalesce("q_m3s", 0) = 0 AND length($geometry) >= @map_scale * 0.006))'
    )
    layer.setRenderer(renderer)


def marker(shape, color, size, *, outline_width="0.55"):
    return QgsMarkerSymbol.createSimple(
        {
            "name": shape,
            "color": color,
            "outline_color": "white",
            "outline_width": outline_width,
            "size": str(size),
        }
    )


def style_group_label(settings):
    """Keep group and connection names readable over waterways and aerial imagery."""
    text_format = settings.format()
    font = text_format.font()
    font.setBold(True)
    text_format.setFont(font)
    text_format.setColor(QColor("#162a23"))
    halo = text_format.buffer()
    halo.setEnabled(True)
    halo.setColor(QColor("white"))
    halo.setSize(0.65)
    halo.setOpacity(0.9)
    text_format.setBuffer(halo)
    settings.setFormat(text_format)


def style_feature_details(
    layer,
    label,
    tip,
    *,
    through_scale=26000,
    important=False,
    separate_directions=False,
    symbol_clearance=False,
):
    """Show detail labels and a map tip containing the source finding."""
    settings = QgsPalLayerSettings()
    settings.fieldName = label
    settings.isExpression = True
    if important:
        settings.priority = 10
        settings.displayAll = True
    if symbol_clearance or separate_directions:
        settings.placement = Qgis.LabelPlacement.OrderedPositionsAroundPoint
        settings.offsetType = Qgis.LabelOffsetType.FromSymbolBounds
        settings.dist = 1.2
    if separate_directions:
        pos = Qgis.LabelPredefinedPointPosition
        right = [pos.MiddleRight, pos.TopRight, pos.BottomRight]
        left = [pos.MiddleLeft, pos.TopLeft, pos.BottomLeft]
        point = settings.pointSettings()
        point.setPredefinedPositionOrder(
            right + left if separate_directions == "In" else left + right
        )
        settings.setPointSettings(point)
        settings.displayAll = False
        callout = QgsSimpleLineCallout()
        callout.setEnabled(True)
        settings.setCallout(callout)
    if through_scale is not None:
        settings.scaleVisibility = True
        settings.minimumScale = through_scale
    font = QgsTextFormat()
    font.setFont(QFont("Arial"))
    font.setSize(9)
    font.setColor(QColor("#182638"))
    buffer = QgsTextBufferSettings()
    buffer.setEnabled(True)
    buffer.setSize(0.65)
    buffer.setColor(QColor("white"))
    font.setBuffer(buffer)
    settings.setFormat(font)
    if separate_directions:
        style_group_label(settings)
        settings.zIndex = 95
    layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    layer.setLabelsEnabled(True)
    layer.setDisplayExpression(label)
    layer.setMapTipTemplate(tip)


def style_attention_points(layer, counts):
    """Geef elk soort een eigen vinkje met het aantal punten in dit scenario."""
    renderer = QgsRuleBasedRenderer(QgsMarkerSymbol.createSimple({}))
    root = renderer.rootRule()
    root.removeChildAt(0)
    kinds = {
        "Bestemming onbekend": "Bestemming onbekend",
        "Lustak zonder bekende bestemming": "Lustak zonder bekende bestemming",
        "Lus met onzekere stroomroute": "Lussen met onzekere stroomroute",
        "Gelijke verdeling aangenomen": "Automatisch gelijk verdeelde afvoer",
    }
    for kind, marker_kind in kinds.items():
        if not counts[kind]:
            continue
        rule = QgsRuleBasedRenderer.Rule(control_marker(marker_kind))
        rule.setLabel(f"{kind} ({counts[kind]})")
        rule.setFilterExpression(f'"soort" = {QgsExpression.quotedString(kind)}')
        if kind == "Gelijke verdeling aangenomen":
            rule.setActive(False)
            rule.setMinimumScale(60001)
        root.appendChild(rule)
    layer.setRenderer(renderer)
    layer.setDisplayExpression("""concat("soort", ' · ', "code")""")
    layer.setMapTipTemplate('<b>[% "soort" %] · [% "code" %]</b><br>[% "reden" %]')


def style_issue_points(layer, *, labels=True):
    """Distinguish source checks and residual-water checks by shape and color."""
    classes = [
        QgsRendererCategory(name, control_marker(name), name)
        for name in sorted(layer.uniqueValues(layer.fields().indexFromName("soort")))
    ]
    layer.setRenderer(QgsCategorizedSymbolRenderer("soort", classes))
    if labels:
        style_feature_details(
            layer,
            """CASE WHEN "soort" = 'Afvoer uit lus onzeker' THEN NULL
            WHEN regexp_match(coalesce("code", ''), '^[0-9 /]+$') THEN "soort"
            ELSE concat("code" || ' · ', "soort") END""",
            """<b>[% "soort" %]</b>[% ' · ' || nullif("code", '') %]<br>[% "reden" %]""",
        )


def style_control_point(layer, kind, label, tip, *, through_scale=26000):
    layer.setRenderer(QgsSingleSymbolRenderer(control_marker(kind)))
    style_feature_details(layer, label, tip, through_scale=through_scale)


def style_point(
    layer,
    shape,
    color,
    size,
    label,
    tip,
    *,
    through_scale=26000,
    important=False,
    separate_directions=False,
):
    layer.setRenderer(QgsSingleSymbolRenderer(marker(shape, color, size)))
    style_feature_details(
        layer,
        label,
        tip,
        through_scale=through_scale,
        important=important,
        separate_directions=separate_directions,
    )
