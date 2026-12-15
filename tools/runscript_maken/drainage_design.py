"""Koppel de drainageformulieren aan de bestaande productieopdrachten."""

import base64
import hashlib
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pyogrio
from afwateringseenheden.area_sets import AREA_DIRECTORY, _point_goal
from afwateringseenheden.discharge_cli import STATIONARY_DISCHARGE_DIR
from afwateringseenheden.discharge_supply import validate_discharge_raster
from afwateringseenheden.distribution_archive import copy_with_checksum
from afwateringseenheden.extra_goals import (
    EXTRA_GOALS,
    extra_goal_layers,
    read_extra_goals,
)
from afwateringseenheden.management_input import (
    OVERRIDES,
    _scenario_code,
    managed_input,
)
from afwateringseenheden.model import (
    CONNECTIONS_LAYER,
    MODEL_FILENAME,
    SEGMENTS_LAYER,
    read_model,
    run_network_path,
)
from afwateringseenheden.runmaker_draft import (
    RUN_DISTRIBUTION,
    validate_runmaker_revision,
)
from afwateringseenheden.scenario_routing import area_scenario
from afwateringseenheden.upstream_files import analysis_arguments
from afwateringseenheden.upstream_network import CompletedRun, DrainageNetwork
from afwateringseenheden.upstream_scenario import ALL_WEIRS
from pyproj import Transformer
from shapely import STRtree, get_point
from shapely.geometry import mapping
from shapely.ops import transform
from waterlagen._production import validate_run_options
from waterlagen._run_lock import production_lock, run_is_locked
from waterlagen.datastore import DataStore

from . import drainage_import, drainage_input, drainage_runfile
from .brandlagen import brand_config, custom_layer_names
from .browser_app import area_arguments
from .drainage_reuse import (
    extra_goal_identity,
    is_completed_basis,
    same_basis_settings,
)
from .drainage_results import (
    check_local_path,
    has_selection,
    model_checksum,
    model_file,
    read_selection,
    uses_standalone_model,
)
from .map_data import save_polygon
from .script import (
    build_batch_script,
    format_command,
    quote,
    save_script,
)
from .upstream_run import (
    basis_metadata,
    choose_basis_file,
    completed_runs,
    recent_basis,
    remember_basis,
    validate_goal_file,
)
from .waterlagen import _drainage_environment, _scope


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
    basis_directory: Path | None = None
    result_directory: Path | None = None
    model: Path | None = None
    model_sha256: str | None = None
    skipped_scenarios: dict[str, str] = field(default_factory=dict)


def area_sets(run: dict) -> list[dict]:
    """Geef complete sets waarvan het scenario actief is."""
    available = _available_scenarios(run)
    defined = {item["code"] for item in run.get("scenarios", ())}
    names = set()
    identifiers = set()
    selected = []
    for settings in run.get("analyses", {}).get("sets", ()):
        name = settings.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError("Geef elke afwateringsgebiedenset een naam.")
        validate_run_options(name, resume=False, overwrite=False)
        if name.casefold() in names:
            raise ValueError(f"Gebruik een unieke setnaam: {name}.")
        names.add(name.casefold())
        identifier = (
            settings.get("id")
            or f"set-{hashlib.sha256(name.casefold().encode()).hexdigest()}"
        )
        validate_run_options(identifier, resume=False, overwrite=False)
        if identifier in identifiers:
            raise ValueError(f"{name}: deze set komt meer dan eens voor.")
        identifiers.add(identifier)
        scenario = settings.get("scenario")
        if scenario not in defined:
            raise ValueError(f"{name}: kies een scenario voor de set.")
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
                layer = read_extra_goals(path, layer, layer_option="--puntenlaag").layer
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
            model_sha256 = verified_model or _check_bound_model(r, basis)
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
        commands.extend(app.commands(production, runmaker=True))
        if outputs is not None:
            outputs.existing = options.resume or options.overwrite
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
        p.get("klass") == "inlaat" for p in r["points"]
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
        if discharge.get("accept"):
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
    has_inlet = any(point.get("klass") == "inlaat" for point in run.get("points", ()))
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


def _network(path: Path, *, standalone: bool = False) -> dict:
    basis = path
    if path.is_file():
        gpkg = path
        path = gpkg.parent
        model = read_model(gpkg)
        meta = {}
    else:
        gpkg = path / MODEL_FILENAME if standalone else run_network_path(path)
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
        "lines": json.loads(lines.to_crs(4326).to_json(na="null", drop_id=True)),
        "works": [row + [classes_by_code.get(row[1].casefold(), "")] for row in works],
    }


def _preview_commands(app, values: dict, outputs: AnalysisOutputs) -> list[str]:
    drawing = values.get("previewDrawing")
    if values["run"].get("basis") or not drawing:
        return _commands(app, _execution_values(values), outputs=outputs, preview=True)
    with TemporaryDirectory() as temp:
        stage = Path(temp) / "gebied.gpkg"
        save_polygon(drawing, stage)
        production = values["production"] | {
            "drawing_saved": True,
            "area_file": str(stage),
            "area_layer": "gebied",
        }
        execution = _execution_values(values | {"production": production})
        proposed = _run_path(execution).with_name(_drawing_name(drawing))
        commands = _commands(app, execution, outputs=outputs, preview=True)
        return [
            command.replace(format_command([stage]), format_command([proposed]))
            for command in commands
        ]


def _review_model_inputs(path: Path, run: dict) -> dict[str, list[str]]:
    """Controleer bestaande invoer op het gekozen netwerk zonder uitvoer te schrijven."""
    warnings: dict[str, list[str]] = {"water": [], "sets": []}
    sets = [
        settings
        for settings in run.get("analyses", {}).get("sets", ())
        if settings.get("source") == "puntenbestand" and settings.get("path")
    ]
    has_distribution = bool(run.get("points") or run.get("groups"))
    if not sets and not has_distribution:
        return warnings
    model_path = path / MODEL_FILENAME if path.is_dir() else path
    model_run = CompletedRun(
        model_path, vector_only=True, keep_endpoint_nodes=not has_distribution
    )
    assert model_run.model is not None
    if has_distribution:
        with TemporaryDirectory() as temp:
            distribution = Path(temp) / RUN_DISTRIBUTION
            try:
                _write_distribution(distribution, run)
                scenarios = _available_scenarios(run)
            except ValueError as error:
                warnings["water"].append(str(error))
                scenarios = set()
            for code in sorted(scenarios):
                try:
                    routing = area_scenario(
                        model_run.network,
                        model_run.model.vispassages,
                        code,
                        distribution,
                        model_run.tolerance,
                    )
                except ValueError as error:
                    warnings["water"].append(f"{code}: {error}")
                    continue
                warnings["water"].extend(
                    item["reden"]
                    for item in routing.decisions
                    if "reden" in item
                    and (
                        item.get("aansluiting") == "te beoordelen"
                        or item.get("koppelstatus") == "te beoordelen"
                    )
                )
    if not sets:
        return warnings
    goal_network = model_run.network
    if has_distribution:
        goal_network = DrainageNetwork(
            model_run.model.segments,
            model_run.model.connections,
            keep_endpoint_nodes=True,
        )
    for settings in sets:
        name = settings.get("name") or "Afwateringsgebieden"
        try:
            points = read_extra_goals(
                Path(settings["path"]),
                settings.get("layer"),
                layer_option="--puntenlaag",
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


def _check_bound_model(run: dict, basis: Path) -> str:
    digest = model_checksum(basis)
    if run.get("basis_sha256") not in (None, digest):
        raise ValueError(
            "De inhoud van het afwateringsmodel is gewijzigd. Wijs het oorspronkelijke model aan of begin een nieuwe run."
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
        if copy_with_checksum(stage, target) != drainage_input.checksum(stage):
            raise ValueError("De tekening is gewijzigd tijdens het kopiëren.")
    elif stage != target and not target.exists():
        with TemporaryDirectory(dir=folder) as spool:
            staged = Path(spool) / target.name
            staged.write_bytes(stage.read_bytes())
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
        if key not in {"run_file", "run_script", "run_directory", "saved_at"}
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
        return copy_with_checksum(source, target)


def _commit_run(
    target: Path,
    form: dict,
    run_input: dict,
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
        raise ValueError(f"{package} hoort niet bij deze run. Kies een andere runnaam.")
    if expected and (
        not package.is_file() or drainage_input.checksum(package) != expected
    ):
        raise ValueError(f"{package} is gewijzigd of ontbreekt. Kies Opslaan als…")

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
    if overwrite:
        from .drainage_project import discard_changed_run_project

        discard_changed_run_project(target.parent, old, form | {"metadata": metadata})
    if not overwrite:
        if has_input:
            digest = _prepare_distribution(package, run_input, calculation)
            metadata["waterverdeling"] = {"bestand": package.name, "sha256": digest}
        content = drainage_runfile.encode_form(form, metadata=metadata)
        drainage_runfile.write_form(target, content, overwrite=False)
        return package if has_input else None
    if expected and has_input and _same_distribution(run, old["run"]):
        if calculation is not None:
            _validate_distribution(calculation | {"source": str(package)})
        metadata["waterverdeling"] = owned
        content = drainage_runfile.encode_form(form, metadata=metadata)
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
        content = drainage_runfile.encode_form(form, metadata=metadata)
        if expected:
            backup.hardlink_to(package)
        if has_input:
            drainage_input.publish_input(staged, package, expected)
        elif expected:
            if drainage_input.checksum(package) != expected:
                raise ValueError(f"{package} is intussen gewijzigd.")
            package.unlink()
        try:
            drainage_runfile.write_form(target, content, overwrite=overwrite)
        except (OSError, ValueError):
            if (
                digest
                and package.is_file()
                and drainage_input.checksum(package) == digest
            ):
                if expected:
                    drainage_input.publish_input(backup, package, digest)
                else:
                    package.unlink()
            elif expected and not has_input and not package.exists():
                drainage_input.publish_input(backup, package, None)
            raise
    return package if has_input else None


def _save_run(
    values: dict, *, basis: Path | None = None, calculation: dict | None = None
) -> dict:
    form = _run_values(values)
    target = _run_path(form)
    previous_run = values.get("draft_run", values["run"])
    previous = previous_run.get("run_file")
    same_run = previous and Path(previous) == target
    save_as = bool(values.get("save_as"))
    if save_as and same_run:
        raise ValueError("Kies een andere naam voor de nieuwe run.")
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
        if old.get("run", {}).get("basis_sha256"):
            run["basis_sha256"] = old["run"]["basis_sha256"]
        run["basis_sha256"] = _check_bound_model(run, model)
        if (
            not copied_basis
            and read_model(model_file(model)).scope != target.parent.parent.name
        ):
            raise ValueError(
                "Het gebied uit het model komt niet overeen met deze runmap."
            )
        run["basis_scope"] = target.parent.parent.name
    if basis is not None and (not run.get("basis") or run.get("basis_local")):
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
        ):
            if key in old_metadata:
                metadata[key] = old_metadata[key]
    if staged is not None:
        _relocate_drawing(form, staged, target.parent)
    distribution = _commit_run(
        physical,
        form,
        values["run"],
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
    same = _matches_started_basis(values, previous)
    if same:
        complete = is_completed_basis(basis)
        available = _available_scenarios(run)
        if complete and (
            has_selection(basis)
            or run.get("analyses", {}).get("upstream")
            or run.get("analyses", {}).get("sets")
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


def _basis_progress(form: dict) -> dict[str, str]:
    """Lees de uitkomst van de laatst gestarte basisberekening."""
    metadata = form.get("metadata", {})
    basis = metadata.get("basis_result")
    if not basis or form["run"].get("basis"):
        return {}
    if not _same_saved_basis_settings(form, metadata):
        return {"status": "gewijzigd"}
    try:
        manifest = json.loads(
            (Path(basis) / "run.json").read_text(encoding="utf-8-sig")
        )
    except (OSError, ValueError):
        return {}
    if not isinstance(manifest, dict):
        return {}
    if manifest.get("status") == "failed":
        return {"status": "mislukt", "error": str(manifest.get("error") or "")}
    if manifest.get("status") == "complete":
        if not is_completed_basis(Path(basis)):
            return {
                "status": "mislukt",
                "error": "Het berekende afwateringsmodel ontbreekt.",
            }
        if not _matches_started_basis(form, metadata):
            return {"status": "gewijzigd"}
        return {"status": "voltooid", "path": basis}
    if manifest.get("status") == "running":
        if run_is_locked(Path(basis)):
            return {"status": "bezig"}
        return {
            "status": "mislukt",
            "error": f"De productie is onderbroken. Bekijk {Path(basis) / 'productie.log'} en hervat de run.",
        }
    return {}


def _list_saved_runs() -> list[dict]:
    rows = []
    candidates = [
        *drainage_runfile.iter_runs(_product_run_root(), "*/*/run.toml"),
        *drainage_runfile.iter_runs(_managed_run_root()),
    ]
    for path, form in candidates:
        run = form["run"]
        analysis = read_selection(path.parent)
        basis = (
            _completed_basis(form) if not run.get("basis") and not analysis else None
        )
        rows.append(
            {
                "path": str(path),
                "run_file": str(path),
                "run_directory": str(path.parent),
                "name": run["name"],
                "label": run.get("label", ""),
                "scope": (run.get("area") or {}).get("label")
                or run.get("basis_scope", ""),
                "saved_at": form.get("metadata", {}).get("saved_at", ""),
                "status": "complete"
                if analysis.get("status") == "voltooid" or basis
                else "draft",
                "analysis_status": analysis.get("status"),
            }
        )
    return sorted(rows, key=lambda row: row["saved_at"], reverse=True)


def _open_run(app, values: dict) -> dict:
    root = _product_run_root()
    if values.get("path"):
        path = Path(values["path"]).resolve()
        if path.name != "run.toml" or (
            not path.is_relative_to(root)
            and not path.is_relative_to(_managed_run_root())
            and path.parent != getattr(app, "drainage_run_directory", None)
        ):
            raise ValueError("Dit bestand staat niet in de lijst van opgeslagen runs.")
    else:
        path = app.dialogs.open("Run openen", "*.toml", initialdir=root)
    if path is None:
        return {"cancelled": True}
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
        run_file=str(path),
        run_directory=str(path.parent),
        saved_at=form.get("metadata", {}).get("saved_at"),
        wvOwned=False,
    )
    app.drainage_run_directory = path.parent.resolve()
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
    basis = _completed_basis(form)
    if basis and not run.get("basis"):
        form["completed_basis"] = str(basis)
        run.update(
            basis_local=True,
            basis_sha256=model_checksum(basis),
            basis_scope=path.parent.parent.name,
        )
    if run.get("basis"):
        try:
            run["basis_sha256"] = _check_bound_model(run, Path(run["basis"]))
        except ValueError as error:
            run["basisError"] = str(error)
    if progress := read_selection(path.parent):
        form["analysis_progress"] = progress
    if path.is_relative_to(_managed_run_root()):
        form["legacy_location"] = True
    if progress := _basis_progress(form):
        form["basis_progress"] = progress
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
        raise ValueError("Bevestig het gebied eerst met Gereed.")


def _local_distribution(config: Path, saved: dict) -> Path | None:
    source = config.with_name(RUN_DISTRIBUTION)
    metadata = saved.get("metadata", {}).get("waterverdeling")
    try:
        if (
            isinstance(metadata, dict)
            and metadata.get("bestand") == source.name == saved["run"].get("source")
            and source.is_file()
            and not source.is_symlink()
            and not any(
                source.with_name(source.name + suffix).is_file()
                for suffix in ("-wal", "-journal")
            )
            and drainage_input.checksum(source) == metadata.get("sha256")
        ):
            return source.resolve()
    except OSError:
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
    try:
        if run.get("points") or run.get("groups"):
            source = _saved_distribution(run, form["run"])
            if source is None:
                source = path.with_name(f"{path.stem}-waterverdeling.gpkg")
                _write_distribution(source, run)
                written = source
                digest = drainage_input.checksum(source)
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
        if written and written.is_file() and drainage_input.checksum(written) == digest:
            written.unlink()
        raise
    return {"path": str(path), "snapshot": str(snapshot)}


def dispatch(app, action: str, values: dict) -> dict:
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
        with app.waterverdeling_lock, _stage_drawing(values) as staged:
            saved = _save_run(staged)
        app.drainage_run_directory = Path(saved["run_directory"])
        return saved | {"analysis_progress": read_selection(app.drainage_run_directory)}
    if action == "open-run":
        return _open_run(app, values)
    if action in {"basis-progress", "analysis-progress"}:
        directory = getattr(app, "drainage_run_directory", None)
        path = Path(values["path"]).resolve()
        if directory is None or path != directory / "run.toml" or not path.is_file():
            return {}
        if action == "basis-progress":
            return _basis_progress(drainage_runfile.read_form(path))
        return read_selection(directory)
    if action == "listed-runs":
        return {"runs": _list_saved_runs()}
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
        with app.waterverdeling_lock, _stage_drawing(values) as staged:
            execution = _execution_values(staged)
            run = execution["run"]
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
            if binding := stored.get("metadata", {}).get("waterverdeling"):
                metadata["waterverdeling"] = binding
            content = drainage_runfile.encode_form(form, metadata=metadata)
            proc = start_run(app.project, content)
        app.drainage_run_directory = Path(saved["run_directory"])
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
        commands = (
            _preview_commands(app, values, outputs)
            if action == "preview"
            else _commands(app, values, outputs=outputs)
        )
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
                "skipped_scenarios": outputs.skipped_scenarios,
                "model_checks": _review_model_inputs(Path(run["basis"]), run)
                if values.get("review_links") and run.get("basis")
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
        if action == "network":
            path = Path(values["path"]).resolve()
        elif standalone:
            start = recent_basis(root) or root / "afwateringseenheden"
            selected = app.dialogs.open(
                "Zelfstandig afwateringsmodel kiezen",
                "*.gpkg",
                initialdir=start if start.is_dir() else root,
            )
            if selected is None:
                return {"cancelled": True}
            path = Path(selected).resolve()
            if path.suffix.casefold() != ".gpkg" or not path.is_file():
                raise ValueError(
                    "Kies een zelfstandig afwateringsmodel in een GeoPackage."
                )
        else:
            path = choose_basis_file(
                app.dialogs, root, recent_basis(root), allow_standalone=True
            )
            if path is None:
                return {"cancelled": True}
        try:
            result = _network(path, standalone=True) if standalone else _network(path)
        except ValueError as error:
            if standalone:
                raise ValueError(
                    f"{error} Kies een geldig zelfstandig model of bereken opnieuw."
                ) from error
            raise
        if standalone:
            digest = model_checksum(path)
            if values.get("sha256") not in (None, digest):
                raise ValueError(
                    "De inhoud van het afwateringsmodel is gewijzigd. Wijs het oorspronkelijke model aan of begin een nieuwe run."
                )
            result["sha256"] = digest
            result["model_directory"] = str(model_file(path).parent)
        if standalone and "review" in values:
            result["model_checks"] = _review_model_inputs(path, values["review"])
        entry = next(iter(_basis_list([result])), result)
        result.update(
            {key: entry[key] for key in ("saved_at", "run_directory") if key in entry}
        )
        remember_basis(root, path.parent if path.is_file() else path)
        return result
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
    if action in {"extra-goal-layer", "area-goal-layer"}:
        option = (
            "--puntenlaag"
            if action == "area-goal-layer"
            else "--extra-afwateringsdoelen-laag"
        )
        selection = read_extra_goals(
            Path(values["path"]), values.get("layer"), layer_option=option
        )
        result = {"path": str(selection.path), "layer": selection.layer}
        if action == "area-goal-layer" and values.get("preview"):
            result["coordinates"] = [
                (point.x, point.y) for point in selection.points.to_crs(4326).geometry
            ]
        return result
    raise ValueError("Onbekende kaartopdracht.")
