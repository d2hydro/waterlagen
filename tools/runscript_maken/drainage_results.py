"""Hergebruik bewezen resultaten en publiceer de actuele kaartselectie."""

import json
import os
import sqlite3
import subprocess
import sys
from collections import deque
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TextIO

from afwateringseenheden import area_sets, discharge_cli
from afwateringseenheden.analysis_plan import _TASKS
from afwateringseenheden.distribution_archive import (
    capture_raster,
    checksum,
    manifest_hash,
    raster_file_pairs,
    snapshot_package,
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
from waterlagen._run_lock import run_is_locked

SELECTION_FILE = "kaartselectie.json"
ANALYSIS_LOG = "analyse.log"
_RESULT_TABLE = "waterlagen_runmaker_resultaat"
_FORMAT = 1
_INPUT_VERSION = 2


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


def model_checksum(path: Path, *, for_status: bool = False) -> str:
    """Controleer de identiteit van een gesloten, zelfstandig model."""
    model = model_file(path)
    if not model.is_file():
        raise ValueError(
            f"Het afwateringsmodel ontbreekt. Wijs het opnieuw aan: {model}"
        )
    _check_sqlite_sidecars(model)
    return status_checksum(model) if for_status else checksum(model)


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


def _publish_result(
    staged: Path, item: "AnalysisStep", identity: dict, previous: dict
) -> None:
    target = item.target
    with closing(_sqlite(staged, writable=True)) as db, db:
        for option, field_name in (
            ("--waterverdeling", "waterverdeling"),
            ("--waterdoelen", "doelbron"),
            ("--afvoerraster", "afvoerraster"),
        ):
            if option in item.copies:
                db.execute(
                    f"UPDATE scenario SET {field_name} = ?", (item.options[option],)
                )
        if item.command[0] == "afvoerkaart":
            model = model_file(Path(item.options["--bestaande-run"]))
            db.execute("UPDATE scenario SET basisrun = ?", (str(model),))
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
    """Geef de status en bewezen actuele GeoPackages voor de opgeslagen run."""
    from .run_execution import saved_analysis_inputs

    data = _read_selection(folder)
    if not data:
        return data
    status = data.get("status")
    if status == "bezig" and not run_is_locked(folder):
        data = _read_selection(folder) or data
        status = data.get("status")
        if status == "bezig":
            data.update(
                status="mislukt", fout="De analyse is onderbroken. Start opnieuw."
            )
    try:
        planned_run = saved_analysis_inputs(folder)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        planned_run = None
    planned = data.get("invoer")
    bindings = data.get("bestanden", {})
    previous = _known_results(folder, data)
    inputs = planned_run.inputs if planned_run else None
    matching = (
        planned_run is not None
        and data.get("run") == planned_run.owner
        and data.get("model_sha256") == planned_run.model_sha256
    )
    skipped = planned_run.skipped if planned_run else None
    same_plan = matching and inputs == planned and skipped == data.get("overgeslagen")
    current = [
        name
        for name in data.get("resultaten", ())
        if matching
        and name in previous
        and previous[name] == bindings.get(name)
        and inputs is not None
        and name in inputs
        and isinstance(planned, dict)
        and inputs[name] == planned.get(name)
    ]
    if status == "voltooid" and (not same_plan or set(current) != set(planned or ())):
        data["status"] = "gewijzigd"
    elif status in {"bezig", "mislukt"} and planned is not None and not same_plan:
        data["status"] = "gewijzigd"
    elif status == "mislukt" and planned is None:
        # Een planningsfout kan optreden voordat de effectieve invoer bekend is.
        try:
            same_revision = status_checksum(folder / "run.toml") == data.get("revisie")
        except (OSError, ValueError):
            same_revision = False
        if not same_revision:
            data["status"] = "gewijzigd"
    data["resultaten"] = current
    data["eerdere_resultaten"] = [name for name in previous if name not in current]
    return data


def has_selection(folder: Path) -> bool:
    """Geef aan of er al een uitvoering was, ook na uitvinken of een fout."""
    return bool(_read_selection(folder))


def _read_selection(folder: Path) -> dict:
    path = folder / SELECTION_FILE
    try:
        check_local_path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if (
        isinstance(data, dict)
        and data.get("format") == _FORMAT
        and isinstance(data.get("run"), str)
        and isinstance(data.get("resultaten"), list)
        and all(isinstance(name, str) for name in data["resultaten"])
        and ("invoer" not in data or isinstance(data["invoer"], dict))
        and all(isinstance(data.get(key, {}), dict) for key in ("bestanden", "eerder"))
    ):
        return data
    return {}


def _result_references(selection: dict) -> dict[str, str | None]:
    known: dict[str, str | None] = {}
    for key in ("eerder", "bestanden"):
        known.update(selection.get(key, {}))
    for name in selection.get("resultaten", ()):
        known.setdefault(name, None)
    return known


def _known_results(folder: Path, selection: dict) -> dict[str, str]:
    results = {}
    for name, expected in _result_references(selection).items():
        binding = _selected_result_binding(folder, name, selection)
        if binding:
            digest = manifest_hash(binding)
            if expected in (None, digest):
                results[name] = digest
    return results


def _selected_result_binding(folder: Path, name: str, selection: dict) -> dict:
    relative = Path(name)
    if (
        len(relative.parts) != 2
        or relative.parts[0]
        not in {area_sets.AREA_DIRECTORY, discharge_cli.STATIONARY_DISCHARGE_DIR}
        or relative.suffix.casefold() != ".gpkg"
    ):
        return {}
    target = folder / relative
    try:
        check_local_path(target)
    except ValueError:
        return {}
    try:
        binding = _result_binding(target)
    except ValueError:
        return {}
    kind = (
        "bovenstrooms"
        if relative.parts[0] == area_sets.AREA_DIRECTORY
        else "afvoerkaart"
    )
    if (
        binding.get("format") == _FORMAT
        and binding.get("run") == selection.get("run")
        and binding.get("model_sha256") == selection.get("model_sha256")
        and binding.get("soort") == kind
    ):
        return binding
    return {}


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
        "eerder": _result_references(_read_selection(folder)),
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


def raster_identity(path: Path, *, for_status: bool = False) -> dict[str, str]:
    digest = status_checksum if for_status else checksum
    return {
        suffix: digest(source)
        for suffix, (source, _) in raster_file_pairs(
            path, path, include_overviews=True
        ).items()
    }


@lru_cache(maxsize=128)
def _read_checksum(path: Path, stamp: tuple[int, int, int, int]) -> str:
    return checksum(path)


def status_checksum(path: Path) -> str:
    """Lees een hash voor statuscontrole en hergebruik die bij dezelfde bestandsstatus."""

    def stamp_for_file() -> tuple[int, int, int, int]:
        stat = path.stat()
        return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino

    stamp = stamp_for_file()
    digest = _read_checksum(path, stamp)
    if stamp_for_file() != stamp:
        raise ValueError(f"Het bestand is intussen gewijzigd: {path}")
    return digest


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


@dataclass(frozen=True)
class _StepLog:
    output: TextIO
    origins: dict[str, str]
    model_sha256: str
    distribution_origin: str | None


def _run_step(step: list[str], log: _StepLog) -> None:
    env = os.environ | {"PYTHONIOENCODING": "utf-8"}
    task = _TASKS[step[0]]
    args = step[1:]
    if step[0] == "afvoerkaart":
        task = (
            "-c",
            "import sys; from pathlib import Path; "
            "from afwateringseenheden.discharge_cli import main; "
            "digest = sys.argv.pop(1); origin = sys.argv.pop(1); "
            "main(prepared_model_sha256=digest, "
            "distribution_origin=Path(origin) if origin else None)",
        )
        args = [log.model_sha256, log.distribution_origin or "", *args]
    tail: deque[str] = deque(maxlen=5)
    with subprocess.Popen(
        [sys.executable, *task, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    ) as process:
        assert process.stdout is not None
        for line in process.stdout:
            for staged, source in log.origins.items():
                line = line.replace(staged, source)
            print(line, end="", flush=True)
            log.output.write(line)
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
    return destination, options, required


def _validate_target(destination: Path) -> None:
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


@dataclass(frozen=True)
class SavedAnalysisInputs:
    owner: str
    model_sha256: str
    inputs: dict[str, str]
    skipped: dict[str, str]


@dataclass(frozen=True)
class AnalysisStep:
    command: list[str]
    target: Path
    options: dict[str, str]
    required_layers: set[str]
    inputs: dict
    copies: dict[str, Path]


@dataclass
class AnalysisCopies:
    """Bewaar de private bronbestanden die de rekenstappen delen."""

    directory: Path
    model: Path
    distribution: Path | None
    goals: dict[Path, Path] = field(default_factory=dict)
    rasters: dict[Path, tuple[Path, dict[str, str]]] = field(default_factory=dict)

    def goal_file(self, source: Path) -> Path:
        if source not in self.goals:
            directory = self.directory / f"doelen-{len(self.goals)}"
            directory.mkdir()
            target = directory / source.name
            snapshot_package(source, target)
            self.goals[source] = target
        return self.goals[source]

    def raster_file(self, source: Path) -> tuple[Path, dict[str, str]]:
        if source not in self.rasters:
            directory = self.directory / f"raster-{len(self.rasters)}"
            directory.mkdir()
            target = directory / source.name
            digest = capture_raster(source, target, include_overviews=True)
            self.rasters[source] = target, digest
        return self.rasters[source]


def describe_steps(
    folder: Path,
    steps: list[list[str]],
    set_ids: dict[str, str],
    *,
    for_status: bool = False,
    captured: AnalysisCopies | None = None,
) -> list[AnalysisStep]:
    """Leg de effectieve selectie, gekoppelde bronnen en rekenopties vast."""
    distributions: dict[tuple[Path, str], str] = {}
    plan = []
    for step in steps:
        target, options, required = _target_options(step, folder)
        copies = {"--bestaande-run": captured.model} if captured is not None else {}
        scenario = options["--kies-scenario"]
        area = step[0] == "bovenstrooms"
        points = area and options["--waterdoelen"] != "alle-stuwen"
        goals = None
        if points:
            source = Path(options["--waterdoelen"])
            if captured is not None:
                copies["--waterdoelen"] = captured.goal_file(source)
            goals = read_extra_goals(
                copies.get("--waterdoelen", source),
                options.get("--puntenlaag"),
                layer_option="--puntenlaag",
            ).identity()
            goals["path"] = str(source)
            options["--puntenlaag"] = goals["layer"]
        raster = None
        if "--afvoerraster" in options:
            source = Path(options["--afvoerraster"])
            if captured is not None:
                copies["--afvoerraster"], raster = captured.raster_file(source)
            else:
                raster = raster_identity(source, for_status=for_status)
        management = None
        if "--waterverdeling" in options:
            if captured is not None and captured.distribution is not None:
                copies["--waterverdeling"] = captured.distribution
            source = copies.get("--waterverdeling", Path(options["--waterverdeling"]))
            key = source, scenario
            if key not in distributions:
                # Zonder het model te openen is dit ook bewijs als er vispassages zijn.
                distributions[key] = manifest_hash(
                    _distribution_identity(*key, fish=True)
                )
            management = distributions[key]
        inputs: dict = {
            "resultaat": set_ids[options["--setnaam"]] if area else scenario,
            "soort": step[0],
            "invoerbinding": _INPUT_VERSION,
            "waterverdeling": management,
            "doelen": goals,
            "raster": raster,
            "rekenopties": {
                key: float(value) if key == "--rasterpercentage" else value
                for key, value in options.items()
                if key
                not in {
                    "--bestaande-run",
                    "--uitvoer",
                    "--waterverdeling",
                    "--afvoerraster",
                    "--waterdoelen",
                }
            },
        }
        plan.append(AnalysisStep(step, target, options, required, inputs, copies))
    return plan


def calculate_results(
    folder: Path,
    model: Path,
    steps: list[AnalysisStep],
    owner: str,
    skipped: dict[str, str],
    *,
    expected_model: str,
    revision: str,
    distribution_sha256: str | None,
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
        "bestanden": {},
        "eerder": _result_references(_read_selection(folder)),
        "invoer": analysis_inputs(folder, steps),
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
            _calculate_selected(
                folder, model, steps, selection, distribution_sha256, progress, log
            )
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


def analysis_inputs(folder: Path, steps: list[AnalysisStep]) -> dict[str, str]:
    """Koppel de vastgelegde invoer aan de geplande GeoPackages."""
    return {
        step.target.relative_to(folder).as_posix(): manifest_hash(step.inputs)
        for step in steps
    }


def _verify_step_inputs(
    item: AnalysisStep, model_sha256: str, distribution_sha256: str | None
) -> None:
    """Controleer vóór publicatie of de originele bronnen nog overeenkomen."""
    options = item.options
    if model_checksum(Path(options["--bestaande-run"])) != model_sha256:
        raise ValueError(
            "De inhoud van het afwateringsmodel is gewijzigd. Start opnieuw."
        )
    if distribution_sha256 is not None and (
        model_checksum(Path(options["--waterverdeling"])) != distribution_sha256
    ):
        raise ValueError("De gekoppelde waterverdeling is gewijzigd. Start opnieuw.")
    goals = item.inputs["doelen"]
    raster = item.inputs["raster"]
    if (
        raster is not None
        and raster_identity(Path(options["--afvoerraster"])) != raster
        or goals is not None
        and read_extra_goals(Path(goals["path"]), goals["layer"]).identity() != goals
    ):
        raise ValueError(
            f"Invoer is gewijzigd tijdens de berekening van {item.target.name}. Start opnieuw."
        )


def _calculate_selected(
    folder: Path,
    model: Path,
    steps: list[AnalysisStep],
    selection: dict,
    distribution_sha256: str | None,
    progress: Callable[[str], None],
    log: TextIO,
) -> None:
    expected_model = selection["model_sha256"]
    if not steps:
        return
    version = capture_source_version(Path(discharge_cli.__file__)).metadata[
        "broncode_sha256"
    ]
    networks: dict[bool, CompletedRun] = {}
    area_inputs: dict[tuple[str, bool, Path | None], str] = {}
    for index, item in enumerate(steps, start=1):
        step, target, options = item.command, item.target, item.options
        _validate_target(target)
        scenario = options["--kies-scenario"]
        distribution = item.copies.get("--waterverdeling")
        area = step[0] == "bovenstrooms"
        points = area and options["--waterdoelen"] != "alle-stuwen"
        if points not in networks:
            networks[points] = CompletedRun(
                model, vector_only=True, keep_endpoint_nodes=points
            )
        run = networks[points]
        assert run.model is not None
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
        identity = {
            "format": _FORMAT,
            "run": selection["run"],
            "resultaat": item.inputs["resultaat"],
            "soort": item.inputs["soort"],
            "invoerbinding": item.inputs["invoerbinding"],
            "model_sha256": expected_model,
            "rekenversie": version,
            "scenarioregels_sha256": management,
            "doelen": item.inputs["doelen"],
            "raster": item.inputs["raster"],
            "rekenopties": item.inputs["rekenopties"],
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
            _validate_result(target, item.required_layers)
            _verify_step_inputs(item, expected_model, distribution_sha256)
            progress(f"Stap {index} van {len(steps)}. Hergebruik {target.name}.")
        else:
            progress(f"Stap {index} van {len(steps)}. Bereken {target.name}.")
            target.parent.mkdir(exist_ok=True)
            with TemporaryDirectory(dir=target.parent) as temp:
                staged = Path(temp) / target.name
                command = step.copy()
                for option, path in item.copies.items():
                    command[command.index(option) + 1] = str(path)
                command[command.index("--uitvoer") + 1] = str(staged)
                origins = {
                    str(path): options[option] for option, path in item.copies.items()
                }
                origins[str(model)] = str(model_file(Path(options["--bestaande-run"])))
                _run_step(
                    command,
                    _StepLog(
                        log, origins, expected_model, options.get("--waterverdeling")
                    ),
                )
                _validate_result(staged, item.required_layers)
                _verify_step_inputs(item, expected_model, distribution_sha256)
                _publish_result(staged, item, identity, previous)
        name = target.relative_to(folder).as_posix()
        selection["resultaten"].append(name)
        selection["bestanden"][name] = manifest_hash(identity)
        _write_selection(folder, selection)
