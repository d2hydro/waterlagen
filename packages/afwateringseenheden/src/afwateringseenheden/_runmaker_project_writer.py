"""Schrijf de geselecteerde Runmaker-lagen in de lokale QGIS-installatie."""

import json
import os
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsExpression,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsProject,
    QgsRectangle,
    QgsReferencedRectangle,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtGui import QPainter

sys.path.insert(0, os.environ["WATERLAGEN_QGIS_WRITER_DIR"])

from _discharge_project_layers import disabled_codes, load, records  # noqa: E402
from _discharge_project_selection import bind_result, point_area_layers  # noqa: E402
from _discharge_project_writer import (  # noqa: E402
    _add_drainage_units,
    _add_input,
    _add_signals,
    _finish_project,
    _group_waterways,
    _scenario_tree,
    _secondary_waterways,
)
from _qgis_project_writer import (  # noqa: E402
    _add_backgrounds,
    add_waterloop_aansluitingen,
    base_inlet_ids,
    style_base_structures,
    style_model_waterways,
)
from _subareas_project import (  # noqa: E402
    _style_points,
    add_subareas,
    link_full_areas,
    selected_name,
)


def _add(project, group, layer, *, checked=True):
    layer.setReadOnly(True)
    project.addMapLayer(layer, False)
    node = group.addLayer(layer)
    node.setItemVisibilityChecked(checked)
    node.setExpanded(False)


def _fish_routes(project, group, model):
    """Toon de routes uit het model één keer, los van de scenariobeslissingen."""
    layer = load(model, "vispassages", "Vispassages")
    if layer is None:
        return
    # Ook in een oud model is een nevenfunctie op zichzelf geen bewezen route.
    if not layer.setSubsetString("""lower(trim("bron")) = 'bgt'"""):
        raise ValueError("Kan de BGT-vispassages niet selecteren.")
    if layer.featureCount() == 0:
        return
    _style_fish_routes(layer)
    _add(project, group, layer)


def _style_fish_routes(layer):
    # De afvoerkaart ligt boven Watersysteem en volgt dezelfde lijn.
    layer.setCustomProperty("rendering/renderAboveLabels", True)
    line = QgsLineSymbol.createSimple(
        {
            "line_color": "#8526ab",
            "line_width": "1.15",
            "line_style": "dot",
            "capstyle": "round",
        }
    )
    layer.setRenderer(QgsSingleSymbolRenderer(line))
    layer.setDisplayExpression('"reden"')


def _optional_group(project, parent, path, title, *, exclude=()):
    if not path.is_file():
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            "SELECT table_name FROM gpkg_contents "
            "WHERE data_type IN ('features', 'attributes') ORDER BY table_name"
        ).fetchall()
    tables = [table for (table,) in rows if table not in exclude]
    if tables:
        group = parent.addGroup(title)
        group.setExpanded(False)
        for table in tables:
            layer = load(path, table, read_only=True)
            if path.name == "controle.gpkg" and table == "vispassages":
                layer.setName("Vispassages ter controle")
                marker = QgsMarkerSymbol.createSimple(
                    {
                        "name": "diamond",
                        "color": "#df7600",
                        "outline_color": "white",
                        "size": "3.1",
                    }
                )
                layer.setRenderer(QgsSingleSymbolRenderer(marker))
                layer.setDisplayExpression('"reden"')
            _add(project, group, layer, checked=False)


def _base_layers(project, parent, folder, model, number):
    group = parent.addGroup(f"{number:02d} Watersysteem")
    connections = load(
        model, "hydroobject_verbinding", "Netwerkverbindingen", read_only=True
    )
    structures = load(
        model, "hydroobject_verbinding", "Gekoppelde kunstwerken", read_only=True
    )
    if not structures.setSubsetString(
        '"kunstwerk_bron_id" IS NOT NULL AND "objecttype" IS NOT NULL'
    ):
        raise ValueError(f"Kan gekoppelde kunstwerken niet selecteren in {model.name}.")
    structures.setDisplayExpression('coalesce("kunstwerk_code", "kunstwerk_bron_id")')
    style_base_structures(structures, base_inlet_ids(folder))
    _add(project, group, structures)
    _fish_routes(project, group, model)
    lines = load(model, "hydroobject_segment", read_only=True)
    style_model_waterways(lines)
    run_record = folder / "run.json"
    parameters = (
        json.loads(run_record.read_text(encoding="utf-8-sig")).get("parameters", {})
        if run_record.is_file()
        else {}
    )
    _group_waterways(
        project, group, lines, _secondary_waterways(folder, parameters), checked=True
    )
    _add(project, group, connections, checked=False)
    for table in ("modeldekking", "metadata"):
        if (layer := load(model, table, read_only=True)) is not None:
            _add(project, group, layer, checked=False)
    for filename, title, exclude in (
        (
            "watersysteem.gpkg",
            "Overige bronwaterlopen",
            (
                "hydroobject_segment",
                "hydroobject_verbinding",
                "hydroobject_secundair",
                "hydroobject_secundair_niet_verbonden",
            ),
        ),
        ("brandlagen.gpkg", "Brandlagen", ()),
        (
            "controle.gpkg",
            "Overige controles",
            ("primaire_aansluitingen", "waterloop_aansluitingen"),
        ),
    ):
        _optional_group(
            project,
            group,
            folder / filename,
            title,
            exclude=exclude,
        )
    group.setExpanded(False)


def _area_source(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        fields = {item[1] for item in db.execute("PRAGMA table_info(scenario)")}
        if "scenario" not in fields:
            return None, False
        goal_source = "doelbron" if "doelbron" in fields else "NULL"
        row = db.execute(
            f"SELECT scenario, {goal_source} FROM scenario LIMIT 1"
        ).fetchone()
        return (row[0], row[1] not in {"alle-stuwen", None}) if row else (None, False)


def _goal_signature(layer):
    keys = ("fid", "doel_id", "aanvoersegmenten", "bron_id", "kunstwerkcode")
    return {
        (tuple(row.get(key) for key in keys), bytes(geometry.asWkb()))
        for row, geometry in records(layer)
    }


def _area_sets(project, parent, paths, subareas, labels, attached, waterway_layers):
    branches = []
    if not paths:
        return branches
    group = parent.addGroup("Afwateringsgebieden")
    sources = [_area_source(path) for path in paths]
    titles = [
        labels.get(code, code or path.stem)
        for path, (code, _) in zip(paths, sources, strict=True)
    ]
    counts = Counter(titles)
    results = []
    for path, (code, own_points), title in zip(paths, sources, titles, strict=True):
        branch = group.addGroup(
            title if counts[title] == 1 else f"{title} · {path.stem}"
        )
        branches.append((code, branch))
        table = waterway_layers.get(str(path))
        compact = load(attached, table) if table else None
        selector, layers = point_area_layers(path, compact)
        project.addMapLayer(selector, False)
        results.append((path, branch, own_points, selector, layers, compact))

    shared = None
    if subareas is None:
        first = results[0][3]
        signatures = [_goal_signature(result[3]) for result in results]
        if all(signature == signatures[0] for signature in signatures):
            shared = first
            _style_points(shared, own_points=results[0][2])
            parent.insertLayer(0, shared).setExpanded(True)

    for path, branch, own_points, selector, layers, compact in results:
        if subareas is None and shared is None:
            _style_points(selector, own_points=own_points)
            branch.addLayer(selector).setExpanded(True)
        captions = {
            "afstroom-afvoergebied": f"Afwateringsgebied van {selected_name(own_points)}",
            "afstroom-waterlopen": f"Waterlopen van {selected_name(own_points)}",
        }
        for role, layer in layers:
            if role in captions:
                layer.setName(captions[role])
            rule = layer.renderer().rootRule().children()[0]
            rule.setLabel("")
            _add(project, branch, layer)
            if subareas:
                link_full_areas(layer, selector, subareas, compact=layer is compact)
            else:
                selection = shared if shared is not None else selector
                if selection is not selector:
                    expression = rule.filterExpression()
                    old_id = QgsExpression.quotedString(selector.id())
                    new_id = QgsExpression.quotedString(selection.id())
                    rule.setFilterExpression(expression.replace(old_id, new_id))
                bind_result(layer, selection)
        if shared is not None and selector is not shared:
            project.removeMapLayer(selector)
        _optional_group(
            project,
            branch,
            path,
            "Controle",
            exclude=(
                "doelen",
                "afvoergebied",
                "waterlopen",
                "bijdragen",
                "vispassages",
            ),
        )
        branch.setExpanded(False)
    group.setIsMutuallyExclusive(True, 0)
    return branches


def _discharge(project, parent, attached, scenarios, units):
    group = parent.insertGroup(0, "01 Afvoerkaarten")
    group.setCustomProperty("waterlagen/rol", "scenarioselectie")
    excluded = disabled_codes(scenarios)
    bookmarks = set()
    nodes = []
    for index, scenario in enumerate(scenarios):
        node, _ = _scenario_tree(
            project,
            attached,
            group,
            scenario,
            index,
            excluded,
            bookmarks,
            None,
            None,
            units,
            {},
            compact=True,
        )
        nodes.append(node)

    # QGIS selecteert de eerste laag bij openen en klapt de bovenliggende
    # groepen daarbij open. Begin in de al geopende groep met verdeelregels.
    initial = _initial_scenario(nodes)
    supply = initial.findGroup("Aanvoer en waterverdeling")
    if supply is not None and supply.findLayers():
        initial.insertChildNode(0, supply.clone())
        initial.removeChildNode(supply)
    if initial != nodes[0]:
        group.insertChildNode(0, initial.clone())
        group.removeChildNode(initial)
    return group, group.children()


_SHORT_NAMES = {
    "Afwateringseenheden bij gekozen doel": "Afwateringseenheden per doel",
    "Externe aanvoer (m³/s)": "Aanvoer van buiten (m³/s)",
    "Aanvoer en doorvoer bij opgegeven punten (m³/s)": "Berekend debiet (m³/s)",
    "Opgegeven debieten en percentages": "Opgaven (m³/s of %)",
    "Overlappende afwateringsdeelgebieden": "Overlappende deelgebieden",
}


def _initial_scenario(nodes):
    """Open zomer indien beschikbaar, anders de eerste kaart met verdeelregels."""
    for node in nodes:
        if node.customProperty("waterlagen/scenario", "").casefold() == "zomer":
            return node
    fallback = None
    for node in nodes:
        if not any(
            child.customProperty("waterlagen/rol", "") == "aanvoer"
            for child in node.children()
        ):
            continue
        if fallback is None:
            fallback = node
        for item in node.findLayers():
            if item.name() == "Verdeelregels" and any(
                rule.label() != "open"
                for rule in item.layer().renderer().rootRule().children()
            ):
                return node
    return fallback if fallback is not None else nodes[0]


def _opening_view(root, drainage, area_branches, scenarios):
    """Stel het openingsbeeld in nadat de afzonderlijke thema’s zijn opgeslagen."""
    for group in root.children():
        if group.name().endswith(" Invoer waterverdeling"):
            group.setItemVisibilityChecked(False)
    signals = drainage.findGroup("Signaalkaart")
    if signals is not None:
        signals.setExpanded(False)
    for title, checked in (
        ("Afwateringsdeelgebieden", True),
        ("Afwateringsgebieden", False),
    ):
        branch = drainage.findGroup(title)
        if branch is not None:
            branch.setItemVisibilityChecked(checked)
            branch.setExpanded(False)
    if area_branches:
        start = (
            scenarios[0].customProperty("waterlagen/scenario") if scenarios else "zomer"
        )
        target = next(
            (branch for code, branch in area_branches if code == start),
            area_branches[0][1],
        )
        target.setItemVisibilityChecked(True)
    for branch in scenarios:
        for node in branch.findLayers():
            role = node.layer().customProperty("waterlagen/rol", "")
            if role == "specifieke-afvoer-scenario":
                # Houd stuwen en gebiedsgrenzen onder het blauwe raster leesbaar.
                node.layer().setBlendMode(QPainter.CompositionMode_Multiply)
                node.setItemVisibilityChecked(False)


def _draw_drainage_layers(root, drainage, subareas):
    """Houd de afwateringslagen onder de afvoer en boven het scenario-raster."""
    original = root.layerOrder()
    rasters = [
        layer
        for layer in original
        if layer.customProperty("waterlagen/rol") == "specifieke-afvoer-scenario"
    ]
    order = [layer for layer in original if layer not in rasters]
    if subareas:
        points, areas = subareas
        # De oranje markering van het ontvangende punt wordt met het vlak getekend.
        order.remove(points)
        order.insert(order.index(areas) + 1, points)
    if rasters:
        drainage_layers = {node.layer() for node in drainage.findLayers()}
        bottom = max(
            index for index, layer in enumerate(order) if layer in drainage_layers
        )
        order[bottom + 1 : bottom + 1] = rasters
    if order != original:
        root.setCustomLayerOrder(order)
        root.setHasCustomLayerOrder(True)


def _overview_style(project):
    """Beperk detailpunten en segmentlabels tot leesbare schalen."""
    for layer in project.mapLayers().values():
        name = layer.name()
        if name in _SHORT_NAMES:
            layer.setName(_SHORT_NAMES[name])
        elif name.startswith("Specifieke afvoer (mm/dag) · "):
            layer.setName(name.replace(" · ", " "))
        if not isinstance(layer, QgsVectorLayer):
            continue
        if layer.geometryType() == Qgis.GeometryType.Point and (
            name in {"Gekoppelde kunstwerken", "Netwerkverbindingen"}
            or (
                layer.featureCount() > 500
                and not layer.hasScaleBasedVisibility()
                and layer.customProperty("waterlagen/rol", "")
                not in {
                    "kunstwerkdebieten",
                    "externe-aanvoer",
                    "aandachtspunten",
                    "afwateringsdoelen",
                }
                and not layer.customProperty("waterlagen/rol", "").startswith("groep/")
            )
        ):
            layer.setScaleBasedVisibility(True)
            layer.setMinimumScale(60001)
        if name == "hydroobject_segment" and layer.labelsEnabled() and layer.labeling():
            settings = layer.labeling().settings()
            settings.scaleVisibility = True
            settings.minimumScale = 10000
            layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))


def main() -> None:
    """Bewaar één kaart met het model en de geselecteerde resultaten."""
    app = QgsApplication([], False)
    app.initQgis()
    data = json.loads(
        Path(os.environ["WATERLAGEN_QGIS_RUN"]).read_text(encoding="utf-8")
    )
    project = QgsProject.instance()
    project.setFileName(os.environ["WATERLAGEN_QGIS_PROJECT"])
    project.setTitle(data["title"])
    project.setFilePathStorage(Qgis.FilePathType.Relative)
    project.writeEntry("waterlagen", "/runOwner", data["owner"])
    project.writeEntry("waterlagen", "/runProject", data["name"])
    root = project.layerTreeRoot()
    folder = Path(data["folder"])
    model = Path(data["model"])
    attached = Path(os.environ["WATERLAGEN_QGIS_LAYERS"])
    units = load(
        model, "afvoergebiedaanvoergebied", "Afwateringseenheden", read_only=True
    )
    project.setCrs(units.crs())
    drainage = _add_drainage_units(project, units)
    drainage.setExpanded(True)
    subareas = (
        add_subareas(project, drainage, Path(data["subareas"]), model)
        if data.get("subareas")
        else None
    )
    area_branches = _area_sets(
        project,
        drainage,
        [Path(path) for path in data["areas"]],
        subareas,
        data["area_labels"],
        attached,
        data["waterway_layers"],
    )
    scenario_nodes = []
    scenarios = data["scenarios"]
    if scenarios:
        drainage.setName("02 Afwatering")
        scenario_group, scenario_nodes = _discharge(
            project, root, attached, scenarios, units
        )
    number = 3 if scenarios else 2
    _base_layers(project, root, folder, model, number)
    signal_folder = Path(data["signal_folder"])
    has_signals = _add_signals(project, signal_folder, drainage)
    signal_group = drainage.findGroup("Signaalkaart")
    _optional_group(
        project,
        signal_group if has_signals else drainage,
        signal_folder / "signaalkaart.gpkg",
        "Overige signalen" if has_signals else "Signaalkaart",
        exclude=("duikers_afwateringsgrens", "duikervlakken_afwateringsgrens"),
    )
    next_group = number + 1
    add_waterloop_aansluitingen(project, folder)
    distribution = Path(data["distribution"]) if data["distribution"] else None
    if distribution:
        _add_input(
            project,
            distribution,
            scenarios,
            None,
            data["functions"],
            next_group,
            group_title=f"{next_group:02d} Invoer waterverdeling",
            include_optional_rasters=False,
            read_only=True,
        )
    _add_backgrounds(project, opacity=0.45)
    background = root.findGroup("Achtergrondkaarten")
    background.setName(f"{next_group + int(bool(distribution)):02d} Achtergrondkaarten")
    background.setExpanded(False)
    background.setItemVisibilityChecked(False)
    if background.children():
        background.children()[0].setItemVisibilityChecked(True)
    _overview_style(project)
    if scenarios:
        _finish_project(
            project,
            scenario_group,
            scenario_nodes,
            units,
            areas=area_branches,
            initial=_initial_scenario(scenario_nodes),
        )
    else:
        extent = QgsRectangle(units.extent())
        extent.scale(1.05)
        project.viewSettings().setDefaultViewExtent(
            QgsReferencedRectangle(extent, units.crs())
        )
    units_node = drainage.findLayer(units.id())
    if drainage.children()[-1] != units_node:
        drainage.addChildNode(units_node.clone())
        drainage.removeChildNode(units_node)
    _opening_view(root, drainage, area_branches, scenario_nodes)
    _draw_drainage_layers(root, drainage, subareas)
    if not project.write():
        raise OSError("QGIS kon het gezamenlijke project niet schrijven.")
    del units
    project.clear()
    app.exitQgis()


if __name__ == "__main__":
    main()
