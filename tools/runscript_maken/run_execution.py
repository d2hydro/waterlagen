"""Start een getoetste Runmaker-configuratie met of zonder kaartvenster."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import TYPE_CHECKING, cast
from uuid import NAMESPACE_URL, uuid4, uuid5

from .script import format_command, quote, read_commands, start_commands
from .waterlagen import _drainage_environment, _existing_layers

_RASTER_DIGEST_SEPARATOR = "-raster-"

if TYPE_CHECKING:
    from .browser_app import RunApplication
    from .drainage_results import AnalysisCopies, AnalysisStep, SavedAnalysisInputs
    from .native_dialogs import NativeDialogs


@dataclass(frozen=True)
class _BoundAnalysis:
    model_sha256: str
    distribution_sha256: str | None
    steps: list["AnalysisStep"] | None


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


def _distribution_checksum(values: dict, *, for_status: bool = False) -> str | None:
    from .drainage_design import analysis_distribution
    from .drainage_results import check_local_path, distribution_checksum

    run = values["run"]
    source = analysis_distribution(run)
    binding = values.get("metadata", {}).get("waterverdeling")
    if source is None and not binding:
        return None
    if (
        source is None
        or binding
        and (not isinstance(binding, dict) or binding.get("bestand") != source.name)
    ):
        raise ValueError(
            "De gekoppelde waterverdeling wijkt af van de opgeslagen invoer."
        )
    if binding:
        check_local_path(Path(run["source"]).absolute())
    if not source.is_file():
        raise ValueError(f"De gekoppelde waterverdeling ontbreekt: {source}")
    digest = distribution_checksum(
        source,
        for_status=for_status,
        expected=binding.get("sha256") if binding else None,
    )
    if binding and digest != binding.get("sha256"):
        raise ValueError(
            "De gekoppelde waterverdeling is gewijzigd. Open de run of exporteer opnieuw."
        )
    return digest


def _input_digest(
    values: dict, *, bound: _BoundAnalysis | None = None, include_rasters: bool = True
) -> str:
    """Signaleer wijzigingen aan gekoppelde invoer voordat de export draait."""
    from afwateringseenheden.extra_goals import read_extra_goals
    from afwateringseenheden.model import model_coverage

    from .drainage_design import _available_scenarios, _scenario_load_error, area_sets
    from .drainage_results import model_checksum, raster_identity, uses_standalone_model
    from .drainage_reuse import extra_goal_identity, production_geometry

    digest = hashlib.sha256()
    if basis := values["run"].get("basis"):
        model = Path(basis)
        if uses_standalone_model(model, values["run"].get("basis_sha256")):
            model_digest = (
                bound.model_sha256
                if bound is not None
                else model_checksum(model, expected=values["run"].get("basis_sha256"))
            )
            digest.update(bytes.fromhex(model_digest))
    source_digest = (
        bound.distribution_sha256
        if bound is not None
        else _distribution_checksum(values)
    )
    if source_digest:
        digest.update(bytes.fromhex(source_digest))
    if not values["run"].get("basis"):
        goals = extra_goal_identity(values["production"])
        if goals is not None:
            digest.update(json.dumps(goals, sort_keys=True).encode())
    bound_steps = bound.steps if bound is not None else None
    goals_by_set = {
        step.options["--setnaam"]: step.inputs["doelen"]
        for step in (bound_steps or ())
        if step.command[0] == "bovenstrooms" and step.inputs["doelen"] is not None
    }
    for settings in area_sets(values["run"]):
        if settings["source"] == "puntenbestand":
            goals = (
                goals_by_set[settings["name"]]
                if bound_steps is not None
                else read_extra_goals(
                    Path(settings["path"]),
                    settings.get("layer"),
                    layer_option="--puntenlaag",
                    area=model_coverage(Path(basis))
                    if basis
                    else production_geometry(values["production"]),
                ).identity()
            )
            digest.update(json.dumps(goals, sort_keys=True).encode())
    subarea = values["run"].get("analyses", {}).get("subareas")
    if subarea and subarea.get("source") == "puntenbestand":
        from afwateringseenheden.subareas import SUBAREAS, read_points

        goals = (
            next(
                step.inputs["doelen"]
                for step in bound_steps
                if step.command[0] == SUBAREAS
            )
            if bound_steps is not None
            else read_points(
                Path(subarea["path"]),
                subarea.get("layer"),
                area=model_coverage(Path(basis))
                if basis
                else production_geometry(values["production"]),
            ).identity()
        )
        digest.update(json.dumps(goals, sort_keys=True).encode())
    base = digest.hexdigest()
    if not include_rasters or not values["run"].get("basis"):
        return base
    if bound_steps is not None:
        rasters = {
            step.options["--kies-scenario"]: step.inputs["raster"]
            for step in bound_steps
            if step.inputs["raster"] is not None
        }
    else:
        run = values["run"]
        available = _available_scenarios(run)
        rasters = {
            scenario["code"]: raster_identity(Path(scenario["load"]["file"]))
            for scenario in run.get("scenarios", ())
            if scenario.get("calc")
            and scenario["code"] in available
            and scenario["load"]["type"] != "vast"
            and _scenario_load_error(scenario) is None
        }
    if not rasters:
        return base
    raster_digest = hashlib.sha256(
        json.dumps(rasters, sort_keys=True).encode()
    ).hexdigest()
    return base + _RASTER_DIGEST_SEPARATOR + raster_digest


def _check_input_digest(
    values: dict, expected: str | None, *, bound: _BoundAnalysis | None = None
) -> None:
    # Eerdere exports bevatten alleen de controlesom van model, beheer en doelen.
    if expected and (
        _input_digest(
            values, bound=bound, include_rasters=_RASTER_DIGEST_SEPARATOR in expected
        )
        != expected
    ):
        raise ValueError(
            "De gekoppelde invoer wijkt af. Controleer de waterverdeling, afwateringsdoelen en afvoerrasters en exporteer opnieuw."
        )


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
        process = start_commands(
            "Write-Host 'Laat dit rekenvenster open. Sluiten onderbreekt de berekening.' "
            f"-ForegroundColor Yellow\ntry {{ {command} }} finally {{ Remove-Item -LiteralPath {quote(str(path))} }}",
            project,
            env=os.environ | {"WATERLAGEN_INTERACTIVE_DOWNLOAD": "1"},
        )
        # PowerShell blijft met -NoExit open, ook na Ctrl+C. De tijdelijke
        # opdracht verdwijnt zodra Python klaar is of de gebruiker stopt.
        process.runmaker_input = path
        return process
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
    from .drainage_design import AnalysisOutputs, _commands, _run_path
    from .drainage_results import uses_standalone_model
    from .drainage_runfile import read_form_bytes

    values = read_form_bytes(content, snapshot_directory=snapshot_directory)
    if values.get("datastore"):
        os.environ["WATERLAGEN_DATASTORE"] = values["datastore"]
    production = values["production"]
    run = values["run"]
    metadata = values.get("metadata", {})
    app = RunApplication(project, cast("NativeDialogs", None))
    basis = Path(run["basis"]).resolve() if run.get("basis") else None
    if basis is not None and uses_standalone_model(basis, run.get("basis_sha256")):
        _execute_analyses(app, values, basis, checksum, inputs)
        return
    if metadata.get("run_directory") and basis is None:
        from .drainage_design import _local_distribution, _publish_drawing
        from .drainage_project import discard_run_project, publish_run_project
        from .drainage_results import model_checksum, model_file
        from .drainage_reuse import is_completed_basis

        folder = _run_path(values).parent
        owner = metadata["run_owner"]
        published_revision = None
        if _claim_run_folder(values, folder, owner):
            distribution = _distribution_checksum(values)
            _check_input_digest(values, inputs)
            published_revision = _create_run_form(values, folder, owner, distribution)
        with _locked_run_form(values, folder, owner, published_revision) as saved:
            _check_input_digest(values, inputs)
            values = _publish_drawing(values, folder)
            revision = _config_checksum(folder)
            if attempted := metadata.get("restart_manifest"):
                from .drainage_restart import archive_interrupted

                archive_interrupted(folder, attempted)
                values["production"]["run_mode"] = "new"
            discard_run_project(
                folder,
                saved,
                analyses=False,
                transfer=bool(run.get("discharge", {}).get("zip")),
            )
        if values["kind"] == "snapshot" and (folder / "run.json").is_file():
            values["production"]["run_mode"] = "resume"
        outputs = AnalysisOutputs()
        steps = _planned_steps(project, _commands(app, values, outputs=outputs))
        if outputs.basis_directory != folder:
            raise ValueError(
                "De geplande basisberekening wijkt af van de eigen runmap."
            )
        brand = brand_config(run.get("brand", {}))
        from afwateringseenheden.cli import cli

        print(
            f"Stap 1 van 1: afwateringseenheden. Log: {folder / 'productie.log'}",
            flush=True,
        )
        cli(steps[0][1:], brandlagen=brand, runmaker=True, runmaker_revision=revision)
        if is_completed_basis(folder):
            # De basisproductie neemt zelf het runslot. Controleer de invoer
            # opnieuw voordat deze uitvoering daarna de kaart publiceert.
            with _locked_run_form(values, folder, owner, revision) as saved:
                model = model_file(folder)
                logpath = folder / "productie.log"
                if logpath.is_file():
                    from .drainage_results import check_local_path

                    check_local_path(logpath)
                    if logpath.stat().st_nlink != 1:
                        raise ValueError(f"Ongeldig productielog: {logpath}")
                with logpath.open("a", encoding="utf-8") as log:
                    publish_run_project(
                        folder,
                        saved,
                        model,
                        model_checksum(model),
                        _local_distribution(folder / "run.toml", saved),
                        log,
                        transfer=bool(run.get("discharge", {}).get("zip")),
                        analyses=False,
                    )
        return
    _check_input_digest(values, inputs)
    if (
        inputs
        and not run.get("basis")
        and _existing_layers(run_settings(production), runmaker=True)
    ):
        # Herhaling buiten de Runmaker mag een gedeelde basis nooit overschrijven.
        production.update(run_id=f"run-{uuid4().hex[:16]}", run_mode="new")
    outputs = AnalysisOutputs()
    commands = _commands(app, values, outputs=outputs)
    for code, reason in outputs.skipped_scenarios.items():
        print(f"{code} wordt overgeslagen. {reason}", file=sys.stderr, flush=True)
    steps = _planned_steps(project, commands)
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


def _planned_steps(project: Path, commands: list[str]) -> list[list[str]]:
    prefix = ["pixi", "run", "--locked", *_drainage_environment(project)]
    steps = []
    for command in commands:
        words = read_commands(command)[0]
        if words[: len(prefix)] != prefix:
            raise ValueError("Onverwachte Pixi-opdracht.")
        steps.append(words[len(prefix) :])
    return steps


def _config_checksum(folder: Path) -> str:
    from afwateringseenheden.distribution_archive import checksum

    return checksum(folder / "run.toml")


def _claim_run_folder(values: dict, folder: Path, owner: str) -> bool:
    """Geef aan of de runnaam vrij is voor een eerste volledige publicatie."""
    from .drainage_results import check_local_path

    check_local_path(folder)
    if values.get("metadata", {}).get("run_directory") not in (None, str(folder)):
        raise ValueError("De uitvoermap wijkt af van de bewaarde runmap.")
    if folder.exists():
        _verify_run_folder(values, folder, owner)
        return False
    if values.get("metadata", {}).get("config_sha256"):
        raise ValueError(
            "De opgeslagen run bestaat niet meer. Open de Runmaker opnieuw."
        )
    return True


@contextmanager
def _locked_run_form(
    values: dict, folder: Path, owner: str, published_revision: str | None
) -> Iterator[dict]:
    from waterlagen._run_lock import production_lock

    from .drainage_results import check_local_path

    check_local_path(folder)
    for marker in (".run.guard", ".run.lock"):
        check_local_path(folder / marker)
    with production_lock(folder):
        yield _verify_run_folder(
            values, folder, owner, published_revision=published_revision
        )


def _verify_run_folder(
    values: dict, folder: Path, owner: str, *, published_revision: str | None = None
) -> dict:
    from .drainage_design import _owned_run_form
    from .drainage_results import check_local_path

    for name in (".run.guard", ".run.lock"):
        check_local_path(folder / name)
    config = folder / "run.toml"
    if not config.is_file():
        raise ValueError(f"De map bevat geen instellingen van deze run: {folder}")
    form = _owned_run_form(config)
    metadata = values.get("metadata", {})
    saved = form.get("metadata", {})
    if saved.get("run_owner") != owner:
        raise ValueError(f"De uitvoermap hoort bij een andere run: {folder}")
    expected_model = form["run"].get("basis_sha256")
    declared_model = values["run"].get("basis_sha256")
    legacy_snapshot = (
        values["kind"] == "snapshot"
        and bool(values["run"].get("basis"))
        and declared_model is None
    )
    if expected_model and declared_model != expected_model and not legacy_snapshot:
        raise ValueError(
            "De inhoud van het afwateringsmodel is gewijzigd. Maak een nieuwe run."
        )
    if expected := metadata.get("config_sha256") or published_revision:
        if _config_checksum(folder) != expected:
            raise ValueError(
                "De opgeslagen run is gewijzigd. Open de run of exporteer opnieuw."
            )
        if values["kind"] == "run":
            binding = saved.get("waterverdeling")
            if (
                binding != metadata.get("waterverdeling")
                or binding
                and (values["run"].get("source") != str(folder / binding["bestand"]))
            ):
                raise ValueError(
                    "De gekoppelde waterverdeling wijkt af van de opgeslagen run."
                )
    return form


def _create_run_form(
    values: dict, folder: Path, owner: str, distribution: str | None
) -> str:
    from afwateringseenheden.runmaker_draft import RUN_DISTRIBUTION

    from .drainage_design import (
        _publish_drawing,
        _relocate_drawing,
        analysis_distribution,
    )
    from .drainage_runfile import encode_run, initialize_run, write_form

    with initialize_run(folder) as staged:
        prepared = _publish_drawing(values, staged, private=True)
        form = prepared | {"run": dict(prepared["run"])}
        _relocate_drawing(form, staged, folder)
        metadata = {"run_owner": owner, "created_at": datetime.now(UTC).isoformat()}
        if not form["run"].get("basis"):
            metadata.update(
                basis_result=str(folder),
                basis_production=form["production"],
                basis_brand=form["run"].get("brand", {}),
            )
        if source := analysis_distribution(form["run"]):
            _copy_bound_distribution(source, staged / RUN_DISTRIBUTION, distribution)
            metadata["waterverdeling"] = {
                "bestand": RUN_DISTRIBUTION,
                "sha256": distribution,
            }
            form["run"]["source"] = RUN_DISTRIBUTION
        write_form(
            staged / "run.toml", encode_run(folder, form, metadata), overwrite=False
        )
        revision = _config_checksum(staged)
    values["production"] = form["production"]
    values["run"] = form["run"]
    if source is not None:
        values["run"]["source"] = str(folder / RUN_DISTRIBUTION)
        values.setdefault("metadata", {})["waterverdeling"] = metadata["waterverdeling"]
    return revision


def _copy_bound_distribution(
    source: Path, destination: Path, expected: str | None
) -> None:
    from afwateringseenheden.runmaker_package import copy_package, package_identity

    if package_identity(source, expected) != expected or copy_package(
        source, destination
    ) != package_identity(source):
        raise ValueError(
            "De gekoppelde waterverdeling is gewijzigd tijdens het kopiëren."
        )


def _execute_analyses(
    app: "RunApplication", values: dict, basis: Path, revision: str, inputs: str | None
) -> None:
    from .analysis_console import analysis_timer
    from .drainage_design import _check_bound_model, _local_distribution, _run_path
    from .drainage_project import discard_run_project, publish_run_project
    from .drainage_results import (
        _open_log,
        calculate_results,
        model_checksum,
        model_file,
        record_planning_failure,
    )

    run = values["run"]
    folder = _run_path(values).parent
    if folder == model_file(basis).parent and not run.get("basis_local"):
        raise ValueError(
            "Kies een zelfstandige runmap buiten de map van het gekozen model."
        )
    owner = (
        values.get("metadata", {}).get("run_owner")
        or uuid5(NAMESPACE_URL, revision).hex
    )
    revision = values.get("metadata", {}).get("config_sha256") or revision
    published_revision = None
    if _claim_run_folder(values, folder, owner):
        digest = _check_bound_model(run, basis)
        values = values | {
            "run": run | {"basis_sha256": digest, "basis_scope": folder.parent.name}
        }
        distribution = _distribution_checksum(values)
        _check_input_digest(
            values,
            inputs.partition(_RASTER_DIGEST_SEPARATOR)[0] if inputs else None,
            bound=_BoundAnalysis(digest, distribution, None),
        )
        published_revision = _create_run_form(values, folder, owner, distribution)
    run = values["run"]
    with (
        _locked_run_form(values, folder, owner, published_revision) as saved,
        analysis_timer() as console,
    ):
        digest = run.get("basis_sha256")
        if digest is None:
            digest = saved.get("run", {}).get("basis_sha256") or model_checksum(basis)
        run["basis_sha256"] = digest
        run["basis_scope"] = folder.parent.name
        with TemporaryDirectory(prefix="waterlagen-analyse-") as temp:
            try:
                distribution = _distribution_checksum(values)
                if (
                    inputs
                    and distribution is not None
                    and not values.get("metadata", {}).get("waterverdeling")
                ):
                    # Een export die het bewaarde beheerbestand hergebruikt kan
                    # de binding alleen in de gezamenlijke controlesom hebben.
                    _check_input_digest(
                        values,
                        inputs.partition(_RASTER_DIGEST_SEPARATOR)[0],
                        bound=_BoundAnalysis(digest, distribution, None),
                    )
                steps, skipped = _analysis_steps(
                    app,
                    values,
                    folder,
                    digest,
                    capture_directory=Path(temp),
                    distribution_sha256=distribution,
                )
                _check_input_digest(
                    values, inputs, bound=_BoundAnalysis(digest, distribution, steps)
                )
            except (OSError, ValueError, KeyError) as error:
                record_planning_failure(folder, owner, revision, digest, error)
                raise
            calculate_results(
                folder,
                steps[0].copies["--bestaande-run"] if steps else model_file(basis),
                steps,
                owner,
                skipped,
                expected_model=digest,
                revision=revision,
                distribution_sha256=distribution,
                console=console,
            )
            console.phase("QGIS-project maken")
            transfer = bool(run.get("discharge", {}).get("zip"))
            discard_run_project(folder, saved, transfer=transfer)
            # De selectie op schijf toetst ook extern uitgevoerde scripts
            # aan de bewaarde run. Toon alleen het actuele snijvlak.
            with _open_log(folder, owner) as log:
                publish_run_project(
                    folder,
                    saved,
                    model_file(basis),
                    digest,
                    _local_distribution(folder / "run.toml", saved),
                    log,
                    transfer=transfer,
                    analyses=True,
                )
            console.message("Analyses afgerond.")


def _analysis_steps(
    app: "RunApplication",
    values: dict,
    folder: Path,
    model_sha256: str,
    *,
    for_status: bool = False,
    capture_directory: Path | None = None,
    distribution_sha256: str | None = None,
) -> tuple[list["AnalysisStep"], dict[str, str]]:
    from .drainage_design import AnalysisOutputs, _commands, area_sets
    from .drainage_results import describe_steps

    outputs = AnalysisOutputs()
    commands = _commands(
        app,
        values,
        outputs=outputs,
        analysis_folder=folder,
        verified_model=model_sha256,
        validate_goals=capture_directory is None,
    )
    steps = _planned_steps(app.project, commands)
    set_ids = {item["name"]: item["id"] for item in area_sets(values["run"])}
    captured = None
    if capture_directory is not None:
        if steps:
            captured = _capture_sources(
                values, capture_directory, model_sha256, distribution_sha256
            )
        else:
            from .drainage_design import _check_bound_model

            _check_bound_model(values["run"], Path(values["run"]["basis"]))
    return (
        describe_steps(
            folder, steps, set_ids, for_status=for_status, captured=captured
        ),
        outputs.skipped_scenarios,
    )


def _capture_sources(
    values: dict, directory: Path, model_sha256: str, distribution_sha256: str | None
) -> "AnalysisCopies":
    from .drainage_design import analysis_distribution
    from .drainage_model_identity import copy_verified_model
    from .drainage_results import AnalysisCopies, model_file

    run = values["run"]
    model = model_file(Path(run["basis"]).resolve())
    target = directory / "model" / model.name
    target.parent.mkdir()
    copy_verified_model(model, target, model_sha256)
    distribution = None
    if source := analysis_distribution(run):
        distribution = directory / source.name
        _copy_bound_distribution(source, distribution, distribution_sha256)
    return AnalysisCopies(directory, target, distribution)


def saved_analysis_inputs(
    folder: Path, *, read_model_digest: Callable[[Path, str | None], str] | None = None
) -> "SavedAnalysisInputs":
    """Geef de geselecteerde analyses van de bewerkbare run op schijf."""
    from .browser_app import RunApplication
    from .drainage_design import _completed_basis, _owned_run_form
    from .drainage_results import (
        SavedAnalysisInputs,
        analysis_inputs,
        model_checksum,
        status_checksum,
    )

    config = folder / "run.toml"
    revision = status_checksum(config)
    values = _owned_run_form(config)
    run = values["run"]
    metadata = values.get("metadata", {})
    if run.get("basis"):
        basis = Path(run["basis"]).resolve()
    else:
        completed = _completed_basis(values)
        if completed is None:
            raise ValueError("Het model voor deze analyses ontbreekt of is gewijzigd.")
        basis = completed
        values["when"] = "analyse"
        run.update(basis=str(basis), basis_local=True)
    if binding := metadata.get("waterverdeling"):
        if not isinstance(binding, dict) or run.get("source") != binding.get("bestand"):
            raise ValueError("De opgeslagen waterverdeling wijkt af van de run.")
        run["source"] = str(folder / run["source"])
    if read_model_digest is None:

        def read_model_digest(path: Path, expected: str | None) -> str:
            return model_checksum(path, expected=expected)

    model = read_model_digest(basis, run.get("basis_sha256"))
    if run.get("basis_sha256") not in (None, model):
        raise ValueError("De inhoud van het afwateringsmodel is gewijzigd.")
    distribution = _distribution_checksum(values, for_status=True)
    app = RunApplication(
        Path(__file__).resolve().parents[2], cast("NativeDialogs", None)
    )
    steps, skipped = _analysis_steps(app, values, folder, model, for_status=True)
    if (
        status_checksum(config) != revision
        or read_model_digest(basis, model) != model
        or _distribution_checksum(values, for_status=True) != distribution
    ):
        raise ValueError("De opgeslagen run is intussen gewijzigd.")
    return SavedAnalysisInputs(
        metadata["run_owner"],
        model,
        analysis_inputs(folder, steps),
        skipped,
        steps,
        basis,
    )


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
