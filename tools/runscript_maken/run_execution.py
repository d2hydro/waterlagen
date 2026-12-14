"""Start een getoetste Runmaker-configuratie met of zonder kaartvenster."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from shutil import copyfile
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import TYPE_CHECKING, cast
from uuid import NAMESPACE_URL, uuid4, uuid5

from .script import format_command, quote, read_commands, start_commands
from .waterlagen import _drainage_environment, _existing_layers

if TYPE_CHECKING:
    from .browser_app import RunApplication
    from .drainage_results import AnalysisStep, SavedAnalysisInputs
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


def _distribution_checksum(values: dict, *, for_status: bool = False) -> str | None:
    from .drainage_design import analysis_distribution
    from .drainage_results import check_local_path, model_checksum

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
    digest = model_checksum(source, for_status=for_status)
    if binding and digest != binding.get("sha256"):
        raise ValueError(
            "De gekoppelde waterverdeling is gewijzigd. Open de run of exporteer opnieuw."
        )
    return digest


def _input_digest(values: dict) -> str:
    """Signaleer wijzigingen aan gekoppelde invoer voordat de export draait."""
    from afwateringseenheden.extra_goals import read_extra_goals

    from .drainage_design import area_sets
    from .drainage_results import model_checksum, uses_standalone_model
    from .drainage_reuse import extra_goal_identity

    digest = hashlib.sha256()
    if basis := values["run"].get("basis"):
        model = Path(basis)
        if uses_standalone_model(model, values["run"].get("basis_sha256")):
            digest.update(bytes.fromhex(model_checksum(model)))
    if source_digest := _distribution_checksum(values):
        digest.update(bytes.fromhex(source_digest))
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


def _check_input_digest(values: dict, expected: str | None) -> None:
    if expected and _input_digest(values) != expected:
        raise ValueError(
            "De gekoppelde invoer wijkt af. Controleer de waterverdeling en afwateringsdoelen en exporteer opnieuw."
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
        from waterlagen._run_lock import production_lock

        folder = _run_path(values).parent
        owner = metadata["run_owner"]
        create = _claim_run_folder(values, folder, owner)
        with production_lock(folder):
            if create:
                distribution = _distribution_checksum(values)
                _check_input_digest(values, inputs)
                _create_run_form(values, folder, owner, distribution)
            else:
                _verify_run_folder(values, folder, owner)
                _check_input_digest(values, inputs)
            revision = metadata.get("config_sha256") or _config_checksum(folder)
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
    """Weiger vreemde locaties voordat het productieslot bestanden aanmaakt."""
    from .drainage_results import check_local_path

    check_local_path(folder)
    if values.get("metadata", {}).get("run_directory") not in (None, str(folder)):
        raise ValueError("De uitvoermap wijkt af van de bewaarde runmap.")
    if folder.exists():
        _verify_run_folder(values, folder, owner)
        return False
    try:
        folder.mkdir(parents=True)
    except FileExistsError as error:
        raise ValueError(
            f"De runmap is intussen in gebruik genomen: {folder}"
        ) from error
    return True


def _verify_run_folder(values: dict, folder: Path, owner: str) -> dict:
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
    if expected := metadata.get("config_sha256"):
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
) -> None:
    from afwateringseenheden.runmaker_draft import RUN_DISTRIBUTION

    from .drainage_design import _publish_drawing, analysis_distribution
    from .drainage_input import publish_input
    from .drainage_results import check_local_path
    from .drainage_runfile import encode_form, write_form

    check_local_path(folder)
    if any(item.name not in {".run.guard", ".run.lock"} for item in folder.iterdir()):
        raise ValueError(f"De runmap is intussen in gebruik genomen: {folder}")
    prepared = _publish_drawing(values, folder)
    values["production"] = prepared["production"]
    values["run"] = prepared["run"]
    form = values | {"run": dict(values["run"])}
    metadata = {"run_owner": owner}
    if not form["run"].get("basis"):
        metadata.update(
            basis_result=str(folder),
            basis_production=form["production"],
            basis_brand=form["run"].get("brand", {}),
        )
    if source := analysis_distribution(form["run"]):
        destination = folder / RUN_DISTRIBUTION
        with TemporaryDirectory(dir=folder) as temp:
            staged = Path(temp) / destination.name
            _copy_bound_distribution(source, staged, distribution)
            publish_input(staged, destination, None)
        metadata["waterverdeling"] = {
            "bestand": destination.name,
            "sha256": distribution,
        }
        form["run"]["source"] = destination.name
    write_form(
        folder / "run.toml", encode_form(form, metadata=metadata), overwrite=False
    )
    if source is not None:
        values["run"]["source"] = str(destination)
        values.setdefault("metadata", {})["waterverdeling"] = metadata["waterverdeling"]


def _copy_bound_distribution(
    source: Path, destination: Path, expected: str | None
) -> None:
    from afwateringseenheden.distribution_archive import checksum

    copyfile(source, destination)
    if checksum(destination) != expected:
        raise ValueError(
            "De gekoppelde waterverdeling is gewijzigd tijdens het kopiëren."
        )


def _execute_analyses(
    app: "RunApplication", values: dict, basis: Path, revision: str, inputs: str | None
) -> None:
    from waterlagen._run_lock import production_lock

    from .drainage_design import _check_bound_model, _run_path, analysis_distribution
    from .drainage_results import (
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
    create = _claim_run_folder(values, folder, owner)
    with production_lock(folder):
        saved = {} if create else _verify_run_folder(values, folder, owner)
        digest = run.get("basis_sha256")
        if digest is None:
            digest = saved.get("run", {}).get("basis_sha256") or model_checksum(basis)
        run["basis_sha256"] = digest
        run["basis_scope"] = folder.parent.name
        if create:
            _check_bound_model(run, basis)
            distribution = _distribution_checksum(values)
            _check_input_digest(values, inputs)
            _create_run_form(values, folder, owner, distribution)
        with TemporaryDirectory(dir=folder) as temp:
            source = analysis_distribution(values["run"])
            try:
                _check_bound_model(run, basis)
                distribution = _distribution_checksum(values)
                _check_input_digest(values, inputs)

                def verify_inputs() -> None:
                    _check_bound_model(run, basis)
                    if _distribution_checksum(values) != distribution:
                        raise ValueError(
                            "De gekoppelde waterverdeling is gewijzigd. Start opnieuw."
                        )

                calculation = values
                if source is not None:
                    staged = Path(temp) / source.name
                    _copy_bound_distribution(source, staged, distribution)
                    calculation = values | {
                        "run": values["run"] | {"source": str(staged)}
                    }
                steps, skipped = _analysis_steps(app, calculation, folder, digest)
                verify_inputs()
                _check_input_digest(values, inputs)
            except (OSError, ValueError, KeyError) as error:
                record_planning_failure(folder, owner, revision, digest, error)
                raise
            calculate_results(
                folder,
                model_file(basis),
                steps,
                owner,
                skipped,
                expected_model=digest,
                revision=revision,
                verify_inputs=verify_inputs,
                distribution_source=source,
            )


def _analysis_steps(
    app: "RunApplication",
    values: dict,
    folder: Path,
    model_sha256: str,
    *,
    for_status: bool = False,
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
    )
    steps = _planned_steps(app.project, commands)
    set_ids = {item["name"]: item["id"] for item in area_sets(values["run"])}
    return (
        describe_steps(folder, steps, set_ids, for_status=for_status),
        outputs.skipped_scenarios,
    )


def saved_analysis_inputs(folder: Path) -> "SavedAnalysisInputs":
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
    model = model_checksum(basis, for_status=True)
    if run.get("basis_sha256") not in (None, model):
        raise ValueError("De inhoud van het afwateringsmodel is gewijzigd.")
    distribution = _distribution_checksum(values, for_status=True)
    app = RunApplication(
        Path(__file__).resolve().parents[2], cast("NativeDialogs", None)
    )
    steps, skipped = _analysis_steps(app, values, folder, model, for_status=True)
    if (
        status_checksum(config) != revision
        or model_checksum(basis, for_status=True) != model
        or _distribution_checksum(values, for_status=True) != distribution
    ):
        raise ValueError("De opgeslagen run is intussen gewijzigd.")
    return SavedAnalysisInputs(
        metadata["run_owner"], model, analysis_inputs(folder, steps), skipped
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
