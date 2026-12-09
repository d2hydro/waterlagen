"""Schrijf het QGIS-project met de afvoerkaart en de bijbehorende controles."""

import os
from pathlib import Path

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsEditorWidgetSetup,
    QgsFeatureRequest,
    QgsLineSymbol,
    QgsMarkerLineSymbolLayer,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsProject,
    QgsRuleBasedRenderer,
    QgsReferencedRectangle,
    QgsSingleSymbolRenderer,
    QgsSymbol,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)


def _discharge_renderer() -> QgsRuleBasedRenderer:
    renderer = QgsRuleBasedRenderer(QgsLineSymbol.createSimple({}))
    root = renderer.rootRule()
    root.removeChildAt(0)
    for expression, title, color, width, style in (
        ('"q_m3s" IS NULL', "Geen waarde", "#999999", "0.18", "dash"),
        ('"q_m3s" = 0', "0", "#b8c5cb", "0.20", "solid"),
        (
            '"q_m3s" > 0 AND "q_m3s" < 0.01',
            "Meer dan 0 tot 0,01",
            "#8bc4db",
            "0.30",
            "solid",
        ),
        (
            '"q_m3s" >= 0.01 AND "q_m3s" < 0.1',
            "0,01 tot 0,1",
            "#4292bb",
            "0.42",
            "solid",
        ),
        ('"q_m3s" >= 0.1 AND "q_m3s" < 1', "0,1 tot 1", "#1671a4", "0.60", "solid"),
        ('"q_m3s" >= 1', "1 of meer", "#083f78", "0.85", "solid"),
    ):
        symbol = QgsLineSymbol.createSimple(
            {"line_color": color, "line_style": style, "line_width": width}
        )
        rule = QgsRuleBasedRenderer.Rule(symbol)
        rule.setFilterExpression(expression)
        rule.setLabel(title)
        root.appendChild(rule)

    arrow = QgsMarkerLineSymbolLayer(True)
    arrow.setPlacements(Qgis.MarkerLinePlacement.CentralPoint)
    arrow.setSubSymbol(
        QgsMarkerSymbol.createSimple({
            "name": "filled_arrowhead", "size": "2.4",
            "color": "#15375c", "outline_color": "white", "outline_width": "0.18",
        })
    )
    direction = QgsRuleBasedRenderer.Rule(QgsLineSymbol([arrow]))
    direction.setLabel("Stroomrichting")
    direction.setMinimumScale(20000)
    direction.setFilterExpression('"q_m3s" > 0 AND length($geometry) >= @map_scale * 0.0025')
    root.appendChild(direction)
    return renderer


def _configure_discharge_layer(layer: QgsVectorLayer) -> None:
    for field, label in (
        ("q_lokaal_m3s", "Q lokaal (m³/s)"),
        ("oppervlak_ha", "Oppervlak lokaal (ha)"),
        ("q_m3s", "Q totaal (m³/s)"),
        ("oppervlak_bovenstrooms_ha", "Oppervlak bovenstrooms (ha)"),
    ):
        field_index = layer.fields().indexFromName(field)
        if field_index >= 0:
            layer.setFieldAlias(field_index, label)

    known = "q_lokaal_bekend_m3s"
    index = layer.fields().indexFromName(known)
    missing = QgsFeatureRequest().setFilterExpression('"q_lokaal_m3s" IS NULL').setLimit(1)
    hide_known = index >= 0 and next(layer.getFeatures(missing), None) is None
    if hide_known:
        layer.setEditorWidgetSetup(index, QgsEditorWidgetSetup("Hidden", {}))
    table = layer.attributeTableConfig()
    table.update(layer.fields())
    order = ("segment_id", "bron_id", "q_lokaal_m3s", "oppervlak_ha", "q_m3s", "oppervlak_bovenstrooms_ha")
    columns = table.columns()
    for column in columns:
        if column.name in order:
            column.hidden = False
        elif column.name == known:
            column.hidden = hide_known
    columns.sort(key=lambda col: order.index(col.name) if col.name in order else len(order))
    table.setColumns(columns)
    layer.setAttributeTableConfig(table)
    layer.setRenderer(_discharge_renderer())
    layer.setDisplayExpression(
        """concat('Q lokaal: ', coalesce(format_number("q_lokaal_m3s", 4), '—'),
                  ' | Q totaal: ', if("status" = 'ondergrens', 'minstens ', ''), coalesce(format_number("q_m3s", 4), '—'), ' m³/s')"""
    )


def main() -> None:
    app = QgsApplication([], False)
    app.initQgis()
    area = Path(os.environ["WATERLAGEN_QGIS_AREA"])
    target = Path(os.environ["WATERLAGEN_QGIS_PROJECT"])
    project = QgsProject.instance()
    project.setFileName(str(target))
    project.setTitle("Stationaire afvoerkaart")
    specs = [
        (area, "debieten", "Q totaal (m³/s)", "#427f9c"),
        (area.with_name("controle.gpkg"), "inlaten_ter_controle", "Inlaten te controleren", "#cf481a"),
        (area.with_name("controle.gpkg"), "onverdeelde_afvoer", "Onverdeelde afvoer", "#b21c43"),
        (area.with_name("controle.gpkg"), "lussen", "Lussen", "#8859a4"),
        (area.with_name("controle.gpkg"), "verdeeltakken", "Verdeeltakken", "#137747"),
        (area.with_name("controle.gpkg"), "verdeelpunten", "Verdeelpunten", "#bc6613"),
        (area.with_name("controle.gpkg"), "meldingen", "Meldingen", "#a43130"),
        (area.with_name("controle.gpkg"), "omwegen", "Omwegen bij inlaten", "#855f3c"),
    ]
    for file, key, title, color in specs:
        layer = QgsVectorLayer(f"{file}|layername={key}", title, "ogr")
        if not layer.isValid():
            if key in {"omwegen", "inlaten_ter_controle", "onverdeelde_afvoer"}:
                continue
            raise RuntimeError(f"Niet leesbaar voor QGIS: {file.name} → {key}")
        symbol = QgsSymbol.defaultSymbol(layer.geometryType())
        from qgis.PyQt.QtGui import QColor

        symbol.setColor(QColor(color))
        layer.setRenderer(QgsSingleSymbolRenderer(symbol))
        if key == "debieten":
            _configure_discharge_layer(layer)
            project.setCrs(layer.crs())
            project.viewSettings().setDefaultViewExtent(
                QgsReferencedRectangle(layer.extent(), layer.crs())
            )
        if key in {"verdeeltakken", "inlaten_ter_controle"}:
            labeling = QgsPalLayerSettings()
            labeling.fieldName = "kunstwerkcode" if key == "inlaten_ter_controle" else "label"
            layer.setLabeling(QgsVectorLayerSimpleLabeling(labeling))
            layer.setLabelsEnabled(True)
        if key == "verdeelpunten":
            for key, alias in (
                ("kunstwerkcode", "Code"),
                ("kunstwerktype", "Type kunstwerk"),
                ("soort_waarde", "Soort waarde"),
            ):
                index = layer.fields().indexFromName(key)
                if index >= 0:
                    layer.setFieldAlias(index, alias)
        project.addMapLayer(layer)
        if key not in {"debieten", "inlaten_ter_controle"}:
            project.layerTreeRoot().findLayer(layer.id()).setItemVisibilityChecked(
                False
            )
    if not project.write():
        raise RuntimeError("Kan het afvoerkaartproject niet schrijven.")


if __name__ == "__main__":
    main()
