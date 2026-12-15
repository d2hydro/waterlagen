"""Koppel de drainageformulieren aan de bestaande productieopdrachten."""

import base64
import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import pyogrio
from afwateringseenheden.config import read_brandlagen_config
from afwateringseenheden.discharge_supply import validate_discharge_raster
from afwateringseenheden.upstream import goal_layers
from afwateringseenheden.upstream_classes import MissingHydamoSource, structures
from afwateringseenheden.upstream_files import analysis_arguments
from afwateringseenheden.upstream_network import CompletedRun
from afwateringseenheden.upstream_scenario import ALL_WEIRS, scenario_preview
from pyproj import Transformer
from shapely import STRtree, get_point
from waterlagen.datastore import DataStore

from . import drainage_import, drainage_input
from .brandlagen import custom_layer_names
from .map_data import save_polygon
from .script import build_batch_script, format_command, save_script
from .upstream_map import UpstreamMap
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


def _upstream_targets(app, basis: Path, picks: list[dict]):
    with app._upstream_lock:
        goal_map = getattr(app, "drainage_goal_map", None)
        if goal_map is None or goal_map.run.path != basis:
            goal_map = UpstreamMap(app.project, app.dialogs)
            goal_map.run = CompletedRun(basis)
            try:
                goal_map.objects = structures(goal_map.run)
            except MissingHydamoSource:
                goal_map.objects = None
            app.drainage_goal_map = goal_map
        return pd.concat(
            [goal_map.runmaker_goal(pick) for pick in picks], ignore_index=True
        )


@dataclass
class AnalysisOutputs:
    goal_file: tuple[Path, Path, list[dict]] | None = None
    discharge_root: Path | None = None
    guarded: list[Path] = field(default_factory=list)
    paths: dict[str, Path] = field(default_factory=dict)
    existing: bool = False


def _commands(
    app, values: dict, *, outputs: AnalysisOutputs | None = None, preview: bool = False
) -> list[str]:
    r = values["run"]
    production = values["production"]
    args = ["pixi", "run", "--locked", *_drainage_environment(app.project)]
    commands = []
    if r.get("basis"):
        if values["when"] != "analyse":
            raise ValueError("Gebruik een voltooide basisrun alleen voor analyses.")
        basis = Path(r["basis"]).resolve()
        basis_metadata(basis)
    else:
        options, _ = app._command_options(production)
        if options.layers != ("afwateringseenheden",):
            raise ValueError("Kies afwateringseenheden als basislaag.")
        commands.extend(app.commands(production))
        if outputs is not None:
            outputs.existing = options.resume or options.overwrite
        basis = (
            options.results_directory
            / "afwateringseenheden"
            / _scope(options.area_arguments)
            / options.run_id
        )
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
    scenarios = [item for item in r["scenarios"] if item["calc"]]
    root = (
        Path(discharge["root"]).resolve()
        if discharge["root"]
        else basis / "afvoerkaart"
    )
    if outputs is not None:
        if source is not None:
            outputs.paths["WATERVERDELING"] = source
        if scenarios and not root.is_relative_to(basis):
            outputs.paths["RESULTATEN"] = root
        outputs.paths["BASISRUN"] = basis
    selected_goals = a.get("upstreamTargets", ALL_WEIRS)
    proposed = a.get("goals", [])
    goals = ALL_WEIRS
    planned: set[Path] = set()
    guarded: list[Path] = []
    output_root = basis / "bovenstrooms"
    name = Path(r["name"]).name
    if a["upstream"]:
        if selected_goals == "punten":
            if not proposed:
                raise ValueError("Kies minstens één punt voor Afstroomgebieden.")
            goals = _free_path(output_root / f"doelen-{name}.gpkg", planned)
            if outputs is not None:
                outputs.goal_file = (goals, basis, proposed)
        elif selected_goals != ALL_WEIRS:
            goals = Path(selected_goals).resolve()
            validate_goal_file(CompletedRun(basis), goals, a.get("goalLayer") or None)

    own_points = a["upstream"] and selected_goals != ALL_WEIRS

    def upstream(mode, purpose, targets, *, explicit, inherit=False):
        directory = (
            _free_path(output_root / f"{purpose}-inlaten-{mode}", planned)
            if explicit
            else None
        )
        output = directory / "afvoergebied.gpkg" if directory is not None else None
        words = analysis_arguments(
            basis,
            targets,
            source if mode == "dicht" and not inherit else None,
            goal_layer=a.get("goalLayer")
            if own_points and targets != ALL_WEIRS and selected_goals != "punten"
            else None,
            inherit=inherit,
            include_waterways=a["withLines"]
            if purpose == "afstroomgebieden"
            else False,
            include_parts=a["withSub"] if purpose == "afstroomgebieden" else False,
            qgis_project=purpose == "afstroomgebieden",
            command=(*args, "bovenstrooms"),
        )
        if mode == "dicht" and source is not None and not inherit:
            words.extend(["--classificatielaag", "inlaten_doorlaten"])
        if output is not None:
            words.extend(["--uitvoer", output])
            guarded.append(directory)
        commands.append(format_command(words))
        return output

    references = bool(
        scenarios and r["points"] and discharge.get("references", not own_points)
    )
    has_inlets = source is not None and any(
        p.get("klass") == "inlaat" for p in r["points"]
    )
    upstream_outputs = {}
    inherits_inlets = a.get("inlets") == "inherit"
    if a["upstream"]:
        mode = a.get("inlets") or ("open" if a.get("noInlets") else "dicht")
        if inherits_inlets:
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
            )
    reference_outputs = {}
    if references:
        if not own_points and not inherits_inlets:
            reference_outputs.update(upstream_outputs)
        for state in ("open", "dicht"):
            if not reference_outputs.get(state):
                reference_outputs[state] = upstream(
                    state, "referentie", ALL_WEIRS, explicit=True
                )

    scenario_outputs = []
    checked_rasters = set()
    for s in scenarios:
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
        ]
        has_rules = source is not None
        if has_rules:
            words.extend(["--waterverdeling", str(source)])
            if directory.name != s["code"]:
                words.extend(["--kies-scenario", s["code"]])
        load = s["load"]
        if load["type"] == "vast":
            number = float(load["mmd"])
            if number < 0:
                raise ValueError("Vul een positieve afvoer of nul in.")
            words.extend(
                [
                    "--mm-per-dag",
                    str(number if has_rules else number * float(s["factor"]) / 100),
                ]
            )
        else:
            raster = Path(load.get("file") or "").resolve()
            if raster not in checked_rasters:
                validate_discharge_raster(raster)
                checked_rasters.add(raster)
            words.extend(["--afvoerraster", str(raster)])
            if not has_rules:
                words.extend(["--rasterpercentage", str(s["factor"])])
        if not has_rules and s["code"] in {"winter", "zomer", "zomer_droog"}:
            words.extend(
                ["--seizoen", {"zomer_droog": "droge-zomer"}.get(s["code"], s["code"])]
            )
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
        raise ValueError("Kies een afvoerkaart of bovenstroomse berekening.")
    return commands


def _network(path: Path) -> dict:
    meta = basis_metadata(path)
    parameters = meta.get("parameters") or {}
    gpkg = path / "watersysteem.gpkg"
    layers = dict(pyogrio.list_layers(gpkg))
    segment_layer = "hydroobject_segment"
    fields = pyogrio.read_info(gpkg, layer=segment_layer)["fields"]
    categories = [
        c
        for c in ("categorieoppervlaktewater", "categorieoppwaterlichaam")
        if c in fields
    ]
    lines = pyogrio.read_dataframe(
        gpkg,
        layer=segment_layer,
        columns=[
            "bron_id",
            "code",
            "segment_id",
            "naam",
            *categories,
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
    for gp, layer, code, typ in (
        (gpkg, "hydroobject_verbinding", "kunstwerk_code", "objecttype"),
        (
            path / "inlaten-en-doorlaten.gpkg",
            "kunstwerkclassificaties",
            "kunstwerkcode",
            "kunstwerktype",
        ),
    ):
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
                symbol = {
                    "stuw": "S",
                    "gemaal": "G",
                    "gemaal beheerregister": "G",
                    "duiker": "D",
                    "duiker/sifon/hevel": "D",
                    "afsluitmiddel": "A",
                }.get(str(kind).strip().lower(), "K")
                works.append([symbol, str(key), geom.x, geom.y])
                known.add(key)
    return {
        "path": str(path),
        "name": meta.get("run_id") or path.name,
        "scope": meta.get("scope") or path.parent.name,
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
                "waterloop_snapafstand",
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
    brand = values.get("previewBrand")
    if not drawing and not brand:
        return _commands(app, values, outputs=outputs, preview=True)
    production = dict(values["production"])
    provisional_paths = {}
    with TemporaryDirectory() as temp:
        if drawing:
            stage = Path(temp) / "eigen-gebied.gpkg"
            save_polygon(drawing, stage)
            production.update(
                drawing_saved=True, area_file=str(stage), area_layer="gebied"
            )
            provisional_paths[str(stage)] = str(app.project / stage.name)
        if brand:
            stage = Path(temp) / "brandlagen.toml"
            stage.write_text(brand, encoding="utf-8")
            production["extra_options"] = [
                option | {"value": str(stage)}
                if option["flag"] == "brandlagen-config"
                else option
                for option in production["extra_options"]
            ]
            provisional_paths[str(stage)] = str(app.project / stage.name)
        commands = _commands(
            app, values | {"production": production}, outputs=outputs, preview=True
        )
    for staged, proposed in provisional_paths.items():
        commands = [
            command.replace(format_command([staged]), format_command([proposed]))
            for command in commands
        ]
    return commands


def _brand_input(path: Path) -> dict:
    config = read_brandlagen_config(path)
    return {
        "path": str(path),
        "config": {
            "lagen": [
                {
                    **(
                        {"bron": layer.bron}
                        if layer.bron
                        else {"path": str(layer.required_path), "layer": layer.layer}
                    ),
                    "brandwaarde": layer.brandwaarde,
                    "prioriteit": layer.prioriteit,
                }
                for layer in config.lagen
            ],
            "defaults": {
                "brandwaarde": config.brandwaarde,
                "prioriteit": config.prioriteit,
            },
            "geisoleerde_branddiepte_m": config.geisoleerde_branddiepte_m,
        },
    }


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
    return {
        "waterverdeling": data,
        "verwijderde_scenarios": [
            code for code, scenario in previous.items() if scenario["calc"]
        ],
    }


def dispatch(app, action: str, values: dict) -> dict:
    if action in {"preview", "save"}:
        name = Path(values["run"]["name"]).name
        path = None
        if action == "save":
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
        script = build_batch_script(commands, app.project, paths=outputs.paths)
        state = {
            "run": values["run"],
            "when": values["when"],
            "datastore": os.environ.get("WATERLAGEN_DATASTORE"),
        }
        details = script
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
            script = build_batch_script([command], app.project).replace(
                f"afvoeranalyses {filename}", f'afvoeranalyses "%~dp0{filename}"'
            )
            state = {"runbestand": filename, "sha256": checksum}
            if path is not None:
                target = path.with_name(filename)
                with TemporaryDirectory(dir=target.parent) as temp:
                    staged = Path(temp) / filename
                    staged.write_bytes(content)
                    try:
                        target.hardlink_to(staged)
                    except FileExistsError:
                        if target.read_bytes() != content:
                            raise ValueError(
                                f"Runbestand is gewijzigd: {target}"
                            ) from None
        if action == "preview":
            visible = [
                line
                for line in script.splitlines()
                if line.startswith(("pixi run ", "cd /d "))
                or any(line.startswith(f'set "{name}=') for name in outputs.paths)
            ]
            return {
                "script": script,
                "commands": "\n".join(visible),
                "steps": details,
                "existing": outputs.existing,
            }
        encoded = base64.b64encode(json.dumps(state, allow_nan=False).encode()).decode()
        digest = hashlib.sha256(script.encode()).hexdigest()
        header = "".join(
            "rem waterlagen-ontwerp " + encoded[i : i + 3000] + "\n"
            for i in range(0, len(encoded), 3000)
        )
        script = script.replace(
            "@echo off\n",
            "@echo off\nrem waterlagen-script " + digest + "\n" + header,
            1,
        )
        if outputs.goal_file is not None:
            target, basis, picks = outputs.goal_file
            target.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=target.parent) as temp:
                staging = Path(temp) / target.name
                _upstream_targets(app, basis, picks).to_file(
                    staging, layer="doelen", index=False
                )
                target.hardlink_to(staging)
        proc = save_script(script, path, app.project, start=bool(values.get("start")))
        if proc is not None:
            app._production_windows.append(proc)
        return {"path": str(path), "started": proc is not None}
    if action == "open-script":
        path = app.dialogs.open("Runscript openen", "*.bat *.ps1")
        if not path:
            return {"cancelled": True}
        saved = path.read_text(encoding="utf-8-sig")
        chunks = [
            line.removeprefix("rem waterlagen-ontwerp ")
            for line in saved.splitlines()
            if line.startswith("rem waterlagen-ontwerp ")
        ]
        if chunks:
            digest = next(
                (
                    line.split()[-1]
                    for line in saved.splitlines()
                    if line.startswith("rem waterlagen-script ")
                ),
                "",
            )
            script = "".join(
                line
                for line in saved.splitlines(keepends=True)
                if not line.startswith(
                    ("rem waterlagen-script ", "rem waterlagen-ontwerp ")
                )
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
        result = {"production": form_values(options)}
        brand = next(
            (
                option.value
                for option in options.extra_options
                if option.flag == "brandlagen-config"
            ),
            None,
        )
        if brand:
            result["brand"] = _brand_input(Path(brand))
        return result
    if action == "goal-propose":
        basis = Path(values["path"]).resolve()
        picked = _upstream_targets(app, basis, [values["pick"]])
        return {"segments": picked.segment_id.tolist()}
    if action == "listed-runs":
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
        return {"runs": runs}
    if action in {"network", "basis"}:
        root = DataStore().processed_data_dir
        if action == "network":
            path = Path(values["path"]).resolve()
        else:
            path = choose_basis_file(app.dialogs, root, recent_basis(root))
            if path is None:
                return {"cancelled": True}
        result = _network(path)
        remember_basis(root, path)
        return result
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
            "brand": "*.toml",
            "own": "*.gpkg",
            "goals": "*.gpkg",
        }
        kind = values["kind"]
        path = app.dialogs.open("Bestand kiezen", patterns[kind])
        if not path:
            return {"cancelled": True}
        if kind == "brand":
            return _brand_input(path)
        if kind == "raster":
            validate_discharge_raster(path)
        result = {"path": str(path)}
        if kind == "goals":
            result["layers"] = goal_layers(path)
        if kind == "own":
            result["layers"] = custom_layer_names(path)
        return result
    if action == "save-brand":
        content = values["toml"]
        path = app.dialogs.save("Brandlagen opslaan", ".toml", "brandlagen.toml")
        if not path:
            return {"cancelled": True}
        if path.suffix.lower() != ".toml":
            raise ValueError("Gebruik de extensie .toml.")
        with TemporaryDirectory(dir=path.parent) as temp:
            stage = Path(temp) / path.name
            stage.write_text(content, encoding="utf8")
            read_brandlagen_config(stage)
            stage.replace(path)
        return {"path": str(path)}
    raise ValueError("Onbekende kaartopdracht.")
