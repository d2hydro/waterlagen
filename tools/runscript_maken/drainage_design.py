"""Koppel de drainageformulieren aan de bestaande productieopdrachten."""

import base64
import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

import pyogrio
from afwateringseenheden.area_sets import AREA_DIRECTORY
from afwateringseenheden.discharge_supply import validate_discharge_raster
from afwateringseenheden.extra_goals import (
    EXTRA_GOALS,
    extra_goal_layers,
    read_extra_goals,
)
from afwateringseenheden.management_input import OVERRIDES, _scenario_code
from afwateringseenheden.model import (
    CONNECTIONS_LAYER,
    MODEL_FILENAME,
    SEGMENTS_LAYER,
    read_model,
    run_network_path,
)
from afwateringseenheden.upstream_files import analysis_arguments
from afwateringseenheden.upstream_network import CompletedRun
from afwateringseenheden.upstream_scenario import ALL_WEIRS, scenario_preview
from pyproj import Transformer
from shapely import STRtree, get_point
from waterlagen._production import validate_run_options
from waterlagen.datastore import DataStore

from . import drainage_import, drainage_input, drainage_runfile
from .brandlagen import brand_config, custom_layer_names
from .browser_app import area_arguments
from .drainage_reuse import (
    ScenarioReuse,
    extra_goal_identity,
    is_completed_basis,
    same_basis_settings,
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
from .waterlagen_run_script import read_commands


def _free_path(path: Path, planned: set[Path]) -> Path:
    number = 1
    candidate = path
    while candidate in planned or candidate.exists() or candidate.is_symlink():
        number += 1
        candidate = path.with_name(f"{path.stem}-{number}{path.suffix}")
    planned.add(candidate)
    return candidate


def _free_scenario(root: Path, name: str, planned: set[Path]) -> Path:
    preview = scenario_preview(root, name)
    candidate = Path(preview["path"])
    number = int(preview["edition"])
    folder = (
        candidate.name if number == 1 else candidate.name.removesuffix(f"-{number}")
    )
    while candidate in planned or candidate.exists() or candidate.is_symlink():
        number += 1
        candidate = root / f"{folder}-{number}"
    planned.add(candidate)
    return candidate


@dataclass
class AnalysisOutputs:
    discharge_root: Path | None = None
    guarded: list[Path] = field(default_factory=list)
    paths: dict[str, Path] = field(default_factory=dict)
    existing: bool = False
    basis_directory: Path | None = None
    skipped_scenarios: dict[str, str] = field(default_factory=dict)


def area_sets(run: dict) -> list[dict]:
    """Geef complete sets waarvan het scenario actief is."""
    available = _available_scenarios(run)
    defined = {item["code"] for item in run.get("scenarios", ())}
    names = set()
    selected = []
    for settings in run.get("analyses", {}).get("sets", ()):
        name = settings.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError("Geef elke afwateringsgebiedenset een naam.")
        validate_run_options(name, resume=False, overwrite=False)
        if name.casefold() in names:
            raise ValueError(f"Gebruik een unieke setnaam: {name}.")
        names.add(name.casefold())
        scenario = settings.get("scenario")
        if scenario not in defined:
            raise ValueError(f"{name}: kies een scenario voor de set.")
        if scenario in available:
            selected.append(settings)
    return selected


def _area_set_commands(
    run: dict, basis: Path, args: list[str], source: Path | None, *, preview: bool
) -> list[str]:
    commands = []
    for settings in area_sets(run):
        destination = basis.parent if basis.suffix.casefold() == ".gpkg" else basis
        name = settings["name"]
        target = destination / AREA_DIRECTORY / f"{name}.gpkg"
        if not preview and (target.exists() or target.is_symlink()):
            raise ValueError(f"Uitvoer bestaat al: {target}. Kies een andere setnaam.")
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
            goals = read_extra_goals(
                Path(settings["path"]),
                settings.get("layer"),
                layer_option="--puntenlaag",
            )
            words.extend(["--waterdoelen", goals.path, "--puntenlaag", goals.layer])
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
    reuse_scenarios: bool = True,
) -> list[str]:
    r = values["run"]
    production = values["production"]
    args = ["pixi", "run", "--locked", *_drainage_environment(app.project)]
    commands = []
    if r.get("basis"):
        if values["when"] != "analyse":
            raise ValueError("Gebruik een voltooide basisrun alleen voor analyses.")
        basis = Path(r["basis"]).resolve()
        if basis.suffix.casefold() == ".gpkg":
            read_model(basis)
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
    if not r.get("basis"):
        return commands
    source = Path(r["source"]).resolve() if r.get("source") else None
    if preview and not r.get("wvSaved", True):
        source = _preview_waterverdeling_target(app, r, source)
    elif r["points"] or r["groups"]:
        if source is None or not source.is_file() or not r["wvSaved"]:
            raise ValueError("Bewaar de waterverdeling voordat je het script maakt.")
    a = r["analyses"]
    discharge = r["discharge"]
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
    if "sets" in a:
        commands.extend(_area_set_commands(r, basis, args, source, preview=preview))
    upstream_scenario = a.get("scenario")
    run_upstream = (
        "sets" not in a
        and a.get("upstream", False)
        and ("scenario" not in a or upstream_scenario in available)
    )
    root = (
        Path(discharge["root"]).resolve()
        if discharge["root"]
        else basis / "afvoerkaart"
    )
    if outputs is not None:
        outputs.skipped_scenarios.update(invalid_loads)
        if source is not None:
            outputs.paths["WATERVERDELING"] = source
        if scenarios and not root.is_relative_to(basis):
            outputs.paths["RESULTATEN"] = root
        outputs.paths["BASISRUN"] = basis
    selected_goals = a.get("upstreamTargets", ALL_WEIRS)
    goals = ALL_WEIRS
    planned: set[Path] = set()
    guarded: list[Path] = []
    output_root = basis / "bovenstrooms"
    name = Path(r["name"]).name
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
            guarded.append(directory)
        commands.append(format_command(words))
        return output

    references = bool(
        basis.is_dir()
        and scenarios
        and r["points"]
        and discharge.get("references", not own_points)
    )
    has_inlets = source is not None and any(
        p.get("klass") == "inlaat" for p in r["points"]
    )
    upstream_outputs = {}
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
            upstream_outputs[state] = upstream(
                state,
                "afstroomgebieden",
                goals,
                explicit=mode == "allebei"
                or references
                or bool(scenarios and own_points),
                inherit=inherits_inlets,
                selection=upstream_scenario,
            )
    reference_outputs = {}
    if references:
        if not own_points and not inherits_inlets:
            reference_outputs.update(
                (state, path)
                for state, path in upstream_outputs.items()
                if state in {"open", "dicht"}
            )
        for state in ("open", "dicht"):
            if not reference_outputs.get(state):
                reference_outputs[state] = upstream(
                    state, "referentie", ALL_WEIRS, explicit=True
                )

    scenario_outputs = []
    reuse = ScenarioReuse(basis, root, source) if reuse_scenarios else None
    for s in scenarios:
        existing = reuse.find(s, discharge) if reuse is not None else None
        if existing is not None:
            scenario_outputs.append(existing)
            continue
        directory = _free_scenario(root, s["code"], planned)
        guarded.append(directory)
        scenario_outputs.append(directory / "afvoerkaart.gpkg")
        words = [
            *args,
            "afvoerkaart",
            "--bestaande-run",
            str(basis),
            "--scenario",
            directory.name,
            "--kies-scenario",
            s["code"],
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
        for option, flag in (
            ("qgis", "--qgis-project"),
            ("accept", "--accepteer-waarschuwingen"),
        ):
            if discharge.get(option, False):
                words.append(flag)
        if discharge.get("shortestLoopRoute") is False:
            words.append("--zonder-kortste-lusroute")
        if discharge["root"]:
            words.extend(["--scenariomap", root])
        commands.append(format_command(words))
    for replay in discharge["replay"]:
        commands.append(
            format_command([*args, "afvoerkaart", "--opnieuw", basis / replay])
        )
    if scenario_outputs:
        output = _free_path(root / f"{name}-scenarios.qgz", planned)
        guarded.append(output)
        words = [*args, "afvoerkaart-leveren", output, *scenario_outputs]
        if source is not None:
            words.extend(["--invoer", source])
        if own_points:
            for state, path in upstream_outputs.items():
                words.extend([f"--afstroomgebieden-{state}", path])
        if references:
            for state in ("open", "dicht"):
                words.extend([f"--inlaten-{state}", reference_outputs[state]])
        if discharge.get("zip"):
            archive = _free_path(root / f"{name}-scenarios.zip", planned)
            guarded.append(archive)
            words.extend(["--zip", archive])
        commands.append(format_command(words))
        if outputs is not None:
            outputs.discharge_root = root
            outputs.guarded = guarded
    if not commands:
        if invalid_loads:
            raise ValueError(
                " ".join(f"{code}: {error}" for code, error in invalid_loads.items())
            )
        if a.get("upstream") and not run_upstream or a.get("sets"):
            raise ValueError("Kies een beschikbaar scenario voor Afwateringsgebieden.")
        raise ValueError("Kies een afvoerkaart of bovenstroomse berekening.")
    return commands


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


def _network(path: Path) -> dict:
    if path.is_file():
        gpkg = path
        path = gpkg.parent
        model = read_model(gpkg)
        meta = {}
    else:
        gpkg = run_network_path(path)
        meta = basis_metadata(path) if (path / "run.json").is_file() else {}
        model = read_model(gpkg) if gpkg.name == MODEL_FILENAME else None
        if model is None and not meta:
            meta = basis_metadata(path)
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
    if model is not None:
        to_map = Transformer.from_crs(lines.crs, 4326, always_xy=True)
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
    if class_file.exists() and class_layer in dict(pyogrio.list_layers(class_file)):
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
    sources = [
        (
            path / "inlaten-en-doorlaten.gpkg",
            "kunstwerkclassificaties",
            "kunstwerkcode",
            "kunstwerktype",
        ),
    ]
    if model is None:
        sources.insert(0, (gpkg, CONNECTIONS_LAYER, "kunstwerk_code", "objecttype"))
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
        "path": str(path),
        "name": model.run_id if model is not None else meta.get("run_id") or path.name,
        "scope": model.scope
        if model is not None
        else meta.get("scope") or path.parent.name,
        "basis_inlets": class_file.is_file(),
        "basis_settings": {
            name: parameters[name]
            for name in (
                "eigen_hydamo",
                "waterbeheercode",
                "met_rijkswateren",
                "overige_waterschappen",
                "brandlagen",
                "dem_resampling",
                "resolution_m",
                "duiker_tolerance",
            )
            if name in parameters
        },
        "lines": json.loads(lines.to_crs(4326).to_json(na="null", drop_id=True)),
        "works": [row + [classes_by_code.get(row[1].casefold(), "")] for row in works],
        "previous": [
            str(p.parent.relative_to(path))
            for p in path.glob("afvoerkaart/*/scenario.json")
        ],
    }


def _waterverdeling_target(app, source: Path | None, folder: Path, name: str):
    picked = app.dialogs.save(
        "Opslaan als", ".gpkg", name, initialdir=folder, confirmoverwrite=False
    )
    if picked is None:
        return None
    target = picked.resolve()
    if target.suffix.lower() != ".gpkg":
        raise ValueError("Kies een GeoPackage met de extensie .gpkg.")
    if target in (source, app.waterverdeling_original):
        raise ValueError(
            "Kies een andere naam of map. Het geopende bronbestand blijft behouden."
        )
    if (
        target.name.casefold() == "waterverdeling.gpkg"
        and (target.parent / "scenario.json").is_file()
    ):
        raise ValueError(
            "Deze kopie hoort bij een opgeslagen afvoerkaartscenario. Kies een andere map."
        )
    if not target.exists():
        return target, None
    expected = drainage_input.checksum(target)
    if app.waterverdeling_writes.get(target, expected) != expected:
        raise ValueError(
            "Het bestand is intussen geopend of gewijzigd. Kies een andere naam."
        )
    if drainage_import.inspect_input(target)["format"] != "waterlagen":
        raise ValueError(
            "Kies een bestaande Waterlagen-waterverdeling of een nieuwe bestandsnaam."
        )
    if not app.dialogs.confirm(
        "Waterverdeling vervangen?",
        f"Wil je {target.name} vervangen?",
        detail=f"{target}\nRunscripts die dit bestand lezen, gebruiken daarna de nieuwe invoer.",
    ):
        return None
    return target, expected


def _waterverdeling_name(run: dict, source: Path | None) -> str:
    if source is not None:
        return f"{source.stem}-bewerkt.gpkg"
    return f"waterverdeling-{Path(run['name']).name}.gpkg"


def _preview_waterverdeling_target(app, run: dict, source: Path | None) -> Path:
    if run.get("wvOwned") and source in app.waterverdeling_writes:
        return source
    folder = source.parent if source else DataStore().source_folder("waterverdeling")
    return folder / _waterverdeling_name(run, source)


def _save_waterverdeling(app, run: dict, *, save_as: bool) -> dict:
    source = Path(run["source"]).resolve() if run.get("source") else None
    folder = DataStore().source_folder("waterverdeling")
    folder.mkdir(parents=True, exist_ok=True)
    name = _waterverdeling_name(run, source)
    with app.waterverdeling_lock:
        if (
            not save_as
            and run.get("wvOwned")
            and source in app.waterverdeling_writes
            and source != app.waterverdeling_original
        ):
            target = source
            expected = app.waterverdeling_writes[target]
        else:
            initial = source.parent if source and not run.get("wvOwned") else folder
            choice = _waterverdeling_target(app, source, initial, name)
            if choice is None:
                return {"cancelled": True}
            target, expected = choice
        drainage_input.save_input(target, run, expected_checksum=expected)
        app.waterverdeling_writes[target] = drainage_input.checksum(target)
    return {"path": str(target), "owned": True}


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
        scope = basis_metadata(basis).get("scope") or basis.parent.name
        if not production.get("output_root") and basis.parent.parent.name == root.name:
            root = basis.parent.parent
    else:
        scope = _scope(area_arguments(production))
    if not isinstance(scope, str) or not scope or Path(scope).name != scope:
        raise ValueError("Het gebied heeft geen geldige mapnaam.")
    target = root / scope / name / "run.toml"
    if not target.is_relative_to(root) or target.resolve() != target:
        raise ValueError("Deze runmap verwijst naar een andere locatie.")
    return target


def _drawing_name(coordinates: list) -> str:
    encoded = json.dumps(coordinates, allow_nan=False, separators=(",", ":")).encode()
    return f"gebied-{hashlib.sha256(encoded).hexdigest()[:16]}.gpkg"


def _with_saved_drawing(values: dict) -> dict:
    drawing = values.get("drawing")
    if not drawing or values["run"].get("basis"):
        return values
    with TemporaryDirectory() as temp:
        stage = Path(temp) / _drawing_name(drawing)
        save_polygon(drawing, stage)
        production = values["production"] | {
            "drawing_saved": True,
            "area_file": str(stage),
            "area_layer": "gebied",
        }
        run_path = _run_path(values | {"production": production})
        previous = Path(values["run"].get("run_file") or "")
        if (
            previous != run_path
            and run_path.parent.is_dir()
            and any(run_path.parent.iterdir())
        ):
            raise ValueError("Kies een vrije runnaam in dit gebied.")
        target = run_path.with_name(stage.name)
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=target.parent) as spool:
                staged = Path(spool) / "invoer.gpkg"
                staged.write_bytes(stage.read_bytes())
                try:
                    if os.name == "nt":
                        staged.rename(target)
                    else:
                        target.hardlink_to(staged)
                except FileExistsError:
                    pass
        if (
            _scope(area_arguments(production | {"area_file": str(target)}))
            != run_path.parent.parent.name
        ):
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
    return {
        "run": run,
        "production": dict(values.get("production", {})),
        "when": values.get("when", ""),
        "datastore": os.environ.get("WATERLAGEN_DATASTORE"),
    }


def _save_run(values: dict, *, basis: Path | None = None) -> dict:
    form = _run_values(values)
    run = form["run"]
    name = run.get("name")
    target = _run_path(form)
    previous = values.get("draft_run", values["run"]).get("run_file")
    same_run = previous and Path(previous).resolve() == target
    save_as = bool(values.get("save_as"))
    if save_as and same_run:
        raise ValueError("Kies een andere naam voor de nieuwe run.")
    overwrite = bool(same_run and target.is_file())
    if not overwrite and target.parent.is_dir():
        drawn_file = Path(form["production"].get("area_file") or "")
        permitted = {drawn_file} if values.get("drawing") else set()
        if any(item not in permitted for item in target.parent.iterdir()):
            raise ValueError(
                "Deze runnaam bestaat al in dit gebied. Kies een vrije runnaam."
            )
    metadata = {"saved_at": datetime.now(UTC).isoformat()}
    copied_basis = None
    if save_as:
        run["wvOwned"] = False
        if not run.get("basis") and previous:
            source = Path(previous).resolve()
            if source.name == "run.toml" and source.is_file():
                old = drainage_runfile.read_form(source)
                copied_basis = _completed_basis(
                    old | {"run": run, "production": form["production"]}
                )
                if copied_basis:
                    run["basis"] = str(copied_basis)
                    form["when"] = "analyse"
        if form["production"]:
            form["production"]["run_id"] = name
    old_metadata = {}
    if overwrite:
        old = drainage_runfile.read_form(target)
        if old["kind"] != "run":
            raise ValueError("Kies een andere runnaam om deze instellingen te bewaren.")
        old_metadata = old.get("metadata", {})
    if basis is not None:
        metadata["basis_result"] = str(basis.resolve())
        metadata["basis_production"] = form["production"]
        metadata["basis_brand"] = run.get("brand", {})
    elif overwrite:
        for key in ("basis_result", "basis_production", "basis_brand"):
            if key in old_metadata:
                metadata[key] = old_metadata[key]
    content = drainage_runfile.encode_form(form, metadata=metadata)
    drainage_runfile.write_form(target, content, overwrite=overwrite)
    result = {
        "path": str(target),
        "run_file": str(target),
        "run_directory": str(target.parent),
        "run_id": name,
        "saved_at": metadata["saved_at"],
        "started": False,
    }
    if run.get("area", {}).get("saved"):
        result["area"] = run["area"]
    if copied_basis:
        result["completed_basis"] = str(copied_basis)
    return result


def _matches_started_basis(values: dict, metadata: dict) -> bool:
    production = values["production"]
    previous = metadata.get("basis_production", {})
    try:
        same = (
            (production.get("output_root") or "") == (previous.get("output_root") or "")
            and same_basis_settings(production, previous)
            and brand_config(values["run"].get("brand", {}))
            == brand_config(metadata.get("basis_brand", {}))
        )
        if not same:
            return False
        goals = extra_goal_identity(production)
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
            run.get("analyses", {}).get("upstream")
            or run.get("analyses", {}).get("sets")
            or any(
                scenario.get("calc") and scenario["code"] in available
                for scenario in run.get("scenarios", [])
            )
            or run.get("discharge", {}).get("replay")
        ):
            return values | {"run": run | {"basis": str(basis)}, "when": "analyse"}
        updates = {"run_id": basis.name}
        if complete:
            updates["run_mode"] = "resume"
    else:
        edition = hashlib.sha256(os.fsencode(basis)).hexdigest()[:16]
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
    if isinstance(basis, str) and basis and is_completed_basis(Path(basis)):
        return Path(basis)
    return None


def _list_saved_runs() -> list[dict]:
    rows = []
    candidates = [
        *drainage_runfile.iter_runs(_product_run_root(), "*/*/run.toml"),
        *drainage_runfile.iter_runs(_managed_run_root()),
    ]
    for path, form in candidates:
        run = form["run"]
        basis = _completed_basis(form)
        rows.append(
            {
                "path": str(path),
                "run_file": str(path),
                "run_directory": str(path.parent),
                "name": run["name"],
                "label": run.get("label", ""),
                "scope": (run.get("area") or {}).get("label") or "",
                "saved_at": form.get("metadata", {}).get("saved_at", ""),
                "status": "complete" if basis else "draft",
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
                raise ValueError(
                    "Kies de brandlagen opnieuw. Deze run bevat alleen een verwijzing "
                    "naar een oud brandlagenbestand."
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
    source = run.get("source")
    if source:
        with app.waterverdeling_lock:
            app.waterverdeling_original = Path(source).resolve()
    basis = _completed_basis(form)
    if basis and not run.get("basis"):
        form["completed_basis"] = str(basis)
    if path.is_relative_to(_managed_run_root()):
        form["legacy_location"] = True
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
        saved = _save_run(_with_saved_drawing(values))
        app.drainage_run_directory = Path(saved["run_directory"])
        return saved
    if action == "open-run":
        return _open_run(app, values)
    if action == "listed-runs":
        return {"runs": _list_saved_runs()}
    if action in {"start-run", "export-run"}:
        from .run_execution import export_run, start_run

        _require_confirmed_area(values)
        path = None
        if action == "export-run":
            name = values["run"]["name"]
            validate_run_options(name, resume=False, overwrite=False)
            path = app.dialogs.save(
                "Runscript exporteren", ".ps1", name + ".ps1", confirmoverwrite=False
            )
            if path is None:
                return {"cancelled": True}
            if path.suffix.casefold() != ".ps1":
                raise ValueError("Gebruik de extensie .ps1.")
        values = _with_saved_drawing(values)
        execution = _execution_values(values)
        if execution["run"]["name"] != values["run"]["name"]:
            execution = _with_saved_drawing(execution)
        draft = {}
        if execution.get("drawing") and not execution["run"].get("basis"):
            target = _run_path(_run_values(execution))
            if not target.is_file():
                draft = _save_run(execution)
                execution["run"]["run_file"] = draft["run_file"]
                if "draft_run" in execution:
                    execution["draft_run"]["run_file"] = draft["run_file"]
                app.drainage_run_directory = target.parent
        outputs = AnalysisOutputs()
        _commands(
            app, execution, outputs=outputs, reuse_scenarios=action == "start-run"
        )
        form = _run_values(execution)
        if execution["run"].get("basis"):
            form["run"]["basis"] = execution["run"]["basis"]
        content = drainage_runfile.encode_form(form, snapshot=action == "export-run")
        if path is not None:
            export_run(path, app.project, content)
            if form["run"].get("source"):
                with app.waterverdeling_lock:
                    source = Path(form["run"]["source"]).resolve()
                    app.waterverdeling_original = source
                    app.waterverdeling_writes.pop(source, None)
            return draft | {
                "path": str(path),
                "snapshot": str(path.with_suffix(".toml")),
            }
        # Een automatisch hergebruikte basis blijft de basis van het bestaande formulier.
        saved_values = (
            values
            if execution["run"].get("basis") and not values["run"].get("basis")
            else execution
        )
        saved = _save_run(saved_values, basis=outputs.basis_directory)
        app.drainage_run_directory = Path(saved["run_directory"])
        proc = start_run(app.project, content)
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
        if outputs.discharge_root is not None:
            prefix = ["pixi", "run", "--locked", *_drainage_environment(app.project)]
            steps = []
            for command in commands:
                words = read_commands(command)[0]
                if words[: len(prefix)] != prefix:
                    raise ValueError("Onverwachte Pixi-opdracht in de afvoeranalyse.")
                steps.append(words[len(prefix) :])
            plan = {
                "stappen": steps,
                "resultatenmap": str(outputs.discharge_root),
                "uitvoer": [str(output) for output in outputs.guarded],
                "runmaker": state,
            }
            content = json.dumps(
                plan, ensure_ascii=False, indent=2, allow_nan=False
            ).encode()
            checksum = hashlib.sha256(content).hexdigest()
            filename = f"afvoeranalyse-{checksum[:12]}.json"
            command = format_command([*prefix, "afvoeranalyses", filename])
            if powershell:
                relative_plan = f"(Join-Path $PSScriptRoot {quote(filename)})"
                script = _powershell_run(
                    [command.removesuffix(filename) + relative_plan], app.project
                )
            else:
                script = build_batch_script([command], app.project).replace(
                    f"afvoeranalyses {filename}", f'afvoeranalyses "%~dp0{filename}"'
                )
            state = {"runbestand": filename, "sha256": checksum}
            if path is not None:
                target = path.with_name(filename)
                with TemporaryDirectory(dir=target.parent) as temp:
                    staged = Path(temp) / filename
                    staged.write_bytes(content)
                    if not target.exists():
                        staged.replace(target)
                    elif target.read_bytes() != content:
                        raise ValueError(f"Runbestand is gewijzigd: {target}")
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
        if action == "network":
            path = Path(values["path"]).resolve()
        else:
            path = choose_basis_file(app.dialogs, root, recent_basis(root))
            if path is None:
                return {"cancelled": True}
        result = _network(path)
        entry = next(iter(_basis_list([result])), result)
        result.update(
            {key: entry[key] for key in ("saved_at", "run_directory") if key in entry}
        )
        remember_basis(root, path)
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
        preview = drainage_import.inspect_input(path)
        if preview["format"] != "waterlagen":
            return preview | {"source": str(path), "name": path.name}
        with app.waterverdeling_lock:
            result = drainage_input.read_input(path)
            app.waterverdeling_original = path.resolve()
        return result
    if action == "import-input":
        source = Path(values["source"]).resolve()
        folder = DataStore().source_folder("waterverdeling")
        folder.mkdir(parents=True, exist_ok=True)
        with app.waterverdeling_lock:
            choice = _waterverdeling_target(
                app, source, folder, f"{source.stem}-waterverdeling.gpkg"
            )
            if choice is None:
                return {"cancelled": True}
            target, expected = choice
            with TemporaryDirectory(dir=target.parent) as temp:
                staged = Path(temp) / target.name
                result = drainage_import.import_input(source, staged, values)
                drainage_input.publish_input(staged, target, expected)
            result["path"] = str(target)
            app.waterverdeling_original = source
            app.waterverdeling_writes[target.resolve()] = drainage_input.checksum(
                target
            )
        return result | {"owned": True}
    if action == "save-input":
        return _save_waterverdeling(
            app, values["run"], save_as=bool(values.get("save_as"))
        )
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
        return {"path": str(selection.path), "layer": selection.layer}
    raise ValueError("Onbekende kaartopdracht.")
