"""Kies een productie en bewaar de opdrachten als aanpasbare runfile."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, replace
from importlib.util import find_spec
from pathlib import Path

from waterlagen import areas
from waterlagen._production import validate_run_options, validate_run_target
from waterlagen._run_lock import run_is_locked
from waterlagen.areas import Area, area_from_bounds, area_name
from waterlagen.datastore import DataStore

from .script import format_command, start_commands
from .waterlagen_options import HelpText, OptionValue, extra_arguments

LAYERS = {
    "functioneel_landgebruik": "Functioneel landgebruik",
    "dem": "DEM (hoogte)",
    "inwoners": "Inwoners",
    "autos": "Auto's",
    "afwateringseenheden": "Afwateringseenheden",
}
WORKER_LAYERS = {"functioneel_landgebruik", "dem", "afwateringseenheden"}


def available_layers() -> dict[str, str]:
    """Geef de producties waarvoor het productpackage is geïnstalleerd."""
    wswo = find_spec("wswo_lagen") is not None
    drainage = find_spec("afwateringseenheden") is not None
    return {
        layer: label
        for layer, label in LAYERS.items()
        if (drainage if layer == "afwateringseenheden" else wswo)
    }


# Waterbeheercodes uit de HWH-waterschapsgrenzen.
AUTHORITIES = {
    "Aa en Maas": "38",
    "Amstel, Gooi en Vecht": "11",
    "Brabantse Delta": "25",
    "De Dommel": "27",
    "De Stichtse Rijnlanden": "14",
    "Delfland": "15",
    "Drents Overijsselse Delta": "59",
    "Hollands Noorderkwartier (HHNK)": "12",
    "Hollandse Delta": "40",
    "Hunze en Aa's": "33",
    "Limburg": "60",
    "Noorderzijlvest": "34",
    "Rijn en IJssel": "7",
    "Rijnland": "13",
    "Rivierenland": "9",
    "Scheldestromen": "42",
    "Schieland en de Krimpenerwaard": "39",
    "Vallei en Veluwe": "43",
    "Vechtstromen": "44",
    "Wetterskip Fryslân": "2",
    "Zuiderzeeland": "37",
}


LAYER_HELP = {
    "functioneel_landgebruik": HelpText(
        "Maakt een kaart met het gebruik van grond en gebouwen.",
        "functioneel-landgebruik",
        category="bewerkte-lagen",
    ),
    "dem": HelpText(
        "Maakt een hoogtemodel met terreinhoogtes en afgeleide gebouwhoogtes.",
        "dem",
        category="bewerkte-lagen",
    ),
    "inwoners": HelpText(
        "Verdeelt de CBS-inwonersaantallen over woonadressen per buurt.",
        "inwoners",
        category="bewerkte-lagen",
    ),
    "autos": HelpText(
        "Verdeelt de CBS-aantallen personenauto's over woonadressen per buurt.",
        "autos",
        category="bewerkte-lagen",
    ),
    "afwateringseenheden": HelpText(
        "Berekent welke gebieden naar hetzelfde deel van een primaire waterloop afwateren.",
        "afwateringseenheden",
        category="bewerkte-lagen",
    ),
}


@dataclass(frozen=True)
class RunSettings:
    """Keuzes voor één gebied en een of meer producties."""

    layers: tuple[str, ...]
    area_arguments: tuple[str, ...]
    run_id: str
    workers: int = 8
    resume: bool = False
    refresh_sources: bool = False
    brandlagen_config: Path | None = None
    extra_options: tuple[OptionValue, ...] = ()
    overwrite: bool = False
    debug: bool = False
    output_root: Path | None = None
    datastore_file: Path | None = None
    download_root: Path | None = None
    offline: bool = False
    ahn_coverage_report: Path | None = None

    @property
    def results_directory(self) -> Path:
        """Geef de gekozen resultatenmap of de standaardmap van Waterlagen."""
        return self.output_root or DataStore().processed_data_dir


def _scope(arguments: tuple[str, ...]) -> str:
    if len(arguments) in {2, 4} and arguments[0] == "--area-file":
        if not hasattr(areas, "area_from_file"):
            raise ValueError("Deze Waterlagen-versie ondersteunt --area-file nog niet.")
        layer = None
        if len(arguments) == 4:
            if arguments[2] != "--area-layer":
                raise ValueError("Kies een laag met --area-layer.")
            layer = arguments[3]
        return area_name(areas.area_from_file(Path(arguments[1]), layer=layer))
    if len(arguments) == 5 and arguments[0] == "--bounds":
        return area_name(area_from_bounds(arguments[1:]))
    if len(arguments) == 2:
        flag, value = arguments
        if flag == "--waterbeheercode":
            return area_name(",".join(areas.parse_authority_codes(value)))
        if flag == "--area" and value in {area.value for area in Area}:
            return area_name(value)
    raise ValueError(
        "Kies een waterschap, heel Nederland, rechthoek of polygoonbestand."
    )


def _validate(options: RunSettings) -> None:
    if not options.layers or any(layer not in LAYERS for layer in options.layers):
        raise ValueError("Kies minstens één basislaag.")
    if any(layer not in available_layers() for layer in options.layers):
        raise ValueError("Dit product is niet geïnstalleerd in deze productieomgeving.")
    _scope(options.area_arguments)
    validate_run_options(
        options.run_id, resume=options.resume, overwrite=options.overwrite
    )
    if (
        options.brandlagen_config is not None
        and "afwateringseenheden" in options.layers
    ):
        from afwateringseenheden.config import read_brandlagen_config

        try:
            read_brandlagen_config(options.brandlagen_config)
        except (ValueError, TypeError, OSError) as error:
            raise ValueError(f"Kan de brandlagen-TOML niet lezen: {error}") from error
    if options.workers < 1:
        raise ValueError("Workers moet minstens 1 zijn.")
    if options.refresh_sources and (options.resume or options.overwrite):
        raise ValueError("Bronnen opnieuw ophalen vereist een nieuwe run.")
    if options.refresh_sources and options.offline:
        raise ValueError("Kies offline werken of bronnen opnieuw ophalen.")
    if (
        options.ahn_coverage_report is not None
        and "dem" in options.layers
        and not any(
            item.layer == "dem"
            and item.flag == "ahn-version"
            and item.value in {"4", "5", "6"}
            for item in options.extra_options
        )
    ):
        raise ValueError("Een AHN-dekkingsrapport vereist een vaste AHN-versie.")
    for layer in options.layers:
        extra_arguments(
            layer,
            options.extra_options,
            authority=options.area_arguments[0] == "--waterbeheercode",
        )


def _existing_layers(options: RunSettings) -> tuple[str, ...]:
    """Zoek alleen bij de geselecteerde lagen en het gekozen gebied."""
    validate_run_options(options.run_id, resume=False, overwrite=False)
    scope = _scope(options.area_arguments)
    output_root = options.results_directory
    return tuple(
        layer
        for layer in options.layers
        if (output_root / layer / scope / options.run_id).exists()
    )


def _window_commands(options: RunSettings, project: Path | None = None) -> list[str]:
    """Hervat of vervang bestaande lagen; ontbrekende lagen beginnen nieuw."""
    existing = _existing_layers(options)
    output_root = options.results_directory
    scope = _scope(options.area_arguments)
    commands = []
    for layer in options.layers:
        present = layer in existing
        target = output_root / layer / scope / options.run_id
        if present and not (target / "run.json").is_file():
            raise ValueError(
                f"De map voor {LAYERS[layer]} bestaat, maar bevat geen run.json. "
                "Kies een nieuwe runnaam."
            )
        if present and not (options.resume or options.overwrite):
            raise ValueError(
                "Deze run bestaat al. Kies hervatten of opnieuw berekenen."
            )
        commands.extend(
            _commands(
                replace(
                    options,
                    layers=(layer,),
                    resume=present and options.resume,
                    overwrite=present and options.overwrite,
                ),
                project,
            )
        )
    if not commands:
        raise ValueError("Kies minstens één basislaag.")
    return commands


def _update_checkout(project: Path, output_roots: tuple[Path, ...] = ()) -> dict:
    """Haal wijzigingen op en werk de huidige branch alleen met een fast-forward bij."""
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}

    def git(*args: str, required: bool = True) -> str:
        try:
            result = subprocess.run(
                ["git", *args],
                cwd=project,
                env=environment,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as error:
            raise ValueError(
                "Git reageerde niet binnen een minuut. Probeer opnieuw."
            ) from error
        if result.returncode:
            if required:
                detail = result.stderr.strip() or result.stdout.strip()
                raise ValueError(f"Code bijwerken via Git is gestopt. {detail}")
            return ""
        return result.stdout.strip()

    branch = git("branch", "--show-current")
    if not branch:
        raise ValueError("Open een Git-branch voordat je de code bijwerkt.")
    remote = (
        git("config", "--get", f"branch.{branch}.remote", required=False) or "origin"
    )
    if remote != ".":
        git("fetch", "--", remote)
    upstream = git("rev-parse", "--symbolic-full-name", "@{upstream}", required=False)
    if not upstream:
        ref = f"refs/remotes/{remote}/{branch}"
        if git("rev-parse", "--verify", ref, required=False):
            upstream = ref
    if not upstream:
        raise ValueError(
            f"Voor branch {branch} is geen bronbranch gevonden op {remote}."
        )
    if not git("rev-list", "--max-count=1", f"HEAD..{upstream}"):
        return {"message": "De code is al bijgewerkt."}
    if git("rev-list", "--max-count=1", f"{upstream}..HEAD"):
        raise ValueError(
            f"Branch {branch} en {upstream.removeprefix('refs/remotes/')} hebben verschillende commits. Git kan de branch niet automatisch bijwerken."
        )
    if git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError(
            "Er staat een update klaar, maar er zijn lokale codewijzigingen. Bewaar die eerst met Git."
        )
    roots = {
        DataStore().processed_data_dir.resolve(),
        *(root.resolve() for root in output_roots),
    }
    for directory in roots:
        active = {
            marker.parent
            for name in (".run.lock", ".run.guard")
            for pattern in (
                f"*/*/*/{name}",
                f"afwateringseenheden/*/*/bovenstrooms/*/{name}",
            )
            for marker in directory.glob(pattern)
        }
        for path in sorted(active):
            if run_is_locked(path):
                raise ValueError(
                    f"Wacht met code bijwerken. De productie draait nog in {path}."
                )
    git(
        "-c",
        "merge.autostash=false",
        "merge",
        "--ff-only",
        "--no-overwrite-ignore",
        upstream,
    )
    return {
        "message": f"Code bijgewerkt vanaf {upstream.removeprefix('refs/remotes/').removeprefix('refs/heads/')}.",
        "detail": "Open de Runmaker opnieuw om de nieuwe code te laden.",
    }


def _start_code_update(project: Path, output_roots: tuple[Path, ...] = ()) -> dict:
    """Start de bestaande updater buiten de actieve productieomgeving."""
    launcher = project / (
        "code_bijwerken.bat" if sys.platform == "win32" else "code_bijwerken.sh"
    )
    if not launcher.is_file():
        if (project / ".git").exists():
            return _update_checkout(project, output_roots)
        raise ValueError(
            "Geen updateprogramma of Git-checkout gevonden in deze projectmap."
        )
    environment = os.environ.copy()
    for name in tuple(environment):
        if name.startswith("CONDA_") or name in {
            "PIXI_ENVIRONMENT_NAME",
            "PIXI_ENVIRONMENT_PLATFORMS",
            "PIXI_IN_SHELL",
            "PIXI_PROJECT_MANIFEST",
            "PIXI_PROJECT_ROOT",
            "PIXI_PROJECT_NAME",
            "PIXI_PROJECT_VERSION",
            "PIXI_PROMPT",
            "GDAL_DATA",
            "GDAL_DRIVER_PATH",
            "PROJ_DATA",
        }:
            environment.pop(name)
        elif name.upper() in {"SSL_CERT_DIR", "SSL_CERT_FILE"} and re.search(
            r"\.pixi[\\/]envs[\\/]", environment[name], re.IGNORECASE
        ):
            environment.pop(name)
        elif name.upper() == "PATH":
            environment[name] = os.pathsep.join(
                part
                for part in environment[name].split(os.pathsep)
                if not re.search(r"\.pixi[\\/]envs[\\/]", part, re.IGNORECASE)
            )
    arguments = [launcher] if sys.platform == "win32" else ["sh", launcher]
    start_commands(format_command(arguments), project, env=environment)
    return {"closing": True}


def _layer_flags(layer: str, options: RunSettings, *, resume: bool) -> list[str | Path]:
    """Gebruik dezelfde productieopties voor een opgeslagen script en een directe start."""
    arguments: list[str | Path] = []
    if options.download_root:
        arguments.extend(["--ahn-download-dir", options.download_root])
    if options.datastore_file:
        arguments.extend(["--datastore", options.datastore_file])
    if layer == "dem" and not any(
        item.layer == "dem" and item.flag in {"ahn-version", "ahn-vrt"} and item.value
        for item in options.extra_options
    ):
        arguments.extend(["--ahn-version", "latest"])
    if layer == "dem" and options.ahn_coverage_report is not None:
        arguments.extend(["--ahn-coverage-report", options.ahn_coverage_report])
    if options.output_root is not None:
        arguments.extend(["--output-root", options.output_root.resolve()])
    if layer in WORKER_LAYERS:
        arguments.extend(["--workers", str(options.workers)])
    if resume:
        arguments.append("--resume")
    if options.refresh_sources:
        arguments.append("--refresh-sources")
    if options.offline:
        arguments.append("--offline")
    if options.overwrite:
        arguments.append("--overwrite")
    if options.debug:
        arguments.append("--debug")
    if layer == "afwateringseenheden" and options.brandlagen_config is not None:
        arguments.extend(["--brandlagen-config", options.brandlagen_config.resolve()])
    arguments.extend(
        extra_arguments(
            layer,
            options.extra_options,
            authority=options.area_arguments[0] == "--waterbeheercode",
        )
    )
    return arguments


def _drainage_environment(project: Path) -> list[str]:
    """Kies de aparte PCRaster-omgeving wanneer het project die declareert."""
    manifest = project / "pixi.toml"
    if manifest.is_file():
        with manifest.open("rb") as stream:
            if "afwateringseenheden" in tomllib.load(stream).get("environments", {}):
                return ["--environment", "afwateringseenheden"]
    return []


def _product_environment(project: Path, layer: str) -> list[str]:
    """Kies de productomgeving uit dezelfde Pixi-workspace als de Runmaker."""
    if layer == "afwateringseenheden":
        return _drainage_environment(project)
    manifest = project / "pixi.toml"
    if manifest.is_file():
        with manifest.open("rb") as stream:
            if "wswo" in tomllib.load(stream).get("environments", {}):
                return ["--environment", "wswo"]
    return []


def _commands(options: RunSettings, project: Path | None = None) -> list[str]:
    """Maak één direct aanpasbaar Pixi-commando per laag."""
    _validate(options)
    area_arguments: list[str | Path] = list(options.area_arguments)
    if area_arguments[0] == "--bounds":
        area_arguments = [
            "--bounds",
            *(str(float(value)) for value in options.area_arguments[1:]),
        ]
    elif area_arguments[0] == "--area-file":
        area_arguments[1] = Path(options.area_arguments[1]).resolve()
    project = project if project is not None else Path(__file__).resolve().parents[2]
    commands = []
    for layer in options.layers:
        environment = _product_environment(project, layer)
        arguments = [
            "pixi",
            "run",
            "--locked",
            *environment,
            layer,
            *area_arguments,
            "--run-id",
            options.run_id,
        ]
        arguments.extend(_layer_flags(layer, options, resume=options.resume))
        commands.append(format_command(arguments))
    return commands


def _start(options: RunSettings, project: Path) -> int:
    """Hervat alleen bestaande runs; de bestaande CLI bewaakt compatibiliteit."""
    _validate(options)
    scope = _scope(options.area_arguments)
    output_root = options.results_directory
    for layer in options.layers:
        target = output_root / layer / scope / options.run_id
        resume = options.resume and target.exists()
        validate_run_target(
            output_root,
            layer,
            scope,
            options.run_id,
            resume=resume,
            overwrite=options.overwrite,
        )
        environment = _product_environment(project, layer)
        executable = ["pixi", "run", "--locked", *environment, layer]
        command = [
            *executable,
            *options.area_arguments,
            "--run-id",
            options.run_id,
        ]
        command.extend(
            str(flag) for flag in _layer_flags(layer, options, resume=resume)
        )
        action = "Nieuwe run"
        if resume:
            action = "Hervatten"
        elif options.overwrite:
            action = "Overschrijven"
        print(f"{action}: {LAYERS[layer]} ({options.run_id})", flush=True)
        result = subprocess.run(command, cwd=project, check=False)
        if result.returncode:
            return result.returncode
    return 0


def main() -> int:
    """Open het keuzevenster of start één laag vanuit een opgeslagen script."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--start", choices=LAYERS)
    parser.add_argument("--run-id")
    parser.add_argument("--output-root", type=Path)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--refresh-sources", action="store_true")
    parser.add_argument("--brandlagen-config", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--waterbeheercode")
    group.add_argument("--area", choices=[area.value for area in Area])
    group.add_argument("--bounds", nargs=4)
    group.add_argument("--area-file", type=Path)
    parser.add_argument("--area-layer")
    args = parser.parse_args()
    project = Path.cwd()
    if not (project / "pixi.toml").is_file():
        parser.error("Start vanuit de projectmap waar pixi.toml staat.")
    if not args.start:
        from .browser_server import open_browser

        open_browser(project)
        return 0
    if not args.run_id:
        parser.error("Geef een runnaam op met --run-id.")
    if args.area_layer and args.area_file is None:
        parser.error("--area-layer vereist --area-file.")
    if args.area_file is not None:
        area_arguments = ("--area-file", str(args.area_file))
        if args.area_layer is not None:
            area_arguments += ("--area-layer", args.area_layer)
    elif args.bounds:
        area_arguments = ("--bounds", *args.bounds)
    elif args.waterbeheercode:
        area_arguments = ("--waterbeheercode", args.waterbeheercode)
    else:
        area_arguments = ("--area", args.area or "nederland")
    try:
        return _start(
            RunSettings(
                (args.start,),
                area_arguments,
                args.run_id,
                args.workers,
                args.resume,
                args.refresh_sources,
                args.brandlagen_config,
                overwrite=args.overwrite,
                debug=args.debug,
                output_root=args.output_root,
            ),
            project,
        )
    except (ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
