"""Style the visible layers in the stationaire afvoerkaart."""

from qgis.core import (
    Qgis,
    QgsCategorizedSymbolRenderer,
    QgsEditorWidgetSetup,
    QgsExpression,
    QgsFeatureRequest,
    QgsLineSymbol,
    QgsMarkerLineSymbolLayer,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsProperty,
    QgsRendererCategory,
    QgsRuleBasedRenderer,
    QgsSimpleLineCallout,
    QgsSingleSymbolRenderer,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtGui import QColor, QFont

Q = """format_number("q_m3s", 3, 'nl')"""
CONTROL_SYMBOLS = {
    "Aansluiting": ("circle", "#b04c04"),
    "Gebiedsgrens": ("square", "#b04c04"),
    "Dubbeltelling": ("triangle", "#ce331c"),
    "Mogelijke dubbeltelling": ("triangle", "#ce331c"),
    "Stroomrichting": ("triangle", "#b04c04"),
    "Ligging": ("circle", "#b04c04"),
    "Externe aanvoer": ("square", "#b04c04"),
    "Ongeldige opgave": ("diamond", "#ce331c"),
    "Verdeling": ("diamond", "#b04c04"),
    "Bestemming onbekend": ("circle", "#b04c04"),
    "Bij rijkswater": ("circle", "#b04c04"),
    "Onverdeelde afvoer op segment": ("square", "#ba2246"),
    "Niet alles verdeeld": ("diamond", "#ba2246"),
    "Lokale afvoer vóór inlaat": ("square", "#ba2246"),
    "Onverdeelde afvoer na begrensde inlaat": ("triangle", "#ba2246"),
    "Lus zonder open uitgang": ("hexagon", "#584694"),
    "Inlaat dicht of begrensd": ("triangle", "#ba2246"),
    "Afvoer uit lus onzeker": ("hexagon", "#584694"),
}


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
        "oppervlak_bovenstrooms_ha": "Bovenstroomse oppervlakte (ha)",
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
    layer.setDisplayExpression(
        f"concat({status}, coalesce({Q} || ' m³/s', 'Onbekend debiet'))"
    )
    tip = "<b>Totale afvoer</b> · [% " + layer.displayExpression() + " %]"
    if "q_lokaal_m3s" in layer.fields().names():
        tip += """<br>Lokale afvoer · [% coalesce(format_number("q_lokaal_m3s", 3, 'nl') || ' m³/s', 'Onbekend') %]"""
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


def style_issue_points(layer, *, labels=True):
    """Distinguish source checks and residual-water checks by shape and color."""
    classes = [
        QgsRendererCategory(
            name, marker(*CONTROL_SYMBOLS.get(name, ("circle", "#a40d61")), 5.6), name
        )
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
