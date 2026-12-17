"""Koppel de drainageformulieren aan de bestaande productieopdrachten."""

import base64
import hashlib
import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from uuid import uuid4

import numpy as np
import pyogrio
from afwateringseenheden import subareas
from afwateringseenheden.area_sets import AREA_DIRECTORY, _point_goal
from afwateringseenheden.discharge_cli import STATIONARY_DISCHARGE_DIR
from afwateringseenheden.discharge_supply import validate_discharge_raster
from afwateringseenheden.extra_goals import (
    EXTRA_GOALS,
    extra_goal_layers,
    read_extra_goals,
    resolve_goal_layer,
)
from afwateringseenheden.management_input import (
    OVERRIDES,
    ManagementInput,
    _scenario_code,
    managed_input,
)
from afwateringseenheden.model import (
    CONNECTIONS_LAYER,
    MODEL_FILENAME,
    SEGMENTS_LAYER,
    DrainageModel,
    model_coverage,
    read_model,
    run_network_path,
)
from afwateringseenheden.runmaker_draft import (
    RUN_DISTRIBUTION,
    is_runmaker_draft,
    validate_runmaker_revision,
)
from afwateringseenheden.runmaker_package import (
    check_writable_package,
    copy_package,
    package_identity,
)
from afwateringseenheden.scenario_routing import DEFAULT_SCENARIOS, PointReview
from afwateringseenheden.upstream_files import analysis_arguments
from afwateringseenheden.upstream_network import CompletedRun, DrainageNetwork
from afwateringseenheden.upstream_scenario import ALL_WEIRS
from pyproj import Transformer
from shapely import STRtree, get_coordinates, get_point, point_on_surface
from shapely.geometry import mapping
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform
from waterlagen._production import validate_run_options
from waterlagen._run_lock import cache_lock, production_lock, run_is_locked
from waterlagen.datastore import DataStore

from . import drainage_import, drainage_input, drainage_runfile
from .brandlagen import (
    brand_config,
    custom_layer_names,
    custom_layer_preview,
    preview_area,
    preview_geometry,
    preview_lines,
    preview_mask,
)
from .browser_app import area_arguments
from .drainage_results import (
    _read_selection,
    describe_steps,
    replacements,
    check_local_path,
    has_selection,
    model_checksum,
    model_file,
    read_selection,
    scenario_set_id,
    uses_standalone_model,
)
from .drainage_reuse import (
    extra_goal_identity,
    is_completed_basis,
    same_basis_settings,
)
from .map_data import save_polygon
from .native_dialogs import last_directory, remember_directory
from .script import (
    build_batch_script,
    format_command,
    quote,
    save_script,
)
from .upstream_run import (
    basis_metadata,
    completed_runs,
    recent_basis,
    remember_basis,
    validate_goal_file,
)
from .waterlagen import _drainage_environment, _scope
from .waterlagen_options import preview_goal_checks

GOAL_PREVIEW_LIMIT = 2_000


def _free_path(path: Path, planned: set[Path]) -> Path:
    number = 1
    candidate = path
    while candidate in planned or candidate.exists() or candidate.is_symlink():
        number += 1
        candidate = path.with_name(f"{path.stem}-{number}{path.suffix}")
    planned.add(candidate)
    return candidate


@dataclass
class AnalysisOutputs:
    paths: dict[str, Path] = field(default_factory=dict)
    existing: bool = False
    restart: bool = False
    basis_directory: Path | None = None
    result_directory: Path | None = None
    model: Path | None = None
    model_sha256: str | None = None
    skipped_scenarios: dict[str, str] = field(default_factory=dict)


def _area_selections(run: dict, available: set[str]) -> Iterator[dict]:
    """Maak één uitvoer per gekozen en beschikbaar scenario."""
    for settings in run.get("analyses", {}).get("sets", ()):
        selection = settings.get("scenario")
        if selection == "*":
            if not available:
                raise ValueError(
                    "Maak eerst een scenario beschikbaar voor de afwateringsgebieden."
                )
            requested = available
        elif isinstance(selection, list):
            defined = {row["code"] for row in run["scenarios"]}
            if not selection or any(
                not isinstance(code, str) or code not in defined for code in selection
            ):
                raise ValueError(
                    "Kies minstens één geldig scenario voor de afwateringsgebieden."
                )
            requested = set(selection) & available
        else:
            yield settings
            continue
        prefix = settings.get("name")
        if not isinstance(prefix, str) or not prefix:
            raise ValueError(
                "De bestandsnaam voor afwateringsgebieden ontbreekt in de runconfiguratie."
            )
        validate_run_options(prefix, resume=False, overwrite=False)
        identity = settings.get("id") or prefix.casefold()
        for row in run["scenarios"]:
            code = row["code"]
            if code not in requested:
                continue
            name = f"{prefix}-{code}"
            if len(name) > 100:
                raise ValueError(
                    f"Verkort de bestandsnaam of de scenarionaam. Samen met het koppelteken mogen ze maximaal 100 tekens bevatten: {name}."
                )
            yield settings | {
                "scenario": code,
                "name": name,
                "id": scenario_set_id(identity, code),
            }


def area_sets(run: dict) -> list[dict]:
    """Geef complete sets waarvan het scenario actief is."""
    available = _available_scenarios(run)
    defined = {item["code"] for item in run.get("scenarios", ())}
    names = set()
    identifiers = set()
    selected = []
    for settings in _area_selections(run, available):
        name = settings.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError(
                "De bestandsnaam voor afwateringsgebieden ontbreekt in de runconfiguratie."
            )
        validate_run_options(name, resume=False, overwrite=False)
        if name.casefold() in names:
            raise ValueError(
                f"Twee berekeningen schrijven naar {name}.gpkg. Controleer de runconfiguratie."
            )
        names.add(name.casefold())
        identifier = (
            settings.get("id")
            or f"set-{hashlib.sha256(name.casefold().encode()).hexdigest()}"
        )
        validate_run_options(identifier, resume=False, overwrite=False)
        if identifier in identifiers:
            raise ValueError(f"De berekening voor {name}.gpkg komt meer dan eens voor.")
        identifiers.add(identifier)
        scenario = settings.get("scenario")
        if scenario not in defined:
            raise ValueError(
                f"Kies een scenario voor de afwateringsgebieden in {name}.gpkg."
            )
        if scenario in available:
            selected.append(settings | {"id": identifier})
    return selected


def _area_set_commands(
    run: dict,
    basis: Path,
    destination: Path,
    args: list[str],
    source: Path | None,
    *,
    validate_goals: bool,
) -> list[str]:
    commands = []
    for settings in area_sets(run):
        name = settings["name"]
        target = destination / AREA_DIRECTORY / f"{name}.gpkg"
        words = [
            *args,
            "bovenstrooms",
            "--bestaande-run",
            basis,
            "--kies-scenario",
            settings["scenario"],
            "--setnaam",
            name,
            "--uitvoer",
            target,
        ]
        if settings.get("source") == ALL_WEIRS:
            words.extend(["--waterdoelen", ALL_WEIRS])
        elif settings.get("source") == "puntenbestand" and settings.get("path"):
            path = Path(settings["path"]).resolve()
            layer = settings.get("layer")
            if validate_goals:
                layer = resolve_goal_layer(path, layer, "--puntenlaag")
            words.extend(["--waterdoelen", path])
            if layer is not None:
                words.extend(["--puntenlaag", layer])
        else:
            raise ValueError(f"{name}: kies een GeoPackage met punten of Alle stuwen.")
        if source is not None:
            words.extend(["--waterverdeling", source])
        if settings.get("withLines"):
            words.append("--met-waterlopen")
        if settings.get("withSub"):
            words.append("--met-deelvlakken")
        commands.append(format_command(words))
    return commands


def _subarea_command(
    settings: dict,
    basis: Path,
    destination: Path,
    args: list[str],
    *,
    validate_goals: bool,
) -> str:
    words = [
        *args,
        subareas.SUBAREAS,
        "--bestaande-run",
        basis,
        "--uitvoer",
        destination / subareas.SUBAREAS / subareas.SUBAREA_FILE,
    ]
    source = settings.get("source", ALL_WEIRS)
    if source == ALL_WEIRS:
        return format_command(words)
    if source != "puntenbestand":
        raise ValueError(
            "Afwateringsdeelgebieden: kies Alle stuwen of Eigen puntenbestand (.gpkg)."
        )
    if not settings.get("path"):
        raise ValueError("Afwateringsdeelgebieden: kies een GeoPackage met punten.")
    path = Path(settings["path"]).resolve()
    layer = settings.get("layer")
    if validate_goals:
        layer = resolve_goal_layer(path, layer, "--puntenlaag")
    words.extend(["--waterdoelen", path])
    if layer is not None:
        words.extend(["--puntenlaag", layer])
    return format_command(words)


def _commands(
    app,
    values: dict,
    *,
    outputs: AnalysisOutputs | None = None,
    preview: bool = False,
    analysis_folder: Path | None = None,
    verified_model: str | None = None,
    validate_goals: bool = True,
) -> list[str]:
    r = values["run"]
    production = values["production"]
    args = ["pixi", "run", "--locked", *_drainage_environment(app.project)]
    commands = []
    model = None
    model_sha256 = None
    destination = None
    if r.get("basis"):
        if values["when"] != "analyse":
            raise ValueError("Gebruik een voltooide basisrun alleen voor analyses.")
        basis = Path(r["basis"]).resolve()
        candidate = model_file(basis)
        if uses_standalone_model(basis, r.get("basis_sha256")):
            model_sha256 = verified_model or _check_bound_model(
                r, basis, app=app if preview else None
            )
            model = candidate
            destination = analysis_folder or _run_path(values).parent
            if destination == model.parent and not r.get("basis_local"):
                raise ValueError(
                    "Kies een eigen runnaam buiten de map van het gekozen model."
                )
        else:
            basis_metadata(basis)
    else:
        brand_config(r.get("brand", {}))
        options, _ = app._command_options(production, runmaker=True)
        if options.layers != ("afwateringseenheden",):
            raise ValueError("Kies afwateringseenheden als basislaag.")
        restart = bool(values.get("restart_manifest"))
        if restart:
            from .waterlagen import _commands as fresh_commands

            commands.extend(
                fresh_commands(
                    replace(options, resume=False, overwrite=False), app.project
                )
            )
        else:
            commands.extend(app.commands(production, runmaker=True))
        if outputs is not None:
            outputs.restart = restart
            outputs.existing = not restart and (options.resume or options.overwrite)
        basis = (
            options.results_directory
            / "afwateringseenheden"
            / _scope(options.area_arguments)
            / options.run_id
        )
    if outputs is not None:
        outputs.basis_directory = basis
        outputs.result_directory = destination
        outputs.model = model
        outputs.model_sha256 = model_sha256
    if not r.get("basis"):
        return commands
    source = analysis_distribution(r)
    if preview and not r.get("wvSaved", True) and (r["points"] or r["groups"]):
        source = _run_path(values).with_name(RUN_DISTRIBUTION)
    elif r["points"] or r["groups"]:
        if source is None or not source.is_file() or not r["wvSaved"]:
            raise ValueError("Bewaar de waterverdeling voordat je het script maakt.")
    a = r["analyses"]
    discharge = r["discharge"]
    if discharge.get("replay"):
        raise ValueError(
            "Herhaal een gearchiveerde afvoerkaart in de terminal met afvoerkaart --opnieuw."
        )
    codes = [item["code"] for item in r["scenarios"]]
    code_set = set(codes)
    if (
        len(code_set) != len(codes)
        or any(not _scenario_code(code) for code in codes)
        or any(f"{code}_{suffix}" in code_set for code in codes for suffix in OVERRIDES)
    ):
        raise ValueError(
            "Kies unieke scenarionamen met kleine letters, cijfers en underscores."
        )
    available = _available_scenarios(r)
    selected = [
        item for item in r["scenarios"] if item["calc"] and item["code"] in available
    ]
    invalid_loads = {
        item["code"]: error
        for item in selected
        if (error := _scenario_load_error(item))
    }
    scenarios = [item for item in selected if item["code"] not in invalid_loads]
    basis_directory = basis.parent if basis.suffix.casefold() == ".gpkg" else basis
    result_directory = destination or basis_directory
    if subarea_settings := a.get("subareas"):
        if model is None:
            raise ValueError(
                "Kies een zelfstandig afwateringsmodel voor Afwateringsdeelgebieden."
            )
        commands.append(
            _subarea_command(
                subarea_settings,
                basis,
                result_directory,
                args,
                validate_goals=validate_goals,
            )
        )
    if "sets" in a:
        commands.extend(
            _area_set_commands(
                r, basis, result_directory, args, source, validate_goals=validate_goals
            )
        )
    upstream_scenario = a.get("scenario")
    run_upstream = (
        "sets" not in a
        and a.get("upstream", False)
        and ("scenario" not in a or upstream_scenario in available)
    )
    root = result_directory / STATIONARY_DISCHARGE_DIR
    if outputs is not None:
        outputs.skipped_scenarios.update(invalid_loads)
        if source is not None:
            outputs.paths["WATERVERDELING"] = source
        outputs.paths["BASISRUN"] = basis
    selected_goals = a.get("upstreamTargets", ALL_WEIRS)
    goals = ALL_WEIRS
    planned: set[Path] = set()
    output_root = basis / "bovenstrooms"
    if run_upstream:
        if selected_goals == "punten":
            raise ValueError(
                "Oude kaartpunten kunnen niet worden gebruikt. Kies een GeoPackage met punten."
            )
        elif selected_goals != ALL_WEIRS:
            goals = Path(selected_goals).resolve()
            validate_goal_file(CompletedRun(basis), goals, a.get("goalLayer") or None)

    own_points = run_upstream and selected_goals != ALL_WEIRS

    def upstream(mode, purpose, targets, *, explicit, inherit=False, selection=None):
        directory = (
            _free_path(output_root / f"{purpose}-inlaten-{mode}", planned)
            if explicit
            else None
        )
        output = directory / "afvoergebied.gpkg" if directory is not None else None
        words = analysis_arguments(
            basis,
            targets,
            source if selection is None and mode == "dicht" and not inherit else None,
            goal_layer=a.get("goalLayer")
            if own_points and targets != ALL_WEIRS
            else None,
            inherit=inherit or selection is not None,
            include_waterways=a["withLines"]
            if purpose == "afstroomgebieden"
            else False,
            include_parts=a["withSub"] if purpose == "afstroomgebieden" else False,
            qgis_project=purpose == "afstroomgebieden",
            command=(*args, "bovenstrooms"),
            selection=selection,
            distribution=source if selection is not None else None,
        )
        if selection is None and mode == "dicht" and source is not None and not inherit:
            words.extend(["--classificatielaag", "inlaten_doorlaten"])
        if output is not None:
            words.extend(["--uitvoer", output])
        commands.append(format_command(words))
        return output

    has_inlets = source is not None and any(
        p.get("klass") == "inlaat" and not p.get("uit") for p in r["points"]
    )
    inherits_inlets = a.get("inlets") == "inherit" and upstream_scenario not in {
        "alles_open",
        "inlaten_dicht",
    }
    if run_upstream:
        mode = a.get("inlets") or ("open" if a.get("noInlets") else "dicht")
        if upstream_scenario == "alles_open":
            mode = "open"
        elif upstream_scenario == "inlaten_dicht":
            mode = "dicht"
        elif upstream_scenario is not None:
            mode = upstream_scenario
        elif inherits_inlets:
            mode = "dicht"
        elif not has_inlets:
            mode = "open"
        for state in ("dicht", "open") if mode == "allebei" else (mode,):
            upstream(
                state,
                "afstroomgebieden",
                goals,
                explicit=mode == "allebei",
                inherit=inherits_inlets,
                selection=upstream_scenario,
            )
    for s in scenarios:
        validate_run_options(s["code"], resume=False, overwrite=False)
        target = root / f"{s['code']}.gpkg"
        if (
            destination is None
            and not preview
            and (target.exists() or target.is_symlink())
        ):
            raise ValueError(f"Uitvoer bestaat al: {target}.")
        words = [
            *args,
            "afvoerkaart",
            "--bestaande-run",
            str(basis),
            "--kies-scenario",
            s["code"],
            "--uitvoer",
            target,
        ]
        if source is not None:
            words.extend(["--waterverdeling", str(source)])
        load = s["load"]
        if load["type"] == "vast":
            number = float(load["mmd"])
            words.extend(["--mm-per-dag", str(number)])
        else:
            raster = Path(load["file"]).resolve()
            words.extend(["--afvoerraster", str(raster)])
            words.extend(["--rasterpercentage", str(s["factor"])])
        # Een Runmaker-run gaat zonder terminalinvoer door. Details staan in analyse.log.
        words.append("--accepteer-waarschuwingen")
        if discharge.get("shortestLoopRoute") is False:
            words.append("--zonder-kortste-lusroute")
        commands.append(format_command(words))
    if not commands:
        if invalid_loads:
            raise ValueError(
                " ".join(f"{code}: {error}" for code, error in invalid_loads.items())
            )
        if a.get("upstream") and not run_upstream or a.get("sets"):
            if destination is None or not has_selection(destination):
                raise ValueError(
                    "Kies een beschikbaar scenario voor Afwateringsgebieden."
                )
        if destination is not None:
            return commands
        raise ValueError("Kies een afvoerkaart of bovenstroomse berekening.")
    return commands


def analysis_distribution(run: dict) -> Path | None:
    """Geef het beheerbestand alleen door als er gekozen punten of groepen zijn."""
    source = run.get("source")
    if source and (run.get("points") or run.get("groups")):
        return Path(source).resolve()
    return None


def _available_scenarios(run: dict) -> set[str]:
    """Respect availability without removing the stored analysis choices."""
    has_inlet = any(
        point.get("klass") == "inlaat" and not point.get("uit")
        for point in run.get("points", ())
    )
    return {
        item["code"]
        for item in run.get("scenarios", ())
        if item.get("available", True)
        and (item["code"] != "inlaten_dicht" or has_inlet)
    }


def _scenario_load_error(scenario: dict) -> str | None:
    load = scenario["load"]
    raster = None
    if load["type"] == "vast":
        value = load.get("mmd")
        problem = "Vul een vaste afvoer van nul of hoger in."
    else:
        raster_file = load.get("file")
        if not raster_file:
            return "Kies een afvoerraster."
        raster = Path(raster_file).resolve()
        if not raster.is_file():
            return f"Het afvoerraster ontbreekt: {raster}."
        value = scenario.get("factor")
        problem = "Vul een rasterfactor van nul of hoger in."
    try:
        number = float(value)
    except (ValueError, TypeError):
        return problem
    if not isfinite(number) or number < 0:
        return problem
    if raster is not None:
        try:
            validate_discharge_raster(raster)
        except ValueError as error:
            return str(error)
    return None


def _compact_map_lines(lines) -> list:
    fields = (
        "bron_id",
        "segment_id",
        "code",
        "naam",
        "categorieoppervlaktewater",
        "categorieoppwaterlichaam",
        "ambigu_begin",
        "ambigu_einde",
    )
    attributes = lines.reindex(columns=list(fields)).astype(object)
    attributes = attributes.where(attributes.notna(), None)
    xyz, indices = get_coordinates(lines.geometry.to_numpy(), return_index=True)
    offsets = np.searchsorted(indices, np.arange(len(lines) + 1)).tolist()
    coordinates = xyz.round(8).tolist()
    return [
        [*values, coordinates[start:end]]
        for values, start, end in zip(
            attributes.itertuples(index=False, name=None),
            offsets[:-1],
            offsets[1:],
            strict=True,
        )
    ]


def _network(
    path: Path,
    *,
    standalone: bool = False,
    app=None,
    digest: str | None = None,
    compact: bool = False,
) -> dict:
    basis = path
    if standalone:
        # De kaart en de puntcontrole gebruiken hetzelfde, al gecontroleerde model.
        model, _ = _opened_network_model(app, path, digest=digest)
        gpkg = model.path
        path = gpkg.parent
        meta = {}
    elif path.is_file():
        gpkg = path
        path = gpkg.parent
        model = read_model(gpkg)
        meta = {}
    else:
        gpkg = run_network_path(path)
        model = read_model(gpkg) if gpkg.name == MODEL_FILENAME else None
        meta = basis_metadata(path) if model is None else {}
    if model is not None:
        parameters = model.parameters
        lines = model.segments[
            [
                name
                for name in (
                    "bron_id",
                    "code",
                    "segment_id",
                    "naam",
                    "categorieoppervlaktewater",
                    "categorieoppwaterlichaam",
                    "geometry",
                )
                if name in model.segments
            ]
        ].copy()
    else:
        parameters = meta.get("parameters") or {}
        fields = pyogrio.read_info(gpkg, layer=SEGMENTS_LAYER)["fields"]
        lines = pyogrio.read_dataframe(
            gpkg,
            layer=SEGMENTS_LAYER,
            columns=[
                "bron_id",
                "code",
                "segment_id",
                "naam",
                *[
                    c
                    for c in ("categorieoppervlaktewater", "categorieoppwaterlichaam")
                    if c in fields
                ],
            ],
        )
    source_ids = lines["bron_id"].fillna("").str.casefold()
    for column, end in (("ambigu_begin", 0), ("ambigu_einde", -1)):
        endpoints = get_point(lines.geometry.to_numpy(), end)
        # De rekenkern beschouwt afstanden binnen 1 cm als gelijk.
        # Controleer op de oorspronkelijke RD-geometrie, vóór de kaartprojectie.
        left, right = STRtree(endpoints).query(
            endpoints, predicate="dwithin", distance=0.01
        )
        ambiguous = (left != right) & (
            source_ids.to_numpy()[left] == source_ids.to_numpy()[right]
        )
        lines[column] = False
        lines.iloc[left[ambiguous], lines.columns.get_loc(column)] = True
    lines.geometry = lines.simplify(1)
    works = []
    symbols = {
        "stuw": "S",
        "gemaal": "G",
        "gemaal beheerregister": "G",
        "duiker": "D",
        "duiker/sifon/hevel": "D",
        "afsluitmiddel": "A",
    }
    coverage = None
    if model is not None:
        to_map = Transformer.from_crs(lines.crs, 4326, always_xy=True)
        coverage = mapping(transform(to_map.transform, model.coverage))
        if compact:
            # Eén kaartsymbool per kunstwerk en locatie. Het rekennetwerk blijft intact.
            connections = model.connections.loc[
                model.connections.objecttype.fillna("").ne("")
            ].drop_duplicates(
                subset=[
                    "objecttype",
                    "kunstwerk_code",
                    "kunstwerk_bron_id",
                    "geometry",
                ]
            )
            coordinates = get_coordinates(connections.geometry.to_numpy())
            xs, ys = to_map.transform(coordinates[:, 0], coordinates[:, 1])
            works = [
                [symbols.get(kind, "K"), code or source or "", x, y]
                for kind, code, source, x, y in zip(
                    connections.objecttype,
                    connections.kunstwerk_code,
                    connections.kunstwerk_bron_id,
                    xs,
                    ys,
                    strict=True,
                )
            ]
        else:
            for structure in model.linked_structures():
                x, y = to_map.transform(structure.point.x, structure.point.y)
                works.append(
                    [
                        symbols.get(structure.object_type, "K"),
                        structure.code or structure.source_id or "",
                        x,
                        y,
                    ]
                )
    layers = dict(pyogrio.list_layers(gpkg)) if model is None else {}
    for layer, kind in (
        ("stuw", "S"),
        ("gemaal", "G"),
        ("duiker", "D"),
        ("afsluitmiddel", "A"),
        ("kunstwerk", "K"),
    ):
        if layer not in layers:
            continue
        frame = pyogrio.read_dataframe(gpkg, layer=layer, columns=["code"]).to_crs(4326)
        for row in frame.itertuples():
            if row.geometry is not None and row.geometry.geom_type == "Point":
                works.append(
                    [
                        kind,
                        str(getattr(row, "code", "")),
                        row.geometry.x,
                        row.geometry.y,
                    ]
                )
    known = {row[1] for row in works}
    classes_by_code = {}
    class_file = path / "inlaten-en-doorlaten.gpkg"
    class_layer = "kunstwerkclassificaties"
    if (
        model is None
        and class_file.exists()
        and class_layer in dict(pyogrio.list_layers(class_file))
    ):
        fields = pyogrio.read_info(class_file, layer=class_layer)["fields"]
        if "classificatie" in fields and "kunstwerkcode" in fields:
            classifications = pyogrio.read_dataframe(
                class_file,
                layer=class_layer,
                columns=["kunstwerkcode", "classificatie"],
                read_geometry=False,
            ).dropna()
            for code, values in classifications.groupby("kunstwerkcode")[
                "classificatie"
            ]:
                kinds = set(values.str.strip().str.casefold()) & {
                    "inlaat",
                    "doorlaat",
                    "uitlaat",
                }
                if len(kinds) == 1:
                    classes_by_code[str(code).casefold()] = kinds.pop()
    sources = []
    if model is None:
        sources = [
            (gpkg, CONNECTIONS_LAYER, "kunstwerk_code", "objecttype"),
            (class_file, class_layer, "kunstwerkcode", "kunstwerktype"),
        ]
    for gp, layer, code, typ in sources:
        if not gp.exists() or layer not in dict(pyogrio.list_layers(gp)):
            continue
        frame = pyogrio.read_dataframe(gp, layer=layer, columns=[code, typ]).dropna(
            subset=[code]
        )
        frame = frame.drop_duplicates(code).to_crs(4326)
        for key, kind, geom in zip(
            frame[code], frame[typ], frame.geometry, strict=True
        ):
            if (
                key
                and key not in known
                and geom is not None
                and geom.geom_type == "Point"
            ):
                symbol = symbols.get(str(kind).strip().lower(), "K")
                works.append([symbol, str(key), geom.x, geom.y])
                known.add(key)
    return {
        "path": str(basis),
        "name": model.run_id if model is not None else meta.get("run_id") or path.name,
        "scope": model.scope
        if model is not None
        else meta.get("scope") or path.parent.name,
        "area_name": model.area_name if model is not None else None,
        "calculated_at": model.created
        if model is not None
        else _calculation_time(path),
        "coverage": coverage,
        "basis_inlets": model is None and class_file.is_file(),
        "basis_settings": {
            name: parameters[name]
            for name in (
                "eigen_hydamo",
                "waterbeheercode",
                "met_rijkswateren",
                "overige_waterschappen",
                "brandlagen",
                "ahn_version",
                "dem_resampling",
                "resolution_m",
                "duiker_tolerance",
                "waterloop_snapafstand",
            )
            if name in parameters
        },
        "lines": _compact_map_lines(lines.to_crs(4326))
        if compact
        else lines.to_crs(4326).to_geo_dict(na="null", drop_id=True),
        "works": [row + [classes_by_code.get(row[1].casefold(), "")] for row in works],
    }


def _prepare_preview_distribution(signature: str) -> TemporaryDirectory:
    copy = TemporaryDirectory(prefix="waterlagen-controle-")
    try:
        _write_distribution(Path(copy.name) / RUN_DISTRIBUTION, json.loads(signature))
    except BaseException:
        copy.cleanup()
        raise
    return copy


def _preview_distribution(app, run: dict) -> TemporaryDirectory:
    signature = json.dumps(
        {key: run[key] for key in ("points", "groups", "scenarios")},
        ensure_ascii=False,
        sort_keys=True,
    )
    folder = Path(gettempdir()) / "waterlagen-resultaatcontrole"
    folder.mkdir(exist_ok=True)
    key = hashlib.sha256(signature.encode()).hexdigest()
    with cache_lock(folder / f"concept-{os.getpid()}-{key}"):
        saved = getattr(app, "_preview_draft", None)
        if isinstance(saved, tuple) and saved[0] == signature:
            return saved[1]
        snapshot = _prepare_preview_distribution(signature)
        app._preview_draft = signature, snapshot
        return snapshot


def _preview_replacements(
    app, run: dict, commands: list[str], outputs: AnalysisOutputs, *, warm: bool = False
) -> dict | None:
    """Controleer de actuele keuze, ook voordat wijzigingen zijn opgeslagen."""
    from .run_execution import _planned_steps

    from .drainage_results import _target_options, disk_space_warning

    folder = outputs.result_directory
    if not folder or not outputs.model:
        return None
    previous = _read_selection(folder)
    if warm and not previous:
        return None
    steps = _planned_steps(app.project, commands)
    if not previous:
        targets = []
        for step in steps:
            path, _, _ = _target_options(step, folder)
            paths = (
                [path, path.with_name(subareas.CONTROL_FILE)]
                if step[0] == subareas.SUBAREAS
                else [path]
            )
            targets.append((step[0], paths))
        warning = disk_space_warning(folder, targets)
        return {"schijfruimte_waarschuwing": warning} if warning else None
    ids = {item["name"]: item["id"] for item in area_sets(run)}
    if not run.get("wvSaved", True) and any(
        "--waterverdeling" in step for step in steps
    ):
        # Houd de kopie vast totdat de planning klaar is, ook bij een nieuwe wijziging.
        snapshot = _preview_distribution(app, run)
        source = Path(snapshot.name) / RUN_DISTRIBUTION
        for step in steps:
            if "--waterverdeling" in step:
                step[step.index("--waterverdeling") + 1] = str(source)
    plan = describe_steps(folder, steps, ids, for_status=True)
    if not isinstance(getattr(app, "_preview_routes", None), dict):
        app._preview_routes = {}
    model = outputs.model
    digest = outputs.model_sha256

    def load_network(points: bool) -> tuple[DrainageModel, DrainageNetwork, float]:
        if points:
            run = CompletedRun(model, vector_only=True, keep_endpoint_nodes=True)
            assert run.model is not None
            return run.model, run.network, run.tolerance
        opened, review = _review_network(app, model, digest=digest)
        return opened, review.network, review.lookup.tolerance

    return replacements(
        folder,
        model,
        plan,
        previous | {"model_sha256": digest},
        write_action=None if warm else "Controle herhalen",
        route_cache=app._preview_routes,
        load_network=load_network,
        check_space=not warm,
    )


def _preview_commands(app, values: dict, outputs: AnalysisOutputs) -> list[str]:
    drawing = values.get("previewDrawing")
    if values["run"].get("basis") or not drawing:
        execution = _execution_values(values)
        if values.get("managed"):
            _check_run_name(execution, _run_path(execution))
        return _commands(app, execution, outputs=outputs, preview=True)
    with TemporaryDirectory() as temp:
        stage = Path(temp) / "gebied.gpkg"
        save_polygon(drawing, stage)
        production = values["production"] | {
            "drawing_saved": True,
            "area_file": str(stage),
            "area_layer": "gebied",
        }
        execution = _execution_values(values | {"production": production})
        target = _run_path(execution)
        if values.get("managed"):
            _check_run_name(execution, target)
        proposed = target.with_name(_drawing_name(drawing))
        commands = _commands(app, execution, outputs=outputs, preview=True)
        return [
            command.replace(format_command([stage]), format_command([proposed]))
            for command in commands
        ]


def _opened_network_model(
    app, path: Path, *, digest: str | None = None
) -> tuple[DrainageModel, str]:
    path = model_file(path).resolve()
    checksum = digest or _preview_model_digest(app, path, None)
    key = path, checksum
    opened = getattr(app, "_open_network_model", None)
    if isinstance(opened, tuple) and opened[0] == key:
        return opened[1], checksum
    model = read_model(path)
    if app is not None:
        app._open_network_model = key, model
        app._water_network = None
    return model, checksum


def _review_network(
    app, path: Path, *, digest: str | None = None
) -> tuple[DrainageModel, PointReview]:
    """Bouw de rekenindex pas op bij de eerste controle van het geopende model."""
    model, checksum = _opened_network_model(app, path, digest=digest)
    key = model.path, checksum
    cached = getattr(app, "_water_network", None)
    if isinstance(cached, tuple) and cached[0] == key:
        return model, cached[1]
    network = DrainageNetwork(
        model.segments,
        model.connections,
        recover_legacy_gaps="waterloop_snapafstand" not in model.parameters,
        keep_endpoint_nodes=False,
    )
    tolerance = float(model.parameters["resolution_m"]) * 2**0.5
    review = PointReview(network, tolerance, model.vispassages)
    if app is not None and getattr(app, "_open_network_model", (None,))[0] == key:
        app._water_network = key, review
    return model, review


def _review_points(app, values: dict) -> dict:
    """Controleer de actuele puntregels op het netwerk van de geopende run."""
    if not values["points"]:
        return {}
    path = Path(values["path"])
    digest = _check_bound_model({"basis_sha256": values.get("sha256")}, path, app=app)
    _, review = _review_network(app, path, digest=digest)
    scenarios = values["scenarios"]
    return review.check(_review_input(values, scenarios), scenarios)


def _review_input(
    values: dict, scenarios: list[str], *, strict: bool = False
) -> ManagementInput:
    """Maak de beheerinvoer in geheugen zonder een tijdelijk GeoPackage te schrijven."""
    import geopandas as gpd
    import pandas as pd
    from afwateringseenheden.management_input import (
        _group_rules,
        _point_rules,
        _validate_group_conflicts,
    )

    records = []
    coordinates = []
    for raw in values["points"]:
        point = drainage_input.normalise_point(raw)
        coordinates.append(point["xy"])
        record = {
            "code": point["code"],
            "classificatie": point["klass"],
            "waterloop": point.get("waterloop", ""),
            "functie": point["functie"],
            "eenheid": point["eenheid"],
            "aansluiting": point.get("aansl", ""),
            **drainage_input._extra_fields(point),
            "van_waterloop": point.get("van", ""),
            "naar_waterloop": point.get("naar", ""),
        }
        for scenario in scenarios:
            cell = point["vals"].get(scenario, {})
            record[scenario] = cell.get("v")
            for override in OVERRIDES:
                record[f"{scenario}_{override}"] = cell.get(override, "")
        records.append(record)
    x, y = zip(*coordinates, strict=True) if coordinates else ([], [])
    frame = gpd.GeoDataFrame(
        records or {"code": []}, geometry=gpd.points_from_xy(x, y), crs=4326
    ).set_index("code", drop=False)
    if not frame.geometry.is_valid.all():
        raise ValueError("Kies een geldige locatie voor elk punt.")
    point_rules = _point_rules(
        frame, [sc for sc in scenarios if sc not in DEFAULT_SCENARIOS], {}
    )
    rows, bindings, anchors = [], {}, {}
    for group in values.get("groups", []):
        name = group["name"]
        if group.get("xy"):
            anchors[name] = tuple(group["xy"])
        bindings[name] = {}
        for scenario, section in group["rules"].items():
            if (
                scenario not in scenarios
                or scenario in DEFAULT_SCENARIOS
                or not section["active"]
            ):
                continue
            skipped = group.get("skip", {}).get(scenario, [])
            if group.get("spot") is False or not all(
                any(k not in skipped for k in group[side]) for side in ("ins", "outs")
            ):
                if strict:
                    raise ValueError(
                        f"Scenario {scenario}: Verdeelpunt {name}: kies een locatie, aanvoer en bestemming."
                    )
                continue
            for direction, keys in (("In", group["ins"]), ("Uit", group["outs"])):
                for key in keys:
                    if key in skipped:
                        continue
                    binding = dict(group.get("bindings", {}).get(key, {}))
                    label = binding.pop("label", key)
                    if key in group.get("pos", {}):
                        binding["anker"] = group["pos"][key]
                    bindings[name][label] = binding
                    kind, value, priority = drainage_input.group_value(
                        section, direction, key
                    )
                    rows.append(
                        dict(
                            groep=name,
                            scenario=scenario,
                            aansluiting=label,
                            richting=direction,
                            regel=kind,
                            waarde=value,
                            prioriteit=priority,
                        )
                    )
    groups = _group_rules(pd.DataFrame(rows), frame, set(scenarios), bindings)
    _validate_group_conflicts(point_rules, groups)
    return ManagementInput(frame, pd.DataFrame(), point_rules, groups, anchors)


def _review_model_inputs(
    path: Path, run: dict, *, app=None, digest: str | None = None
) -> dict[str, list[str]]:
    """Controleer bestaande invoer op het gekozen netwerk zonder uitvoer te schrijven."""
    warnings: dict[str, list[str]] = {"water": [], "sets": []}
    sets = [
        settings
        for settings in run.get("analyses", {}).get("sets", ())
        if settings.get("source") == "puntenbestand" and settings.get("path")
    ]
    selection = run.get("analyses", {}).get("subareas")
    if (
        selection
        and selection.get("source") == "puntenbestand"
        and selection.get("path")
    ):
        sets.append(selection)
    has_distribution = bool(run.get("points") or run.get("groups"))
    if not sets and not has_distribution:
        return warnings
    model_path = path / MODEL_FILENAME if path.is_dir() else path
    if has_distribution:
        model, review = _review_network(app, model_path, digest=digest)
        try:
            drainage_input.validate_names(
                run["points"],
                [
                    sc["code"]
                    for sc in run["scenarios"]
                    if sc["code"] not in DEFAULT_SCENARIOS
                ],
            )
            scenarios = _available_scenarios(run)
        except ValueError as error:
            warnings["water"].append(str(error))
            scenarios = set()
        saved = getattr(app, "_scenario_reviews", None)
        if not isinstance(saved, tuple) or saved[0] != (model.path, digest):
            saved = (model.path, digest), {}
            if app is not None and digest:
                app._scenario_reviews = saved
        prepared = saved[1] if digest else {}
        points = [drainage_input.normalise_point(point) for point in run["points"]]
        for code in sorted(scenarios):
            signature = hashlib.sha256(
                json.dumps(
                    [
                        [
                            point | {"vals": {code: point["vals"].get(code, {})}}
                            for point in points
                        ],
                        [
                            group
                            | {
                                "rules": {code: group.get("rules", {}).get(code, {})},
                                "skip": {code: group.get("skip", {}).get(code, [])},
                            }
                            for group in run.get("groups", [])
                        ],
                    ],
                    sort_keys=True,
                ).encode()
            ).hexdigest()
            cached = prepared.get(code)
            if cached and cached[0] == signature:
                warnings["water"].extend(cached[1])
                continue
            messages = []
            try:
                routing = review.route(_review_input(run, [code], strict=True), code)
            except ValueError as error:
                warnings["water"].append(f"{code}: {error}")
                continue
            for item in routing.decisions:
                if "te beoordelen" not in (
                    item.get("aansluiting"),
                    item.get("koppelstatus"),
                ):
                    continue
                reason = item.get("reden")
                if not reason:
                    continue
                if not reason.startswith(f"Scenario {code}, kunstwerk "):
                    point = item.get("code")
                    label = f"{code} · {point}" if point else code
                    reason = f"{label} · {reason}"
                messages.append(reason)
            prepared[code] = signature, messages
            warnings["water"].extend(messages)
        warnings["water"] = list(dict.fromkeys(warnings["water"]))
        if not sets:
            return warnings
        goal_network = DrainageNetwork(
            model.segments,
            model.connections,
            keep_endpoint_nodes=True,
        )
    else:
        goal_network = CompletedRun(
            model_path, vector_only=True, keep_endpoint_nodes=True
        ).network
    coverage = model_coverage(model_path)
    for settings in sets:
        name = settings.get("name") or "Afwateringsgebieden"
        try:
            if settings is selection:
                name = "Afwateringsdeelgebieden"
                source = subareas.read_points(
                    Path(settings["path"]), settings.get("layer"), area=coverage
                )
                linked = subareas.link_points(goal_network, source)
                messages = [message for point in linked if (message := point.warning())]
                if messages:
                    warnings["sets"].extend(messages)
                    warnings["sets"].append(
                        "Kies bij een nieuwe basisrun onder Waternetwerk → Extra afwateringsdoelen "
                        "hetzelfde puntenbestand om de waterlopen bij de punten te splitsen."
                    )
                continue
            points = read_extra_goals(
                Path(settings["path"]),
                settings.get("layer"),
                layer_option="--puntenlaag",
                area=coverage,
            ).points.to_crs(goal_network.crs)
        except ValueError as error:
            warnings["sets"].append(f"{name}: {error}")
            continue
        findings = sum(
            _point_goal(goal_network, int(fid), point).finding is not None
            for fid, point in points.geometry.items()
        )
        if findings:
            warnings["sets"].append(
                f"{name}: {findings} van {len(points)} doelen zonder eenduidige koppeling in dit model."
            )
    return warnings


def _reopened_distribution(app, run: dict) -> dict:
    source = Path(run["source"]).resolve()
    if not source.is_file():
        raise ValueError(
            f"Het waterverdelingsbestand uit het runscript ontbreekt: {source}"
        )
    with app.waterverdeling_lock:
        data = drainage_input.read_input(source)
        app.waterverdeling_original = source
    previous = {scenario["code"]: scenario for scenario in run["scenarios"]}
    for scenario in data["scenarios"]:
        saved = previous.pop(scenario["code"], None)
        if saved is not None:
            scenario.update(calc=saved["calc"], load=saved["load"])
            if "available" in saved:
                scenario["available"] = saved["available"]
                if "factor" in saved:
                    scenario["factor"] = saved["factor"]
    if any("available" in scenario for scenario in run["scenarios"]):
        # A run can have scenarios of its own without columns in the imported file.
        data["scenarios"].extend(dict(scenario) for scenario in previous.values())
        previous.clear()
    return {
        "waterverdeling": data,
        "verwijderde_scenarios": [
            code for code, scenario in previous.items() if scenario["calc"]
        ],
    }


def _managed_run_root() -> Path:
    """Geef de oude conceptlocatie voor het heropenen van bestaande runs."""
    return DataStore().processed_data_dir.resolve() / "runmaker" / "afwateringseenheden"


def _product_run_root(output_root: str | Path | None = None) -> Path:
    root = Path(output_root) if output_root else DataStore().processed_data_dir
    return root.resolve() / "afwateringseenheden"


def _preview_model_digest(app, basis: Path, expected: str | None) -> str:
    """Houd uitsluitend de identiteit van het geopende model in deze sessie."""
    from .drainage_result_stamp import result_stamp

    model = model_file(basis).resolve()
    stamp = result_stamp(model)
    saved = getattr(app, "_preview_model", None)
    if stamp is not None and isinstance(saved, tuple):
        cached_path, cached_stamp, previous_expected, digest = saved
        if (
            model == cached_path
            and stamp == cached_stamp
            and expected in (previous_expected, digest)
        ):
            return digest
    digest = model_checksum(basis, expected=expected)
    if app is not None:
        app._preview_model = (
            (model, stamp, expected, digest)
            if stamp is not None and result_stamp(model) == stamp
            else None
        )
    return digest


def _opened_model_identity(run: dict, basis: Path, *, app=None) -> str:
    expected = run.get("basis_sha256")
    actual = _preview_model_digest(app, basis, expected)
    if expected and actual != expected:
        try:
            _opened_network_model(app, basis, digest=actual)
        except (ValueError, OSError, sqlite3.Error) as error:
            raise ValueError(
                f"De inhoud van het afwateringsmodel is gewijzigd of beschadigd: {basis}"
            ) from error
        run["previous_model_sha256"] = expected
    return actual


def _check_bound_model(run: dict, basis: Path, *, app=None) -> str:
    expected = run.get("basis_sha256")
    digest = (
        _preview_model_digest(app, basis, expected)
        if app is not None
        else model_checksum(basis, expected=expected)
    )
    if expected not in (None, digest):
        raise ValueError(
            "De inhoud van het afwateringsmodel is gewijzigd. Kies run.toml van de oorspronkelijke run of begin een nieuwe run."
        )
    return digest


def _run_path(values: dict) -> Path:
    run = values["run"]
    production = values["production"]
    name = run.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError("Geef de run een naam.")
    validate_run_options(name, resume=False, overwrite=False)
    root = _product_run_root(production.get("output_root"))
    if run.get("basis"):
        basis = Path(run["basis"]).resolve()
        model = model_file(basis)
        if run.get("basis_scope"):
            scope = run["basis_scope"]
        elif uses_standalone_model(basis, run.get("basis_sha256")):
            scope = read_model(model).scope
        else:
            scope = basis_metadata(basis).get("scope") or basis.parent.name
    else:
        scope = _scope(area_arguments(production))
    if (
        not isinstance(scope, str)
        or scope in {"", ".", ".."}
        or scope.endswith((" ", "."))
        or any(ord(char) < 32 or char in '/\\:<>|?*"' for char in scope)
        or Path(scope).name != scope
    ):
        raise ValueError("Het gebied heeft geen geldige mapnaam.")
    target = root / scope / name / "run.toml"
    if not target.is_relative_to(root) or target.resolve() != target:
        raise ValueError("Deze runmap verwijst naar een andere locatie.")
    return target


def _drawing_name(coordinates: list) -> str:
    encoded = json.dumps(coordinates, allow_nan=False, separators=(",", ":")).encode()
    return f"gebied-{hashlib.sha256(encoded).hexdigest()[:16]}.gpkg"


@contextmanager
def _stage_drawing(values: dict) -> Iterator[dict]:
    drawing = values.get("drawing")
    if not drawing or values["run"].get("basis"):
        yield values
        return
    with TemporaryDirectory() as temp:
        stage = Path(temp) / _drawing_name(drawing)
        save_polygon(drawing, stage)
        yield values | {
            "production": values["production"]
            | {
                "drawing_saved": True,
                "area_file": str(stage),
                "area_layer": "gebied",
            }
        }


def _publish_drawing(values: dict, folder: Path, *, private: bool = False) -> dict:
    production = values["production"]
    if not production.get("drawing_saved") or values["run"].get("basis"):
        return values
    stage = Path(production["area_file"])
    target = folder / stage.name
    check_local_path(target)
    if private:
        if copy_package(stage, target) != package_identity(stage):
            raise ValueError("De tekening is gewijzigd tijdens het kopiëren.")
    elif stage != target and not target.exists():
        with TemporaryDirectory(dir=folder) as spool:
            staged = Path(spool) / target.name
            copy_package(stage, staged)
            if os.name == "nt":
                staged.rename(target)
            else:
                target.hardlink_to(staged)
    if not private and _scope(
        area_arguments(production | {"area_file": str(target)})
    ) != _scope(area_arguments(production)):
        raise ValueError("Het opgeslagen gebied komt niet overeen met de tekening.")
    updates = {
        "file": str(target),
        "layer": "gebied",
        "layers": ["gebied"],
        "saved": True,
        "savedOutline": values.get("drawing_outline"),
    }
    run = values["run"]
    result = values | {
        "run": run | {"area": (run.get("area") or {}) | updates},
        "production": production | {"area_file": str(target)},
    }
    if "draft_run" in values:
        draft = values["draft_run"]
        result["draft_run"] = draft | {"area": (draft.get("area") or {}) | updates}
    return result


def _relocate_drawing(form: dict, staged: Path, folder: Path) -> None:
    """Bewaar het definitieve pad van de privé voorbereide tekening."""
    production = form["production"]
    if not production.get("drawing_saved"):
        return
    physical = Path(production["area_file"])
    if physical.parent != staged:
        return
    logical = str(folder / physical.name)
    production["area_file"] = logical
    run = form["run"]
    if (area := run.get("area")) and area.get("file") == str(physical):
        run["area"] = area | {"file": logical}


def _run_values(values: dict) -> dict:
    # The run file must remain portable if its parent directory is moved.
    run = {
        key: value
        for key, value in values.get("draft_run", values["run"]).items()
        if key
        not in {
            "run_file",
            "run_script",
            "run_directory",
            "saved_at",
            "name_locked",
            "draft_revision",
            "previous_model_sha256",
        }
    }
    if "brand" in run:
        run["brand"] = {
            key: value
            for key, value in run["brand"].items()
            if key in {"iso", "layers", "own"}
        }
    if "sets" in run.get("analyses", {}):
        sets = []
        for settings in run["analyses"]["sets"]:
            name = settings.get("name", "")
            digest = hashlib.sha256(name.casefold().encode()).hexdigest()
            sets.append(settings | {"id": settings.get("id") or f"set-{digest}"})
        run["analyses"] = run["analyses"] | {"sets": sets}
    return {
        "run": run,
        "production": dict(values.get("production", {})),
        "when": values.get("when", ""),
        "datastore": os.environ.get("WATERLAGEN_DATASTORE"),
    }


def _write_distribution(path: Path, run: dict) -> None:
    # Het concept in run.toml blijft leidend voor onvolledige regels.
    scenarios = [
        scenario
        for scenario in run["scenarios"]
        if scenario["code"] not in {"alles_open", "inlaten_dicht"}
    ]
    drainage_input.save_input(
        path,
        run | {"source": None, "scenarios": scenarios, "removedPointCodes": []},
        draft=True,
    )


def _same_distribution(run: dict, saved: dict) -> bool:
    return (
        run.get("points", []) == saved.get("points", [])
        and run.get("groups", []) == saved.get("groups", [])
        and [(row["code"], row.get("factor")) for row in run.get("scenarios", [])]
        == [(row["code"], row.get("factor")) for row in saved.get("scenarios", [])]
    )


def _prepare_distribution(target: Path, run: dict, calculation: dict | None) -> str:
    """Maak en valideer de GeoPackage op een kort pad vóór publicatie."""
    with TemporaryDirectory() as temp:
        source = Path(temp) / "w.gpkg"
        _write_distribution(source, run)
        if calculation is not None:
            _validate_distribution(calculation | {"source": str(source)})
        return copy_package(source, target)


def _commit_run(
    target: Path,
    form: dict,
    run_input: dict,
    folder: Path,
    metadata: dict,
    old: dict,
    *,
    overwrite: bool,
    calculation: dict | None,
) -> Path | None:
    """Publiceer de lokale invoer en gebruik run.toml als laatste schrijfactie."""
    run = form["run"]
    package = target.with_name(RUN_DISTRIBUTION)
    owned = old.get("metadata", {}).get("waterverdeling", {})
    expected = (
        owned.get("sha256")
        if isinstance(owned, dict)
        and owned.get("bestand") == package.name
        and old["run"].get("source") == package.name
        else None
    )
    has_input = bool(run_input.get("points") or run_input.get("groups"))
    if package.is_symlink() or package.exists() and expected is None:
        raise ValueError(f"{package} hoort niet bij deze run. Begin een nieuwe run.")
    if expected and (
        not package.is_file() or package_identity(package, expected) != expected
    ):
        raise ValueError(
            f"{package} is gewijzigd of ontbreekt. "
            "Herstel het oorspronkelijke bestand voordat je deze run opslaat."
        )

    run.update(
        source=package.name if has_input else None,
        wvOwned=has_input,
        wvSaved=True,
        wvFile=package.name,
    )
    run.pop("removedPointHistory", None)
    run.pop("removedPointCodes", None)
    for collection, name in (
        ("points", "code"),
        ("groups", "name"),
        ("scenarios", "code"),
    ):
        if has_input and collection in run:
            run[collection] = [row | {"original": row[name]} for row in run[collection]]
    reuse = bool(expected and has_input and _same_distribution(run, old["run"]))
    if reuse and calculation is None:
        # Ook bij alleen een naamswijziging schrijft Opslaan het nieuwe formaat.
        with closing(
            sqlite3.connect(package.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            reuse = any(
                row[1] == "regel"
                for row in db.execute("PRAGMA table_info(inlaten_doorlaten)")
            )
    if expected and not reuse:
        check_writable_package(
            package, "Starten" if calculation is not None else "Opslaan"
        )
    if not overwrite:
        if has_input:
            digest = _prepare_distribution(package, run_input, calculation)
            metadata["waterverdeling"] = {"bestand": package.name, "sha256": digest}
        content = drainage_runfile.encode_run(folder, form, metadata)
        drainage_runfile.write_form(target, content, overwrite=False)
        return package if has_input else None
    if reuse:
        if calculation is not None:
            _validate_distribution(calculation | {"source": str(package)})
        metadata["waterverdeling"] = owned
        content = drainage_runfile.encode_run(folder, form, metadata)
        drainage_runfile.write_form(target, content, overwrite=overwrite)
        return package
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as temp:
        staged = Path(temp) / package.name
        backup = Path(temp) / "vorige.gpkg"
        digest = None
        if has_input:
            digest = _prepare_distribution(staged, run_input, calculation)
            metadata["waterverdeling"] = {"bestand": package.name, "sha256": digest}
        content = drainage_runfile.encode_run(folder, form, metadata)
        if expected:
            backup.hardlink_to(package)
        if has_input:
            drainage_input.publish_input(staged, package, expected)
        elif expected:
            if package_identity(package, expected) != expected:
                raise ValueError(f"{package} is intussen gewijzigd.")
            package.unlink()
        try:
            drainage_runfile.write_form(target, content, overwrite=overwrite)
        except (OSError, ValueError):
            if digest and package.is_file() and package_identity(package) == digest:
                if expected:
                    drainage_input.publish_input(backup, package, digest)
                else:
                    package.unlink()
            elif expected and not has_input and not package.exists():
                drainage_input.publish_input(backup, package, None)
            raise
    return package if has_input else None


def _name_locked(path: Path, form: dict) -> bool:
    """Een oude startvlag of alleen een run.json is geen bewijs van voltooiing."""
    return is_completed_basis(path.parent) or (
        bool(form["run"].get("basis"))
        and (
            has_selection(path.parent)
            or (
                form["run"].get("basis_local")
                and (path.parent / MODEL_FILENAME).is_file()
                and form["run"].get("basis_sha256")
                and not (path.parent / "run.json").exists()
            )
        )
    )


def _check_run_name(values: dict, target: Path) -> None:
    """Een naam hoort bij één run binnen hetzelfde gebied, ook bij oude labels."""
    run = values.get("draft_run", values["run"])
    previous = Path(run["run_file"]) if run.get("run_file") else None
    if (
        previous is not None
        and previous == target
        and previous.parent.name == target.parent.name
    ):
        return
    duplicate = f"De naam ‘{target.parent.name}’ bestaat al in dit gebied. Kies een andere naam."
    if target.parent.exists() and previous != target:
        raise ValueError(duplicate)
    if not target.parent.parent.is_dir():
        return
    name = target.parent.name.casefold()
    for folder in target.parent.parent.iterdir():
        if folder / "run.toml" == previous:
            continue
        if folder.name.casefold() == name:
            raise ValueError(duplicate)
    # Voorheen had een run een vrij label naast een automatisch gegenereerde ID.
    for path, form in drainage_runfile.iter_runs(
        target.parent.parent, "run-*/run.toml"
    ):
        if (
            path != previous
            and (form["run"].get("label") or "").strip().casefold() == name
        ):
            raise ValueError(duplicate)


def _rename_draft(
    previous: Path,
    target: Path,
    values: dict,
    basis: Path | None,
    calculation: dict | None,
) -> dict:
    """Verplaats alleen het geopende concept. Herstel de map bij een schrijffout."""
    run = values.get("draft_run", values["run"])

    def checked_draft(path: Path) -> dict:
        if drainage_input.checksum(path) != run.get("draft_revision"):
            raise ValueError("Het concept is intussen gewijzigd. Open de run opnieuw.")
        form = drainage_runfile.read_form(path)
        if form["kind"] != "run" or form["run"]["name"] != previous.parent.name:
            raise ValueError("De runmap hoort niet bij dit concept.")
        if _name_locked(path, form):
            raise ValueError(
                "De naam staat vast sinds de eerste berekening. Kies Nieuwe run."
            )
        return form

    if (
        previous.name != "run.toml"
        or previous.resolve() != previous
        or previous.parent.parent != target.parent.parent
    ):
        raise ValueError(
            "Open het oorspronkelijke concept in de datastore om het te hernoemen."
        )
    for marker in (".run.guard", ".run.lock"):
        check_local_path(previous.parent / marker)
    with production_lock(previous.parent):
        checked_draft(previous)
        from .drainage_restart import archive_interrupted, interrupted_revision

        if revision := interrupted_revision(previous.parent):
            archive_interrupted(previous.parent, revision)
    # Op Windows moeten ook de eigen bestandshandles dicht zijn bij een mapverplaatsing.
    drainage_runfile.rename_run_directory(previous.parent, target.parent)
    try:
        with production_lock(target.parent):
            old = checked_draft(target)
            # Een hernoemd concept heeft geen uitvoer meer in de vorige map.
            for field in (
                "basis_result",
                "basis_production",
                "basis_brand",
                "basis_extra_goals",
                "restart_manifest",
            ):
                old.get("metadata", {}).pop(field, None)
            updated = values | {
                "production": dict(values["production"]),
                "run": dict(values["run"]),
            }
            _relocate_drawing(updated, previous.parent, target.parent)
            if "draft_run" in values:
                updated["draft_run"] = values["draft_run"] | {
                    "area": updated["run"].get("area", {})
                }
            return _write_run(
                target,
                updated,
                old,
                basis=basis,
                calculation=calculation,
                save_as=False,
            )
    except BaseException:
        drainage_runfile.rename_run_directory(target.parent, previous.parent)
        raise


def _save_run(
    values: dict, *, basis: Path | None = None, calculation: dict | None = None
) -> dict:
    form = _run_values(values)
    target = _run_path(form)
    from .drainage_remove_run import PENDING

    if (target.parent / PENDING).is_file():
        raise ValueError("De vorige verwijdering van deze run is nog niet hersteld.")
    previous_run = values.get("draft_run", values["run"])
    previous = previous_run.get("run_file")
    same_run = previous and Path(previous) == target
    save_as = bool(values.get("save_as"))
    if (
        not save_as
        and not form["run"].get("basis")
        and form["production"].get("run_id", form["run"]["name"]) != form["run"]["name"]
    ):
        raise ValueError("De run-ID komt niet overeen met de runnaam.")
    if save_as and same_run:
        raise ValueError("Kies een andere naam voor de nieuwe run.")
    if not save_as:
        if (
            previous
            and previous_run.get("draft_revision")
            and not Path(previous).is_file()
        ):
            raise ValueError("De runmap is intussen verplaatst. Open de run opnieuw.")
        if previous and Path(previous).parent.name != target.parent.name:
            source = Path(previous)
            if source.is_file() and _name_locked(
                source, drainage_runfile.read_form(source)
            ):
                raise ValueError(
                    "De naam staat vast sinds de eerste berekening. Kies Nieuwe run."
                )
            if (
                source.parent.parent == target.parent.parent
                and source.name == "run.toml"
            ):
                _check_run_name(values, target)
                return _rename_draft(source, target, values, basis, calculation)
        if not same_run:
            _check_run_name(values, target)
    overwrite = bool(same_run and target.is_file())
    if overwrite:
        _owned_run_form(target)
        for marker in (".run.guard", ".run.lock"):
            check_local_path(target.parent / marker)
        with production_lock(target.parent):
            return _write_run(
                target,
                values,
                _owned_run_form(target),
                basis=basis,
                calculation=calculation,
                save_as=save_as,
            )
    with drainage_runfile.initialize_run(target.parent) as staged:
        saved = _write_run(
            target,
            values,
            {},
            basis=basis,
            calculation=calculation,
            save_as=save_as,
            staged=staged,
        )
    for marker in (".run.guard", ".run.lock"):
        check_local_path(target.parent / marker)
    with production_lock(target.parent):
        current = _owned_run_form(target)
        if current.get("metadata", {}).get("run_owner") != saved["run_owner"]:
            raise ValueError("Deze map hoort bij een andere run.")
        validate_runmaker_revision(target.parent, saved["config_sha256"])
        if saved["waterverdeling"] and _local_distribution(target, current) is None:
            raise ValueError("De waterverdeling is intussen gewijzigd.")
        if current["run"].get("basis_sha256"):
            _check_bound_model(current["run"], Path(current["run"]["basis"]))
        production = current["production"]
        if production.get("drawing_saved") and not current["run"].get("basis"):
            check_local_path(Path(production["area_file"]))
            if _scope(area_arguments(production)) != target.parent.parent.name:
                raise ValueError(
                    "Het opgeslagen gebied komt niet overeen met de tekening."
                )
    return saved


def _owned_run_form(path: Path) -> dict:
    check_local_path(path)
    form = drainage_runfile.read_form(path)
    if form["kind"] != "run" or form["run"]["name"] != path.parent.name:
        raise ValueError("Deze map hoort bij een andere run. Kies een vrije runnaam.")
    return form


def _write_run(
    target: Path,
    values: dict,
    old: dict,
    *,
    basis: Path | None,
    calculation: dict | None,
    save_as: bool,
    staged: Path | None = None,
) -> dict:
    physical = target if staged is None else staged / target.name
    values = _publish_drawing(values, physical.parent, private=staged is not None)
    form = _run_values(values)
    run = form["run"]
    old_metadata = old.get("metadata", {})
    saved_at = datetime.now(UTC).isoformat()
    metadata = {
        "saved_at": saved_at,
        "created_at": old_metadata.get("created_at")
        or old_metadata.get("saved_at")
        or saved_at,
        "run_owner": old_metadata.get("run_owner") or uuid4().hex,
    }
    if (
        old
        and _name_locked(target, old)
        and run.get("label", "") != old["run"].get("label", "")
    ):
        raise ValueError(
            "De naam staat vast sinds de eerste berekening. Kies Nieuwe run."
        )
    copied_basis = None
    if save_as:
        run["wvOwned"] = False
        run["basis_local"] = False
        previous = values.get("draft_run", values["run"]).get("run_file")
        if not run.get("basis") and previous:
            source = Path(previous).resolve()
            if source.name == "run.toml" and source.is_file():
                source_form = drainage_runfile.read_form(source)
                copied_basis = _completed_basis(
                    source_form | {"run": run, "production": form["production"]}
                )
                if copied_basis:
                    run["basis"] = str(copied_basis)
                    run["basis_scope"] = target.parent.parent.name
                    form["when"] = "analyse"
        if form["production"]:
            form["production"]["run_id"] = run["name"]
    if run.get("basis") and (
        copied_basis
        or uses_standalone_model(Path(run["basis"]), run.get("basis_sha256"))
    ):
        model = Path(run["basis"]).resolve()
        previous = old.get("run", {})
        previous_digest = previous.get("basis_sha256")
        previous_model = model_file(
            Path(previous.get("basis") or target.parent)
        ).resolve()
        if previous_digest and (
            not run.get("basis_sha256") or previous_model != model_file(model)
        ):
            run["basis_sha256"] = previous_digest
        run["basis_sha256"] = _check_bound_model(run, model)
        if previous_digest and calculation is None:
            # Opslaan mag de invoer bewaren terwijl de kaart nog op het vorige model berust.
            run["basis_sha256"] = previous_digest
        if (
            not copied_basis
            and read_model(model_file(model)).scope != target.parent.parent.name
        ):
            raise ValueError(
                "Het gebied uit het model komt niet overeen met deze runmap."
            )
        run["basis_scope"] = target.parent.parent.name
    if basis is not None and (not run.get("basis") or run.get("basis_local")):
        if revision := values.get("restart_manifest"):
            metadata["restart_manifest"] = revision
        metadata["basis_result"] = str(basis.resolve())
        metadata["basis_production"] = form["production"]
        metadata["basis_brand"] = run.get("brand", {})
        if goals := extra_goal_identity(form["production"]):
            metadata["basis_extra_goals"] = goals
    elif old:
        for key in (
            "basis_result",
            "basis_production",
            "basis_brand",
            "basis_extra_goals",
            "restart_manifest",
        ):
            if key in old_metadata:
                metadata[key] = old_metadata[key]
    if staged is not None:
        _relocate_drawing(form, staged, target.parent)
    distribution = _commit_run(
        physical,
        form,
        values["run"],
        target.parent,
        metadata,
        old,
        overwrite=bool(old),
        calculation=calculation,
    )
    result = {
        "path": str(target),
        "run_file": str(target),
        "run_directory": str(target.parent),
        "run_id": run["name"],
        "run_owner": metadata["run_owner"],
        "config_sha256": drainage_input.checksum(physical),
        "saved_at": metadata["saved_at"],
        "started": False,
        "waterverdeling": str(target.with_name(distribution.name))
        if distribution
        else None,
    }
    if run.get("area", {}).get("saved"):
        result["area"] = run["area"]
    if copied_basis:
        result["completed_basis"] = str(copied_basis)
    for key in ("basis_sha256", "basis_scope", "basis_local"):
        if key in run:
            result[key] = run[key]
    return result


def _same_saved_basis_settings(values: dict, metadata: dict) -> bool:
    production = values["production"]
    previous = metadata.get("basis_production", {})
    try:
        return (
            (production.get("output_root") or "") == (previous.get("output_root") or "")
            and same_basis_settings(production, previous)
            and brand_config(values["run"].get("brand", {}))
            == brand_config(metadata.get("basis_brand", {}))
        )
    except (OSError, TypeError, ValueError, KeyError):
        return False


def _matches_started_basis(values: dict, metadata: dict) -> bool:
    if not _same_saved_basis_settings(values, metadata):
        return False
    try:
        goals = extra_goal_identity(values["production"])
        if "basis_extra_goals" in metadata:
            return metadata["basis_extra_goals"] == goals
        if goals is None:
            return True
        path = Path(metadata["basis_result"]) / "run.json"
        actual = json.loads(path.read_text(encoding="utf-8-sig"))
        return actual["parameters"].get(EXTRA_GOALS) == goals
    except (OSError, TypeError, ValueError, KeyError):
        return False


def _execution_values(values: dict) -> dict:
    """Hergebruik stap 1 alleen als de ingestelde invoer nog overeenkomt."""
    values = values.copy()
    values.pop("restart_manifest", None)
    run = values["run"]
    run_file = run.get("run_file")
    if run.get("basis") or not run_file:
        return values
    path = Path(run_file).resolve()
    if not path.is_file():
        return values
    if _run_path(values) != path:
        return values
    previous = drainage_runfile.read_form(path).get("metadata", {})
    basis_result = previous.get("basis_result")
    if not basis_result:
        return values
    basis = Path(basis_result)
    production = values["production"]
    # Starten bewaart het formulier al vóór de productie een run.json maakt.
    # Een afgebroken start zonder uitvoer is nog steeds een bewerkbaar concept.
    if basis == path.parent and is_runmaker_draft(basis):
        return values | {
            "production": production | {"run_id": basis.name, "run_mode": "new"}
        }
    same = _matches_started_basis(values, previous)
    if basis == path.parent and (not same or previous.get("restart_manifest")):
        from .drainage_restart import interrupted_revision

        if run_is_locked(basis):
            raise ValueError(
                "De afwateringseenheden worden nog berekend. Wacht tot de berekening stopt."
            )
        revision = interrupted_revision(basis)
        if revision and (not same or revision == previous.get("restart_manifest")):
            return values | {
                "restart_manifest": revision,
                "production": production | {"run_id": basis.name, "run_mode": "resume"},
            }
    if same:
        complete = is_completed_basis(basis)
        available = _available_scenarios(run)
        if complete and (
            has_selection(basis)
            or run.get("analyses", {}).get("upstream")
            or run.get("analyses", {}).get("sets")
            or run.get("analyses", {}).get("subareas")
            or any(
                scenario.get("calc") and scenario["code"] in available
                for scenario in run.get("scenarios", [])
            )
        ):
            return values | {
                "run": run | {"basis": str(basis), "basis_local": True},
                "when": "analyse",
            }
        updates = {"run_id": basis.name}
        if complete or (
            (basis / "run.json").is_file()
            and production.get("run_mode") not in {"resume", "overwrite"}
        ):
            updates["run_mode"] = "resume"
    elif (
        values.get("managed")
        or "draft_run" in values
        or run.get("label") == run["name"]
    ):
        # De interactieve Runmaker gebruikt de gekozen naam. Alleen oude losse
        # opdrachten mogen nog automatisch een afzonderlijke editie aanmaken.
        raise ValueError(
            "Open stap 1 en kies ‘Aanpassen in een nieuwe run…’ om de berekende "
            "afwateringseenheden te wijzigen."
        )
    else:
        edition = hashlib.sha256(
            json.dumps(
                [str(basis), production, run.get("brand")], sort_keys=True
            ).encode()
        ).hexdigest()[:16]
        run_id = f"run-{edition}"
        updates = {"run_id": run_id, "run_mode": "new"}
        copied_run = run | {"name": run_id, "run_file": None}
        values = values | {"run": copied_run}
        if "draft_run" in values:
            values["draft_run"] = values["draft_run"] | {
                "name": run_id,
                "run_file": None,
            }
    return values | {"production": production | updates}


def _completed_basis(form: dict) -> Path | None:
    basis = form["run"].get("basis")
    metadata = form.get("metadata", {})
    if not basis and _matches_started_basis(form, metadata):
        basis = metadata.get("basis_result")
    if isinstance(basis, str) and basis:
        path = Path(basis)
        if form["run"].get("basis"):
            try:
                _check_bound_model(form["run"], path)
                return path
            except ValueError:
                return None
        if is_completed_basis(path):
            return path
    return None


def _basis_progress(form: dict, *, summary: bool = False) -> dict[str, str]:
    """Lees de uitkomst van de laatst gestarte basisberekening."""
    metadata = form.get("metadata", {})
    basis = metadata.get("basis_result")
    if not basis or form["run"].get("basis"):
        return {}
    if not summary and not _same_saved_basis_settings(form, metadata):
        return {"status": "gewijzigd"}
    try:
        manifest = json.loads(
            (Path(basis) / "run.json").read_text(encoding="utf-8-sig")
        )
    except (OSError, ValueError):
        return {}
    if not isinstance(manifest, dict):
        return {}
    if manifest.get("status") in {"failed", "running"}:
        if manifest["status"] == "running" and run_is_locked(Path(basis)):
            return {"status": "bezig"}
        from .drainage_basis_stop import production_stop

        return production_stop(
            Path(basis),
            failed=manifest["status"] == "failed",
            error=str(manifest.get("error") or ""),
        )
    if manifest.get("status") == "complete":
        if summary:
            return {}
        if not is_completed_basis(Path(basis)):
            return {
                "status": "mislukt",
                "error": "Het berekende afwateringsmodel ontbreekt.",
            }
        if not _matches_started_basis(form, metadata):
            return {"status": "gewijzigd"}
        return {"status": "voltooid", "path": basis}
    return {}


def _recent_run_key() -> str:
    return f"afwateringseenheden-run:{_product_run_root()}"


def _recent_run() -> Path | None:
    directory = last_directory(_recent_run_key())
    if directory is not None:
        path = directory / "run.toml"
        if (
            path.is_file()
            and not path.is_symlink()
            and not (directory / ".runmaker-verwijdering").is_file()
            and (
                path.resolve().is_relative_to(_product_run_root())
                or path.resolve().is_relative_to(_managed_run_root())
            )
        ):
            return path.resolve()
    return None


def _calculation_time(path: str | Path | None) -> str:
    """Toon de datum van het basisresultaat, ook na opnieuw opslaan."""
    if not path:
        return ""
    source = Path(path)
    model = source if source.suffix.lower() == ".gpkg" else source / MODEL_FILENAME
    if model.is_file():
        try:
            with closing(
                sqlite3.connect(model.resolve().as_uri() + "?mode=ro", uri=True)
            ) as db:
                row = db.execute("SELECT aanmaakdatum FROM metadata LIMIT 1").fetchone()
                if row and row[0]:
                    return str(row[0])
        except (sqlite3.Error, OSError):
            pass  # Een ouder model heeft soms alleen een run.json.
    source = model.parent
    try:
        modified = (source / "run.json").stat().st_mtime
    except OSError:
        return ""
    return datetime.fromtimestamp(modified, UTC).isoformat()


def _run_roots() -> tuple[Path, Path]:
    return _product_run_root(), _managed_run_root()


def _run_mutation_lock():
    """Laat een verwijdering en het bewaren van een verwijzing niet tegelijk lopen."""
    root = _product_run_root().parent
    root.mkdir(parents=True, exist_ok=True)
    return cache_lock(root / "runmaker-runs")


def _run_starting(app, path: Path) -> bool:
    process = getattr(app, "drainage_starts", {}).get(path)
    if process is None:
        return False
    pending = getattr(process, "runmaker_input", None)
    if process.poll() is not None or (
        isinstance(pending, Path) and not pending.exists()
    ):
        app.drainage_starts.pop(path, None)
        return False
    return True


def _list_saved_runs(*, summary: bool = False) -> list[dict]:
    from .drainage_remove_run import PENDING, saved_forms

    rows = []
    for path, form in saved_forms(_run_roots()).items():
        if (path.parent / PENDING).is_file():
            continue
        run = form["run"]
        # De lijst toont de opgeslagen status. Toets de inhoud alleen bij openen.
        analysis = (
            _read_selection(path.parent) if summary else read_selection(path.parent)
        )
        basis = (
            _completed_basis(form) if not run.get("basis") and not analysis else None
        )
        status = _basis_progress(form, summary=True).get("status")
        analyses = run.get("analyses") or {}
        products = []
        if analyses.get("sets") or analyses.get("upstream"):
            products.append("Afwateringsgebieden")
        if analyses.get("subareas"):
            products.append("Afwateringsdeelgebieden")
        if any(
            s.get("calc") and s.get("available", True) for s in run.get("scenarios", [])
        ):
            products.append("Stationaire afvoer")
        rows.append(
            {
                "products": products,
                "calculated_at": _calculation_time(run.get("basis") or basis),
                "path": str(path),
                "run_file": str(path),
                "run_directory": str(path.parent),
                "name": run["name"],
                "label": run.get("label", ""),
                "scope": (run.get("area") or {}).get("label")
                or run.get("basis_scope", ""),
                "area_key": path.parent.parent.name,
                "saved_at": form.get("metadata", {}).get("saved_at", ""),
                "status": status
                or (
                    "complete"
                    if analysis.get("status") == "voltooid"
                    or (
                        not analysis
                        and (basis or run.get("basis"))
                        and not run.get("basis_source_name")
                    )
                    else "draft"
                ),
                "analysis_status": analysis.get("status"),
                "running": run_is_locked(path.parent),
            }
        )
    return sorted(rows, key=lambda row: row["saved_at"], reverse=True)


def _choose_model_run(app, root: Path) -> tuple[Path, str] | None:
    """Lees de afwateringseenheden die de gekozen bronrun aanwijst."""
    selected = app.dialogs.open(
        "Kies run.toml van de bronrun",
        "run.toml",
        initialdir=root / "afwateringseenheden",
    )
    if selected is None:
        return None
    if selected.name.casefold() != "run.toml":
        raise ValueError(
            "Kies run.toml van de run met de berekende afwateringseenheden."
        )
    form = drainage_runfile.read_form(selected)
    if form["kind"] != "run":
        raise ValueError("Kies run.toml van een opgeslagen run.")
    model = _completed_basis(form)
    if model is None:
        raise ValueError(
            "Deze run heeft geen bruikbare afwateringseenheden. "
            "Controleer of ze zijn berekend en of het model nog aanwezig en ongewijzigd is."
        )
    run = form["run"]
    if not run.get("basis") and run.get("basis_sha256"):
        _check_bound_model(run, model)
    return model, run.get("basis_source_name") or run.get("label") or run["name"]


def _running_analysis(directory: Path, saved: dict) -> dict | None:
    """Lees tijdens het schrijven alleen de voortgang van een actieve run."""
    if saved.get("status") == "bezig" and run_is_locked(directory):
        return {"status": "bezig", "revisie": saved.get("revisie")}
    return None


def _open_run(app, values: dict) -> dict:
    root = _product_run_root()
    if values.get("path"):
        path = Path(values["path"]).resolve()
        if path.name != "run.toml" or (
            not path.is_relative_to(root)
            and not path.is_relative_to(_managed_run_root())
            and path.parent != getattr(app, "drainage_run_directory", None)
            and path != _recent_run()
        ):
            raise ValueError("Dit bestand staat niet in de lijst van opgeslagen runs.")
    else:
        path = app.dialogs.open("Run openen", "*.toml", initialdir=root)
    if path is None:
        return {"cancelled": True}
    if path.suffix.casefold() == ".gpkg":
        raise ValueError("Kies run.toml om een run te openen.")
    from .drainage_remove_run import PENDING

    if (path.parent / PENDING).is_file():
        raise ValueError("De vorige verwijdering van deze run is nog niet hersteld.")
    form = drainage_runfile.read_form(path)
    run = form["run"]
    # Oudere runbestanden hebben dezelfde laagkeuzes plus een verwijzing naar het
    # losse bestand. Alleen de ingebedde keuzes zijn nog uitvoerbaar.
    for container, key in (
        (form["production"], "extra_options"),
        (run, "importedOptions"),
    ):
        options = container.get(key, [])
        if any(option["flag"] == "brandlagen-config" for option in options):
            if "brand" not in run:
                run["reopenWarning"] = (
                    "Kies de brandlagen opnieuw. Het oude losse brandlagenbestand "
                    "kan niet worden gebruikt."
                )
            container[key] = [
                option for option in options if option["flag"] != "brandlagen-config"
            ]
    if "brand" in run:
        for key in ("file", "saved", "loaded"):
            run["brand"].pop(key, None)
    run.update(
        name_locked=_name_locked(path, form),
        draft_revision=drainage_input.checksum(path),
        run_file=str(path),
        run_directory=str(path.parent),
        saved_at=form.get("metadata", {}).get("saved_at"),
        wvOwned=False,
    )
    if form["kind"] == "run" and form.get("metadata", {}).get("waterverdeling"):
        package = _local_distribution(path, form)
        if package is not None:
            run.update(source=str(package), wvOwned=True)
        else:
            warning = "De waterverdeling in deze runmap ontbreekt of is gewijzigd. De invoer uit run.toml is geladen."
            run.update(
                source=None,
                wvSaved=False,
                reopenWarning=" ".join(
                    filter(None, (run.get("reopenWarning"), warning))
                ),
            )
    # Een voltooid eigen model blijft beschikbaar als de oorspronkelijke
    # puntenlaag later wijzigt of niet meer op deze computer staat.
    local_model = (
        not run.get("basis")
        and form.get("metadata", {}).get("basis_result") == str(path.parent)
        and is_completed_basis(path.parent)
    )
    if run.get("basis"):
        basis = Path(run["basis"])
    else:
        basis = path.parent if local_model else _completed_basis(form)
    defer_network = bool(
        values.get("path")
        and values.get("defer_network")
        and basis
        and model_file(basis).is_file()
    )
    known = getattr(app, "_preview_model", None)
    verify_now = not defer_network or (
        isinstance(known, tuple) and basis and known[0] == model_file(basis).resolve()
    )
    if defer_network:
        form["deferred_network"] = True
        form["deferred_model_validation"] = not verify_now
    if basis and not run.get("basis"):
        form["completed_basis"] = str(basis)
        run.update(basis_local=True, basis_scope=path.parent.parent.name)
        if verify_now:
            run["basis_sha256"] = _opened_model_identity(run, basis, app=app)
    if run.get("basis"):
        from .drainage_remove_run import MARKER

        directory = model_file(Path(run["basis"])).parent
        form["basis_source_removed"] = (directory / MARKER).is_file()
        try:
            if verify_now:
                run["basis_sha256"] = _opened_model_identity(
                    run, Path(run["basis"]), app=app
                )
        except ValueError as error:
            run["basisError"] = str(error)
            directory = model_file(Path(run["basis"])).parent
            if directory != path.parent and not directory.exists():
                name = run.get("basis_source_name") or directory.name
                run["basis_source_name"] = name
                run["basisError"] = (
                    f"De afwateringseenheden komen uit run {name}. Die map is niet gevonden."
                )
                form["missing_basis_directory"] = str(directory)
    # Een import neemt geen resultaten over. Bij heropenen kan de kaart
    # alvast worden geladen terwijl de browser de controle apart opvraagt.
    if values.get("path"):
        if values.get("defer_results"):
            saved = _read_selection(path.parent)
            if saved:
                form["analysis_progress"] = _running_analysis(path.parent, saved) or {
                    "status": "controleren"
                }
        elif progress := read_selection(path.parent):
            form["analysis_progress"] = progress
    if path.is_relative_to(_managed_run_root()):
        form["legacy_location"] = True
    if local_model:
        form["basis_progress"] = {"status": "voltooid", "path": str(path.parent)}
    elif progress := _basis_progress(form):
        form["basis_progress"] = progress
    form["calculated_at"] = _calculation_time(
        run.get("basis") or form.get("basis_progress", {}).get("path")
    )
    if not values.get("path"):
        # Ook een handmatig gekozen bron binnen de datastore blijft ongewijzigd.
        return _import_run(form, path, basis)
    app.drainage_run_directory = path.parent.resolve()
    if path.name == "run.toml":
        remember_directory(_recent_run_key(), path.parent.resolve())
    return form


def _import_run(form: dict, path: Path, basis: Path | None) -> dict:
    """Maak de invoer los van de bronmap. Alleen het model blijft een verwijzing."""
    run = form["run"]
    form["imported_from"] = str(path)
    if path.resolve().is_relative_to(_product_run_root()):
        form["imported_area_key"] = path.parent.parent.name
    elif (
        basis is None
        and not run.get("basis")
        and form["production"].get("mode") == "bounds"
    ):
        form["imported_area_key"] = _scope(area_arguments(form["production"]))
    for key in (
        "run_file",
        "run_directory",
        "saved_at",
        "draft_revision",
        "outputRoot",
    ):
        run.pop(key, None)
    for key in ("metadata", "basis_progress", "analysis_progress", "legacy_location"):
        form.pop(key, None)
    form["production"].pop("output_root", None)
    run.update(name_locked=False, wvOwned=False, status="nieuw")
    form["production"]["run_id"] = run["name"]
    if basis is not None or run.get("basis"):
        # De basis kan ook uitsluitend in metadata.basis_result staan.
        if basis is not None:
            run["basis"] = str(basis)
        run["basis_local"] = False
        run.setdefault("basis_source_name", run.get("label") or run["name"])
        form["when"] = "analyse"
    else:
        form["when"] = "hervatten"
    return form


def _basis_list(bases: list[dict]) -> list[dict]:
    rows = []
    for base in bases:
        path = Path(base["path"]).resolve()
        if not (path / "afwateringseenheden.gpkg").is_file():
            continue
        try:
            modified = (path / "run.json").stat().st_mtime
        except OSError:
            continue
        rows.append(
            base
            | {
                "status": "complete",
                "run_directory": str(path),
                "saved_at": datetime.fromtimestamp(modified, UTC).isoformat(),
            }
        )
    return sorted(rows, key=lambda row: row["saved_at"], reverse=True)


def _powershell_run(commands: list[str], project: Path) -> str:
    lines = [
        "$ErrorActionPreference = 'Stop'",
        "$previousDatastore = $env:WATERLAGEN_DATASTORE",
        f"Push-Location -LiteralPath {quote(str(project.resolve()))}",
        "try {",
    ]
    if datastore := os.environ.get("WATERLAGEN_DATASTORE"):
        lines.append(f"    $env:WATERLAGEN_DATASTORE = {quote(datastore)}")
    for command in commands:
        lines.extend(
            [
                f"    {command}",
                "    if ($LASTEXITCODE -ne 0) {",
                '        throw "Pixi-opdracht gestopt met foutcode $LASTEXITCODE."',
                "    }",
            ]
        )
    lines.extend(["} finally {", "    Pop-Location"])
    lines.extend(["    $env:WATERLAGEN_DATASTORE = $previousDatastore", "}", ""])
    return "\n".join(lines)


def _require_confirmed_area(values: dict) -> None:
    if not values["run"].get("basis") and not values.get("area_confirmed"):
        raise ValueError("Kies en bevestig het gebied.")


def _local_distribution(config: Path, saved: dict) -> Path | None:
    source = config.with_name(RUN_DISTRIBUTION)
    metadata = saved.get("metadata", {}).get("waterverdeling")
    try:
        if (
            isinstance(metadata, dict)
            and metadata.get("bestand") == source.name == saved["run"].get("source")
            and source.is_file()
            and not source.is_symlink()
            and package_identity(source, metadata.get("sha256"))
            == metadata.get("sha256")
        ):
            return source.resolve()
    except (OSError, ValueError):
        pass
    return None


def _saved_distribution(run: dict, draft: dict) -> Path | None:
    if run.get("wvSaved") and run.get("run_file"):
        config = Path(run["run_file"])
        if config.is_file():
            saved = drainage_runfile.read_form(config)
            if _same_distribution(draft, saved["run"]):
                return _local_distribution(config, saved)
    return None


def _validate_distribution(run: dict) -> None:
    source = analysis_distribution(run)
    if source is None or not run.get("basis"):
        return
    available = _available_scenarios(run)
    codes = {item["scenario"] for item in area_sets(run)}
    codes.update(
        scenario["code"]
        for scenario in run["scenarios"]
        if scenario.get("calc")
        and scenario["code"] in available
        and _scenario_load_error(scenario) is None
    )
    analyses = run["analyses"]
    if analyses.get("upstream") and analyses.get("scenario") in available:
        codes.add(analyses["scenario"])
    for code in sorted(codes):
        managed_input(source, selection=code)


def _export_run(app, values: dict, path: Path) -> dict:
    from .run_execution import export_run

    snapshot = path.with_suffix(".toml")
    if path.exists() or snapshot.exists():
        raise ValueError("Kies een vrije naam voor het script en de bijbehorende TOML.")
    with _stage_drawing(values) as staged:
        execution = _execution_values(staged)
        destination = _run_path(execution)
        if not execution.get("save_as"):
            _check_run_name(execution, destination)
        if snapshot == destination:
            raise ValueError("Kies een scriptnaam die vrij blijft naast run.toml.")
        if not execution["run"].get("basis"):
            execution = _publish_drawing(execution, path.parent)
    run = execution["run"]
    form = _run_values(execution)
    if run.get("basis") and uses_standalone_model(
        Path(run["basis"]), run.get("basis_sha256")
    ):
        form["run"].update(
            basis=run["basis"],
            basis_local=bool(run.get("basis_local")),
            basis_sha256=_check_bound_model(run, Path(run["basis"])),
            basis_scope=destination.parent.parent.name,
        )
    existing = {}
    if destination.is_file() and run.get("run_file") == str(destination):
        existing = _owned_run_form(destination)
    written = None
    digest = None
    metadata = {
        "run_directory": str(destination.parent),
        "run_owner": existing.get("metadata", {}).get("run_owner") or uuid4().hex,
    }
    if existing and not run.get("basis"):
        metadata["config_sha256"] = drainage_input.checksum(destination)
        if revision := execution.get("restart_manifest"):
            metadata["restart_manifest"] = revision
    try:
        if run.get("points") or run.get("groups"):
            source = _saved_distribution(run, form["run"])
            if source is None:
                source = path.with_name(f"{path.stem}-waterverdeling.gpkg")
                _write_distribution(source, run)
                written = source
                digest = package_identity(source)
                metadata["waterverdeling"] = {"bestand": source.name, "sha256": digest}
            run = run | {"source": str(source), "wvSaved": True}
            form["run"].update(
                source=source.name if written else str(source), wvSaved=True
            )
        _validate_distribution(run)
        _commands(app, execution | {"run": run}, outputs=AnalysisOutputs())
        content = drainage_runfile.encode_form(form, metadata=metadata, snapshot=True)
        export_run(path, app.project, content)
    except (OSError, ValueError):
        if written and written.is_file() and package_identity(written) == digest:
            written.unlink()
        raise
    return {"path": str(path), "snapshot": str(snapshot)}


def _raster_preview(path: Path, area: BaseGeometry | None = None) -> dict:
    """Maak alleen voor de kaart een verkleinde weergave in Web Mercator."""
    import base64
    from io import BytesIO

    import numpy as np
    import rasterio
    from PIL import Image
    from rasterio.transform import from_bounds
    from rasterio.warp import reproject, transform_bounds

    with rasterio.open(path, driver="GTiff") as src:
        from rasterio.errors import WindowError
        from rasterio.features import geometry_window
        from rasterio.windows import Window

        window = Window(0, 0, src.width, src.height)
        if area is not None:
            if area.is_empty:
                return {"error": "Geen raster in dit kaartbeeld."}
            try:
                window = geometry_window(src, [preview_mask(area, src.crs)])
            except WindowError:
                return {"error": "Geen raster in dit kaartbeeld."}
        ratio = min(1.0, 512 / max(window.height, window.width))
        size = (
            max(1, round(window.height * ratio)),
            max(1, round(window.width * ratio)),
        )
        sample = src.read(
            1, window=window, out_shape=size, masked=True, out_dtype="float32"
        ).filled(np.nan)
        extent = transform_bounds(src.crs, 3857, *src.window_bounds(window))
        image = np.full(size, np.nan, dtype="float32")
        reproject(
            sample,
            image,
            src_transform=src.window_transform(window)
            * src.transform.scale(window.width / size[1], window.height / size[0]),
            src_crs=src.crs,
            src_nodata=np.nan,
            dst_transform=from_bounds(*extent, size[1], size[0]),
            dst_crs=3857,
            dst_nodata=np.nan,
        )
    valid = np.isfinite(image)
    if not valid.any():
        return {"error": "Geen afvoerwaarden zichtbaar in het kaartvoorbeeld."}
    low, high = np.percentile(image[valid], [2, 98])
    rgba = np.zeros((*size, 4), dtype=np.uint8)
    shade = np.clip((image[valid] - low) / (high - low if high > low else 1), 0, 1)
    rgba[valid] = np.column_stack(
        (
            135 - 123 * shade,
            225 - 135 * shade,
            240 - 80 * shade,
            np.full_like(shade, 175),
        )
    )
    buffer = BytesIO()
    Image.fromarray(rgba).save(buffer, format="PNG")
    return {
        "bounds": transform_bounds(3857, 4326, *extent),
        "png": base64.b64encode(buffer.getvalue()).decode("ascii"),
    }


def _goal_preview(
    path: Path, layer: str | None, option: str, area: BaseGeometry | None
) -> dict:
    """Pas de limiet voor kaartpunten pas na de gebiedsselectie toe."""
    layer = resolve_goal_layer(path, layer, option)
    info = pyogrio.read_info(path, layer=layer)
    count = int(info["features"])
    if not info["crs"] or count == 0:
        raise ValueError(
            f"{path.name} · {layer}: kies geldige punten met een coördinatenstelsel."
        )
    result = {"path": str(path.resolve()), "layer": layer, "coordinates": []}
    if area is not None and area.is_empty:
        return result
    frame = pyogrio.read_dataframe(
        path,
        layer=layer,
        columns=[],
        mask=preview_mask(area, info["crs"]),
        max_features=GOAL_PREVIEW_LIMIT + 1,
    )
    if not frame.geom_type.eq("Point").all() or frame.geometry.is_empty.any():
        raise ValueError(
            f"{path.name} · {layer}: kies geldige punten met een coördinatenstelsel."
        )
    if len(frame) > GOAL_PREVIEW_LIMIT:
        result["total"] = count if area is None else -1
    result["coordinates"] = get_coordinates(
        frame.iloc[:GOAL_PREVIEW_LIMIT].to_crs(4326).geometry.array
    ).tolist()
    return result


def _hydamo_preview(
    path: Path, *, works_only: bool = False, area: BaseGeometry | None = None
) -> dict:
    """Toon de bronlijnen en kunstwerken zonder een rekennetwerk te bouwen."""
    from .waterlagen_options import _validate_geopackage

    if path.suffix.lower() != ".gpkg" or not path.is_file():
        raise ValueError("Kies een lokaal HyDAMO-GeoPackage.")
    if not works_only:
        _validate_geopackage(path, "eigen-hydamo")
        return preview_lines(
            preview_geometry(path, "hydroobject", area),
            polygons=False,
            allow_empty=area is not None,
        )

    layers = dict(pyogrio.list_layers(path))
    works = []
    for layer, kind in (
        ("stuw", "S"),
        ("gemaal", "G"),
        ("duikersifonhevel", "D"),
        ("sluis", "K"),
    ):
        if layer in layers:
            points = point_on_surface(preview_geometry(path, layer, area))
            coords = get_coordinates(points).round(8).tolist()
            works.extend((kind, x, y) for x, y in coords)
    return {"works": works}


def dispatch(app, action: str, values: dict) -> dict:
    if action == "review-model":
        run = values["run"]
        path = Path(run["basis"])
        return {
            "model_checks": _review_model_inputs(
                path, run, app=app, digest=_check_bound_model(run, path, app=app)
            )
        }
    if action == "review-points":
        return _review_points(app, values)
    if action == "confirm-area":
        production = values["production"]
        if production.get("mode") == "draw":
            with TemporaryDirectory() as temp:
                stage = Path(temp) / "gebied.gpkg"
                save_polygon(values["drawing"], stage)
                area_arguments(
                    production
                    | {
                        "drawing_saved": True,
                        "area_file": str(stage),
                        "area_layer": "gebied",
                    }
                )
        else:
            area_arguments(production)
        return {"confirmed": True}
    if action == "save-run":
        _require_confirmed_area(values)
        lock = (
            _run_mutation_lock()
            if values["run"].get("basis") or values.get("save_as")
            else nullcontext()
        )
        with app.waterverdeling_lock, lock, _stage_drawing(values) as staged:
            saved = _save_run(staged)
        app.drainage_run_directory = Path(saved["run_directory"])
        remember_directory(_recent_run_key(), app.drainage_run_directory)
        return saved | {"analysis_progress": read_selection(app.drainage_run_directory)}
    if action == "open-run":
        return _open_run(app, values)
    if action in {"basis-progress", "analysis-progress"}:
        directory = getattr(app, "drainage_run_directory", None)
        path = Path(values["path"]).resolve()
        if directory is None or path != directory / "run.toml" or not path.is_file():
            return {}
        if action == "basis-progress":
            progress = _basis_progress(drainage_runfile.read_form(path))
            process = app.drainage_starts.get(path)
            if process is not None:
                pending = getattr(process, "runmaker_input", None)
                ended = process.poll() is not None or (
                    isinstance(pending, Path) and not pending.exists()
                )
                if not ended and progress.get("status") in {"mislukt", "onderbroken"}:
                    return {"status": "bezig"}
                if ended:
                    app.drainage_starts.pop(path, None)
                    if not progress and is_runmaker_draft(path.parent):
                        return {"status": "gewijzigd"}
            return progress
        if values.get("poll"):
            progress = _running_analysis(directory, _read_selection(directory))
            if progress:
                return progress
        return read_selection(
            directory,
            read_model_digest=lambda model, expected: _preview_model_digest(
                app, model, expected
            ),
        )
    if action == "listed-runs":
        from .drainage_remove_run import recover

        roots = _run_roots()
        stage = roots[0].parent / ".runmaker-verwijderen"
        check_local_path(stage)
        conflicts = []
        if stage.is_dir() and any(stage.iterdir()):
            with _run_mutation_lock():
                conflicts = recover(stage, roots)
        result = {"runs": _list_saved_runs(summary=bool(values.get("summary")))}
        if conflicts:
            result["recovery_conflicts"] = conflicts
        for row in result["runs"]:
            row["running"] = row["running"] or _run_starting(app, Path(row["path"]))
        if recent := _recent_run():
            return {**result, "recent": str(recent)}
        if last_directory(_recent_run_key()) == _product_run_root():
            return result | {"show_list": True}
        return result
    if action in {"remove-run-preview", "remove-run"}:
        from .drainage_remove_run import preview, recover, removal_plan, remove

        path = Path(values["path"])
        roots = _run_roots()
        if action == "remove-run-preview":
            plan = removal_plan(path, roots)
            return preview(plan, with_size=bool(values.get("size")))
        with app.waterverdeling_lock, _run_mutation_lock():
            stage = roots[0].parent / ".runmaker-verwijderen"
            check_local_path(stage)
            if stage.is_dir():
                recover(stage, roots)
            if _run_starting(app, path):
                raise ValueError(
                    "Deze run rekent nog. Verwijder de run als de berekening klaar is."
                )
            plan = removal_plan(path, roots)
            if values.get("revision") != plan.revision:
                raise ValueError("De run is gewijzigd. Open Verwijderen opnieuw.")
            if sorted(values.get("users", [])) != sorted(plan.users):
                raise ValueError(
                    "De runs die deze afwateringseenheden gebruiken zijn gewijzigd. Open Verwijderen opnieuw."
                )
            stage.mkdir(exist_ok=True)
            was_recent = _recent_run() == path
            result = remove(plan, stage)
            if was_recent:
                remember_directory(_recent_run_key(), roots[0])
            if getattr(app, "drainage_run_directory", None) == plan.directory:
                app.drainage_run_directory = None
            return result
    if action == "export-run":
        _require_confirmed_area(values)
        name = values["run"]["name"]
        validate_run_options(name, resume=False, overwrite=False)
        current = Path(values["run"].get("run_file") or "")
        kwargs: dict = {"confirmoverwrite": False}
        if current.is_file():
            kwargs["initialdir"] = current.parent
        path = app.dialogs.save("Runscript exporteren", ".ps1", name + ".ps1", **kwargs)
        if path is None:
            return {"cancelled": True}
        if path.suffix.casefold() != ".ps1":
            raise ValueError("Gebruik de extensie .ps1.")
        return _export_run(app, values, path.resolve())
    if action == "start-run":
        from .run_execution import start_run

        _require_confirmed_area(values)
        with (
            app.waterverdeling_lock,
            _run_mutation_lock(),
            _stage_drawing(values) as staged,
        ):
            execution = _execution_values(staged)
            run = execution["run"]
            if values.get("resume_basis") and (
                run.get("basis")
                or execution.get("restart_manifest")
                or execution["production"].get("run_mode") != "resume"
            ):
                raise ValueError(
                    "De invoer is gewijzigd. Kies Runnen om opnieuw te berekenen."
                )
            outputs = AnalysisOutputs()
            _commands(
                app,
                execution | {"run": run | {"wvSaved": False}},
                outputs=outputs,
                preview=True,
            )
            # Een automatisch hergebruikte basis blijft de basis van het formulier.
            saved_values = (
                staged
                if run.get("basis") and not staged["run"].get("basis")
                else execution
            )
            saved = _save_run(
                saved_values,
                basis=outputs.basis_directory if not run.get("basis") else None,
                calculation=run,
            )
            config = Path(saved["run_file"])
            stored = drainage_runfile.read_form(config)
            run = run | {"source": saved["waterverdeling"], "wvSaved": True}
            form = _run_values(execution | {"production": stored["production"]})
            form["run"].update(source=run["source"], wvSaved=True)
            if "area" in saved:
                form["run"]["area"] = saved["area"]
            if run.get("basis"):
                form["run"].update(
                    basis=run["basis"],
                    basis_local=bool(run.get("basis_local")),
                    basis_sha256=outputs.model_sha256 or saved.get("basis_sha256"),
                    basis_scope=config.parent.parent.name,
                )
            metadata = {
                "run_directory": str(config.parent),
                "run_owner": saved["run_owner"],
                "config_sha256": saved["config_sha256"],
            }
            if revision := execution.get("restart_manifest"):
                metadata["restart_manifest"] = revision
            if binding := stored.get("metadata", {}).get("waterverdeling"):
                metadata["waterverdeling"] = binding
            content = drainage_runfile.encode_form(form, metadata=metadata)
            proc = start_run(app.project, content)
            app.drainage_starts[config] = proc
        app.drainage_run_directory = Path(saved["run_directory"])
        remember_directory(_recent_run_key(), app.drainage_run_directory)
        app._production_windows.append(proc)
        return saved | {"started": True}
    if action in {"preview", "save"}:
        name = Path(values["run"]["name"]).name
        path = None
        powershell = action == "preview" and values.get("managed", False)
        brand = brand_config(values["run"].get("brand", {}))
        has_brand = not values["run"].get("basis") and (
            brand.lagen or brand.geisoleerde_branddiepte_m != 10
        )
        if action == "save":
            if has_brand:
                raise ValueError(
                    "Exporteer deze run als PowerShell-script met de bijbehorende TOML."
                )
            path = app.dialogs.save("Runscript opslaan", ".bat", name + ".bat")
            if not path:
                return {"cancelled": True}
            if path.suffix.lower() != ".bat":
                raise ValueError("Gebruik de extensie .bat.")
        outputs = AnalysisOutputs()
        if action == "preview":
            with preview_goal_checks() as goal_counts:
                commands = _preview_commands(app, values, outputs)
        else:
            commands = _commands(app, values, outputs=outputs)
        run = values["run"]
        script = (
            _powershell_run(commands, app.project)
            if powershell
            else build_batch_script(commands, app.project, paths=outputs.paths)
        )
        state = {
            "run": run,
            "when": values["when"],
            "datastore": os.environ.get("WATERLAGEN_DATASTORE"),
        }
        details = script
        if powershell and not run.get("basis"):
            details += "\nStart de opgeslagen run vanuit de Runmaker of via het geëxporteerde PowerShell-script.\n"
        if has_brand:
            details += (
                "\nBrandlagen worden bij uitvoering gelezen uit de runinstellingen.\n"
            )
        if action == "preview":
            visible = [
                line.lstrip()
                for line in script.splitlines()
                if line.lstrip().startswith(("pixi run ", "cd /d "))
                or any(line.startswith(f'set "{name}=') for name in outputs.paths)
            ]
            return {
                "script": script,
                "commands": "\n".join(visible),
                "steps": details,
                "existing": outputs.existing,
                "restart": outputs.restart,
                "replacements": _preview_replacements(
                    app, run, commands, outputs, warm=bool(values.get("warm"))
                )
                if powershell and values.get("review_links")
                else None,
                "extra_goal_count": next(iter(goal_counts.values()), None),
                "large_goal_layer": any(
                    count < 0 or count > GOAL_PREVIEW_LIMIT
                    for count in goal_counts.values()
                ),
                "skipped_scenarios": outputs.skipped_scenarios,
                "model_checks": _review_model_inputs(
                    Path(run["basis"]), run, app=app, digest=outputs.model_sha256
                )
                if values.get("review_links")
                and run.get("basis")
                and not values.get("defer_model_checks")
                else {},
            }
        encoded = base64.b64encode(json.dumps(state, allow_nan=False).encode()).decode()
        digest = hashlib.sha256(script.encode()).hexdigest()
        comment = "#" if powershell else "rem"
        header = f"{comment} waterlagen-script {digest}\n" + "".join(
            f"{comment} waterlagen-ontwerp " + encoded[i : i + 3000] + "\n"
            for i in range(0, len(encoded), 3000)
        )
        script = (
            header + script
            if powershell
            else script.replace("@echo off\n", "@echo off\n" + header, 1)
        )
        proc = save_script(script, path, app.project, start=bool(values.get("start")))
        if proc is not None:
            app._production_windows.append(proc)
        return {"path": str(path), "started": proc is not None}
    if action == "open-script":
        path = app.dialogs.open("Runscript openen", "*.bat *.ps1")
        if not path:
            return {"cancelled": True}
        saved = path.read_text(encoding="utf-8-sig")
        comment = "#" if path.suffix.lower() == ".ps1" else "rem"
        design_tag = f"{comment} waterlagen-ontwerp "
        digest_tag = f"{comment} waterlagen-script "
        chunks = [
            line.removeprefix(design_tag)
            for line in saved.splitlines()
            if line.startswith(design_tag)
        ]
        if chunks:
            digest = next(
                (
                    line.split()[-1]
                    for line in saved.splitlines()
                    if line.startswith(digest_tag)
                ),
                "",
            )
            script = "".join(
                line
                for line in saved.splitlines(keepends=True)
                if not line.startswith((digest_tag, design_tag))
            )
            if hashlib.sha256(script.encode()).hexdigest() != digest:
                raise ValueError(
                    "Het runscript is buiten de Runmaker gewijzigd. De opgeslagen formulierkeuzes kunnen afwijken."
                )
            form = json.loads(base64.b64decode("".join(chunks)))
            if "runbestand" in form:
                content = path.with_name(form["runbestand"]).read_bytes()
                if hashlib.sha256(content).hexdigest() != form["sha256"]:
                    raise ValueError("Het runbestand is buiten de Runmaker gewijzigd.")
                form = json.loads(content)["runmaker"]
            if form.get("datastore") != os.environ.get("WATERLAGEN_DATASTORE"):
                raise ValueError("Open dit script vanuit de bijbehorende datastore.")
            run = form.get("run") or {}
            if run.get("source"):
                form.update(_reopened_distribution(app, run))
            return form
        from .browser_app import form_values
        from .waterlagen_runfile import production_commands, runfile_commands

        commands = runfile_commands(path)
        from .upstream_run import read_upstream_command

        upstream = (
            read_upstream_command(commands[0], app.project)
            if len(commands) == 1
            else None
        )
        if upstream:
            return {"upstream": upstream}
        options = production_commands(commands, path, app.project)
        if options.datastore_file and str(options.datastore_file) != os.environ.get(
            "WATERLAGEN_DATASTORE"
        ):
            raise ValueError(f"Open dit script met datastore {options.datastore_file}.")
        return {"production": form_values(options)}
    if action == "listed-bases":
        root = DataStore().processed_data_dir
        runs = completed_runs(root)
        recent = recent_basis(root)
        if recent:
            last = next((item for item in runs if Path(item["path"]) == recent), None)
            if last:
                runs.remove(last)
            else:
                meta = basis_metadata(recent)
                last = {
                    "path": str(recent),
                    "name": meta.get("run_id") or recent.name,
                    "scope": meta.get("scope") or recent.parent.name,
                }
            runs.insert(0, {**last, "recent": True})
        return {"runs": _basis_list(runs)}
    if action in {"network", "basis"}:
        root = DataStore().processed_data_dir
        standalone = bool(values.get("standalone"))
        source_name = None
        if action == "network":
            path = Path(values["path"]).resolve()
        else:
            selection = _choose_model_run(app, root)
            if selection is None:
                return {"cancelled": True}
            path, source_name = selection
        if standalone:
            rule = {"basis_sha256": values.get("sha256")}
            if action == "network" and values.get("reopen"):
                digest = _opened_model_identity(rule, path, app=app)
            else:
                digest = _check_bound_model(rule, path, app=app)
        try:
            result = (
                _network(
                    path,
                    standalone=True,
                    app=app,
                    digest=digest,
                    compact=bool(values.get("compact")),
                )
                if standalone
                else _network(path)
            )
        except ValueError as error:
            if standalone:
                raise ValueError(
                    f"{error} Kies run.toml van de bronrun of bereken de afwateringseenheden opnieuw."
                ) from error
            raise
        if standalone:
            result["sha256"] = digest
            if rule.get("previous_model_sha256"):
                result["previous_model_sha256"] = rule["previous_model_sha256"]
            result["model_directory"] = str(model_file(path).parent)
        if source_name:
            result["basis_source_name"] = source_name
        if standalone and "review" in values:
            result["model_checks"] = _review_model_inputs(
                path, values["review"], app=app, digest=digest
            )
        entry = next(iter(_basis_list([result])), result)
        result.update(
            {key: entry[key] for key in ("saved_at", "run_directory") if key in entry}
        )
        remember_basis(root, path.parent if path.is_file() else path)
        return result
    if action in {"open-production-log", "open-analysis-log"}:
        directory = getattr(app, "drainage_run_directory", None)
        if not isinstance(directory, Path):
            raise ValueError("Open eerst een opgeslagen run.")
        log = directory / (
            "analyse.log" if action == "open-analysis-log" else "productie.log"
        )
        if not log.is_file() or log.resolve() != log or log.is_symlink():
            raise ValueError("Het logbestand van deze run ontbreekt.")
        os.startfile(log)
        return {}
    if action == "open-run-folder":
        path = Path(values["path"]).resolve()
        if not path.is_dir() or not (
            path.is_relative_to(DataStore().processed_data_dir.resolve())
            or path == recent_basis(DataStore().processed_data_dir)
            or path == getattr(app, "drainage_run_directory", None)
        ):
            raise ValueError("Deze runmap is niet beschikbaar.")
        try:
            os.startfile(path)
        except PermissionError:
            return {"folder_path": str(path)}
        return {}
    if action == "open-input":
        path = app.dialogs.water_distribution()
        if path is None:
            return {"cancelled": True}
        return drainage_import.inspect_input(path) | {
            "source": str(path),
            "name": path.name,
        }
    if action == "import-input":
        source = Path(values["source"]).resolve()
        return drainage_import.import_input(source, values)
    if action == "rectangle":
        transform = Transformer.from_crs(4326, 28992, always_xy=True).transform
        x, y = zip(*(transform(*p) for p in values["corners"]), strict=True)
        return {
            "bounds": dict(
                xmin=round(min(x)),
                ymin=round(min(y)),
                xmax=round(max(x)),
                ymax=round(max(y)),
            )
        }
    if action == "choose":
        patterns = {
            "raster": "*.tif *.tiff",
            "own": "*.gpkg",
            "goals": "*.gpkg",
            "extra-goals": "*.gpkg",
        }
        kind = values["kind"]
        path = app.dialogs.open("Bestand kiezen", patterns[kind])
        if not path:
            return {"cancelled": True}
        if kind == "raster":
            validate_discharge_raster(path)
        result = {"path": str(path)}
        if kind in {"goals", "extra-goals"}:
            result["layers"], result["requires_layer"] = extra_goal_layers(path)
        if kind == "own":
            result["layers"] = custom_layer_names(path)
        return result
    if action == "raster-preview":
        path = Path(values["path"])
        if not path.is_file() or path.suffix.lower() not in {".tif", ".tiff"}:
            raise ValueError("Kies een GeoTIFF.")
        validate_discharge_raster(path)
        return _raster_preview(path, preview_area(values))
    if action == "hydamo-preview":
        return _hydamo_preview(
            Path(values["path"]),
            works_only=values.get("works_only") is True,
            area=preview_area(values),
        )
    if action == "brand-preview":
        return custom_layer_preview(
            Path(values["path"]), values["layer"], preview_area(values)
        )
    if action in {"extra-goal-layer", "area-goal-layer"}:
        option = (
            "--puntenlaag"
            if action == "area-goal-layer"
            else "--extra-afwateringsdoelen-laag"
        )
        if values.get("preview"):
            return _goal_preview(
                Path(values["path"]), values.get("layer"), option, preview_area(values)
            )
        selection = read_extra_goals(
            Path(values["path"]), values.get("layer"), layer_option=option
        )
        return {"path": str(selection.path), "layer": selection.layer}
    raise ValueError("Onbekende kaartopdracht.")
