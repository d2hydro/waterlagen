"""Schrijf de geselecteerde Runmaker-lagen in de lokale QGIS-installatie."""

import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsProject,
    QgsRectangle,
    QgsReferencedRectangle,
)

sys.path.insert(0, os.environ["WATERLAGEN_QGIS_WRITER_DIR"])

from _discharge_project_layers import disabled_codes, load  # noqa: E402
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


def _add(project, group, layer, *, checked=True):
    layer.setReadOnly(True)
    project.addMapLayer(layer, False)
    node = group.addLayer(layer)
    node.setItemVisibilityChecked(checked)
    node.setExpanded(False)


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
            _add(project, group, load(path, table, read_only=True), checked=False)


def _base_layers(project, parent, folder, model):
    group = parent.addGroup("02 Watersysteem")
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
    lines = load(model, "hydroobject_segment", read_only=True)
    style_model_waterways(lines)
    run_record = folder / "run.json"
    parameters = (
        json.loads(run_record.read_text(encoding="utf-8-sig")).get("parameters", {})
        if run_record.is_file()
        else {}
    )
    _group_waterways(project, group, lines, _secondary_waterways(folder, parameters))
    _add(project, group, connections, checked=False)
    for table in ("modeldekking", "vispassages", "metadata"):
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


def _area_sets(project, parent, paths):
    if not paths:
        return
    group = parent.addGroup("Afwateringsgebieden")
    for path in paths:
        branch = group.addGroup(path.stem)
        result = branch.addGroup("Resultaat")
        selector, layers = point_area_layers(path)
        _add(project, result, selector)
        for _, layer in layers:
            _add(project, result, layer)
            bind_result(layer, selector)
        _optional_group(
            project,
            branch,
            path,
            "Controle",
            exclude=("doelen", "afvoergebied", "waterlopen", "bijdragen"),
        )
        branch.setExpanded(False)


def _discharge(project, parent, attached, scenarios, units):
    group = parent.addGroup("Stationaire afvoer")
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
        )
        _optional_group(
            project,
            node,
            Path(scenario["area"]),
            "Controletabellen",
            exclude=("debieten",),
        )
        nodes.append(node)
    return group, nodes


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
    _add_drainage_units(project, units)
    _area_sets(project, root, [Path(path) for path in data["areas"]])
    scenarios = data["scenarios"]
    if scenarios:
        scenario_group, scenario_nodes = _discharge(
            project, root, attached, scenarios, units
        )
    _base_layers(project, root, folder, model)
    has_signals = _add_signals(project, folder, 3)
    signal_group = root.findGroup("03 Signaalkaart")
    _optional_group(
        project,
        signal_group if has_signals else root,
        folder / "signaalkaart.gpkg",
        "Overige signalen" if has_signals else "03 Signaalkaart",
        exclude=("duikers_afwateringsgrens", "duikervlakken_afwateringsgrens"),
    )
    next_group = 4 if root.findGroup("03 Signaalkaart") else 3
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
            group_title="Waterverdeling",
            include_optional_rasters=False,
            read_only=True,
        )
    _add_backgrounds(project, opacity=0.45)
    background = root.findGroup("Achtergrondkaarten")
    background.setExpanded(False)
    if background.children():
        background.children()[0].setItemVisibilityChecked(True)
    if scenarios:
        _finish_project(project, scenario_group, scenario_nodes, units)
    else:
        extent = QgsRectangle(units.extent())
        extent.scale(1.05)
        project.viewSettings().setDefaultViewExtent(
            QgsReferencedRectangle(extent, units.crs())
        )
    if not project.write():
        raise OSError("QGIS kon het gezamenlijke project niet schrijven.")
    del units
    project.clear()
    app.exitQgis()


if __name__ == "__main__":
    main()
