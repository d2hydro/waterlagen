"""Maak een bovenstroomse run vanaf een voltooide basisrun."""

import json
from pathlib import Path
from typing import TYPE_CHECKING

from afwateringseenheden.classificatiebron import (
    CLASS_LAYER,
    MANAGEMENT_POINTS_LAYER,
    lees_classificaties,
)
from afwateringseenheden.model import read_model
from afwateringseenheden.upstream import read_goals, resolve_goals
from afwateringseenheden.upstream_files import analysis_arguments
from afwateringseenheden.upstream_network import CompletedRun
from afwateringseenheden.upstream_scenario import ALL_WEIRS
from pyogrio import list_layers

from .native_dialogs import last_directory, remember_directory
from .script import format_command
from .waterlagen import _drainage_environment

if TYPE_CHECKING:
    from .native_dialogs import NativeDialogs


BASIS_FILENAME = "afwateringseenheden.gpkg"
BASIS_FILE_MESSAGE = (
    "Kies het bestand afwateringseenheden.gpkg in de map van een voltooide run."
)


def basis_metadata(path: Path) -> dict:
    """Lees de status van een basisrun zonder kaartlagen te laden."""
    file = path / "run.json"
    try:
        data = json.loads(file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise ValueError(BASIS_FILE_MESSAGE) from None
    if (
        not isinstance(data, dict)
        or data.get("dataset") != "afwateringseenheden"
        or data.get("status") != "complete"
    ):
        raise ValueError(BASIS_FILE_MESSAGE)
    return data


def recent_basis(results_root: Path) -> Path | None:
    """Zoek de laatst geopende, voltooide basisrun bij deze resultatenmap."""
    path = last_directory(f"basisrun:{results_root.resolve()}")
    if path is None:
        previous = last_directory("open:Kies afwateringseenheden.gpkg van de run")
        if previous and previous.is_relative_to(results_root.resolve()):
            path = previous
    if path and (path / BASIS_FILENAME).is_file():
        try:
            basis_metadata(path)
            return path
        except ValueError:
            pass
    return None


def remember_basis(results_root: Path, path: Path) -> None:
    """Onthoud de basisrun voor het menu en de bestandskiezer."""
    remember_directory(f"basisrun:{results_root.resolve()}", path)


def choose_basis_file(
    dialogs: "NativeDialogs",
    results_root: Path,
    previous: Path | None,
    *,
    allow_standalone: bool = False,
) -> Path | None:
    """Kies het kaartbestand en geef de map van het gekozen model terug."""
    root = results_root / "afwateringseenheden"
    initialdir = previous or root
    if not initialdir.is_dir():
        initialdir = root if root.is_dir() else results_root
    selected = dialogs.open(
        "Kies afwateringseenheden.gpkg van de run",
        BASIS_FILENAME,
        initialdir=initialdir,
    )
    if selected is None:
        return None
    if selected.name.casefold() != BASIS_FILENAME or not selected.is_file():
        raise ValueError(BASIS_FILE_MESSAGE)
    path = selected.parent
    if not allow_standalone:
        basis_metadata(path)
    else:
        try:
            basis_metadata(path)
        except ValueError:
            read_model(selected)
    return path


def completed_runs(results_root: Path) -> list[dict[str, str]]:
    """Som voltooide basisruns op op basis van hun run.json."""
    runs = []
    for file in sorted((results_root / "afwateringseenheden").glob("*/*/run.json")):
        try:
            meta = basis_metadata(file.parent)
        except ValueError:
            continue
        runs.append(
            {
                "path": str(file.parent),
                "name": meta.get("run_id") or file.parent.name,
                "scope": meta.get("scope") or file.parent.parent.name,
            }
        )
    return runs


def validate_goal_file(run: CompletedRun, path: Path, layer: str | None) -> None:
    """Controleer de gekozen puntenlaag op het netwerk van de basisrun."""
    if not path.is_file():
        raise ValueError("Kies een GeoPackage met punten.")
    rows = read_goals(path, layer)
    if rows.empty:
        raise ValueError("De gekozen puntenlaag is leeg.")
    resolve_goals(run, rows)


def upstream_command(project: Path, values: dict) -> str:
    """Valideer de gekozen invoer en bouw de bovenstroomse Pixi-opdracht."""
    if not values.get("basis"):
        raise ValueError("Kies de map van een voltooide basisrun.")
    basis = Path(values["basis"]).resolve()
    run = CompletedRun(basis)
    goals: str | Path = ALL_WEIRS
    goal_layer = None
    if values["targets"] == "file":
        goals = Path(values.get("goals") or "").resolve()
        goal_layer = (values.get("goalLayer") or "").strip() or None
        validate_goal_file(run, goals, goal_layer)
    elif values["targets"] != "all":
        raise ValueError("Kies alle stuwen of een doelenbestand.")
    classes = None
    inlet_mode = values["inlets"]
    if inlet_mode == "file":
        classes = Path(values.get("classes") or "").resolve()
        if not classes.is_file():
            raise ValueError("Kies het GeoPackage met inlaten en doorlaten.")
        layers = {name.casefold(): name for name, kind in list_layers(classes)}
        layer = (
            values.get("layer")
            or layers.get(CLASS_LAYER)
            or layers.get(MANAGEMENT_POINTS_LAYER, CLASS_LAYER)
        )
        field = values.get("field") or "classificatie"
        lees_classificaties(
            classes, layer, field, require_recognized=layer != MANAGEMENT_POINTS_LAYER
        )
    elif inlet_mode not in {"inherit", "none"}:
        raise ValueError("Kies hoe de run de inlaten moet gebruiken.")
    arguments = analysis_arguments(
        basis,
        goals,
        classes,
        goal_layer=goal_layer,
        inherit=inlet_mode != "none",
        include_waterways=bool(values.get("lines")),
        include_parts=bool(values.get("parts")),
        qgis_project=bool(values.get("qgis")),
        command=(
            "pixi",
            "run",
            "--locked",
            *_drainage_environment(project),
            "bovenstrooms",
        ),
    )
    if classes is not None:
        arguments.extend(["--classificatielaag", layer, "--classificatieveld", field])
    return format_command(arguments)


def read_upstream_command(words: list[str], project: Path) -> dict | None:
    """Herstel de invoer uit een zelfstandig bovenstrooms runscript."""
    from afwateringseenheden.upstream_cli import _parser

    args = words[2:]
    if args[:1] == ["--locked"]:
        args = args[1:]
    if args[:2] == ["--environment", "afwateringseenheden"]:
        args = args[2:]
    if args[:1] != ["bovenstrooms"]:
        return None
    try:
        options = _parser().parse_args(args[1:])
    except SystemExit as error:
        raise ValueError("Controleer de opties van de bovenstroomse run.") from error
    if options.uitvoer:
        raise ValueError(
            "Dit script heeft een vaste uitvoerlocatie. Start het rechtstreeks om die locatie te behouden."
        )
    return {
        "basis": str((project / options.bestaande_run).resolve()),
        "targets": "all" if options.waterdoelen == ALL_WEIRS else "file",
        "goals": ""
        if options.waterdoelen == ALL_WEIRS
        else str((project / options.waterdoelen).resolve()),
        **({"goalLayer": options.puntenlaag} if options.puntenlaag else {}),
        "inlets": "file"
        if options.inlaten
        else "none"
        if options.zonder_inlaten
        else "inherit",
        "classes": str((project / options.inlaten).resolve())
        if options.inlaten
        else "",
        "layer": options.classificatielaag or "",
        "field": options.classificatieveld or "classificatie",
        "lines": options.met_waterlopen,
        "parts": options.met_deelvlakken,
        "qgis": options.qgis_project,
    }
