"""Draai dit script in de Python-omgeving die bij QGIS hoort."""

import json
import os
import sqlite3
from base64 import b64encode
from collections import defaultdict
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from qgis.core import (
    Qgis,
    QgsAction,
    QgsApplication,
    QgsCategorizedSymbolRenderer,
    QgsCoordinateReferenceSystem,
    QgsDatumTransform,
    QgsExpression,
    QgsFeature,
    QgsFeatureRequest,
    QgsField,
    QgsFields,
    QgsFillSymbol,
    QgsGeometry,
    QgsLineSymbol,
    QgsMarkerLineSymbolLayer,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsProject,
    QgsProperty,
    QgsRasterLayer,
    QgsRectangle,
    QgsReferencedRectangle,
    QgsRendererCategory,
    QgsRuleBasedRenderer,
    QgsSingleSymbolRenderer,
    QgsSvgMarkerSymbolLayer,
    QgsSymbol,
    QgsVariantUtils,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import QMetaType

_APPLIED_INLETS_TITLE = "Toegepaste inlaten"

_ACTION = r"""
from urllib.parse import parse_qs

from qgis.core import QgsCoordinateTransform, QgsProject, QgsRectangle
from qgis.utils import iface

def show_area():
    fields = parse_qs("[% url_encode(map('id', to_string("doel_id"), 'name', coalesce("kunstwerkcode", "naam"))) %]")
    goal = fields.get("id", [""])[0]
    if not goal:
        return
    project = QgsProject.instance()
    layer = project.mapLayer("__AREAS_LAYER__")
    where = '"doel_id" = ' + "'" + goal.replace("'", "''") + "'"
    if layer is None or not layer.setSubsetString(where):
        return
    root = project.layerTreeRoot()
    node = root.findLayer(layer.id())
    node.setItemVisibilityCheckedParentRecursive(True)
    for result_id in __DETAIL_LAYER_IDS__:
        result = project.mapLayer(result_id)
        if result is not None:
            result.setSubsetString(where)
    name = fields.get("name", [goal])[0]
    layer.setName(f"Afvoergebied bij {name}")
    feature = next(layer.getFeatures(), None)
    if feature is None:
        if iface is not None:
            iface.messageBar().pushWarning("Afvoergebied", f"Geen resultaat voor {name}.")
        return
    if iface is not None:
        canvas = iface.mapCanvas()
        transform = QgsCoordinateTransform(layer.crs(), canvas.mapSettings().destinationCrs(), project)
        extent = QgsRectangle(feature.geometry().boundingBox())
        extent = transform.transformBoundingBox(extent)
        extent.scale(1.2)
        canvas.setExtent(extent)
        iface.messageBar().pushInfo("Afvoergebied", name)
        canvas.refresh()

show_area()
"""


def _layer(
    path: Path, layer: str, title: str, *, read_only: bool = False
) -> QgsVectorLayer:
    options = QgsVectorLayer.LayerOptions()
    options.forceReadOnly = read_only
    result = QgsVectorLayer(f"{path}|layername={layer}", title, "ogr", options)
    if not result.isValid():
        raise ValueError(f"Kan laag {layer} niet openen in {path.name}.")
    return result


def _set_rd_background_transform(
    project: QgsProject, background_crs: QgsCoordinateReferenceSystem
) -> None:
    """Leg de beschikbare RD-transformatie naar en vanuit de achtergrond vast."""
    rd = project.crs()
    if rd.authid() != "EPSG:28992" or background_crs.authid() != "EPSG:3857":
        return

    context = project.transformContext()
    if context.hasTransform(rd, background_crs):
        return

    # QGIS uses the stored pipeline in reverse when it transforms RD to Web Mercator.
    operation = next(
        (
            candidate
            for candidate in QgsDatumTransform.operations(background_crs, rd)
            if candidate.isAvailable and "Amersfoort to WGS 84 (4)" in candidate.name
        ),
        None,
    )
    if operation is not None and context.addCoordinateOperation(
        background_crs, rd, operation.proj, False
    ):
        project.setTransformContext(context)


def _add_backgrounds(project: QgsProject, *, opacity: float = 0.65) -> None:
    group = project.layerTreeRoot().addGroup("Achtergrondkaarten")
    for title, template, maximum in (
        ("OpenStreetMap", "https://tile.openstreetmap.org/{z}/{x}/{y}.png", 19),
        (
            "PDOK-luchtfoto",
            "https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0/Actueel_orthoHR/"
            "OGC:1.0:GoogleMapsCompatible/{z}/{x}/{y}.jpeg",
            21,
        ),
    ):
        # QGIS must receive the XYZ placeholders as literal braces.
        uri = f"type=xyz&url={template}&zmin=0&zmax={maximum}"
        layer = QgsRasterLayer(uri, title, "wms")
        if layer.isValid():
            _set_rd_background_transform(project, layer.crs())
            layer.renderer().setOpacity(opacity)
            project.addMapLayer(layer, False)
            group.addLayer(layer).setItemVisibilityChecked(False)
    group.setIsMutuallyExclusive(True, -1)
    group.setExpanded(True)
    project.writeEntry("CopyrightLabel", "/Enabled", True)
    project.writeEntry(
        "CopyrightLabel",
        "/Label",
        "Achtergronden © OpenStreetMap contributors | PDOK / Beeldmateriaal Nederland",
    )


def _model_waterways(
    project: QgsProject, base: Path, folder: Path, inlet_ids: set[str]
) -> None:
    model = _optional_layer(
        base / "afwateringseenheden.gpkg", "hydroobject_segment", read_only=True
    ) or _layer(
        base / "watersysteem.gpkg",
        "hydroobject_segment",
        "Waterlopen in het model",
        read_only=True,
    )
    model.setName("Waterlopen in het model")
    source_fields = model.fields()
    names = [
        name
        for name in (
            "segment_id",
            "code",
            "nen3610id",
            "naam",
            "bron_id",
            "bronlaag",
            "waterbeheercode",
            "categorieoppervlaktewater",
            "afwateringsdoel",
        )
        if name in source_fields.names()
    ]
    fields = QgsFields()
    for name in names:
        fields.append(source_fields.field(name))
    fields.append(QgsField("bron", QMetaType.Type.QString))
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = "modelwaterlopen"
    destination = folder / "modelwaterlopen.gpkg"
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"De laag {destination.name} bestaat al.")
    with TemporaryDirectory(dir=folder) as temporary:
        staged = Path(temporary) / destination.name
        writer = QgsVectorFileWriter.create(
            str(staged),
            fields,
            model.wkbType(),
            model.crs(),
            project.transformContext(),
            options,
        )
        if writer.hasError() != QgsVectorFileWriter.NoError:
            raise OSError(writer.errorMessage())
        references = [
            name for name in ("bron", "bronbestand") if name in source_fields.names()
        ]
        request = QgsFeatureRequest().setSubsetOfAttributes(
            names + references, source_fields
        )
        for source in model.getFeatures(request):
            origin = ""
            for field in references:
                raw = source[field]
                if not QgsVariantUtils.isNull(raw) and str(raw).strip():
                    origin = str(raw).replace(chr(92), "/").rsplit("/", 1)[-1]
                    break
            feature = QgsFeature(fields)
            feature.setGeometry(source.geometry())
            feature.setAttributes([source[name] for name in names] + [origin or None])
            if not writer.addFeature(feature):
                raise OSError(writer.lastError())
        del writer
        write_model_structures(project, base, staged, model)
        if os.name == "nt":
            staged.rename(destination)
        else:
            os.link(staged, destination)
    layer = _layer(destination, options.layerName, model.name())
    style_model_waterways(layer)
    project.addMapLayer(layer)
    add_model_structures(project, destination, inlet_ids=inlet_ids)


def _optional_layer(
    path: Path, table: str, *, read_only: bool = False
) -> QgsVectorLayer | None:
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        present = db.execute(
            "SELECT 1 FROM gpkg_geometry_columns WHERE table_name = ?", (table,)
        ).fetchone()
    if not present:
        return None
    return _layer(path, table, table, read_only=read_only)


def _connected_points(
    base: Path,
) -> Iterator[tuple[QgsGeometry, str, str | None, str, str | None]]:
    connections = _optional_layer(
        base / "afwateringseenheden.gpkg", "hydroobject_verbinding", read_only=True
    ) or _optional_layer(
        base / "watersysteem.gpkg", "hydroobject_verbinding", read_only=True
    )
    if connections is None:
        return
    names = connections.fields().names()
    id_field, code_field = "kunstwerk_bron_id", "kunstwerk_code"
    if id_field not in names:
        id_field, code_field = "punt_bron_id", "punt_code"
    if id_field not in names or "objecttype" not in names:
        return

    request = QgsFeatureRequest().setFilterExpression(
        f'"{id_field}" IS NOT NULL AND "objecttype" IS NOT NULL'
    )
    for row in connections.getFeatures(request):
        geometry = row.geometry()
        if geometry.isEmpty():
            continue
        code = row[code_field] if code_field in names else None
        yield (
            geometry,
            str(row["objecttype"]),
            None if QgsVariantUtils.isNull(code) else str(code),
            str(row[id_field]),
            "HyDAMO",
        )


def _connected_culverts(
    base: Path, model: QgsVectorLayer
) -> Iterator[tuple[QgsGeometry, str, str | None, str, str | None]]:
    identifiers = set()
    for name in ("duiker_ids", "aansluit_duiker_ids"):
        index = model.fields().indexFromName(name)
        if index < 0:
            continue
        for value in model.uniqueValues(index):
            if not QgsVariantUtils.isNull(value) and value:
                identifiers.update(json.loads(value))
    if not identifiers:
        return

    hydamo = _optional_layer(base / "brandlagen.gpkg", "hydamo_duikers", read_only=True)
    codes = {}
    if hydamo is not None and {"bron_id", "code"}.issubset(hydamo.fields().names()):
        request = QgsFeatureRequest().setFlags(Qgis.FeatureRequestFlag.NoGeometry)
        request.setSubsetOfAttributes(["bron_id", "code"], hydamo.fields())
        codes = {
            str(row["bron_id"]): str(row["code"])
            for row in hydamo.getFeatures(request)
            if str(row["bron_id"]) in identifiers
            and not QgsVariantUtils.isNull(row["code"])
        }

    culverts = _optional_layer(
        base / "controle.gpkg", "duikers_waternet", read_only=True
    )
    if culverts is None:
        culverts = hydamo
    if culverts is None or "bron_id" not in culverts.fields().names():
        return

    has_origin = "bron" in culverts.fields().names()
    for row in culverts.getFeatures():
        identifier = str(row["bron_id"])
        if identifier not in identifiers:
            continue
        geometry = row.geometry()
        if geometry.isEmpty():
            continue
        location = geometry.interpolate(geometry.length() / 2)
        if location.isEmpty():
            continue
        origin = (
            str(row["bron"]).strip()
            if has_origin and not QgsVariantUtils.isNull(row["bron"])
            else ""
        )
        dataset = {"hydamo": "HyDAMO", "bgt": "BGT"}.get(origin.lower(), origin)
        if not dataset and culverts is hydamo:
            dataset = "HyDAMO"
        yield (
            location,
            "duiker/sifon/hevel",
            codes.get(identifier),
            identifier,
            dataset or None,
        )


def write_model_structures(
    project: QgsProject, base: Path, destination: Path, model: QgsVectorLayer
) -> None:
    """Schrijf één punt per gekoppeld kunstwerk naast de modelwaterlopen."""
    if _optional_layer(destination, "kunstwerken") is not None:
        raise FileExistsError("De laag kunstwerken bestaat al.")
    fields = QgsFields()
    for name in ("kunstwerktype", "kunstwerkcode", "bron_id", "bron"):
        fields.append(QgsField(name, QMetaType.Type.QString))
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = "kunstwerken"
    options.actionOnExistingFile = QgsVectorFileWriter.CreateOrOverwriteLayer
    writer = QgsVectorFileWriter.create(
        str(destination),
        fields,
        Qgis.WkbType.Point,
        model.crs(),
        project.transformContext(),
        options,
    )
    try:
        if writer.hasError() != QgsVectorFileWriter.NoError:
            raise OSError(writer.errorMessage())
        seen = set()
        for structures in (_connected_points(base), _connected_culverts(base, model)):
            for geometry, kind, code, identifier, dataset in structures:
                if identifier in seen:
                    continue
                feature = QgsFeature(fields)
                feature.setGeometry(geometry)
                feature.setAttributes([kind, code, identifier, dataset])
                if not writer.addFeature(feature):
                    raise OSError(writer.lastError())
                seen.add(identifier)
    finally:
        del writer


def add_model_structures(
    project: QgsProject, path: Path, *, inlet_ids: set[str] | None = None
) -> None:
    """Toon gekoppelde kunstwerken boven de modelwaterlopen."""
    layer = _layer(path, "kunstwerken", "Kunstwerken in het model")
    style_base_structures(layer, inlet_ids or set())
    layer.setDisplayExpression('coalesce("kunstwerkcode", "bron_id")')
    project.addMapLayer(layer, False)
    node = project.layerTreeRoot().insertLayer(0, layer)
    node.setExpanded(False)


def add_waterloop_aansluitingen(project: QgsProject, base: Path) -> None:
    """Toon de aansluitcontrole van de basisrun op aanvraag."""
    control = base / "controle.gpkg"
    layer = _optional_layer(control, "primaire_aansluitingen", read_only=True)
    if layer is None:
        layer = _optional_layer(control, "waterloop_aansluitingen", read_only=True)
    if (
        layer is None
        or next(layer.getFeatures(QgsFeatureRequest().setLimit(1)), None) is None
    ):
        return

    layer.setName("Aansluitingen waterlopen")
    layer.setCustomProperty("waterlagen/rol", "waterloop-aansluitingen")
    categories = []
    for state, title, shape, color in (
        ("verbonden", "Verbonden", "circle", "#21834f"),
        ("te beoordelen", "Te beoordelen", "triangle", "#c26a19"),
    ):
        marker = QgsMarkerSymbol.createSimple(
            {"name": shape, "color": color, "outline_color": "#ffffff", "size": "3.2"}
        )
        categories.append(QgsRendererCategory(state, marker, title))
    status = "status" if "status" in layer.fields().names() else "'te beoordelen'"
    layer.setRenderer(QgsCategorizedSymbolRenderer(status, categories))
    for field, alias in (
        ("van_segment", "Van segment"),
        ("naar_segment", "Naar segment"),
        ("afstand_m", "Afstand (m)"),
        ("status", "Status"),
        ("kandidaten", "Kandidaten"),
        ("reden", "Reden"),
    ):
        index = layer.fields().indexFromName(field)
        if index >= 0:
            layer.setFieldAlias(index, alias)

    description = """concat("van_segment", if("naar_segment" IS NULL, '', ' → ' || "naar_segment"),
        ' · ', if("afstand_m" < 0.001, '< 0,001', replace(to_string(round("afstand_m", 3)), '.', ',')), ' m')"""
    layer.setDisplayExpression(description)
    labels = QgsPalLayerSettings()
    labels.fieldName = description
    labels.isExpression = True
    labels.scaleVisibility = True
    labels.minimumScale = 10000
    layer.setLabeling(QgsVectorLayerSimpleLabeling(labels))
    layer.setLabelsEnabled(True)
    project.addMapLayer(layer, False)
    group = project.layerTreeRoot().addGroup("Controle basisrun")
    group.addLayer(layer).setExpanded(False)
    group.setItemVisibilityChecked(False)
    group.setExpanded(False)


def style_model_waterways(layer: QgsVectorLayer) -> None:
    """Toon de tekenrichting van modelsegmenten bij detailzoom."""
    waterway = QgsLineSymbol.createSimple(
        {"line_color": "34,112,175,255", "line_width": "0.36"}
    )
    renderer = QgsRuleBasedRenderer(waterway)
    root = renderer.rootRule()
    root.children()[0].setLabel("Waterloop")

    arrow = QgsMarkerLineSymbolLayer(True)
    arrow.setPlacements(Qgis.MarkerLinePlacement.CentralPoint)
    arrow.setSubSymbol(
        QgsMarkerSymbol.createSimple(
            {
                "name": "filled_arrowhead",
                "color": "15,74,158,255",
                "outline_color": "255,255,255,255",
                "outline_width": "0.22",
                "size": "2.4",
            }
        )
    )
    direction = QgsRuleBasedRenderer.Rule(QgsLineSymbol([arrow]))
    direction.setLabel("Stroomrichting")
    direction.setMinimumScale(20000)
    direction.setFilterExpression("length($geometry) >= @map_scale * 0.0025")
    root.appendChild(direction)
    layer.setRenderer(renderer)


def _show_polygon_area(layer: QgsVectorLayer, name: str, label: str) -> None:
    index = layer.fields().indexFromName(name)
    if index < 0:
        index = layer.addExpressionField(
            "area($geometry) / 10000", QgsField(name, QMetaType.Type.Double)
        )
    layer.setFieldAlias(index, label)
    table = layer.attributeTableConfig()
    table.update(layer.fields())
    layer.setAttributeTableConfig(table)


def organize_analysis_layers(
    project: QgsProject, base: Path, goals: QgsVectorLayer, areas: QgsVectorLayer
) -> None:
    """Groepeer de resultaatlagen en toon de afwateringseenheden als achtergrond."""
    root = project.layerTreeRoot()
    order = root.layerOrder()
    group = root.insertGroup(0, "Afwateringsgebieden")
    group.setExpanded(True)
    _show_polygon_area(areas, "oppervlak_bovenstrooms_ha", "Aanvoerend oppervlak (ha)")
    for result in (goals, areas):
        node = root.findLayer(result.id())
        group.addChildNode(node.clone())
        node.parent().removeChildNode(node)

    units = _optional_layer(
        base / "afwateringseenheden.gpkg", "afvoergebiedaanvoergebied", read_only=True
    )
    if units is not None:
        units.setReadOnly(True)
        units.setName("Afwateringseenheden (hele gebied)")
        _show_polygon_area(units, "oppervlak_ha", "Oppervlak lokaal (ha)")
        units.renderer().setSymbol(
            QgsFillSymbol.createSimple(
                {
                    "color": "116,147,164,42",
                    "outline_color": "45,72,88,133",
                    "outline_width": "0.24",
                }
            )
        )
        project.addMapLayer(units, False)
        backgrounds = root.findGroup("Achtergrondkaarten")
        index = (
            root.children().index(backgrounds)
            if backgrounds is not None
            else len(root.children())
        )
        units_node = root.insertLayer(index, units)
        units_node.setItemVisibilityChecked(False)
        units_node.setExpanded(False)
        order.insert(order.index(areas) + 1, units)

    # Goal and inlet markings must stay above the plain symbols.
    point_priority = {_APPLIED_INLETS_TITLE: 0, goals.name(): 1}
    order.sort(key=lambda layer: point_priority.get(layer.name(), 2))
    root.setCustomLayerOrder(order)
    root.setHasCustomLayerOrder(True)


def set_show_area_action(
    goals: QgsVectorLayer, areas: QgsVectorLayer, details: list[QgsVectorLayer]
) -> None:
    """Filter het gebied en de detailresultaten op het aangeklikte doel."""
    script = _ACTION.replace("__AREAS_LAYER__", areas.id()).replace(
        "__DETAIL_LAYER_IDS__", repr([layer.id() for layer in details])
    )
    previous = goals.actions().defaultAction("Canvas")
    if previous.name() == "Toon afvoergebied":
        goals.actions().removeAction(previous.id())
    action = QgsAction(
        QgsAction.GenericPython,
        "Toon afvoergebied",
        script,
    )
    action.setActionScopes({"Canvas", "Feature"})
    goals.actions().addAction(action)
    goals.actions().setDefaultAction("Canvas", action.id())


def _load_applied_inlets(
    project: QgsProject, path: Path, goals: QgsVectorLayer
) -> None:
    result = _optional_layer(path, "toegepaste_inlaten")
    if result is not None:
        result.setName(_APPLIED_INLETS_TITLE)
        style_applied_inlets(result, goals)
        project.addMapLayer(result)
    _load_unapplied_inlets(project, path, result)
    _load_original_inlet_sources(project, path)


def _load_unapplied_inlets(
    project: QgsProject, path: Path, applied: QgsVectorLayer | None
) -> None:
    layer = _optional_layer(
        path.with_name("inlaten-en-doorlaten.gpkg"), "kunstwerkclassificaties"
    )
    if layer is None or not {"classificatie", "punt_id"}.issubset(
        layer.fields().names()
    ):
        return

    subset = "classificatie = 'Inlaat'"
    if applied is not None:
        index = applied.fields().indexFromName("punt_id")
        if index < 0:
            return
        ids = sorted(
            str(value)
            for value in applied.uniqueValues(index)
            if not QgsVariantUtils.isNull(value)
        )
        if ids:
            values = ", ".join("'" + value.replace("'", "''") + "'" for value in ids)
            subset += f' AND ("punt_id" IS NULL OR "punt_id" NOT IN ({values}))'
    if not layer.setSubsetString(subset) or layer.featureCount() == 0:
        return

    layer.setName("Inlaten ter controle")
    _style_structure_markers(layer, inlet=False)
    configure_inlet_review_table(layer)
    project.addMapLayer(layer, False)
    root = project.layerTreeRoot()
    applied_node = root.findLayer(applied.id()) if applied is not None else None
    parent = applied_node.parent() if applied_node is not None else root
    index = parent.children().index(applied_node) + 1 if applied_node is not None else 0
    node = parent.insertLayer(index, layer)
    node.setItemVisibilityChecked(False)
    node.setExpanded(False)


def configure_inlet_review_table(layer: QgsVectorLayer) -> None:
    """Zet de brongegevens en één leesbare beoordelingsreden vooraan."""
    names = layer.fields().names()
    codes = [
        f"nullif(trim(\"{field}\"), '')"
        for field in ("kunstwerkcode", "bron_kunstwerkcode")
        if field in names
    ]
    reasons = [
        f"nullif(trim(\"{field}\"), '')"
        for field in ("beoordelingsreden", "bronmelding")
        if field in names
    ]
    label = "coalesce(" + ", ".join([*codes, "'Inlaat'"]) + ")" if codes else "'Inlaat'"
    fallback = "'Bij deze inlaat is geen benedenstroomse passage afgesloten.'"
    reason = (
        "coalesce(" + ", ".join([*reasons, fallback]) + ")" if reasons else fallback
    )

    layer.setDisplayExpression(f"{label} || char(10) || {reason}")
    layer.setMapTipTemplate(f"<b>[% {label} %]</b><br>[% {reason} %]")

    display_reason = "controle_beoordelingsreden"
    index = layer.fields().indexFromName(display_reason)
    if index < 0:
        layer.addExpressionField(
            reason, QgsField(display_reason, QMetaType.Type.QString)
        )
    else:
        layer.updateExpressionField(index, reason)

    table = layer.attributeTableConfig()
    table.update(layer.fields())
    columns = table.columns()
    by_name = {column.name.casefold(): column for column in columns}
    layout = (
        (("OBJECT", "kunstwerktype"), "OBJECT", 96),
        (("CODE", "CODE_1", "bron_kunstwerkcode", "kunstwerkcode"), None, 92),
        ((display_reason,), "Beoordelingsreden", 450),
        (("classificatie",), "Classificatie", 110),
        (("FUNCTIE",), "FUNCTIE", 140),
        (("WATERLOOP",), "WATERLOOP", 155),
        (("OPMERKING", "DCOPMERKING"), "OPMERKING", 220),
    )
    visible = []
    shown = set()
    for alternatives, alias, width in layout:
        column = next(
            (
                by_name[name.casefold()]
                for name in alternatives
                if name.casefold() in by_name
            ),
            None,
        )
        if column is None:
            continue
        if alias is not None:
            layer.setFieldAlias(layer.fields().indexFromName(column.name), alias)
        column.hidden = False
        column.width = width
        visible.append(column)
        shown.add(column.name)

    hidden = [column for column in columns if column.name not in shown]
    for column in hidden:
        column.hidden = True
    table.setColumns(visible + hidden)
    layer.setAttributeTableConfig(table)


def _copy_original_inlet_source(source: Path, destination: Path) -> None:
    """Maak een volledige kopie, inclusief wijzigingen in het SQLite-journaal."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temporary:
        staged = Path(temporary) / destination.name
        with (
            closing(
                sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
            ) as original,
            closing(sqlite3.connect(staged)) as snapshot,
        ):
            original.backup(snapshot)
        if os.name == "nt":
            staged.rename(destination)
        else:
            os.link(staged, destination)


def _load_original_inlet_sources(project: QgsProject, path: Path) -> None:
    choices_path = path.with_name("inlaten-en-doorlaten.gpkg")
    choices = _optional_layer(choices_path, "kunstwerkclassificaties")
    if choices is None:
        return
    fields = choices.fields()
    source_index = fields.indexFromName("bronbestand")
    if source_index < 0:
        return
    layer_index = fields.indexFromName("bronlaag")
    indices = [source_index]
    if layer_index >= 0:
        indices.append(layer_index)
    request = QgsFeatureRequest().setFlags(Qgis.FeatureRequestFlag.NoGeometry)
    request.setSubsetOfAttributes(indices)
    sources: dict[Path, set[str]] = defaultdict(set)
    for row in choices.getFeatures(request):
        value = row[source_index]
        if QgsVariantUtils.isNull(value) or not str(value).strip():
            continue
        source = Path(str(value))
        if not source.is_absolute():
            source = choices_path.parent / source
        source = source.resolve()
        if (
            source != choices_path.resolve()
            and source.suffix.lower() == ".gpkg"
            and source.is_file()
        ):
            value = row[layer_index] if layer_index >= 0 else None
            name = "" if QgsVariantUtils.isNull(value) else str(value)
            sources[source].add(name)

    layers = []
    for number, (source, names) in enumerate(sorted(sources.items()), start=1):
        try:
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
                tables = {
                    table
                    for (table,) in db.execute(
                        "SELECT table_name FROM gpkg_geometry_columns "
                        "WHERE geometry_type_name IN ('POINT', 'MULTIPOINT', 'GEOMETRY')"
                    )
                }
        except sqlite3.Error:
            continue
        selected = tables.intersection(names)
        if "" in names and len(tables) == 1:
            selected = tables
        if not selected:
            continue

        folder = path.parent / "bronleveringen"
        title = "Oorspronkelijke levering inlaten en doorlaten"
        if len(sources) > 1:
            folder /= str(number)
            title = f"{title} - {source.stem}"
        destination = folder / source.name
        _copy_original_inlet_source(source, destination)
        for name in sorted(selected):
            layer_title = f"{title} - {name}" if len(selected) > 1 else title
            try:
                layers.append(_layer(destination, name, layer_title))
            except ValueError:
                continue

    root = project.layerTreeRoot()
    for layer in layers:
        symbol = QgsMarkerSymbol.createSimple(
            {
                "name": "circle",
                "color": "74,89,101,255",
                "outline_color": "255,255,255,255",
                "outline_width": "0.35",
                "size": "3",
            }
        )
        symbol.setDataDefinedSize(size_by_scale(3.0, 1.5))
        layer.setRenderer(QgsSingleSymbolRenderer(symbol))
        fields = layer.fields().names()
        for code in ("kunstwerkcode", "CODE_1", "code"):
            if code in fields:
                layer.setDisplayExpression(QgsExpression.quotedColumnRef(code))
                break

        applied = project.mapLayersByName(_APPLIED_INLETS_TITLE)
        review = project.mapLayersByName("Inlaten ter controle")
        neighbours = review or applied
        node = root.findLayer(neighbours[0].id()) if neighbours else None
        index = root.children().index(node) + 1 if node is not None else 0
        project.addMapLayer(layer, False)
        original = root.insertLayer(index, layer)
        original.setItemVisibilityChecked(False)
        original.setExpanded(False)


WEIR_MARKER_SIZES = (5.4, 2.5)


_STRUCTURE_TYPE = """coalesce(nullif(lower(trim("kunstwerktype")), ''), 'punt')"""


def _structure_types(layer: QgsVectorLayer, field: str = "kunstwerktype") -> list[str]:
    index = layer.fields().indexFromName(field)
    if index < 0:
        return []
    types = {_structure_kind(value) for value in layer.uniqueValues(index)}
    return sorted(types)


def size_by_scale(detail: float, overview: float) -> QgsProperty:
    # Interpolate on a logarithmic scale so zoom steps change size gradually.
    return QgsProperty.fromExpression(
        "scale_linear(log10(clamp(20000, @map_scale, 200000)), "
        f"log10(20000), log10(200000), {detail}, {overview})"
    )


def weir_face(fill: str, outline: str) -> str:
    """Teken het bestaande stuwteken in een vierkant op een raster van 32 SVG-eenheden."""
    return (
        f'<rect x="3" y="3" width="26" height="26" rx="2" fill="{fill}" stroke="{outline}" stroke-width="2.4"/>'
        '<path d="M10 9V23M22 9V23M10 16H22" stroke="#10383C" stroke-width="3.2" stroke-linecap="round"/>'
    )


def _inlet_marker(kind: str) -> QgsMarkerSymbol:
    """Toon het inlaatkunstwerk op elke schaal met hetzelfde SVG-symbool."""
    overview = 5.0
    if kind == "stuw":
        icon = weir_face("#FFD253", "#774400")
    elif kind in {"gemaal", "gemaal beheerregister"}:
        overview = 5.5
        icon = (
            '<path d="M16 2L30 16L16 30L2 16Z" fill="#FFD253" stroke="#872661" stroke-width="2.5"/>'
            '<path d="M12 9L23 16L12 23Z" fill="#872661"/>'
        )
    elif kind == "afsluitmiddel":
        icon = (
            '<rect x="4" y="4" width="24" height="24" rx="3" stroke="#774400" fill="#FFD253" stroke-width="2.5"/>'
            '<path d="M8 16H24M18 10L24 16L18 22" fill="none" stroke="#593500" stroke-width="3"/>'
        )
    else:
        icon = '<circle cx="16" cy="16" r="12" fill="#FFD253" stroke="#774400" stroke-width="2.5"/>'
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32">'
        + icon
        + '<circle cx="26" cy="6" r="4.3" stroke="white" stroke-width="1.4" fill="#9E4A00"/></svg>'
    )
    embedded = "base64:" + b64encode(svg.encode("utf-8")).decode("ascii")
    marker = QgsMarkerSymbol([QgsSvgMarkerSymbolLayer(embedded, 8.0)])
    marker.setDataDefinedSize(
        QgsProperty.fromExpression(
            f"scale_exp(clamp(26000,@map_scale,250000),26000,250000,8.0,{overview},0.42)"
        )
    )
    return marker


def _structure_marker(kind: str, *, inlet: bool, goal: bool) -> QgsMarkerSymbol:
    if inlet:
        return _inlet_marker(kind)
    # Every occurrence of a structure type uses the same centre symbol.
    centre_fill = "none" if goal else "white"
    if kind == "stuw":
        weir_fill = "#e8b87b" if goal else "#ffffff"
        icon = (
            f'<rect x="4" y="4" width="16" height="16" rx="1" fill="{weir_fill}" '
            'stroke="#18573e" stroke-width="1.6"/>'
            '<path d="M8 8v8m8-8v8m-8-4h8" stroke="#237447" stroke-width="1.7" '
            'stroke-linecap="round"/>'
        )
    elif kind in {"gemaal", "gemaal beheerregister"}:
        icon = (
            '<g stroke="#c0287c" stroke-width="1.4" stroke-linecap="round">'
            f'<circle cx="12" cy="12" r="6.3" fill="{centre_fill}"/>'
            '<path d="M12 12Q11 10 12 8"/>'
            '<path d="M12 12Q11 10 12 8" transform="rotate(120 12 12)"/>'
            '<path d="M12 12Q11 10 12 8" transform="rotate(240 12 12)"/></g>'
        )
    elif kind == "duiker/sifon/hevel":
        icon = (
            f'<path d="M6 9h12m-12 6h12" fill="none" stroke="{centre_fill}" stroke-width="4" '
            'stroke-linecap="round"/>'
            '<path d="M6 9h12m-12 6h12" fill="none" stroke="#4b5a65" stroke-width="1.8" '
            'stroke-linecap="round"/>'
        )
    else:
        icon = (
            f'<circle cx="12" cy="12" r="5.6" fill="{centre_fill}" '
            'stroke="#4b5a65" stroke-width="1.6"/>'
        )

    background = ""
    if goal and kind != "stuw":
        background = '<circle cx="12" cy="12" r="10.8" fill="#e8b87b" stroke="white" stroke-width="1"/>'
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f"{background}{icon}</svg>"
    )
    embedded = "base64:" + b64encode(svg.encode("utf-8")).decode("ascii")
    culvert = kind == "duiker/sifon/hevel" and not goal
    if goal:
        size, overview_size = 5.4, 1.5
    elif culvert:
        size, overview_size = 4.5, 2.3
    elif kind in {"gemaal", "gemaal beheerregister"}:
        size, overview_size = 6.0, 2.9
    elif kind == "stuw":
        size, overview_size = WEIR_MARKER_SIZES
    else:
        size, overview_size = 5.4, 1.5

    marker = QgsMarkerSymbol([QgsSvgMarkerSymbolLayer(embedded, size)])
    marker.setDataDefinedSize(size_by_scale(size, overview_size))
    if culvert:
        marker.dataDefinedProperties().setProperty(
            QgsSymbol.PropertyOpacity, size_by_scale(100, 40)
        )
    return marker


def _structure_kind(value: object) -> str:
    if QgsVariantUtils.isNull(value):
        return "punt"
    return str(value).strip().lower() or "punt"


def _inlet_goal_categories(
    inlets: QgsVectorLayer, goals: QgsVectorLayer
) -> tuple[str, set[tuple[str, bool]]]:
    """Koppel de twee rollen met het opgeslagen NEN3610-ID van het kunstwerk."""
    field = "nen3610id"
    inlet_index = inlets.fields().indexFromName(field)
    goal_index = goals.fields().indexFromName(field)
    if min(inlet_index, goal_index) < 0:
        return _STRUCTURE_TYPE, set()

    goal_ids = {
        str(value).strip().lower()
        for value in goals.uniqueValues(goal_index)
        if not QgsVariantUtils.isNull(value) and str(value).strip()
    }
    request = QgsFeatureRequest().setFlags(Qgis.FeatureRequestFlag.NoGeometry)
    request.setSubsetOfAttributes(["kunstwerktype", field], inlets.fields())
    categories = set()
    matching_ids = set()
    for feature in inlets.getFeatures(request):
        identifier = str(feature[field]).strip().lower()
        is_goal = not QgsVariantUtils.isNull(feature[field]) and identifier in goal_ids
        categories.add((_structure_kind(feature["kunstwerktype"]), is_goal))
        if is_goal:
            matching_ids.add(identifier)

    if not matching_ids:
        return _STRUCTURE_TYPE, set()
    identifiers = ", ".join(
        QgsExpression.quotedString(value) for value in sorted(matching_ids)
    )
    expression = (
        f'CASE WHEN lower(trim("{field}")) IN ({identifiers}) '
        f"THEN {_STRUCTURE_TYPE} || '|afwateringsdoel' ELSE {_STRUCTURE_TYPE} END"
    )
    return expression, categories


def _style_structure_markers(
    layer: QgsVectorLayer,
    *,
    inlet: bool,
    goal: bool = False,
    goals: QgsVectorLayer | None = None,
) -> None:
    field = (
        "objecttype"
        if "kunstwerktype" not in layer.fields().names()
        else "kunstwerktype"
    )
    types = _structure_types(layer, field)
    if not types:
        layer.setRenderer(
            QgsSingleSymbolRenderer(_structure_marker("punt", inlet=inlet, goal=goal))
        )
        return

    structure_type = _STRUCTURE_TYPE.replace(
        '"kunstwerktype"', QgsExpression.quotedColumnRef(field)
    )
    expression = structure_type
    categories = {(kind, goal) for kind in types}
    if inlet and goals is not None:
        expression, inlet_categories = _inlet_goal_categories(layer, goals)
        if inlet_categories:
            categories = inlet_categories

    # Later rows draw on top. The legend lists the same types from top to bottom.
    priority = {"stuw": 0, "gemaal beheerregister": 1, "gemaal": 2}
    ordered = sorted(
        categories,
        key=lambda entry: (-priority.get(entry[0], -1), not entry[1], entry[0]),
    )
    symbols = []
    for kind, is_goal in ordered:
        label = "Overig doel" if goal and kind == "punt" else kind.capitalize()
        value = kind
        if inlet and is_goal:
            label += " · ook afwateringsdoel"
            value += "|afwateringsdoel"
        symbols.append(
            QgsRendererCategory(
                value, _structure_marker(kind, inlet=inlet, goal=is_goal), label
            )
        )

    renderer = QgsCategorizedSymbolRenderer(expression, symbols)
    ordered_types = ", ".join(f"'{kind}'" for kind in priority)
    priority_expression = f"array_find(array({ordered_types}), {structure_type})"
    renderer.setOrderBy(
        QgsFeatureRequest.OrderBy(
            [QgsFeatureRequest.OrderByClause(priority_expression)]
        )
    )
    renderer.setOrderByEnabled(True)
    layer.setRenderer(renderer)


def base_inlet_ids(base: Path) -> set[str]:
    """Lees de gekoppelde inlaten uit de classificatie van de basisrun."""
    layer = _optional_layer(
        base / "inlaten-en-doorlaten.gpkg", "kunstwerkclassificaties", read_only=True
    )
    fields = {"nen3610id", "classificatie", "koppelstatus"}
    if layer is None or not fields.issubset(layer.fields().names()):
        return set()
    request = QgsFeatureRequest().setFlags(Qgis.FeatureRequestFlag.NoGeometry)
    request.setFilterExpression(
        "classificatie = 'Inlaat' AND koppelstatus = 'gekoppeld'"
    )
    request.setSubsetOfAttributes(["nen3610id"], layer.fields())
    return {
        str(row["nen3610id"]).strip().lower()
        for row in layer.getFeatures(request)
        if not QgsVariantUtils.isNull(row["nen3610id"])
        and str(row["nen3610id"]).strip()
    }


def style_base_structures(
    layer: QgsVectorLayer, inlet_ids: set[str], *, goal: bool = False
) -> None:
    """Markeer gekoppelde basisinlaten op hun oorspronkelijke locatie."""
    _style_structure_markers(layer, inlet=False, goal=goal)
    if not inlet_ids or "kunstwerktype" not in layer.fields().names():
        return
    if "nen3610id" in layer.fields().names():
        field = 'lower(trim("nen3610id"))'
        values = inlet_ids
    elif "bron_id" in layer.fields().names():
        # HyDAMO encodes bron_id as objectlaag:nen3610id without NL.WBHCODE.
        field = """regexp_replace(lower(trim("bron_id")), '^[^:]+:', '')"""
        values = {value.removeprefix("nl.wbhcode.") for value in inlet_ids}
    else:
        return
    keys = ", ".join(QgsExpression.quotedString(value) for value in sorted(values))
    condition = f"{field} IN ({keys})"
    request = QgsFeatureRequest().setFilterExpression(condition)
    request.setFlags(Qgis.FeatureRequestFlag.NoGeometry)
    request.setSubsetOfAttributes(["kunstwerktype"], layer.fields())
    kinds = {
        _structure_kind(row["kunstwerktype"]) for row in layer.getFeatures(request)
    }
    if not kinds:
        return
    renderer = layer.renderer()
    renderer.setClassAttribute(
        f"CASE WHEN {condition} THEN {_STRUCTURE_TYPE} || '|inlaat' ELSE {_STRUCTURE_TYPE} END"
    )
    for kind in sorted(kinds):
        renderer.addCategory(
            QgsRendererCategory(
                kind + "|inlaat", _inlet_marker(kind), f"{kind.capitalize()} als inlaat"
            )
        )
    order = renderer.orderBy().list()
    order.insert(
        0, QgsFeatureRequest.OrderByClause(f"CASE WHEN {condition} THEN 1 ELSE 0 END")
    )
    renderer.setOrderBy(QgsFeatureRequest.OrderBy(order))
    renderer.setOrderByEnabled(True)
    layer.triggerRepaint()


def style_applied_inlets(layer: QgsVectorLayer, goals: QgsVectorLayer) -> None:
    """Toon het inlaatsymbool ook wanneer het kunstwerk een afwateringsdoel is."""
    _style_structure_markers(layer, inlet=True, goals=goals)


def style_goals(layer: QgsVectorLayer, inlet_ids: set[str] | None = None) -> None:
    """Toon afwateringsdoelen met het kunstwerksymbool en hun eventuele inlaatrol."""
    style_base_structures(layer, inlet_ids or set(), goal=True)


def main() -> None:
    """Bewaar een klikbare kaart met de lagen uit het gekozen scenario."""
    app = QgsApplication([], False)
    app.initQgis()
    source = Path(os.environ["WATERLAGEN_QGIS_AREA"])
    destination = Path(os.environ["WATERLAGEN_QGIS_PROJECT"])
    project = QgsProject.instance()
    project.setTitle("Afwateringsgebieden")
    project.setFilePathStorage(Qgis.FilePathType.Relative)
    areas = _layer(source, "afvoergebied", "Afwateringsgebied bij gekozen doel")
    goals = _layer(source, "doelen", "Afwateringsdoelen")
    project.setCrs(goals.crs())
    extent = QgsRectangle(goals.extent())
    extent.grow(100)
    project.viewSettings().setDefaultViewExtent(
        QgsReferencedRectangle(extent, goals.crs())
    )

    if not areas.setSubsetString("1 = 0"):
        raise ValueError("Het afvoergebied kan niet worden gefilterd.")
    areas.renderer().setSymbol(
        QgsFillSymbol.createSimple(
            {
                "color": "74,147,192,76",
                "outline_color": "26,89,135,255",
                "outline_width": "0.55",
            }
        )
    )
    _add_backgrounds(project)
    project.addMapLayer(areas)
    with closing(
        sqlite3.connect(
            source.with_name("controle.gpkg").as_uri() + "?mode=ro", uri=True
        )
    ) as db:
        base = Path(db.execute("SELECT basisrun FROM scenario").fetchone()[0])
    inlet_ids = base_inlet_ids(base)
    _model_waterways(project, base, destination.parent, inlet_ids)
    _load_applied_inlets(project, source, goals)
    add_waterloop_aansluitingen(project, base)

    style_goals(goals, inlet_ids)
    name = 'coalesce("kunstwerkcode", "naam")'
    goals.setDisplayExpression(name)
    labels = QgsPalLayerSettings()
    labels.fieldName = name
    labels.isExpression = True
    labels.scaleVisibility = True
    labels.minimumScale = 75000
    goals.setLabeling(QgsVectorLayerSimpleLabeling(labels))
    goals.setLabelsEnabled(True)
    project.addMapLayer(goals)
    organize_analysis_layers(project, base, goals, areas)
    root = project.layerTreeRoot()
    group = root.findLayer(areas.id()).parent()
    order = root.customLayerOrder()
    details = []
    for table, title, symbol in (
        (
            "waterlopen",
            "Waterlopen bij gekozen doel",
            QgsLineSymbol.createSimple({"line_color": "#176678", "line_width": "0.9"}),
        ),
        (
            "bijdragen",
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
        layer = _optional_layer(source, table)
        if layer is not None and "doel_id" in layer.fields().names():
            layer.setName(title)
            layer.setReadOnly(True)
            if not layer.setSubsetString("1 = 0"):
                raise ValueError(f"{title} kunnen niet worden gefilterd.")
            layer.renderer().setSymbol(symbol)
            project.addMapLayer(layer, False)
            group.addLayer(layer)
            details.append(layer)
    index = order.index(areas)
    root.setCustomLayerOrder([*order[:index], *details, *order[index:]])
    set_show_area_action(goals, areas, details)

    project.setFileName(str(destination))
    if not project.write():
        raise OSError("QGIS kon het projectbestand niet schrijven.")
    project.clear()


if __name__ == "__main__":
    main()
