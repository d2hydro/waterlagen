"""Build the Waterlagen scenario overview in the local QGIS Python runtime."""

import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from osgeo import gdal
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsBookmark,
    QgsColorRampShader,
    QgsDataProvider,
    QgsEditorWidgetSetup,
    QgsExpression,
    QgsFeatureRequest,
    QgsFieldConstraints,
    QgsFillSymbol,
    QgsLayerTreeModel,
    QgsMapThemeCollection,
    QgsProject,
    QgsProperty,
    QgsSymbolLayer,
    QgsRasterLayer,
    QgsRasterShader,
    QgsRectangle,
    QgsRenderContext,
    QgsReferencedRectangle,
    QgsSingleBandPseudoColorRenderer,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)
from qgis.PyQt.QtGui import QColor

WRITER_DIR = Path(os.environ["WATERLAGEN_QGIS_WRITER_DIR"])
sys.path.insert(0, str(WRITER_DIR))

from point_rule_labels import RULE_LABELS  # noqa: E402

from _discharge_project_layers import (  # noqa: E402
    attention_layer,
    control_layers,
    disabled_codes,
    equal_assumption_layer,
    group_layers,
    load,
    records,
    supply_layers,
    write_layer,
)
from _discharge_project_selection import (  # noqa: E402
    bind_result,
    comparison_result,
    configure_selector,
    membership_layer,
    point_area_layers,
    scenario_results,
    selector_layer,
)
from _discharge_project_styles import (  # noqa: E402
    STRUCTURE_SIZE_FACTOR,
    format_discharge_fields,
    responsive_size,
    responsive_waterway,
    style_discharge,
    style_flow_direction,
)
from _qgis_project_writer import (  # noqa: E402
    _add_backgrounds,
    _connected_culverts,
    _connected_points,
    add_waterloop_aansluitingen,
    style_base_structures,
)


def add_layer(project, group, layer, role, *, checked=True, scenario=None):
    """Add a layer to the tree with its functional role and optional scenario ID."""
    layer.setCustomProperty("waterlagen/rol", role)
    if scenario is not None:
        layer.setCustomProperty("waterlagen/scenario", scenario)
    project.addMapLayer(layer, False)
    node = group.addLayer(layer)
    node.setItemVisibilityChecked(checked)
    node.setExpanded(False)
    return node


def _polygon(fill, stroke, width="0.24"):
    return QgsFillSymbol.createSimple(
        {"color": fill, "outline_color": stroke, "outline_width": width}
    )


def _identity(identifier):
    return str(identifier).strip().casefold().removeprefix("nl.wbhcode.")


def _source_id(identifier):
    return _identity(identifier.split(":", 1)[-1])


def _structure_layer(project, attached, base, waterways, goal_path, excluded):
    apply = load(goal_path, "toegepaste_inlaten")
    if apply is None:
        apply = load(
            base / "inlaten-en-doorlaten.gpkg",
            "kunstwerkclassificaties",
            read_only=True,
        )
    inlets = {}
    for row, geometry in records(apply):
        if row.get("classificatie") != "Inlaat" or row.get("kunstwerkcode") in excluded:
            continue
        if row.get("koppelstatus") != "gekoppeld":
            continue
        identifier = row.get("nen3610id") or row.get("punt_id")
        if identifier:
            inlets[_identity(identifier)] = row, geometry
    goals = {}
    for row, _ in records(load(goal_path, "doelen")):
        if row.get("nen3610id"):
            goals[_identity(row["nen3610id"])] = str(row["nen3610id"])
        elif row.get("doel_id") is not None:
            goals[_identity(row.get("bron_id") or row["doel_id"])] = "doel:" + str(
                row["doel_id"]
            )

    rows = []
    seen = set()
    for geometry, kind, code, identifier, dataset in (
        *_connected_points(base),
        *_connected_culverts(base, waterways),
    ):
        key = _source_id(identifier)
        if key in seen or code in excluded:
            continue
        seen.add(key)
        info = inlets.get(key, ({}, None))[0]
        if info:
            kind = info.get("kunstwerktype") or kind
        rows.append(
            (
                {
                    "kunstwerktype": kind,
                    "kunstwerkcode": code,
                    "bron_id": identifier,
                    "bron": dataset,
                    "nen3610id": key,
                    "doelsleutel": goals.get(key, key),
                    "waterloop": info.get("WATERLOOP"),
                    "functie": info.get("FUNCTIE"),
                    "classificatie": info.get("classificatie"),
                    "opmerkingen": info.get("OPMERKING"),
                },
                geometry,
            )
        )
    for key, (row, geometry) in inlets.items():
        if key in seen:
            continue
        rows.append(
            (
                {
                    "kunstwerktype": row.get("kunstwerktype"),
                    "kunstwerkcode": row.get("kunstwerkcode"),
                    "bron_id": row.get("nen3610id") or row.get("punt_id"),
                    "nen3610id": key,
                    "bron": row.get("bronbestand"),
                    "doelsleutel": goals.get(key, key),
                    "waterloop": row.get("WATERLOOP"),
                    "functie": row.get("FUNCTIE"),
                    "classificatie": row.get("classificatie"),
                    "opmerkingen": row.get("OPMERKING"),
                },
                geometry,
            )
        )
    if not rows:
        return None
    fields = (
        "kunstwerktype",
        "kunstwerkcode",
        "bron_id",
        "bron",
        "nen3610id",
        "doelsleutel",
        "waterloop",
        "functie",
        "classificatie",
        "opmerkingen",
    )
    layer = write_layer(
        project,
        attached,
        "kunstwerken",
        "Kunstwerken",
        waterways.crs(),
        rows,
        Qgis.WkbType.Point,
        fields,
    )
    style_base_structures(layer, set(inlets))
    for symbol in layer.renderer().symbols(QgsRenderContext()):
        size = symbol.dataDefinedSize().expressionString()
        symbol.setDataDefinedSize(
            responsive_size(f"({size}) * {STRUCTURE_SIZE_FACTOR}")
        )
    layer.setDisplayExpression('concat("kunstwerkcode" || \' · \', "kunstwerktype")')
    layer.setMapTipTemplate(
        '<b>[% "kunstwerkcode" %]</b> · [% "kunstwerktype" %]<br>[% "functie" %] [% "waterloop" %]<br>[% "opmerkingen" %]'
    )
    return layer


def _map_bookmark(project, name, layer):
    if layer is None or layer.extent().isEmpty():
        return
    bookmark = QgsBookmark()
    bookmark.setName(name)
    bookmark.setGroup("Verdeelgroepen")
    rectangle = QgsRectangle(layer.extent())
    rectangle.scale(1.40)
    bookmark.setExtent(QgsReferencedRectangle(rectangle, layer.crs()))
    project.bookmarkManager().addBookmark(bookmark)


def _scenario_tree(
    project,
    attached,
    root,
    scenario,
    index,
    excluded,
    bookmarks,
    selector,
    memberships,
    units,
    report,
    *,
    compact=False,
):
    area = Path(scenario["area"])
    display = scenario["name"]
    code = scenario["code"]
    prefix = f"scenario_{index}"
    group = root.addGroup(display)
    group.setCustomProperty("waterlagen/scenario", code)
    for key in (
        "id",
        "edition",
        "execution",
        "run_identity",
        "base_hash",
        "network_hash",
    ):
        value = scenario.get(key)
        if value is not None:
            group.setCustomProperty(f"waterlagen/scenario/{key}", value)
    group.setExpanded(index == 0)
    discharge = group.addGroup("Afvoerkaart" if compact else "Debiet en stroomrichting")
    discharge.setCustomProperty("waterlagen/rol", "afvoerkaart")
    if compact:
        discharge.setExpanded(False)
    flow = load(area, "debieten", "Totale afvoer (m³/s)")
    if flow is None:
        raise ValueError(f"Geen berekende afvoer in {area}.")
    flow.setReadOnly(True)
    style_discharge(flow)
    add_layer(project, discharge, flow, "debieten", scenario=code)
    crs = flow.crs()
    arrows = load(area, "debieten", "Stroomrichting")
    arrows.setReadOnly(True)
    style_flow_direction(arrows)
    add_layer(project, discharge, arrows, "stroomrichting", scenario=code)
    if not compact and scenario.get("effective_raster"):
        _add_effective_raster(project, discharge, scenario)

    if selector is not None:
        upstream = group.addGroup("Afwateringsgebieden")
        upstream.setCustomProperty("waterlagen/rol", "stuwgroep")
        selector_node = upstream.addLayer(selector)
        selector_node.setExpanded(True)
        for role, result in scenario_results(
            selector, memberships, units, flow, scenario
        ):
            add_layer(
                project,
                upstream,
                result,
                role,
                checked=role != "stuweenheden",
                scenario=code,
            )
            bind_result(result, selector)
        upstream.setItemVisibilityChecked(False)
        upstream.setExpanded(False)

    supply, source_issues = supply_layers(
        project, attached, prefix, scenario, crs, excluded, report, compact=compact
    )
    calculated_groups = group_layers(project, attached, prefix, scenario, crs)
    if supply or calculated_groups:
        supply_group = group.addGroup("Aanvoer en waterverdeling")
        supply_group.setCustomProperty("waterlagen/rol", "aanvoer")
        show_rules = compact and any(
            layer.name() == "Verdeelregels" for _, layer in supply
        )
        for role, layer in supply:
            node = add_layer(
                project,
                supply_group,
                layer,
                role,
                checked=role != "opgaven" or show_rules,
                scenario=code,
            )
            if show_rules and role == "opgaven":
                node.setExpanded(True)
        for index_group, (
            group_id,
            name,
            center,
            incoming,
            outgoing,
            scheme,
        ) in enumerate(calculated_groups):
            division = (
                group.insertGroup(1 + index_group, name)
                if compact
                else supply_group.insertGroup(index_group, name)
            )
            division.setCustomProperty("waterlagen/rol", f"groep/{group_id}")
            division.setExpanded(False)
            if center is not None:
                node = add_layer(
                    project,
                    division,
                    center,
                    f"groep/{group_id}/locatie",
                    scenario=code,
                )
                node.setExpanded(False)
            for key, layer in (("in", incoming), ("uit", outgoing), ("schema", scheme)):
                node = add_layer(
                    project,
                    division,
                    layer,
                    f"groep/{group_id}/{key}",
                    scenario=code,
                )
                node.setExpanded(key != "schema")
                headings = [
                    rule.ruleKey()
                    for rule in layer.renderer().rootRule().children()
                    if rule.children()
                ]
                node.setCustomProperty("expandedLegendNodes", headings)
            if group_id not in bookmarks:
                extent_layer = scheme if scheme.featureCount() else incoming
                _map_bookmark(
                    project,
                    name,
                    extent_layer if extent_layer.featureCount() else outgoing,
                )
                bookmarks.add(group_id)
    if compact:
        attention = attention_layer(project, attached, prefix, scenario, crs)
        if attention is not None:
            add_layer(
                project,
                group,
                attention,
                "aandachtspunten",
                checked=False,
                scenario=code,
            )
        if scenario.get("effective_raster"):
            # Teken het raster achter de lijnen en de verdeelregels.
            _add_effective_raster(project, group, scenario)
        return group, flow

    controls, notices = control_layers(
        project, attached, prefix, scenario, crs, source_issues
    )
    equal = equal_assumption_layer(project, attached, prefix, scenario, crs, notices)
    if controls or equal is not None:
        control_group = group.addGroup("Controles en onzekerheden")
        control_group.setCustomProperty("waterlagen/rol", "controle")
        control_group.setExpanded(False)
        control_group.setItemVisibilityChecked(False)
        for role, layer in controls:
            layer.setReadOnly(True)
            node = add_layer(
                project, control_group, layer, role, checked=False, scenario=code
            )
            node.setExpanded(role in {"controle-bron", "controle-afvoer"})
        if equal is not None:
            assumptions = control_group.addGroup("Aangenomen waterverdeling")
            assumptions.setExpanded(False)
            add_layer(
                project,
                assumptions,
                equal,
                "gelijke-verdeling-punten",
                checked=False,
                scenario=code,
            )
    return group, flow


def _configure_input_table(layer, aliases):
    fields = layer.fields()
    positions = {name: index for index, name in enumerate(aliases)}
    for index, field in enumerate(fields):
        name = field.name()
        if name not in positions:
            layer.setEditorWidgetSetup(index, QgsEditorWidgetSetup("Hidden", {}))
            continue
        label = aliases.get(name, name)
        layer.setFieldAlias(index, label)
    config = layer.attributeTableConfig()
    config.update(fields)
    columns = sorted(
        config.columns(), key=lambda column: positions.get(column.name, len(positions))
    )
    for column in columns:
        column.hidden = column.name not in positions
    config.setColumns(columns)
    layer.setAttributeTableConfig(config)
    metadata = layer.metadata()
    metadata.setAbstract(
        "Bewerkbare invoer voor een volgende berekening. De bestaande kaartresultaten blijven behouden."
    )
    layer.setMetadata(metadata)


def _field_value_map(layer, field, options):
    index = layer.fields().indexFromName(field)
    if index >= 0:
        config = {"map": [{label: value} for label, value in options]}
        layer.setEditorWidgetSetup(index, QgsEditorWidgetSetup("ValueMap", config))


def _validate_field(layer, field, expression, text):
    index = layer.fields().indexFromName(field)
    if index >= 0:
        layer.setConstraintExpression(index, expression, text)
        layer.setFieldConstraint(index, QgsFieldConstraints.ConstraintExpression)


def configure_point_rules(layer, names):
    """Configureer de regelkeuze en controleer de waarden per scenario."""
    options = [(label, label) for label in RULE_LABELS]
    _field_value_map(layer, "regel", options)
    for name, _ in names:
        key = QgsExpression.quotedColumnRef(name)
        field = f"{name}_regel"
        rule = '"regel"'
        if field in layer.fields().names():
            _field_value_map(layer, field, options)
            rule = f"""coalesce(nullif({QgsExpression.quotedColumnRef(field)}, ''), "regel")"""
        _validate_field(
            layer,
            name,
            f"""{key} IS NULL OR ({key}>=0 AND ({rule} <> '%' OR {key}<=100)
            AND {rule} <> 'open' AND ({rule} <> 'dicht' OR {key}=0))""",
            "Laat open leeg. Vul bij dicht nul in en bij een percentage hoogstens 100.",
        )


def _configure_group_rules(layer, scenarios, *, labelled=False):
    direction = """lower(trim(coalesce("richting", '')))"""
    rule = """lower(trim(coalesce("regel", '')))"""
    discharge_units = (
        "('m³/s gevraagd', 'm³/s max', 'm³/s', 'm3/s', 'max m³/s', 'max m3/s')"
    )
    has_discharge = f"{rule} IN {discharge_units}"
    _field_value_map(layer, "scenario", scenarios)
    _field_value_map(layer, "richting", [("In", "In"), ("Uit", "Uit")])
    _field_value_map(
        layer,
        "regel",
        [
            ("Percentage (%)", "%"),
            ("m³/s gevraagd", "m³/s gevraagd" if labelled else "m³/s"),
            ("m³/s max", "m³/s max" if labelled else "max m³/s"),
            ("Restant", "restant"),
            ("Dicht", "dicht"),
        ],
    )
    _validate_field(
        layer,
        "regel",
        f"({rule} IN ('', '%', 'dicht') OR {has_discharge} OR "
        f"({direction} = 'uit' AND {rule} = 'restant'))",
        "Kies een percentage, debiet, maximum of Dicht. Restant kan alleen bij Uit.",
    )
    _validate_field(
        layer,
        "waarde",
        f"""CASE WHEN {rule} = '%' OR {has_discharge}
        THEN coalesce("waarde" >= 0 AND ({rule} <> '%' OR "waarde" <= 100), false)
        ELSE "waarde" IS NULL END""",
        "Vul een getal vanaf nul in bij een percentage, debiet of maximum. Een percentage is maximaal 100.",
    )
    _validate_field(
        layer,
        "prioriteit",
        f""""prioriteit" IS NULL OR coalesce(
        ({direction} = 'uit' AND {has_discharge} AND "waarde" > 0
        AND "prioriteit" >= 0 AND "prioriteit" = floor("prioriteit")), false)""",
        "Vul alleen bij een positief debiet of maximum voor Uit een geheel getal vanaf 0 in.",
    )


def _input_raster(path, title):
    # QGIS bepaalt het kaartcontrast met GDAL-statistieken. Gebruik daarvoor
    # de effectieve rastermetadata zonder de PAM-invoer van het scenario te wijzigen.
    with TemporaryDirectory() as work:
        style = str(Path(work) / "weergave.vrt")
        with gdal.ExceptionMgr():
            gdal.Translate(style, path, format="VRT")
        with gdal.config_option("GDAL_PAM_ENABLED", "NO"):
            layer = QgsRasterLayer(style, title, "gdal")
        layer.setDataSource(path, title, "gdal", QgsDataProvider.ProviderOptions())
    return layer


def _add_effective_raster(project, discharge, scenario):
    percentage = scenario["raster_percentage"]
    caption = format(percentage, "g").replace(".", ",")
    title = f"Specifieke afvoer (mm/dag) \u00b7 {caption}%"
    layer = _input_raster(scenario["effective_raster"], title)
    if not layer.isValid():
        raise ValueError(f"Kan het raster voor {scenario['name']} niet openen.")
    stops = [
        (0, "#f3f8fa", "0"),
        (0.25, "#d0e7f2", "0,25"),
        (1, "#94c8e2", "1"),
        (2, "#62a9cf", "2"),
        (5, "#2d81b1", "5"),
        (10, "#155888", "10"),
        (20, "#102f54", "20 en hoger"),
    ]
    ramp = QgsColorRampShader(0, 20)
    ramp.setColorRampType(QgsColorRampShader.Interpolated)
    ramp.setColorRampItemList(
        [
            QgsColorRampShader.ColorRampItem(value, QColor(color), label)
            for value, color, label in stops
        ]
    )
    ramp.setClip(False)
    shader = QgsRasterShader(0, 20)
    shader.setRasterShaderFunction(ramp)
    renderer = QgsSingleBandPseudoColorRenderer(layer.dataProvider(), 1, shader)
    renderer.setClassificationMin(0)
    renderer.setClassificationMax(20)
    renderer.setOpacity(0.83)
    layer.setRenderer(renderer)
    layer.setCustomProperty("waterlagen/rasterpercentage", percentage)
    add_layer(
        project,
        discharge,
        layer,
        "specifieke-afvoer-scenario",
        checked=False,
        scenario=scenario["name"],
    )


def _add_input(
    project,
    distribution,
    scenarios,
    class_source,
    known_functions,
    first_number,
    *,
    group_title=None,
    include_optional_rasters=True,
    read_only=False,
):
    if distribution is None:
        return 0
    root = project.layerTreeRoot()
    group = root.addGroup(group_title or f"{first_number:02d} Invoer waterverdeling")
    group.setExpanded(False)
    names = [
        (row["scenario"], row["scenario"])
        for row, _ in records(load(distribution, "scenario"))
        if row.get("scenario")
    ]
    basic_units = [("Percentage (%)", "%"), ("Debiet (m³/s)", "m3/s")]
    functions = [(value.capitalize(), value) for value in known_functions]
    labelled = False
    for table, title, aliases in (
        (
            "scenario",
            "Scenario’s",
            {"scenario": "Scenario", "afvoerfactor_pct": "Afvoerfactor (%)"},
        ),
        (
            "inlaten_doorlaten",
            "Inlaten, doorlaten en uitlaten",
            {
                "code": "Kunstwerkcode",
                "kunstwerktype": "Type kunstwerk",
                "waterloop": "Waterloop",
                "regel": "Regel",
                "functie": "Functie",
                "classificatie": "Classificatie",
                "eenheid": "Eenheid",
            },
        ),
        (
            "verdeelgroepen",
            "Verdeelgroepen",
            {
                "groep": "Verdeelgroep",
                "scenario": "Scenario",
                "aansluiting": "Aansluiting",
                "richting": "Richting",
                "regel": "Regel",
                "waarde": "Waarde",
                "prioriteit": "Prioriteit (laagste eerst)",
            },
        ),
    ):
        layer = load(distribution, table, title, read_only=read_only)
        if layer is None:
            continue
        if table == "inlaten_doorlaten":
            labelled = "regel" in layer.fields().names()
            if labelled:
                configure_point_rules(layer, names)
            aliases.update({name: name for name, _ in names})
            aliases["opmerkingen"] = "Opmerkingen"
            for name, _ in names:
                aliases[f"{name}_eenheid"] = f"{name} · eenheid"
                aliases[f"{name}_functie"] = f"{name} · functie"
                aliases[f"{name}_status"] = f"{name} · stand"
                if labelled:
                    aliases[f"{name}_regel"] = f"{name} · regel"
                    continue
                key = QgsExpression.quotedColumnRef(name)
                unit = QgsExpression.quotedColumnRef(f"{name}_eenheid")
                if f"{name}_eenheid" not in layer.fields().names():
                    unit = '"eenheid"'
                _validate_field(
                    layer,
                    name,
                    f"{key} IS NULL OR ({key} >= 0 AND (coalesce({unit}, \"eenheid\", '') <> '%' OR {key} <= 100))",
                    "Gebruik een positief getal, nul of leeg. Percentages lopen van 0 tot 100.",
                )
                _field_value_map(layer, f"{name}_eenheid", basic_units)
                _field_value_map(layer, f"{name}_functie", functions)
            _field_value_map(layer, "functie", functions)
        _configure_input_table(layer, aliases)
        if table == "scenario":
            _validate_field(
                layer,
                "afvoerfactor_pct",
                '"afvoerfactor_pct" IS NULL OR "afvoerfactor_pct" >= 0',
                "Vul een positieve rasterfactor of nul in.",
            )
            _validate_field(
                layer,
                "mm_per_dag",
                '"mm_per_dag" IS NULL OR "mm_per_dag" >= 0',
                "Vul een positieve specifieke afvoer of nul in.",
            )
        if table == "verdeelgroepen":
            _configure_group_rules(layer, names, labelled=labelled)
        _field_value_map(layer, "eenheid", basic_units)
        add_layer(project, group, layer, f"invoer-{table}", checked=False)

    group_count = int(bool(group.children()))
    if not group_count:
        root.removeChildNode(group)
    sources = root.addGroup(f"{first_number + group_count:02d} Brongegevens")
    sources.setExpanded(False)
    raster_inputs = {}
    for entry in scenarios:
        if entry.get("raster") and not entry.get("effective_raster"):
            path = entry["raster"]
            identity = entry.get("raster_identity") or path
            raster_inputs.setdefault(identity, []).append((entry["name"], path))
    optional = not any(entry.get("raster") for entry in scenarios)
    if optional and include_optional_rasters:
        for record, _ in records(load(distribution, "scenario")):
            if path := record.get("rasterpad"):
                filename = (distribution.parent / path).resolve().as_posix()
                name = record.get("scenario") or record.get("code") or Path(path).name
                raster_inputs.setdefault(filename, []).append((name, filename))
    for entries in raster_inputs.values():
        path = entries[0][1]
        title = "Afvoerraster (mm/dag)"
        if len(raster_inputs) > 1:
            title += " · " + ", ".join(code for code, _ in entries)
        try:
            raster = _input_raster(path, title)
            if not raster.isValid():
                raise ValueError("Ongeldige QGIS-rasterlaag.")
        except (RuntimeError, ValueError) as error:
            if not optional:
                raise RuntimeError(
                    f"Kan het opgeslagen afvoerraster niet openen: {path}."
                ) from error
            message = f"Optioneel afvoerraster uit het beheerbestand overgeslagen: {Path(path).name}. Controleer het rasterpad en het bestand."
            print("Waarschuwing: " + message, file=sys.stderr)
            sources.insertGroup(0, message)
            sources.setExpanded(True)
            continue
        add_layer(project, sources, raster, "invoerbron", checked=False)
    if class_source is not None:
        class_source.setReadOnly(True)
        add_layer(project, sources, class_source, "invoerbron", checked=False)
    if not sources.children():
        root.removeChildNode(sources)
        return group_count
    return group_count + 1


def _secondary_waterways(base, params):
    authorities = [
        c.strip()
        for c in str(params.get("waterbeheercode") or "").split(",")
        if c.strip()
    ]
    layers = []
    for table, stroke in (
        ("hydroobject_secundair", "solid"),
        ("hydroobject_secundair_niet_verbonden", "dot"),
    ):
        source = load(base / "watersysteem.gpkg", table, read_only=True)
        if source is None:
            continue
        geometry = QgsExpression.quotedColumnRef(
            source.dataProvider().geometryColumnName()
        )
        filters = [f"{geometry} IS NOT NULL AND NOT ST_IsEmpty({geometry})"]
        if authorities:
            if "waterbeheercode" not in source.fields().names():
                continue
            codes = ", ".join(QgsExpression.quotedString(c) for c in authorities)
            filters.append(f'"waterbeheercode" IN ({codes})')
        if not source.setSubsetString(" AND ".join(filters)):
            raise ValueError(
                f"Kan de secundaire waterlopen uit {table} niet selecteren."
            )
        source.setReadOnly(True)
        source.setRenderer(
            QgsSingleSymbolRenderer(
                responsive_waterway("#257b89", 0.62, 0.31, stroke=stroke)
            )
        )
        source.setDisplayExpression("""coalesce("naam", "code", "bron_id")""")
        layers.append(source)
    return layers


def _group_waterways(project, system, primary, secondary, *, checked=False):
    group = system.addGroup("Waterlopen")
    request = QgsFeatureRequest()
    request.setFlags(Qgis.FeatureRequestFlag.NoGeometry).setNoAttributes().setLimit(1)
    for layer in (primary, *secondary):
        if layer is None or next(layer.getFeatures(request), None) is None:
            continue
        is_primary = layer is primary
        role = "waterlopen" if is_primary else "secundaire-waterlopen"
        add_layer(project, group, layer, role, checked=is_primary)
    if group.children():
        group.setItemVisibilityChecked(checked)
        if checked:
            group.setExpanded(False)
    else:
        system.removeChildNode(group)


def _add_signals(project, base, drainage):
    """Show the basis run's culvert signals independently of the scenario."""
    path = base / "signaalkaart.gpkg"
    lines = load(path, "duikers_afwateringsgrens", "BGT-duikerlijnen", read_only=True)
    polygons = load(
        path, "duikervlakken_afwateringsgrens", "BGT-duikervlakken", read_only=True
    )
    if lines is None and polygons is None:
        return False

    group = drainage.addGroup("Signaalkaart")
    group.setExpanded(True)
    group.setItemVisibilityChecked(False)
    if lines is not None:
        lines.setRenderer(
            QgsSingleSymbolRenderer(responsive_waterway("#b42318", 1.15, 0.55))
        )
        add_layer(project, group, lines, "signaalkaart-duikerlijnen")
    if polygons is not None:
        polygons.setRenderer(
            QgsSingleSymbolRenderer(_polygon("255,214,209,120", "180,35,24", "0.5"))
        )
        add_layer(project, group, polygons, "signaalkaart-duikervlakken")
    return True


def _base(project, attached, base, closed, excluded, number):
    root = project.layerTreeRoot()
    system = root.addGroup(f"{number:02d} Watersysteem")
    system.setExpanded(False)
    ways = load(
        base / "afwateringseenheden.gpkg", "hydroobject_segment", read_only=True
    )
    if ways is None:
        ways = load(base / "watersysteem.gpkg", "hydroobject_segment", read_only=True)
    structures = None
    if ways is not None:
        ways.setReadOnly(True)
        ways.setLabelsEnabled(False)
        ways.setRenderer(
            QgsSingleSymbolRenderer(responsive_waterway("#176678", 1.15, 0.53))
        )
        structures = _structure_layer(project, attached, base, ways, closed, excluded)
        if structures is not None:
            add_layer(project, system, structures, "kunstwerken", checked=False)
    run_file = base / "run.json"
    run = (
        json.loads(run_file.read_text(encoding="utf-8-sig"))
        if run_file.exists()
        else {}
    )
    secondary = _secondary_waterways(base, run.get("parameters", {}))
    if ways is not None or secondary:
        _group_waterways(project, system, ways, secondary)
    if not system.children():
        root.removeChildNode(system)
    return structures


def _add_drainage_units(project, units):
    if units is None:
        return
    group = project.layerTreeRoot().addGroup("01 Afwatering")
    group.setExpanded(False)
    units.setReadOnly(True)
    # The layer tree preview uses the base stroke without a map scale.
    symbol = _polygon("135,165,148,3", "70,94,86", "0.30")
    edge = symbol.symbolLayer(0)
    # Keep regional boundaries quiet. Increase contrast mostly at detail scales.
    zoom = "log10(250000 / clamp(5000, @map_scale, 250000)), 0, log10(50)"
    for prop, expression in (
        (QgsSymbolLayer.PropertyStrokeWidth, f"scale_exp({zoom}, 0.09, 0.23, 1.8)"),
        (
            QgsSymbolLayer.PropertyStrokeColor,
            f"color_rgba(70, 94, 86, scale_exp({zoom}, 24, 155, 1.8))",
        ),
        (
            QgsSymbolLayer.PropertyFillColor,
            f"color_rgba(135, 165, 148, scale_exp({zoom}, 3, 32, 1.8))",
        ),
    ):
        edge.setDataDefinedProperty(prop, QgsProperty.fromExpression(expression))
    units.setRenderer(QgsSingleSymbolRenderer(symbol))
    add_layer(project, group, units, "afwateringseenheden")
    return group


def _comparison(project, selector, closed, opened, number):
    if selector is None or (closed is None and opened is None):
        return False
    root = project.layerTreeRoot()
    group = root.addGroup(f"{number:02d} Afwateringsgebieden met inlaten open of dicht")
    group.setExpanded(False)
    group.addLayer(selector).setExpanded(True)
    for state, path in (("dicht", closed), ("open", opened)):
        result = comparison_result(path, selector, state)
        if result is not None:
            add_layer(project, group, result, f"vergelijking-{state}")
            bind_result(result, selector)
    if len(group.children()) == 1:
        root.removeChildNode(group)
        return False
    group.setItemVisibilityChecked(False)
    return True


def _point_areas(project, point_areas):
    if not point_areas:
        return
    root = project.layerTreeRoot()
    group = root.addGroup("Afwateringsgebieden bij eigen punten")
    for state, path in point_areas.items():
        branch = group.addGroup(f"Inlaten {state}")
        selector, layers = point_area_layers(Path(path))
        add_layer(project, branch, selector, "afstroomdoelen")
        for role, layer in layers:
            add_layer(project, branch, layer, role)
            bind_result(layer, selector)
    group.setItemVisibilityChecked(False)
    group.setExpanded(False)


def _classification_source(base: Path, closed: Path | None) -> QgsVectorLayer | None:
    table = load(
        base / "inlaten-en-doorlaten.gpkg",
        "kunstwerkclassificaties",
        "Inlaatclassificaties uit de basisrun",
        read_only=True,
    )
    provenances = {
        (Path(row["bronbestand"]), row.get("bronlaag") or "Wateraanvoersysteem")
        for row, _ in records(table)
        if row.get("bronbestand")
    }
    if len(provenances) == 1:
        path, layer = next(iter(provenances))
        for candidate in (closed.parent / path.name if closed else None, path):
            if candidate is not None and candidate.suffix.lower() == ".gpkg":
                original = load(
                    candidate,
                    layer,
                    "Oorspronkelijk bestand inlaten en doorlaten",
                    read_only=True,
                )
                if original is not None:
                    return original
    return table


def _draw_points_in_front(root):
    # QGIS paints this foreground pass after waterways, without custom tree order.
    # This preserves visibility through every occurrence of the shared selector.
    for node in root.findLayers():
        layer = node.layer()
        if not isinstance(layer, QgsVectorLayer):
            continue
        role = layer.customProperty("waterlagen/rol", "")
        if layer.geometryType() == Qgis.GeometryType.Point and (
            role
            in {
                "kunstwerken",
                "stuwselectie",
                "afstroomdoelen",
                "externe-aanvoer",
                "kunstwerkdebieten",
                "opgaven",
            }
            or role.startswith(("opgaven-", "groep/"))
        ):
            layer.setCustomProperty("rendering/renderAboveLabels", True)


def _activate_scenario(group, areas):
    """Bewaar alleen afwateringsgebieden van hetzelfde scenario in het kaartthema."""
    group.setItemVisibilityChecked(True)
    code = group.customProperty("waterlagen/scenario")
    for area_code, branch in areas:
        branch.setItemVisibilityChecked(area_code == code)


def _finish_project(
    project, scenario_group, scenarios, flow, *, areas=(), initial=None
):
    # The mutually exclusive tree keeps one scenario active and leaves the canvas extent alone.
    scenario_group.setIsMutuallyExclusive(True, 0)
    root = project.layerTreeRoot()
    _draw_points_in_front(root)
    result_layers = {
        node.layerId(): node.layer() for node in scenario_group.findLayers()
    }
    for layer in result_layers.values():
        if isinstance(layer, QgsVectorLayer):
            format_discharge_fields(layer)
    model = QgsLayerTreeModel(root)
    for group in scenarios:
        _activate_scenario(group, areas)
        theme = QgsMapThemeCollection.createThemeFromCurrentState(root, model)
        project.mapThemeCollection().insert(group.name(), theme)
    active = initial or scenarios[0]
    _activate_scenario(active, areas)
    if initial is not None:
        for group in scenarios:
            group.setExpanded(group == active)
    extent = QgsRectangle(flow.extent())
    extent.scale(1.05)
    project.viewSettings().setDefaultViewExtent(
        QgsReferencedRectangle(extent, flow.crs())
    )
    project.setBackgroundColor(QColor("white"))


def main():
    app = QgsApplication([], False)
    app.initQgis()
    data = json.loads(
        Path(os.environ["WATERLAGEN_QGIS_OVERVIEW"]).read_text(encoding="utf-8")
    )
    project = QgsProject.instance()
    project.setFileName(os.environ["WATERLAGEN_QGIS_PROJECT"])
    project.setTitle(data["title"])
    project.setFilePathStorage(Qgis.FilePathType.Relative)
    layer_source = Path(os.environ["WATERLAGEN_QGIS_LAYERS"])
    base = Path(data["base"]) if data.get("base") else None
    closed = Path(data["closed"]) if data.get("closed") else None
    opened = Path(data["opened"]) if data.get("opened") else None
    distribution = Path(data["distribution"]) if data.get("distribution") else None
    report_path = distribution.with_suffix(".migratie.json") if distribution else None
    report = (
        json.loads(report_path.read_text(encoding="utf-8-sig"))
        if report_path and report_path.is_file()
        else {}
    )
    scenarios = data["scenarios"]
    excluded = disabled_codes(scenarios)
    root = project.layerTreeRoot()
    references = (
        load(
            base / "afwateringseenheden.gpkg",
            "afvoergebiedaanvoergebied",
            "Afwateringseenheden",
            read_only=True,
        )
        if base is not None
        else None
    )
    drainage = _add_drainage_units(project, references)
    if drainage is not None:
        drainage.setName("02 Afwatering")
    scenario_number = 2 if references is not None else 1
    scenarios_root = root.insertGroup(0, "01 Afvoerkaarten")
    scenarios_root.setCustomProperty("waterlagen/rol", "scenarioselectie")
    structures = None
    classification = None
    if base is not None:
        structures = _base(
            project, layer_source, base, closed, excluded, scenario_number + 1
        )
        classification = _classification_source(base, closed)
    native = data["native_selection"]
    selector = selector_layer(project, layer_source, structures, native, scenarios)
    memberships = (
        membership_layer(
            project, layer_source, native["scenarios"], selector, references
        )
        if selector is not None
        else None
    )
    scenario_nodes = []
    bookmarks = set()
    first_flow = None
    for index, scenario in enumerate(scenarios):
        node, flow = _scenario_tree(
            project,
            layer_source,
            scenarios_root,
            scenario,
            index,
            excluded,
            bookmarks,
            selector,
            memberships,
            references,
            report,
        )
        scenario_nodes.append(node)
        if first_flow is None:
            first_flow = flow
    if base is not None:
        if drainage is None:
            drainage = root.insertGroup(1, "02 Afwatering")
        _add_signals(project, base, drainage)
    comparison_number = scenario_number + 2
    has_comparison = _comparison(project, selector, closed, opened, comparison_number)
    first_input_number = max(4, comparison_number + has_comparison)
    _point_areas(project, data.get("point_areas", {}))
    if selector is not None:
        configure_selector(selector, scenario_nodes)
    project.setCrs(first_flow.crs())
    if base is not None:
        add_waterloop_aansluitingen(project, base)
    input_groups = _add_input(
        project,
        distribution,
        scenarios,
        classification,
        data["functions"],
        first_input_number,
    )
    _add_backgrounds(project, opacity=0.45)
    background = root.findGroup("Achtergrondkaarten")
    background.setName(f"{first_input_number + input_groups:02d} Achtergrondkaarten")
    background.setExpanded(False)
    if background.children():
        background.children()[0].setItemVisibilityChecked(True)
    _finish_project(project, scenarios_root, scenario_nodes, first_flow)
    if not project.write():
        raise RuntimeError("Kan het afvoerkaartproject niet schrijven.")
    del references
    project.clear()
    app.exitQgis()


if __name__ == "__main__":
    main()
