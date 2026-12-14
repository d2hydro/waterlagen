"""Hergebruik bewezen resultaten en publiceer de actuele kaartselectie."""

import json
import os
import sqlite3
import subprocess
import sys
from collections import deque
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TextIO

from afwateringseenheden import area_sets, discharge_cli
from afwateringseenheden.analysis_plan import _TASKS
from afwateringseenheden.distribution_archive import (
    checksum,
    manifest_hash,
    raster_file_pairs,
)
from afwateringseenheden.extra_goals import read_extra_goals
from afwateringseenheden.management_input import (
    LINK_FIELDS,
    POINT_FIELDS,
    ManagementInput,
    managed_input,
)
from afwateringseenheden.model import MODEL_FILENAME, run_network_path
from afwateringseenheden.scenario_routing import area_scenario
from afwateringseenheden.source_version import capture_source_version
from afwateringseenheden.upstream_network import CompletedRun

SELECTION_FILE = "kaartselectie.json"
ANALYSIS_LOG = "analyse.log"
_RESULT_TABLE = "waterlagen_runmaker_resultaat"
_FORMAT = 1


def model_file(path: Path) -> Path:
    """Geef het zelfstandige modelbestand voor een bestand of runmap."""
    return path if path.suffix.casefold() == ".gpkg" else path / MODEL_FILENAME


def uses_standalone_model(path: Path, expected: str | None) -> bool:
    """Onderscheid het zelfstandige model van een oudere volledige basisrun."""
    return bool(
        expected
        or path.suffix.casefold() == ".gpkg"
        or run_network_path(path).name == MODEL_FILENAME
    )


def model_checksum(path: Path) -> str:
    """Controleer de identiteit van een gesloten, zelfstandig model."""
    model = model_file(path)
    if not model.is_file():
        raise ValueError(
            f"Het afwateringsmodel ontbreekt. Wijs het opnieuw aan: {model}"
        )
    _check_sqlite_sidecars(model)
    return checksum(model)


def check_local_path(path: Path) -> None:
    """Weiger paden die via links naar een andere locatie verwijzen."""
    if path.is_symlink() or path.resolve() != path:
        raise ValueError(f"Dit pad verwijst naar een andere locatie: {path}")


def _check_sqlite_sidecars(path: Path) -> None:
    if any(
        sidecar.exists() or sidecar.is_symlink()
        for suffix in ("-wal", "-journal", "-shm")
        for sidecar in (path.with_name(path.name + suffix),)
    ):
        raise ValueError(f"Sluit het GeoPackage en start opnieuw: {path}")


def _sqlite(path: Path, *, writable: bool = False) -> sqlite3.Connection:
    mode = "rw" if writable else "ro"
    return sqlite3.connect(path.as_uri() + f"?mode={mode}", uri=True, timeout=0)


def _result_binding(path: Path) -> dict:
    try:
        with closing(_sqlite(path)) as db:
            row = db.execute(f"SELECT identiteit FROM {_RESULT_TABLE}").fetchone()
            data = json.loads(row[0]) if row else {}
            return data if isinstance(data, dict) else {}
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            raise ValueError(
                f"Sluit het GeoPackage en start opnieuw: {path}"
            ) from error
        return {}
    except (sqlite3.Error, ValueError, TypeError):
        return {}


def _validate_result(path: Path, required: set[str]) -> None:
    try:
        with closing(_sqlite(path)) as db:
            layers = {
                row[0] for row in db.execute("SELECT table_name FROM gpkg_contents")
            }
            if not required <= layers or db.execute(
                "PRAGMA quick_check"
            ).fetchall() != [("ok",)]:
                raise ValueError(f"Onvolledig of ongeldig analysebestand: {path.name}")
    except sqlite3.Error as error:
        raise ValueError(f"Kan het analysebestand niet lezen: {path}") from error


def _publish_result(staged: Path, target: Path, identity: dict, previous: dict) -> None:
    with closing(_sqlite(staged, writable=True)) as db, db:
        db.execute(f"CREATE TABLE {_RESULT_TABLE} (identiteit TEXT NOT NULL)")
        db.execute(f"INSERT INTO {_RESULT_TABLE} VALUES (?)", (json.dumps(identity),))
    check_local_path(target)
    _check_sqlite_sidecars(target)
    if previous:
        if _result_binding(target) != previous:
            raise ValueError(f"Het eerdere resultaat is intussen gewijzigd: {target}")
        try:
            with closing(_sqlite(target, writable=True)) as db:
                db.execute("BEGIN EXCLUSIVE")
        except sqlite3.Error as error:
            raise ValueError(
                f"Sluit het GeoPackage en start opnieuw: {target}"
            ) from error
        try:
            staged.replace(target)
        except PermissionError as error:
            raise PermissionError(
                f"Sluit het GeoPackage en start opnieuw: {target}. {error}"
            ) from error
    elif os.name == "nt":
        staged.rename(target)
    else:
        target.hardlink_to(staged)


def read_selection(folder: Path) -> dict:
    """Lees de status en gekozen actuele GeoPackages uit de analyse-runmap."""
    data = _read_selection(folder)
    if data:
        data["resultaten"] = [
            name
            for name in data.get("resultaten", ())
            if isinstance(name, str) and _is_selected_result(folder, name, data)
        ]
    return data


def _read_selection(folder: Path) -> dict:
    path = folder / SELECTION_FILE
    try:
        check_local_path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("format") == _FORMAT else {}


def _is_selected_result(folder: Path, name: str, selection: dict) -> bool:
    relative = Path(name)
    if (
        len(relative.parts) != 2
        or relative.parts[0]
        not in {area_sets.AREA_DIRECTORY, discharge_cli.STATIONARY_DISCHARGE_DIR}
        or relative.suffix.casefold() != ".gpkg"
    ):
        return False
    target = folder / relative
    try:
        check_local_path(target)
    except ValueError:
        return False
    try:
        binding = _result_binding(target)
    except ValueError:
        return False
    return bool(
        binding.get("format") == _FORMAT
        and binding.get("run") == selection.get("run")
        and binding.get("model_sha256") == selection.get("model_sha256")
    )


def _write_selection(folder: Path, selection: dict) -> None:
    path = folder / SELECTION_FILE
    check_local_path(path)
    if path.exists() and _read_selection(folder).get("run") != selection["run"]:
        raise ValueError(f"Dit kaartselectiebestand hoort niet bij deze run: {path}")
    with TemporaryDirectory(dir=folder) as temp:
        staged = Path(temp) / path.name
        staged.write_text(json.dumps(selection, ensure_ascii=False), encoding="utf-8")
        staged.replace(path)


def record_planning_failure(
    folder: Path, owner: str, revision: str, model_sha256: str, error: Exception
) -> None:
    """Publiceer een planningsfout zonder eerdere resultaatbestanden te wijzigen."""
    selection = {
        "format": _FORMAT,
        "run": owner,
        "model_sha256": model_sha256,
        "revisie": revision,
        "status": "mislukt",
        "resultaten": [],
        "log": ANALYSIS_LOG,
        "fout": str(error),
    }
    with _open_log(folder, owner) as log:
        log.write(f"Analyse gestopt: {error}. Start opnieuw na herstel.\n")
    _write_selection(folder, selection)


def _open_log(folder: Path, owner: str) -> TextIO:
    logfile = folder / ANALYSIS_LOG
    marker = f"Waterlagen run {owner}\n"
    check_local_path(logfile)
    if logfile.exists():
        if not logfile.is_file() or logfile.stat().st_nlink != 1:
            raise ValueError(f"Dit logbestand hoort niet bij deze run: {logfile}")
        with logfile.open(encoding="utf-8") as log:
            if log.readline() != marker:
                raise ValueError(f"Dit logbestand hoort niet bij deze run: {logfile}")
    else:
        with logfile.open("x", encoding="utf-8") as log:
            log.write(marker)
    return logfile.open("a", encoding="utf-8", buffering=1)


def _step_options(step: list[str]) -> dict[str, str]:
    result = {}
    for index, word in enumerate(step[1:], start=1):
        if word.startswith("--"):
            result[word] = (
                step[index + 1]
                if index + 1 < len(step) and not step[index + 1].startswith("--")
                else ""
            )
    return result


def _raster_identity(path: Path) -> dict[str, str]:
    return {
        suffix: checksum(source)
        for suffix, (source, _) in raster_file_pairs(path, path).items()
    }


def _distribution_identity(path: Path, scenario: str, *, fish: bool) -> dict:
    data = managed_input(path, selection=scenario)
    if scenario == "alles_open" and not fish:
        return {}
    if isinstance(data, ManagementInput):
        # The selected rules already include the effective per-scenario overrides.
        fields = [*POINT_FIELDS, *LINK_FIELDS, "geometry"]
        groups = {rule.group for rule in data.group_rules}
        return {
            "punten": data.points.loc[:, fields].to_json(drop_id=True),
            "crs": str(data.points.crs),
            "puntregels": [asdict(rule) for rule in data.point_rules],
            "verdeelregels": [asdict(rule) for rule in data.group_rules],
            "verdeelpunten": {
                name: coordinates
                for name, coordinates in data.group_anchors.items()
                if name in groups
            },
        }
    return {
        "punten": data.points.to_json(drop_id=True),
        "crs": str(data.points.crs),
        "groepen": data.groups.to_json(drop_id=True),
        "relaties": data.relations.to_json(drop_id=True),
        "regels": data.rules.to_json(orient="records"),
    }


def _run_step(step: list[str], log: TextIO) -> None:
    env = os.environ | {"PYTHONIOENCODING": "utf-8"}
    tail: deque[str] = deque(maxlen=5)
    with subprocess.Popen(
        [sys.executable, *_TASKS[step[0]], *step[1:]],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    ) as process:
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="", flush=True)
            log.write(line)
            tail.append(line.strip())
        if process.wait():
            raise ValueError(
                " ".join(filter(None, tail)) or "De berekening is gestopt."
            )


def _target_options(
    step: list[str], folder: Path
) -> tuple[Path, dict[str, str], set[str]]:
    options = _step_options(step)
    code = options["--kies-scenario"]
    if step[0] == "bovenstrooms":
        destination = folder / area_sets.AREA_DIRECTORY / f"{options['--setnaam']}.gpkg"
        required = {"scenario", "doelen", "afvoergebied", "controle"}
        if "--met-waterlopen" in options:
            required.add("waterlopen")
        if "--met-deelvlakken" in options:
            required.add("bijdragen")
    elif step[0] == "afvoerkaart":
        destination = folder / discharge_cli.STATIONARY_DISCHARGE_DIR / f"{code}.gpkg"
        required = {"scenario", "debieten", "waterbalans"}
    else:
        raise ValueError(f"Onbekende analysestap: {step[0]}")
    if Path(options["--uitvoer"]) != destination or destination.parent.parent != folder:
        raise ValueError(f"Ongeldig uitvoerpad voor analyse: {destination}")
    check_local_path(destination)
    _check_sqlite_sidecars(destination)
    if destination.parent.is_dir():
        for sibling in destination.parent.iterdir():
            if (
                sibling.name.casefold() == destination.name.casefold()
                and sibling.name != destination.name
            ):
                raise ValueError(
                    f"De naam botst met een eerder resultaat: {sibling.name}"
                )
    return destination, options, required


def calculate_results(
    folder: Path,
    model: Path,
    steps: list[list[str]],
    owner: str,
    set_ids: dict[str, str],
    skipped: dict[str, str],
    *,
    expected_model: str,
    revision: str,
) -> None:
    """Schrijf alleen gewijzigde resultaten en bewaar de selectie onder het runslot."""
    selection: dict = {
        "format": _FORMAT,
        "run": owner,
        "model_sha256": expected_model,
        "status": "bezig",
        "revisie": revision,
        "log": ANALYSIS_LOG,
        "resultaten": [],
        "overgeslagen": skipped,
    }
    logfile = folder / ANALYSIS_LOG
    with _open_log(folder, owner) as log:
        _write_selection(folder, selection)

        def progress(message: str) -> None:
            print(message, flush=True)
            log.write(message + "\n")

        try:
            progress(f"Analyses in {folder}. Log: {logfile}")
            _calculate_selected(folder, model, steps, set_ids, selection, progress, log)
            selection["status"] = "voltooid"
            progress("Kaartselectie bijgewerkt.")
        except BaseException as error:
            reason = (
                "De analyse is onderbroken."
                if isinstance(error, KeyboardInterrupt)
                else str(error)
            )
            progress(f"Analyse gestopt. {reason}")
            progress(f"Start opnieuw na herstel. Log: {logfile}")
            selection.update(status="mislukt", fout=reason)
            raise
        finally:
            _write_selection(folder, selection)


def _calculate_selected(
    folder: Path,
    model: Path,
    steps: list[list[str]],
    set_ids: dict[str, str],
    selection: dict,
    progress: Callable[[str], None],
    log: TextIO,
) -> None:
    expected_model = selection["model_sha256"]
    if model_checksum(model) != expected_model:
        raise ValueError(
            "De inhoud van het afwateringsmodel is gewijzigd. Maak een nieuwe run."
        )
    if not steps:
        return
    version = capture_source_version(Path(discharge_cli.__file__)).metadata[
        "broncode_sha256"
    ]
    networks: dict[bool, CompletedRun] = {}
    area_inputs: dict[tuple[str, bool, Path | None], str] = {}
    for index, step in enumerate(steps, start=1):
        target, options, required = _target_options(step, folder)
        scenario = options["--kies-scenario"]
        distribution = (
            Path(options["--waterverdeling"]) if "--waterverdeling" in options else None
        )
        input_checksum = model_checksum(distribution) if distribution else None
        area = step[0] == "bovenstrooms"
        points = area and options["--waterdoelen"] != "alle-stuwen"
        if points not in networks:
            networks[points] = CompletedRun(
                model, vector_only=True, keep_endpoint_nodes=points
            )
        run = networks[points]
        assert run.model is not None
        goals = None
        raster = (
            Path(options["--afvoerraster"]) if "--afvoerraster" in options else None
        )
        if points:
            goals = read_extra_goals(
                Path(options["--waterdoelen"]),
                options["--puntenlaag"],
                layer_option="--puntenlaag",
            ).identity()
        if area:
            key = scenario, points, distribution
            if key not in area_inputs:
                routing = area_scenario(
                    run.network,
                    run.model.vispassages,
                    scenario,
                    distribution,
                    run.tolerance,
                )
                area_inputs[key] = manifest_hash(
                    area_sets.area_routing_identity(routing)
                )
            management = area_inputs[key]
        else:
            fish = run.model.vispassages is not None and not run.model.vispassages.empty
            management = (
                manifest_hash(_distribution_identity(distribution, scenario, fish=fish))
                if distribution
                else manifest_hash({})
            )
        raster_hashes = _raster_identity(raster) if raster else None
        identity = {
            "format": _FORMAT,
            "run": selection["run"],
            "resultaat": set_ids[options["--setnaam"]] if area else scenario,
            "soort": step[0],
            "model_sha256": expected_model,
            "rekenversie": version,
            "scenarioregels_sha256": management,
            "doelen": goals,
            "raster": raster_hashes,
            "rekenopties": {
                key: value
                for key, value in options.items()
                if key
                not in {
                    "--bestaande-run",
                    "--uitvoer",
                    "--waterverdeling",
                    "--afvoerraster",
                }
            },
        }
        previous = _result_binding(target) if target.is_file() else {}
        if target.exists() and (
            previous.get("format") != _FORMAT
            or previous.get("run") != selection["run"]
            or previous.get("soort") != step[0]
            or previous.get("resultaat") != identity["resultaat"]
        ):
            raise ValueError(
                f"De naam hoort bij een ander resultaat: {target.name}. Kies een andere naam."
            )
        if previous == identity:
            _validate_result(target, required)
            progress(f"Stap {index} van {len(steps)}. Hergebruik {target.name}.")
        else:
            progress(f"Stap {index} van {len(steps)}. Bereken {target.name}.")
            target.parent.mkdir(exist_ok=True)
            with TemporaryDirectory(dir=target.parent) as temp:
                staged = Path(temp) / target.name
                command = step.copy()
                command[command.index("--uitvoer") + 1] = str(staged)
                _run_step(command, log)
                _validate_result(staged, required)
                if (
                    model_checksum(model) != expected_model
                    or distribution is not None
                    and model_checksum(distribution) != input_checksum
                    or raster is not None
                    and _raster_identity(raster) != raster_hashes
                    or goals is not None
                    and read_extra_goals(Path(goals["path"]), goals["layer"]).identity()
                    != goals
                ):
                    raise ValueError(
                        f"Invoer is gewijzigd tijdens de berekening van {target.name}. Start opnieuw."
                    )
                _publish_result(staged, target, identity, previous)
        selection["resultaten"].append(target.relative_to(folder).as_posix())
        _write_selection(folder, selection)
