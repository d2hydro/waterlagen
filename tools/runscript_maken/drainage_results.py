"""Hergebruik bewezen resultaten en publiceer de actuele kaartselectie."""

import errno
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack, closing
from datetime import datetime
from threading import Lock
from time import perf_counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from typing import TextIO

from afwateringseenheden import area_sets, discharge_cli, subareas
from afwateringseenheden.model import DrainageModel
from afwateringseenheden.analysis_plan import _TASKS
from afwateringseenheden.analysis_resources import area_workers
from afwateringseenheden.discharge_supply import supply_cache_path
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
from afwateringseenheden.model import MODEL_FILENAME, model_coverage, run_network_path
from afwateringseenheden.runmaker_package import (
    OpenPackageError,
    check_writable_package,
    package_identity,
    package_in_use,
    sqlite_in_use,
)
from afwateringseenheden.scenario_routing import area_scenario
from afwateringseenheden.source_version import capture_source_version
from afwateringseenheden.upstream_files import _publish_analysis_files
from afwateringseenheden.upstream_network import CompletedRun, DrainageNetwork
from waterlagen._run_lock import cache_lock, run_is_locked

from .analysis_console import AnalysisTimer, work_progress
from .drainage_result_stamp import result_stamp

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


def model_checksum(path: Path, *, expected: str | None = None) -> str:
    """Vergelijk alleen de modelinhoud, ook als QGIS het model open heeft."""
    from .drainage_model_identity import model_identity

    model = model_file(path)
    if not model.is_file():
        raise ValueError(f"Het afwateringsmodel ontbreekt: {model}")
    return model_identity(model, expected)


def distribution_checksum(
    path: Path, *, for_status: bool = False, expected: str | None = None
) -> str:
    """Lees de vastgelegde regels, ook wanneer QGIS de laag toont."""
    try:
        return package_identity(path, expected)
    except ValueError as error:
        raise ValueError(
            f"De gekoppelde invoer wijkt af. Controleer het bestand voor waterverdeling: {path}."
        ) from error


def check_local_path(path: Path) -> None:
    """Weiger paden die via links naar een andere locatie verwijzen."""
    if path.is_symlink() or path.resolve() != path:
        raise ValueError(f"Dit pad verwijst naar een andere locatie: {path}")


def _sqlite(path: Path, *, writable: bool = False) -> sqlite3.Connection:
    mode = "rw" if writable else "ro"
    return sqlite3.connect(path.as_uri() + f"?mode={mode}", uri=True, timeout=0)


def scenario_set_id(identifier: str, scenario: str) -> str:
    """Herken dezelfde gebiedenset bij de keuze Alle scenario’s."""
    return "set-" + hashlib.sha256(f"{identifier}:{scenario}".encode()).hexdigest()


def _same_result(binding: dict, identity: dict) -> bool:
    old, new = binding.get("resultaat"), identity["resultaat"]
    if old == new:
        return True
    # Een losse keuze bewaart de set-id. Alle scenario’s leidt per scenario
    # een id af van diezelfde set. Alleen die overgang mag de naam delen.
    scenario = identity["rekenopties"].get("--kies-scenario")
    if (
        identity["soort"] != "bovenstrooms"
        or not isinstance(old, str)
        or not scenario
        or binding.get("rekenopties", {}).get("--kies-scenario") != scenario
    ):
        return False
    return old == scenario_set_id(new, scenario) or new == scenario_set_id(
        old, scenario
    )


def _result_access(path: Path):
    """Laat Runmaker-processen hetzelfde resultaat om beurten lezen of vervangen."""
    directory = Path(gettempdir()) / "waterlagen-resultaatcontrole"
    directory.mkdir(exist_ok=True)
    name = hashlib.sha256(os.fsencode(os.path.normcase(path.resolve()))).hexdigest()
    return cache_lock(directory / name)


def _result_content(
    path: Path, expected: str | None, recorded: dict | None
) -> tuple[str, dict | None]:
    """Herlees de tabellen als de bestandstempel niet meer bij de controle past."""
    with _result_access(path):
        before = result_stamp(path)
        if (
            expected
            and before is not None
            and recorded == {"inhoud": expected, "stamp": before}
        ):
            return expected, recorded
        digest = package_identity(path)
        after = result_stamp(path) if before is not None else None
        fingerprint = (
            {"inhoud": digest, "stamp": after}
            if after is not None and before == after
            else None
        )
        return digest, fingerprint


def _result_fingerprints(selection: dict) -> dict:
    entries = selection.get("vingerafdrukken")
    return entries if isinstance(entries, dict) else {}


def _result_binding(path: Path) -> dict:
    try:
        with closing(_sqlite(path)) as db:
            row = db.execute(f"SELECT identiteit FROM {_RESULT_TABLE}").fetchone()
            data = json.loads(row[0]) if row else {}
            return data if isinstance(data, dict) else {}
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            raise ValueError(f"Kan het analysebestand niet lezen: {path}") from error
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
    with ExitStack() as access:
        for path in sorted(item.outputs):
            access.enter_context(_result_access(path))
        _replace_results(staged, item, identity, previous)


def _replace_results(
    staged: Path, item: "AnalysisStep", identity: dict, previous: dict
) -> None:
    target = item.target
    if item.command[0] == subareas.SUBAREAS:
        files: dict[Path, Path | None] = {}
        for destination in item.outputs:
            prepared = staged.with_name(destination.name)
            _validate_target(destination)
            check_writable_package(destination, "Starten")
            if destination.exists() and (
                not previous or _result_binding(destination) != previous
            ):
                raise ValueError(
                    f"Het eerdere resultaat is intussen gewijzigd: {destination}"
                )
            with closing(_sqlite(prepared, writable=True)) as db, db:
                db.execute(f"CREATE TABLE {_RESULT_TABLE} (identiteit TEXT NOT NULL)")
                db.execute(
                    f"INSERT INTO {_RESULT_TABLE} VALUES (?)", (json.dumps(identity),)
                )
            files[destination] = prepared
        _publish_analysis_files(files, staged.parent / "backup")
        return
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
    check_writable_package(target, "Starten")
    if previous:
        if _result_binding(target) != previous:
            raise ValueError(f"Het eerdere resultaat is intussen gewijzigd: {target}")
        try:
            with closing(_sqlite(target, writable=True)) as db:
                db.execute("BEGIN EXCLUSIVE")
        except sqlite3.Error as error:
            if sqlite_in_use(error):
                raise package_in_use(target, "Starten") from error
            raise ValueError(f"{target.name}: {error}") from error
        try:
            staged.replace(target)
        except PermissionError as error:
            check_writable_package(target, "Starten")
            if getattr(error, "winerror", None) in (32, 33):
                raise package_in_use(target, "Starten") from error
            raise
    elif os.name == "nt":
        staged.rename(target)
    else:
        target.hardlink_to(staged)


def read_selection(
    folder: Path, *, read_model_digest: Callable[[Path, str | None], str] | None = None
) -> dict:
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
        planned_run = saved_analysis_inputs(folder, read_model_digest=read_model_digest)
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
    # Bewaar oude, aan deze run gekoppelde resultaten apart van actuele invoer.
    contents = data.get("inhoud", {})
    recorded = _result_fingerprints(data)
    updated = {}
    if isinstance(contents, dict):
        for name in current.copy():
            if name in contents:
                try:
                    digest, fingerprint = _result_content(
                        folder / name, contents[name], recorded.get(name)
                    )
                    valid = digest == contents[name]
                    if (
                        valid
                        and fingerprint is not None
                        and fingerprint != recorded.get(name)
                    ):
                        updated[name] = fingerprint
                except (ValueError, OSError):
                    valid = False
                if not valid:
                    current.remove(name)
                    data["resultaat_gewijzigd"] = True
                    data["status"] = "gewijzigd"
    if updated:
        try:
            _remember_result_fingerprints(folder, data["run"], updated)
        except (ValueError, OSError):
            # De resultaatcontrole blijft bruikbaar als de opslag alleen-lezen is.
            pass
    data["resultaten"] = current
    if data["status"] == "mislukt":
        data.update(
            _failure_details(
                folder, data, planned_run.steps if planned_run else (), previous
            )
        )
    if data["status"] == "voltooid":
        data["opgeplust"] = _topup_results(folder, current)
    data["eerdere_resultaten"] = [name for name in previous if name not in current]
    if matching and planned_run and data["status"] == "gewijzigd":
        # Ook een aangepast resultaat met ongewijzigde invoer wordt vervangen.
        changed = set(data["eerdere_resultaten"])
        steps = [
            step
            for step in planned_run.steps
            if any(
                path.relative_to(folder).as_posix() in changed for path in step.outputs
            )
        ]
        try:
            data.update(
                replacements(folder, planned_run.model, steps, data, write_action=None)
            )
        except (OSError, ValueError, RuntimeError):
            # Een onuitvoerbaar plan mag het openen niet blokkeren. Runnen toont de fout.
            pass
    return data


def _topup_results(folder: Path, current: list[str]) -> dict:
    """Lees de aanvulling per kunstwerk uit gecontroleerde, actuele scenario's."""
    amounts = {}
    for name in current:
        relative = Path(name)
        if relative.parent != Path(discharge_cli.STATIONARY_DISCHARGE_DIR):
            continue
        try:
            path = folder / relative
            with _result_access(path), closing(_sqlite(path)) as db:
                rows = db.execute(
                    "SELECT code, q_aangeboden_m3s, q_bovenstrooms_m3s, q_aanvoer_extern_m3s "
                    "FROM koppelingen_waterverdeling WHERE bronrol = 'aanvullen' "
                    "AND aansluiting IN ('bron','begin')"
                )
                points = {
                    code: {"target": target, "upstream": upstream, "extra": extra}
                    for code, target, upstream, extra in rows
                    if None not in (code, target, upstream, extra)
                }
        except sqlite3.OperationalError:
            # Eerdere edities hebben geen kolom voor het bovenstroomse debiet.
            continue
        if points:
            amounts[relative.stem] = points
    return amounts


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


def _previous_outputs(selection: dict, model_sha256: str) -> dict:
    outputs = {"eerder": _result_references(selection)}
    previous_model = selection.get("vorig_model_sha256") or selection.get(
        "model_sha256"
    )
    if outputs["eerder"] and previous_model and previous_model != model_sha256:
        outputs["vorig_model_sha256"] = previous_model
    return outputs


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
        not in {
            area_sets.AREA_DIRECTORY,
            discharge_cli.STATIONARY_DISCHARGE_DIR,
            subareas.SUBAREAS,
        }
        or relative.suffix.casefold() != ".gpkg"
    ):
        return {}
    target = folder / relative
    try:
        check_local_path(target)
    except ValueError:
        return {}
    try:
        with _result_access(target):
            binding = _result_binding(target)
    except ValueError:
        return {}
    kind = {
        area_sets.AREA_DIRECTORY: "bovenstrooms",
        discharge_cli.STATIONARY_DISCHARGE_DIR: "afvoerkaart",
        subareas.SUBAREAS: subareas.SUBAREAS,
    }[relative.parts[0]]
    if (
        binding.get("format") == _FORMAT
        and binding.get("run") == selection.get("run")
        and binding.get("soort") == kind
    ):
        return binding
    return {}


def _write_selection(folder: Path, selection: dict) -> None:
    with _result_access(folder / SELECTION_FILE):
        _replace_selection_file(folder, selection)


def _remember_result_fingerprints(folder: Path, owner: str, updates: dict) -> None:
    """Voeg stempels toe zonder intussen gepubliceerde resultaten terug te draaien."""
    with _result_access(folder / SELECTION_FILE):
        current = _read_selection(folder)
        if current.get("run") != owner or not isinstance(
            digests := current.get("inhoud"), dict
        ):
            return
        matching = {
            name: value
            for name, value in updates.items()
            if digests.get(name) == value["inhoud"]
        }
        if matching:
            current["vingerafdrukken"] = _result_fingerprints(current) | matching
            _replace_selection_file(folder, current)


def _replace_selection_file(folder: Path, selection: dict) -> None:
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
        **_failure_status(error),
        "resultaten": [],
        **_previous_outputs(_read_selection(folder), model_sha256),
        "log": ANALYSIS_LOG,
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


def status_checksum(path: Path) -> str:
    """Hash de huidige inhoud en controleer de bestandskenmerken tijdens het lezen."""

    if path.suffix.casefold() == ".gpkg":
        return package_identity(path)

    def stamp_for_file() -> tuple[int, int, int, int]:
        stat = path.stat()
        return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino

    stamp = stamp_for_file()
    digest = checksum(path)
    if stamp_for_file() != stamp:
        raise ValueError(f"Het bestand is intussen gewijzigd: {path}")
    return digest


def _distribution_identity(path: Path, scenario: str, *, fish: bool) -> dict:
    data = managed_input(path, selection=scenario)
    if scenario == "alles_open" and not fish:
        return {}
    if isinstance(data, ManagementInput):
        # The selected rules already include the effective per-scenario overrides.
        # Een gekozen passage kan van tak wisselen zonder andere puntregel.
        fields = [*POINT_FIELDS, *LINK_FIELDS, "geometry"]
        for field in ("gekozen_passage", "uitgeschakeld", "sluitroute"):
            if field == "sluitroute" and scenario != "inlaten_dicht":
                continue
            if field in data.points and data.points[field].fillna("").ne("").any():
                fields.append(field)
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


# Raming voor nieuwe resultaten, afgerond boven de grootste Aa en Maas-bestanden.
_NEW_OUTPUT_BYTES = {
    "bovenstrooms": 1_500_000_000,
    "afvoerkaart": 25_000_000,
    subareas.SUBAREAS: 100_000_000,
}


def _output_size(task: str, paths: Iterable[Path]) -> int:
    sizes = 0
    missing = False
    for path in paths:
        try:
            sizes += path.stat().st_size
        except OSError:
            missing = True
    return max(sizes, _NEW_OUTPUT_BYTES[task]) if missing else sizes


def _size_text(size: int) -> str:
    unit, divisor = (
        ("GB", 1_000_000_000) if size >= 1_000_000_000 else ("MB", 1_000_000)
    )
    value = f"{size / divisor:.1f}".rstrip("0").rstrip(".").replace(".", ",")
    return f"{value} {unit}"


def _free_space(folder: Path) -> int | None:
    try:
        existing = next(path for path in (folder, *folder.parents) if path.is_dir())
        return shutil.disk_usage(existing).free
    except (OSError, StopIteration):
        return None


def _disk_description(folder: Path) -> str:
    return f"schijf {folder.drive}" if folder.drive else f"de schijf van {folder.name}"


def disk_space_warning(
    folder: Path, outputs: Iterable[tuple[str, Iterable[Path]]]
) -> str | None:
    """Vergelijk bestandsgroottes met vrije ruimte zonder GeoPackages in te lezen."""
    needed = sum(_output_size(task, paths) for task, paths in outputs)
    if not needed:
        return None
    needed = (6 * needed + 4) // 5
    free = _free_space(folder)
    if free is None or free >= needed:
        return None
    return (
        f"Er is ongeveer {_size_text(needed)} nodig op {_disk_description(folder)}, "
        f"met momenteel {_size_text(free)} vrij. Maak eerst ruimte vrij."
    )


_FULL_DISK = re.compile(
    r"database or disk is full|no space left on device|\bSQLITE_FULL\b|\bENOSPC\b|"
    r"\bErrno\s+28\b|\bWinError\s+112\b|\bERROR_DISK_FULL\b",
    re.IGNORECASE,
)
_LOG_LINE = re.compile(r"^(DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+(?:\[[^]]*\]\s*)?")
_LAUNCHER_TAIL = re.compile(
    r'\s+"?[A-Za-z]:[\\/][^\r\n"]*?[\\/]run-maken-afwateringseenheden\.bat"?\s*$',
    re.IGNORECASE,
)


class _AnalysisStepFailure(ValueError):
    """Een rekenstap is gestopt en levert een korte melding voor de Runmaker."""

    def __init__(self, message: str, *, disk_needed: int | None = None):
        super().__init__(message)
        self.disk_needed = disk_needed


def _failure_status(error: str | BaseException) -> dict:
    status = {
        "status": "mislukt",
        "fout": str(error),
        "mislukt_om": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    if isinstance(error, _AnalysisStepFailure) and error.disk_needed is not None:
        status["schijfruimte_nodig"] = error.disk_needed
    return status


def _failure_details(
    folder: Path,
    selection: dict,
    steps: Iterable["AnalysisStep"],
    previous: Iterable[str],
) -> dict:
    details = {}
    if not selection.get("mislukt_om"):
        try:
            changed = (folder / SELECTION_FILE).stat().st_mtime
            details["mislukt_om"] = (
                datetime.fromtimestamp(changed)
                .astimezone()
                .isoformat(timespec="seconds")
            )
        except OSError:
            pass
    needed = selection.get("schijfruimte_nodig")
    message = selection.get("fout", "")
    if needed is None and _disk_full(message):
        filename = message.partition(": ")[0]
        matching = next((step for step in steps if step.target.name == filename), None)
        estimate_for = (matching,) if matching else steps
        size = sum(_output_size(step.command[0], step.outputs) for step in estimate_for)
        needed = (6 * size + 4) // 5
        label = (
            _analysis_label(matching)
            if matching
            else f"Resultaat {filename}"
            if filename.endswith(".gpkg")
            else "Analyse"
        )
        free = _free_space(folder)
        details["fout"] = _disk_failure_message(folder, label, needed, free)
    elif needed is None:
        details["fout"] = _saved_error_message(message)
        return details
    else:
        free = _free_space(folder)
    if isinstance(needed, int) and needed > 0 and free is not None and free >= needed:
        details["schijfruimte_nu"] = _size_text(free)
        newest = 0.0
        for path in previous:
            try:
                newest = max(newest, (folder / path).stat().st_mtime)
            except OSError:
                continue
        if newest:
            details["vorig_resultaat_om"] = (
                datetime.fromtimestamp(newest)
                .astimezone()
                .isoformat(timespec="seconds")
            )
    return details


def _saved_error_message(message: str) -> str:
    logs = list(
        re.finditer(r"(?<!\S)(DEBUG|INFO|WARNING|ERROR|CRITICAL) \[[^]]*\]\s*", message)
    )
    last_error = ""
    for index, entry in enumerate(logs):
        if entry[1] in {"ERROR", "CRITICAL"}:
            end = logs[index + 1].start() if index + 1 < len(logs) else len(message)
            last_error = message[entry.end() : end]
    if logs and not last_error:
        lines = [
            line.strip() for line in message.splitlines() if not _LOG_LINE.match(line)
        ]
        last_error = (
            lines[-1]
            if lines and not re.search(r"\b(?:INFO|DEBUG)\s+\[", lines[-1])
            else ""
        )
    text = _LAUNCHER_TAIL.sub("", last_error if logs else message).strip()
    return text or "De berekening is gestopt. Bekijk het analyselog."


def _disk_full(error: str | BaseException) -> bool:
    return bool(
        getattr(error, "errno", None) == errno.ENOSPC
        or getattr(error, "winerror", None) == 112
        or getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL
        or _FULL_DISK.search(str(error))
    )


class _AreaBatch:
    """Houd alleen de subprocessen van deze tijdelijke groep bij."""

    def __init__(self, threads: int) -> None:
        self.threads = threads
        self.lock = Lock()
        self.processes: list[subprocess.Popen] = []
        self.cancelled = False

    def register(self, process: subprocess.Popen) -> None:
        with self.lock:
            if self.cancelled:
                process.terminate()
            else:
                self.processes.append(process)

    def cancel(self) -> None:
        with self.lock:
            self.cancelled = True
            for process in self.processes:
                if process.poll() is None:
                    process.terminate()


@dataclass(frozen=True)
class _StepLog:
    output: TextIO
    origins: dict[str, str]
    model_sha256: str
    distribution_origin: str | None
    supply_cache: Path | None = None
    batch: _AreaBatch | None = None
    prefix: str = ""
    console: AnalysisTimer | None = None
    label: str = ""
    target: Path | None = None
    needed: int = 0
    previous: dict[Path, list[int]] = field(default_factory=dict)


def _analysis_failure(
    log: _StepLog, error: str | BaseException
) -> _AnalysisStepFailure:
    if not _disk_full(error):
        message = _LAUNCHER_TAIL.sub("", str(error)).strip()
        return _AnalysisStepFailure(
            message or "De berekening is gestopt. Bekijk het analyselog."
        )
    folder = log.target.parent if log.target else Path.cwd()
    message = _disk_failure_message(
        folder, log.label or "Analyse", log.needed, _free_space(folder)
    )
    if log.previous and all(
        result_stamp(path) == stamp for path, stamp in log.previous.items()
    ):
        message += " De vorige resultaten zijn bewaard."
    return _AnalysisStepFailure(message, disk_needed=log.needed)


def _disk_failure_message(
    folder: Path, label: str, needed: int, free: int | None
) -> str:
    disk = _disk_description(folder)
    parts = [f"{label} niet opgeslagen. {disk[0].upper()}{disk[1:]} was vol."]
    if free is not None:
        estimate = (
            f"Er is ongeveer {_size_text(needed)} nodig voor deze stap, met "
            if needed
            else "Er is "
        )
        parts.append(f"{estimate}{_size_text(free)} vrij.")
    if free is None or not needed or free < needed:
        parts.append("Maak ruimte vrij en kies opnieuw Starten.")
    return " ".join(parts)


def _print_warning_summary(warnings: list[str], write: Callable[[str], None]) -> None:
    """Toon de hoofdzaken en bewaar alle waarschuwingen in het runlog."""
    categories = {
        "Gelijke verdeling aangenomen": "gelijke verdeling bij splitsingen",
        "Kortste routes bij meerdere lusuitgangen": "kortste routes bij lussen",
        "Lustak eindigt zonder bekende bestemming": "lustakken zonder bekende bestemming",
    }
    counts = dict.fromkeys(categories, 0)
    other = []
    for line in warnings:
        for reason in categories:
            if reason in line:
                counts[reason] += 1
                break
        else:
            other.append(line)
    summary = [f"{n} × {categories[key]}" for key, n in counts.items() if n]
    if other:
        summary.append(f"overige meldingen ({len(other)})")
    write(" · ".join(summary))
    for line in other[:2]:
        write(line.rstrip())
    write(f"Bekijk alle meldingen in {ANALYSIS_LOG} in de runmap.")


def _run_step(step: list[str], log: _StepLog) -> None:
    env = os.environ | {"PYTHONIOENCODING": "utf-8"}
    if step[0] == "bovenstrooms":
        env["WATERLAGEN_AREA_START"] = str(perf_counter())
        if log.batch:
            env["WATERLAGEN_AREA_THREADS"] = str(log.batch.threads)
    task = _TASKS[step[0]]
    args = step[1:]
    if step[0] == "afvoerkaart":
        task = (
            "-c",
            "import sys; from pathlib import Path; "
            "from afwateringseenheden.discharge_cli import main; "
            "digest = sys.argv.pop(1); origin = sys.argv.pop(1); "
            "cache = sys.argv.pop(1); "
            "main(prepared_model_sha256=digest, supply_cache=Path(cache) if cache else None, "
            "distribution_origin=Path(origin) if origin else None)",
        )
        args = [
            log.model_sha256,
            log.distribution_origin or "",
            str(log.supply_cache or ""),
            *args,
        ]
    last_error = last_detail = disk_error = ""

    def write(line: str) -> None:
        if log.console:
            log.console.message(line)
        else:
            print(line.rstrip("\n"), flush=True)

    first = None
    with subprocess.Popen(
        [sys.executable, *task, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    ) as process:
        if log.batch:
            log.batch.register(process)
        assert process.stdout is not None
        warnings = []
        for line in process.stdout:
            for staged, source in log.origins.items():
                line = line.replace(staged, source)
            if log.batch:
                with log.batch.lock:
                    log.output.write(log.prefix + line)
            else:
                log.output.write(line)
            if step[0] == "afvoerkaart" and line.startswith("Waarschuwing: "):
                warnings.append(line)
                continue
            if warnings:
                _print_warning_summary(warnings, write)
                warnings.clear()
            parsed = _LOG_LINE.match(line)
            message = (line[parsed.end() :] if parsed else line).strip()
            level = parsed[1] if parsed else ""
            if _disk_full(message):
                disk_error = message
            if level in {"ERROR", "CRITICAL"}:
                last_error = message
            if (
                not level
                and message
                and not work_progress(message, 0, None)[0]
                and not message.lower().endswith(".bat")
            ):
                last_detail = message
            if log.console and log.console.live:
                info = level == "INFO"
                work, first = work_progress(message, perf_counter(), first)
                if work:
                    log.console.phase(f"{log.label} · {work}")
                    continue
                if message.startswith("Stationaire afvoerkaart berekenen voor "):
                    log.console.phase(f"{log.label} · Invoer voorbereiden")
                    continue
                if message.startswith("Bereken gebieden voor "):
                    log.console.phase(f"{log.label} · Afwateringsdoelen verwerken")
                    continue
                if message in {
                    "Lokale afvoer bepalen",
                    "Afvoer met de verdeelregels door het netwerk rekenen",
                    "Debieten en aandachtspunten opslaan",
                }:
                    log.console.phase(f"{log.label} · {message}")
                    continue
                if info:
                    continue
            write((log.prefix if log.batch else "") + line)
        if warnings:
            _print_warning_summary(warnings, write)
        if process.wait():
            raise _analysis_failure(log, disk_error or last_error or last_detail)


def _target_options(
    step: list[str], folder: Path
) -> tuple[Path, dict[str, str], set[str]]:
    options = _step_options(step)
    if step[0] == subareas.SUBAREAS:
        destination = folder / subareas.SUBAREAS / subareas.SUBAREA_FILE
        required = {subareas.SUBAREAS, subareas.POINTS}
        options.setdefault("--waterdoelen", "alle-stuwen")
    elif step[0] == "bovenstrooms":
        destination = folder / area_sets.AREA_DIRECTORY / f"{options['--setnaam']}.gpkg"
        required = {"scenario", "doelen", "afvoergebied", "controle"}
        if "--met-waterlopen" in options:
            required.add("waterlopen")
        if "--met-deelvlakken" in options:
            required.add("bijdragen")
    elif step[0] == "afvoerkaart":
        code = options["--kies-scenario"]
        destination = folder / discharge_cli.STATIONARY_DISCHARGE_DIR / f"{code}.gpkg"
        required = {"scenario", "debieten", "waterbalans"}
    else:
        raise ValueError(f"Onbekende analysestap: {step[0]}")
    if Path(options["--uitvoer"]) != destination or destination.parent.parent != folder:
        raise ValueError(f"Ongeldig uitvoerpad voor analyse: {destination}")
    return destination, options, required


def _validate_target(destination: Path) -> None:
    check_local_path(destination)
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
    steps: list["AnalysisStep"]
    model: Path


@dataclass(frozen=True)
class AnalysisStep:
    command: list[str]
    target: Path
    options: dict[str, str]
    required_layers: set[str]
    inputs: dict
    copies: dict[str, Path]
    cache_dir: Path | None = None

    @property
    def outputs(self) -> dict[Path, set[str]]:
        outputs = {self.target: self.required_layers}
        if self.command[0] == subareas.SUBAREAS:
            outputs[self.target.with_name(subareas.CONTROL_FILE)] = set(
                subareas.CONTROL_LAYERS
            )
        return outputs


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


def _goal_identity(
    task: str, path: Path, layer: str | None, model: Path
) -> dict[str, str]:
    area = model_coverage(model)
    if task == subareas.SUBAREAS:
        return subareas.read_points(path, layer, area=area).identity()
    return read_extra_goals(
        path, layer, layer_option="--puntenlaag", area=area
    ).identity()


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
    rasters: dict[Path, dict[str, str]] = {}
    plan = []
    for step in steps:
        target, options, required = _target_options(step, folder)
        copies = {"--bestaande-run": captured.model} if captured is not None else {}
        scenario = options.get("--kies-scenario", "")
        area = step[0] == "bovenstrooms"
        points = (area or step[0] == subareas.SUBAREAS) and options[
            "--waterdoelen"
        ] != "alle-stuwen"
        goals = None
        if points:
            source = Path(options["--waterdoelen"])
            if captured is not None:
                copies["--waterdoelen"] = captured.goal_file(source)
            goals = _goal_identity(
                step[0],
                copies.get("--waterdoelen", source),
                options.get("--puntenlaag"),
                captured.model if captured else Path(options["--bestaande-run"]),
            )
            goals["path"] = str(source)
            options["--puntenlaag"] = goals["layer"]
        raster = None
        if "--afvoerraster" in options:
            source = Path(options["--afvoerraster"])
            if captured is not None:
                copies["--afvoerraster"], raster = captured.raster_file(source)
            else:
                if source not in rasters:
                    rasters[source] = raster_identity(source, for_status=for_status)
                raster = rasters[source]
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
            "resultaat": set_ids[options["--setnaam"]] if area else scenario or step[0],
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
        cache_dir = (
            captured.directory
            if captured and raster and step[0] == "afvoerkaart"
            else None
        )
        plan.append(
            AnalysisStep(step, target, options, required, inputs, copies, cache_dir)
        )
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
    console: AnalysisTimer | None = None,
) -> None:
    """Schrijf alleen gewijzigde resultaten en bewaar de selectie onder het runslot."""
    previous_selection = _read_selection(folder)
    selection: dict = {
        "format": _FORMAT,
        "run": owner,
        "model_sha256": expected_model,
        "status": "bezig",
        "revisie": revision,
        "log": ANALYSIS_LOG,
        "resultaten": [],
        "bestanden": {},
        **_previous_outputs(previous_selection, expected_model),
        "invoer": analysis_inputs(folder, steps),
        "overgeslagen": skipped,
    }
    selection["inhoud"] = dict(previous_selection.get("inhoud", {}))
    selection["vingerafdrukken"] = dict(_result_fingerprints(previous_selection))
    logfile = folder / ANALYSIS_LOG
    with _open_log(folder, owner) as log:

        def progress(message: str) -> None:
            if console:
                console.message(message)
            else:
                print(message, flush=True)
            log.write(message + "\n")

        try:
            progress(f"Analyses starten. Details staan in {ANALYSIS_LOG} in de runmap.")
            _calculate_selected(
                folder,
                model,
                steps,
                selection,
                distribution_sha256,
                progress,
                log,
                console,
            )
            selection["status"] = "voltooid"
            selection.pop("vorig_model_sha256", None)
            progress("Kaartselectie bijgewerkt.")
        except OpenPackageError as error:
            progress(f"Analyse gestopt. {error}")
            if previous_selection and not selection["resultaten"]:
                selection = previous_selection
            else:
                selection.update(_failure_status(error))
            raise
        except BaseException as error:
            failure = error
            if isinstance(error, KeyboardInterrupt):
                failure = "De analyse is onderbroken."
            elif not isinstance(error, _AnalysisStepFailure) and _disk_full(error):
                failure = _analysis_failure(
                    _StepLog(log, {}, expected_model, None, target=logfile), error
                )
            selection.update(_failure_status(failure))
            try:
                if failure is not error and not isinstance(error, KeyboardInterrupt):
                    log.write(f"{error}\n")
                progress(f"Analyse gestopt. {failure}")
                progress(f"Start opnieuw na herstel. Log: {logfile}")
            except OSError as log_error:
                if not _disk_full(log_error):
                    raise
                print(f"Analyse gestopt. {failure}", flush=True)
            if isinstance(failure, _AnalysisStepFailure) and failure is not error:
                raise failure from error
            raise
        finally:
            try:
                _write_selection(folder, selection)
            except OSError as status_error:
                if selection["status"] != "mislukt" or not _disk_full(status_error):
                    raise


def analysis_inputs(folder: Path, steps: list[AnalysisStep]) -> dict[str, str]:
    """Koppel de vastgelegde invoer aan de geplande GeoPackages."""
    return {
        path.relative_to(folder).as_posix(): manifest_hash(step.inputs)
        for step in steps
        for path in step.outputs
    }


def _verify_step_inputs(
    item: AnalysisStep, model_sha256: str, distribution_sha256: str | None
) -> None:
    """Controleer vóór publicatie of de originele bronnen nog overeenkomen."""
    options = item.options
    if (
        model_checksum(Path(options["--bestaande-run"]), expected=model_sha256)
        != model_sha256
    ):
        raise ValueError(
            "De inhoud van het afwateringsmodel is gewijzigd. Start opnieuw."
        )
    if (
        distribution_sha256 is not None
        and "--waterverdeling" in options
        and (
            distribution_checksum(
                Path(options["--waterverdeling"]), expected=distribution_sha256
            )
            != distribution_sha256
        )
    ):
        raise ValueError("De gekoppelde waterverdeling is gewijzigd. Start opnieuw.")
    goals = item.inputs["doelen"]
    raster = item.inputs["raster"]
    if (
        raster is not None
        and raster_identity(Path(options["--afvoerraster"])) != raster
        or goals is not None
        and _goal_identity(
            item.command[0],
            Path(goals["path"]),
            goals["layer"],
            Path(options["--bestaande-run"]),
        )
        != goals
    ):
        raise ValueError(
            f"Invoer is gewijzigd tijdens de berekening van {item.target.name}. Start opnieuw."
        )


def _scenario_input_digest(
    step: AnalysisStep,
    distribution: Path | None,
    scenario: str,
    model: Path,
    networks: dict[bool, tuple[DrainageModel, DrainageNetwork, float]],
    load_network: Callable[[bool], tuple[DrainageModel, DrainageNetwork, float]] | None,
) -> str | None:
    kind = step.command[0]
    if kind == subareas.SUBAREAS:
        return None
    if kind != "bovenstrooms" and distribution is None:
        return manifest_hash({})
    points = kind == "bovenstrooms" and step.options["--waterdoelen"] != "alle-stuwen"
    if points not in networks:
        if load_network is not None:
            networks[points] = load_network(points)
        else:
            loaded = CompletedRun(model, vector_only=True, keep_endpoint_nodes=points)
            assert loaded.model is not None
            networks[points] = loaded.model, loaded.network, loaded.tolerance
    opened, network, tolerance = networks[points]
    if kind == "bovenstrooms":
        routing = area_scenario(
            network, opened.vispassages, scenario, distribution, tolerance
        )
        return manifest_hash(area_sets.area_routing_identity(routing))
    assert distribution is not None
    fish = opened.vispassages is not None and not opened.vispassages.empty
    return manifest_hash(_distribution_identity(distribution, scenario, fish=fish))


def _result_plan(
    folder: Path,
    model: Path,
    steps: list[AnalysisStep],
    selection: dict,
    *,
    write_action: str | None,
    preview: bool = False,
    route_cache: dict | None = None,
    load_network: Callable[[bool], tuple[DrainageModel, DrainageNetwork, float]]
    | None = None,
) -> list[tuple[AnalysisStep, dict, dict, bool]]:
    """Gebruik voor de aankondiging en de uitvoering dezelfde hergebruiktoets."""
    expected_model = selection["model_sha256"]
    version = capture_source_version(Path(discharge_cli.__file__)).metadata[
        "broncode_sha256"
    ]
    networks: dict[bool, tuple[DrainageModel, DrainageNetwork, float]] = {}
    route_cache = route_cache if route_cache is not None else {}
    pending = []
    # Eerst alle benodigde schrijfacties toetsen, vóór de eerste vervanging.
    for item in steps:
        step, options = item.command, item.options
        for path in item.outputs:
            _validate_target(path)
        scenario = options.get("--kies-scenario", "")
        distribution = item.copies.get("--waterverdeling")
        if distribution is None and "--waterverdeling" in options:
            distribution = Path(options["--waterverdeling"])
        identity = {
            "format": _FORMAT,
            "run": selection["run"],
            "resultaat": item.inputs["resultaat"],
            "soort": item.inputs["soort"],
            "invoerbinding": item.inputs["invoerbinding"],
            "model_sha256": expected_model,
            "rekenversie": version,
            "doelen": item.inputs["doelen"],
            "raster": item.inputs["raster"],
            "rekenopties": item.inputs["rekenopties"],
        }
        previous = {}
        for path in item.outputs:
            if not path.exists():
                continue
            with _result_access(path):
                binding = _result_binding(path)
            if (
                binding.get("format") != _FORMAT
                or binding.get("run") != selection["run"]
                or binding.get("soort") != step[0]
                or not _same_result(binding, identity)
                or previous
                and previous != binding
            ):
                raise ValueError(
                    f"De naam hoort bij een ander resultaat: {path.name}. Kies een andere naam."
                )
            previous = binding
        name = item.target.relative_to(folder).as_posix()
        if preview and (
            not all(path.exists() for path in item.outputs)
            or identity
            != {
                key: value
                for key, value in previous.items()
                if key != "scenarioregels_sha256"
            }
        ):
            # De uitkomst wordt al vervangen door een ander verschil in de invoer.
            # Alleen de daadwerkelijke uitvoering heeft de nieuwe route-identiteit nodig.
            management = None
        elif (
            previous
            and "scenarioregels_sha256" in previous
            and previous.get("model_sha256") == expected_model
            and previous.get("rekenversie") == version
            and selection.get("invoer", {}).get(name) == manifest_hash(item.inputs)
            and selection.get("bestanden", {}).get(name) == manifest_hash(previous)
        ):
            # De gepubliceerde koppeling bindt de routering aan juist deze invoer.
            # Controleer hieronder nog altijd de actuele bestanden en eventuele schrijfacties.
            management = previous["scenarioregels_sha256"]
        else:
            route_key = (
                version,
                expected_model,
                item.inputs["invoerbinding"],
                step[0],
                options.get("--waterdoelen") not in (None, "alle-stuwen"),
                scenario,
                item.inputs["waterverdeling"],
            )
            if route_key in route_cache:
                management = route_cache[route_key]
            else:
                management = _scenario_input_digest(
                    item, distribution, scenario, model, networks, load_network
                )
                route_cache[route_key] = management
                if len(route_cache) > 64:
                    route_cache.pop(next(iter(route_cache)), None)
        identity["scenarioregels_sha256"] = management
        reuse = previous == identity and all(path.exists() for path in item.outputs)
        for path in item.outputs:
            name = path.relative_to(folder).as_posix()
            recorded = selection.get("inhoud", {}).get(name)
            if reuse and recorded:
                digest, _ = _result_content(
                    path, recorded, _result_fingerprints(selection).get(name)
                )
                reuse = digest == recorded
        if write_action and not reuse:
            for path in item.outputs:
                with _result_access(path):
                    check_writable_package(path, write_action)
        pending.append((item, identity, previous, reuse))

    return pending


def replacements(
    folder: Path,
    model: Path,
    steps: list[AnalysisStep],
    selection: dict,
    *,
    write_action: str | None,
    route_cache: dict | None = None,
    load_network: Callable[[bool], tuple[DrainageModel, DrainageNetwork, float]]
    | None = None,
    check_space: bool = False,
) -> dict:
    plan = _result_plan(
        folder,
        model,
        steps,
        selection,
        write_action=write_action,
        preview=True,
        route_cache=route_cache,
        load_network=load_network,
    )
    outputs = {
        path.relative_to(folder).as_posix(): {
            "analyse": item.command[0],
            "scenario": item.options.get("--kies-scenario", ""),
        }
        for item, _, _, reuse in plan
        if not reuse
        for path in item.outputs
        if path.is_file()
    }
    result = {"bijwerken": list(outputs), "vervangingen": outputs}
    if check_space and (
        warning := disk_space_warning(
            folder,
            (
                (item.command[0], item.outputs)
                for item, _, _, reuse in plan
                if not reuse
            ),
        )
    ):
        result["schijfruimte_waarschuwing"] = warning
    return result


def _calculate_selected(
    folder: Path,
    model: Path,
    steps: list[AnalysisStep],
    selection: dict,
    distribution_sha256: str | None,
    progress: Callable[[str], None],
    log: TextIO,
    console: AnalysisTimer | None = None,
) -> None:
    expected_model = selection["model_sha256"]
    if not steps:
        return
    pending = _result_plan(folder, model, steps, selection, write_action="Starten")
    # Het CLI-archief verwijst naar de daadwerkelijke tijdelijke rekenkopie.
    archive_digest = None
    _write_selection(folder, selection)
    position = 0
    while position < len(pending):
        count = 0
        for item, _, _, reuse in pending[position : position + 4]:
            if item.command[0] != "bovenstrooms" or reuse:
                break
            count += 1
        size, threads = area_workers(count) if count > 1 else (1, 0)
        batch = _AreaBatch(threads) if size > 1 else None
        jobs = []
        group = pending[position : position + size]
        with ExitStack() as stack:
            for index, (item, _, _, reuse) in enumerate(group, start=position + 1):
                target = item.target
                label = _analysis_label(item)
                action = "Hergebruiken" if reuse else "Berekenen"
                progress(f"Stap {index}/{len(steps)} · {label} · {action}")
                if console:
                    console.phase(f"{label} · {action}")
                if reuse:
                    continue
                target.parent.mkdir(exist_ok=True)
                temp = stack.enter_context(TemporaryDirectory(dir=target.parent))
                if item.command[0] == "afvoerkaart" and archive_digest is None:
                    archive_digest = checksum(model)
                jobs.append(
                    _prepare_job(
                        item,
                        Path(temp),
                        model,
                        archive_digest,
                        expected_model,
                        log,
                        batch,
                        console,
                        label,
                    )
                )

            if batch:
                progress(f"{size} afwateringsgebiedenkaarten tegelijk berekenen.")
                if console:
                    console.phase("Afwateringsgebieden per scenario berekenen")
                _run_area_batch(jobs, batch)
            elif jobs:
                _run_job(jobs[0])

            # Publiceer alleen complete sets, in de oorspronkelijke volgorde.
            for offset, (item, identity, previous, reuse) in enumerate(group):
                started = perf_counter()
                if console:
                    console.phase(
                        f"{_analysis_label(item)} · Resultaat controleren en opslaan"
                    )
                staged = item.target if reuse else jobs[offset].staged
                for path, required in item.outputs.items():
                    if reuse:
                        with _result_access(path):
                            _validate_result(path, required)
                    else:
                        _validate_result(staged.with_name(path.name), required)
                checked = perf_counter()
                _verify_step_inputs(item, expected_model, distribution_sha256)
                verified = perf_counter()
                if not reuse:
                    _publish_result(staged, item, identity, previous)
                for path in item.outputs:
                    name = path.relative_to(folder).as_posix()
                    selection["resultaten"].append(name)
                    selection["bestanden"][name] = manifest_hash(identity)
                    digest, fingerprint = _result_content(
                        path,
                        selection["inhoud"].get(name),
                        selection["vingerafdrukken"].get(name),
                    )
                    selection["inhoud"][name] = digest
                    if fingerprint is None:
                        selection["vingerafdrukken"].pop(name, None)
                    else:
                        selection["vingerafdrukken"][name] = fingerprint
                _write_selection(folder, selection)
                log.write(
                    f"[{item.target.name}] Uitvoercontrole {checked - started:.2f} s, "
                    f"broncontrole {verified - checked:.2f} s, "
                    f"publicatie en inhoud {perf_counter() - verified:.2f} s.\n"
                )
        position += size


@dataclass(frozen=True)
class _Job:
    command: list[str]
    staged: Path
    log: _StepLog


def _analysis_label(item: AnalysisStep) -> str:
    name = {
        "bovenstrooms": "Afwateringsgebieden",
        "afvoerkaart": "Stationaire afvoer",
        subareas.SUBAREAS: "Afwateringsdeelgebieden",
    }[item.command[0]]
    code = item.options.get("--kies-scenario") or item.options.get("--scenario")
    scenario = {
        "alles_open": "Alles open",
        "inlaten_dicht": "Inlaten dicht",
        "winter": "Winter",
        "zomer": "Zomer",
        "zomer_droog": "Droge zomer",
    }.get(code, code)
    return f"{name} · {scenario}" if scenario else name


def _prepare_job(
    item: AnalysisStep,
    temp: Path,
    model: Path,
    archive_digest: str | None,
    expected_model: str,
    log: TextIO,
    batch: _AreaBatch | None,
    console: AnalysisTimer | None,
    label: str,
) -> _Job:
    staged = temp / item.target.name
    command = item.command.copy()
    for option, path in item.copies.items():
        command[command.index(option) + 1] = str(path)
    command[command.index("--uitvoer") + 1] = str(staged)
    origins = {str(path): item.options[option] for option, path in item.copies.items()}
    origins[str(model)] = str(model_file(Path(item.options["--bestaande-run"])))
    cache = (
        supply_cache_path(item.cache_dir, archive_digest, item.inputs["raster"])
        if item.cache_dir and archive_digest
        else None
    )
    previous = {
        path: stamp
        for path in item.outputs
        if (stamp := result_stamp(path)) is not None
    }
    return _Job(
        command,
        staged,
        _StepLog(
            log,
            origins,
            archive_digest or expected_model,
            item.options.get("--waterverdeling"),
            cache,
            batch,
            f"[{staged.name}] ",
            console,
            label,
            target=item.target,
            needed=(6 * _output_size(item.command[0], item.outputs) + 4) // 5,
            previous=previous if len(previous) == len(item.outputs) else {},
        ),
    )


def _run_job(job: _Job) -> None:
    started = perf_counter()
    try:
        _run_step(job.command, job.log)
    except OSError as error:
        if _disk_full(error):
            raise _analysis_failure(job.log, error) from error
        raise
    message = f"{job.log.prefix}Rekentijd inclusief opstarten {perf_counter() - started:.2f} s.\n"
    if job.log.batch:
        with job.log.batch.lock:
            job.log.output.write(message)
    else:
        job.log.output.write(message)


def _run_area_batch(jobs: list[_Job], batch: _AreaBatch) -> None:
    """Stop de andere sets ook bij Ctrl+C, vóór het opruimen van de tijdelijke mappen."""
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {}
        try:
            for job in jobs:
                futures[pool.submit(_run_job, job)] = job.staged.name
            for future in as_completed(futures):
                try:
                    future.result()
                except _AnalysisStepFailure as error:
                    if error.disk_needed is not None:
                        raise
                    raise _AnalysisStepFailure(f"{futures[future]}: {error}") from error
                except Exception as error:
                    raise ValueError(f"{futures[future]}: {error}") from error
        except BaseException:
            batch.cancel()
            raise
