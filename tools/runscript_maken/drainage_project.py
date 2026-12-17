"""Lever de kaart van de run zonder oudere resultaten als actueel te tonen."""

import re
import sqlite3
import zlib
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import TextIO
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from afwateringseenheden.area_sets import AREA_DIRECTORY
from afwateringseenheden.discharge_cli import STATIONARY_DISCHARGE_DIR
from afwateringseenheden.discharge_delivery import package_project
from afwateringseenheden.qgis_project import create_run_project
from afwateringseenheden.subareas import CONTROL_FILE, SUBAREA_FILE, SUBAREAS

from .drainage_model_identity import copy_verified_model
from .drainage_results import check_local_path, model_checksum, read_selection


def _project_owner(project: Path) -> str | None:
    name = project.with_suffix(".qgz").name
    with ZipFile(project) as archive:
        if project.suffix == ".zip":
            # De overdracht draagt hetzelfde eigendomskenmerk als de QGZ.
            with ZipFile(BytesIO(archive.read(name))) as qgz:
                return _read_owner(qgz, name)
        return _read_owner(archive, name)


def _read_owner(archive: ZipFile, name: str) -> str | None:
    (definition,) = [name for name in archive.namelist() if name.endswith(".qgs")]
    root = ElementTree.fromstring(archive.read(definition))
    if root.findtext("./properties/waterlagen/runProject") == name:
        return root.findtext("./properties/waterlagen/runOwner")
    return None


def discard_run_project(
    folder: Path, form: dict, *, analyses: bool = True, transfer: bool = False
) -> None:
    """Ruim de eigen kaart op. Vervang een overdrachts-ZIP alleen op verzoek."""
    owner = form["metadata"]["run_owner"]
    kinds = (True, None) if analyses else (False, True, None)
    paths = [
        folder / f"{_project_name(folder, form, analyses=kind)[1]}.qgz"
        for kind in kinds
    ]
    if transfer:
        paths.append(
            folder / f"{_project_name(folder, form, analyses=analyses)[1]}.zip"
        )
    for path in paths:
        if not path.is_file() or path.is_symlink():
            continue
        try:
            check_local_path(path)
            owned = path.stat().st_nlink == 1 and _project_owner(path) == owner
        except (
            BadZipFile,
            ElementTree.ParseError,
            KeyError,
            OSError,
            ValueError,
            zlib.error,
        ):
            continue
        if owned:
            path.unlink()


def discard_changed_run_project(folder: Path, previous: dict, current: dict) -> None:
    """Maak de vorige kaart ongeldig voordat gewijzigde invoer wordt opgeslagen."""
    name = _project_name(folder, previous, analyses=True)
    _, stem = name
    if not (folder / f"{stem}.qgz").exists() and not (folder / f"{stem}.zip").exists():
        return
    before, after = previous["run"], current["run"]
    if (
        name != _project_name(folder, current, analyses=True)
        or previous["production"] != current["production"]
        or any(
            before.get(key) != after.get(key)
            for key in (
                "basis",
                "brand",
                "analyses",
                "scenarios",
                "points",
                "groups",
                "discharge",
            )
        )
        or read_selection(folder).get("status") == "gewijzigd"
    ):
        discard_run_project(folder, previous)


def _project_name(
    folder: Path, form: dict, *, analyses: bool | None
) -> tuple[str, str]:
    run = form["run"]
    title = str(run.get("label") or "").strip()
    if not title:
        if run.get("name") and not run["name"].startswith("run-"):
            title = run["name"]
        else:
            area = (run.get("area") or {}).get("label") or folder.parent.name
            metadata = form["metadata"]
            created = metadata.get("created_at") or metadata.get("saved_at")
            date = (
                datetime.fromisoformat(created).strftime("%Y-%m-%d %H-%M-%S")
                if created
                else ""
            )
            title = f"{area} {date}".strip()
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", title).strip(" .")
    # Houd ruimte voor de extensie en QGIS-hulpbestanden op Windows.
    kind = "Scenarioresultaten" if analyses else "Afwateringseenheden"
    suffix = f" - {kind}" if analyses is not None else ""
    max_length = min(100, max(len(suffix) + 12, 244 - len(str(folder))))
    stem = stem[: max_length - len(suffix)].rstrip(" .")
    if re.fullmatch(
        r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]",
        stem.partition(".")[0].rstrip().upper(),
    ):
        stem = f"Run {stem}"
    fallback = "Afwateringseenheden" if analyses is None else "Run"
    return title + suffix, (stem or fallback) + suffix


def publish_run_project(
    folder: Path,
    form: dict,
    model: Path,
    expected_model: str,
    distribution: Path | None,
    log: TextIO,
    *,
    transfer: bool,
    analyses: bool,
) -> None:
    """Schrijf de gezamenlijke kaart onder het runslot en log kaartfouten."""
    project = None
    try:
        title, stem = _project_name(folder, form, analyses=analyses)
        owner = form["metadata"]["run_owner"]
        paths = (
            [folder / name for name in read_selection(folder).get("resultaten", ())]
            if analyses
            else []
        )
        if model_checksum(model, expected=expected_model) != expected_model:
            raise ValueError(f"Het afwateringsmodel is gewijzigd: {model}")
        candidate = folder / f"{stem}.qgz"
        check_local_path(candidate)
        log.write(f"QGIS-project maken: {candidate.name}\n")
        project = create_run_project(
            candidate,
            model,
            owner=owner,
            title=title,
            areas=[path for path in paths if path.parent.name == AREA_DIRECTORY],
            subareas=(
                folder / SUBAREAS / SUBAREA_FILE
                if all(
                    folder / SUBAREAS / name in paths
                    for name in (SUBAREA_FILE, CONTROL_FILE)
                )
                else None
            ),
            discharge=[
                path for path in paths if path.parent.name == STATIONARY_DISCHARGE_DIR
            ],
            distribution=distribution,
        )
        if model_checksum(model, expected=expected_model) != expected_model:
            project.unlink()
            raise ValueError(f"Het afwateringsmodel is gewijzigd: {model}")
        log.write(f"QGIS-project opgeslagen: {project.name}\n")
        if transfer:
            destination = project.with_suffix(".zip")
            check_local_path(destination)
            package_project(
                project,
                destination,
                source_checksums={model: expected_model},
                copy_bound_source=copy_verified_model,
            )
            log.write(f"Overdrachts-ZIP opgeslagen: {destination.name}\n")
    except (
        OSError,
        ValueError,
        RuntimeError,
        BadZipFile,
        zlib.error,
        sqlite3.Error,
        ElementTree.ParseError,
    ) as error:
        kind = (
            "Overdrachts-ZIP"
            if project is not None and project.is_file()
            else "QGIS-project"
        )
        message = f"{kind} maken mislukt: {error}"
        print(message, flush=True)
        log.write(message + "\n")
