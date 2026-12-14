"""Start een getoetste Runmaker-configuratie met of zonder kaartvenster."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, cast
from uuid import uuid4

from .script import format_command, quote, read_commands, start_commands
from .waterlagen import _drainage_environment, _existing_layers

if TYPE_CHECKING:
    from .native_dialogs import NativeDialogs


def _launcher(project: Path) -> str:
    return format_command(
        [
            "pixi",
            "run",
            "--locked",
            *_drainage_environment(project),
            "python",
            "-m",
            "tools.runscript_maken.run_execution",
        ]
    )


def _input_digest(values: dict) -> str:
    """Signaleer wijzigingen aan gekoppelde invoer voordat de export draait."""
    from afwateringseenheden.extra_goals import read_extra_goals

    from .drainage_design import analysis_distribution, area_sets
    from .drainage_reuse import extra_goal_identity

    source = analysis_distribution(values["run"])
    digest = hashlib.sha256()
    if source:
        with source.open("rb") as stream:
            source_digest = hashlib.file_digest(stream, "sha256")
        expected = values.get("metadata", {}).get("waterverdeling", {}).get("sha256")
        if expected and source_digest.hexdigest() != expected:
            raise ValueError("De gekoppelde invoer wijkt af. Exporteer opnieuw.")
        digest.update(source_digest.digest())
    if not values["run"].get("basis"):
        goals = extra_goal_identity(values["production"])
        if goals is not None:
            digest.update(json.dumps(goals, sort_keys=True).encode())
    for settings in area_sets(values["run"]):
        if settings["source"] == "puntenbestand":
            goals = read_extra_goals(
                Path(settings["path"]),
                settings.get("layer"),
                layer_option="--puntenlaag",
            )
            digest.update(json.dumps(goals.identity(), sort_keys=True).encode())
    return digest.hexdigest()


def export_run(path: Path, project: Path, content: bytes) -> None:
    """Bewaar een nieuw paar en laat bestaande scripts en configuraties intact."""
    from .drainage_runfile import read_form_bytes

    if path.suffix.lower() != ".ps1":
        raise ValueError("Gebruik de extensie .ps1.")
    config = path.with_suffix(".toml")
    if path.exists() or config.exists():
        raise ValueError("Kies een vrije naam voor het script en de bijbehorende TOML.")
    checksum = hashlib.sha256(content).hexdigest()
    inputs = _input_digest(read_form_bytes(content, snapshot_directory=path.parent))
    script = f"""$ErrorActionPreference = 'Stop'
$config = [IO.Path]::ChangeExtension($PSCommandPath, '.toml')
Push-Location -LiteralPath {quote(str(project.resolve()))}
try {{
    {_launcher(project)} $config {checksum} --inputs {inputs}
    if ($LASTEXITCODE -ne 0) {{ throw "Berekening gestopt met foutcode $LASTEXITCODE." }}
}} finally {{
    Pop-Location
}}
"""
    _write_new(config, content)
    try:
        _write_new(path, script.encode("utf-8-sig"))
    except OSError:
        config.unlink(missing_ok=True)
        raise


def _write_new(path: Path, content: bytes) -> None:
    stream = path.open("xb")
    try:
        with stream:
            stream.write(content)
    except OSError:
        path.unlink(missing_ok=True)
        raise


def start_run(project: Path, content: bytes) -> subprocess.Popen:
    """Geef het nieuwe proces een eigen kopie, ook als het concept meteen wijzigt."""
    with NamedTemporaryFile(suffix=".toml", delete=False) as file:
        path = Path(file.name)
        file.write(content)
    if os.getenv("PIXI_ENVIRONMENT_NAME") == "afwateringseenheden":
        launcher = format_command(
            [Path(sys.executable), "-m", "tools.runscript_maken.run_execution"]
        )
    else:
        launcher = _launcher(project)
    command = f"{launcher} {quote(str(path))} {hashlib.sha256(content).hexdigest()}"
    try:
        return start_commands(
            f"try {{ {command} }} finally {{ Remove-Item -LiteralPath {quote(str(path))} }}",
            project,
            env=os.environ | {"WATERLAGEN_INTERACTIVE_DOWNLOAD": "1"},
        )
    except OSError:
        path.unlink(missing_ok=True)
        raise


def execute(
    content: bytes,
    checksum: str,
    inputs: str | None,
    project: Path,
    *,
    snapshot_directory: Path | None = None,
) -> None:
    """Plan nieuwe uitvoerpaden op het moment van uitvoeren."""
    if hashlib.sha256(content).hexdigest() != checksum:
        raise ValueError(
            "De TOML is gewijzigd. Gebruik de oorspronkelijke configuratie."
        )
    from afwateringseenheden.analysis_plan import execute_plan
    from afwateringseenheden.runmaker_draft import is_runmaker_draft

    from .brandlagen import brand_config
    from .browser_app import RunApplication, run_settings
    from .drainage_design import AnalysisOutputs, _commands
    from .drainage_runfile import read_form_bytes

    values = read_form_bytes(content, snapshot_directory=snapshot_directory)
    if inputs and _input_digest(values) != inputs:
        raise ValueError(
            "De gekoppelde invoer wijkt af. Controleer de waterverdeling en afwateringsdoelen en exporteer opnieuw."
        )
    if values.get("datastore"):
        os.environ["WATERLAGEN_DATASTORE"] = values["datastore"]
    production = values["production"]
    if (
        inputs
        and not values["run"].get("basis")
        and _existing_layers(run_settings(production), runmaker=True)
    ):
        # Herhaling buiten de Runmaker mag een gedeelde basis nooit overschrijven.
        production.update(run_id=f"run-{uuid4().hex[:16]}", run_mode="new")
    app = RunApplication(project, cast("NativeDialogs", None))
    outputs = AnalysisOutputs()
    commands = _commands(app, values, outputs=outputs)
    for code, reason in outputs.skipped_scenarios.items():
        print(f"{code} wordt overgeslagen. {reason}", file=sys.stderr, flush=True)
    prefix = ["pixi", "run", "--locked", *_drainage_environment(project)]
    steps = []
    for command in commands:
        words = read_commands(command)[0]
        if words[: len(prefix)] != prefix:
            raise ValueError("Onverwachte Pixi-opdracht.")
        steps.append(words[len(prefix) :])
    if len(steps) == 1 and steps[0][0] == "afwateringseenheden":
        brand = brand_config(values["run"].get("brand", {}))
        folder = outputs.basis_directory
        draft = folder is not None and is_runmaker_draft(folder)
        if draft or brand.lagen or brand.geisoleerde_branddiepte_m != 10:
            from afwateringseenheden.cli import cli

            print("Stap 1 van 1: afwateringseenheden", flush=True)
            cli(steps[0][1:], brandlagen=brand, runmaker=draft)
            return
    execute_plan(steps, None, [])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("checksum")
    parser.add_argument("--inputs")
    args = parser.parse_args()
    try:
        execute(
            args.config.read_bytes(),
            args.checksum,
            args.inputs,
            Path.cwd(),
            snapshot_directory=args.config.resolve().parent,
        )
    except subprocess.CalledProcessError as error:
        parser.exit(error.returncode, "Berekening gestopt.\n")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Berekening gestopt: {error}\n")


if __name__ == "__main__":
    main()
