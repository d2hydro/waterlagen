"""Plan en verwijder opgeslagen runs binnen de actieve datastore."""

import json
import shutil
import stat
import tomllib
from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import mkdtemp

from afwateringseenheden.runmaker_package import (
    OpenPackageError,
    _in_use_on_windows,
    check_writable_package,
)
from waterlagen._run_lock import production_lock, run_is_locked
from waterlagen.logger import get_logger

from . import drainage_input, drainage_runfile
from .drainage_results import model_file, uses_standalone_model

MARKER = "VERWIJDERDE-RUN.txt"
PENDING = ".runmaker-verwijdering"
_GUARDS = {".run.guard", ".run.lock", PENDING}
logger = get_logger(__name__)


def saved_forms(roots: tuple[Path, Path]) -> dict[Path, dict]:
    """Gebruik dezelfde twee locaties als Wissel van run."""
    product, managed = roots
    return dict(
        [
            *drainage_runfile.iter_runs(product, "*/*/run.toml"),
            *drainage_runfile.iter_runs(managed),
        ]
    )


def _additional_dependencies(roots: tuple[Path, Path], known: set[Path]):
    """Lees herkenbare verwijzingen ook uit een TOML van een nieuwere Runmaker."""
    product, managed = roots
    for path in [*product.glob("*/*/run.toml"), *managed.glob("*/run.toml")]:
        if path in known or not _allowed(path.parent, roots) or path.resolve() != path:
            continue
        try:
            form = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        run, metadata = form.get("run"), form.get("metadata", {})
        if not isinstance(run, dict) or not isinstance(metadata, dict):
            continue
        model, basis_result = run.get("basis"), metadata.get("basis_result")
        if not isinstance(model, str) and not isinstance(basis_result, str):
            continue
        yield {
            "run": {
                "name": path.parent.name,
                "basis": str(path.parent / model)
                if isinstance(model, str) and model
                else None,
            },
            "metadata": {
                "basis_result": str(path.parent / basis_result)
                if isinstance(basis_result, str) and basis_result
                else None
            },
        }


def _sources(form: dict) -> list[Path]:
    return [
        Path(value)
        for value in (
            form["run"].get("basis"),
            form.get("metadata", {}).get("basis_result"),
        )
        if value
    ]


def _allowed(directory: Path, roots: tuple[Path, Path]) -> bool:
    product, managed = roots
    return directory.resolve() == directory and (
        directory.parent.parent == product or directory.parent == managed
    )


def _same_tree(path: Path) -> bool:
    info = path.lstat()
    return not (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _entries(path: Path) -> Iterator[Path]:
    """Loop door gewone bestanden en mappen binnen één run."""
    if not _same_tree(path):
        raise ValueError(f"{path.name} verwijst naar een andere locatie.")
    if path.is_dir():
        for child in path.iterdir():
            yield from _entries(child)
    elif path.is_file():
        yield path
    else:
        raise ValueError(f"{path.name} is geen gewoon bestand.")


@dataclass
class Removal:
    directory: Path
    name: str
    revision: str
    retained: set[str]
    users: list[str]
    unused_source: Path | None

    def moves(self) -> dict[Path, list[str]]:
        folders = [self.directory]
        if self.unused_source is not None:
            folders.append(self.unused_source)
        return {
            folder: sorted(
                p.name
                for p in folder.iterdir()
                if p.name not in _GUARDS
                and (folder != self.directory or p.name not in self.retained)
            )
            for folder in folders
        }


def removal_plan(path: Path, roots: tuple[Path, Path]) -> Removal:
    """Bepaal welke bronbestanden op hun huidige pad moeten blijven."""
    forms = saved_forms(roots)
    if (path.parent / PENDING).is_file():
        raise ValueError("De vorige verwijdering van deze run is nog niet hersteld.")
    if path not in forms or not _allowed(path.parent, roots):
        raise ValueError("Kies een opgeslagen run uit de actieve datastore.")
    directory = path.parent
    form = forms.pop(path)
    name = form["run"].get("label") or form["run"]["name"]
    retained: set[str] = set()
    users = []
    others = [*forms.values(), *_additional_dependencies(roots, set(forms) | {path})]
    for other in others:
        sources = [
            source.resolve()
            for source in _sources(other)
            if source.resolve().is_relative_to(directory)
        ]
        if not sources:
            continue
        users.append(other["run"].get("label") or other["run"]["name"])
        # Ook het QGIS-project van een afhankelijke run gebruikt de signaalkaart.
        retained.add("signaalkaart.gpkg")
        if not other["run"].get("basis"):
            # Een oud concept vindt zijn basis via de voltooiingsstatus.
            retained.add("run.json")
        for source in sources:
            model = model_file(source).resolve()
            if model.is_relative_to(directory):
                member = model.relative_to(directory).parts[0]
                retained.add(member)
            if not uses_standalone_model(source, other["run"].get("basis_sha256")):
                retained.update(
                    {
                        "run.json",
                        "watersysteem.gpkg",
                        "berekening",
                        "inlaten-en-doorlaten.gpkg",
                        # RunGrid hergebruikt de registraties van buurtegels.
                        "controle.gpkg",
                        "brandlagen.gpkg",
                        # Oudere uitvoeropdrachten schrijven in de gedeelde basisrun.
                        "bovenstrooms",
                        "afwateringsgebieden",
                        "stationaire_afvoer",
                        "afvoerkaart",
                    }
                )
    # Een GeoPackage kan vastgelegde wijzigingen in een SQLite-hulpbestand hebben.
    retained.update(
        name + suffix
        for name in retained.copy()
        if name.endswith(".gpkg")
        for suffix in ("-wal", "-shm", "-journal")
    )
    unused_source = None
    basis = form["run"].get("basis")
    if basis:
        source_dir = model_file(Path(basis).resolve()).parent
        if (
            source_dir != directory
            and _allowed(source_dir, roots)
            and not (source_dir / "run.toml").exists()
            and not (source_dir / PENDING).exists()
            and (source_dir / MARKER).is_file()
            and not any(
                ref.resolve().is_relative_to(source_dir)
                for other in others
                for ref in _sources(other)
            )
        ):
            unused_source = source_dir
    revision = drainage_input.checksum(path)
    return Removal(directory, name, revision, retained, users, unused_source)


def _size(path: Path) -> int:
    return sum(file.stat().st_size for file in _entries(path))


def preview(plan: Removal, *, with_size: bool) -> dict:
    response: dict = {
        "name": plan.name,
        "users": sorted(plan.users),
        "revision": plan.revision,
    }
    if with_size:
        response["bytes_removed"] = sum(
            _size(folder / name)
            for folder, names in plan.moves().items()
            for name in names
        )
        response["bytes_retained"] = sum(
            _size(plan.directory / name)
            for name in plan.retained
            if (plan.directory / name).exists()
        )
    return response


def _check_file_available(file: Path) -> None:
    try:
        if _in_use_on_windows(file):
            raise OpenPackageError(file.name)
        if file.suffix.casefold() == ".gpkg":
            check_writable_package(file, "Verwijderen")
    except OpenPackageError as error:
        raise OpenPackageError(
            f"{file.name} is open in QGIS. Sluit het project in QGIS en kies opnieuw Verwijderen."
        ) from error


def _preflight(moves: dict[Path, list[str]]) -> None:
    for folder, names in moves.items():
        if run_is_locked(folder):
            raise ValueError(
                "Deze run rekent nog. Verwijder de run als de berekening klaar is."
            )
        for name in names:
            item = folder / name
            if item.name.endswith(("-wal", "-shm", "-journal")) and not item.exists():
                continue
            for file in _entries(item):
                _check_file_available(file)


def _read_moves(stage: Path, roots: tuple[Path, Path]) -> dict[Path, list[str]]:
    if not _same_tree(stage):
        raise ValueError("De tijdelijke verwijdermap verwijst naar een andere locatie.")
    entries = json.loads((stage / "herstel.json").read_text(encoding="utf-8"))
    moves = {Path(folder): names for folder, names in entries}
    for folder, names in moves.items():
        if not _allowed(folder, roots) or not all(
            name and name not in {".", ".."} and Path(name).name == name
            for name in names
        ):
            raise ValueError("De tijdelijke verwijdermap bevat ongeldige paden.")
    return moves


def _restore(stage: Path, moves: dict[Path, list[str]]) -> None:
    """Zet alleen onderdelen terug die daadwerkelijk zijn verplaatst."""
    for index, (folder, names) in enumerate(moves.items()):
        for name in reversed(names):
            source = stage / str(index) / name
            if source.exists():
                target = folder / name
                if target.exists():
                    raise ValueError(f"Herstellen kan niet omdat {name} al bestaat.")
                source.rename(target)


def _clear_pending(stage: Path, moves: dict[Path, list[str]]) -> None:
    for folder in moves:
        pending = folder / PENDING
        if pending.is_file() and pending.read_text(encoding="utf-8") == stage.name:
            pending.unlink()


def _finish(stage: Path, moves: dict[Path, list[str]]) -> None:
    # Bewaar het herstelbestand tot de laatste gegevens uit de tijdelijke map weg zijn.
    _clear_pending(stage, moves)
    for index in range(len(moves)):
        data = stage / str(index)
        if data.exists():
            shutil.rmtree(data)
    for folder in moves:
        if not folder.is_dir() or any(
            p.name not in {".run.guard", ".run.lock"} for p in folder.iterdir()
        ):
            continue
        if run_is_locked(folder):
            continue
        # Een schrijffout bij het sluiten kan een eigen oud runslot achterlaten.
        if (folder / ".run.lock").is_file():
            with production_lock(folder):
                pass
        try:
            (folder / ".run.guard").unlink(missing_ok=True)
            folder.rmdir()
        except OSError:
            # Een andere berekening kan inmiddels dezelfde naam hebben gekozen.
            continue
    shutil.rmtree(stage)


def recover(staging: Path, roots: tuple[Path, Path]) -> list[str]:
    """Herstel elke verwijdering afzonderlijk en geef herstelconflicten door."""
    conflicts = []
    for stage in staging.glob("run-*"):
        name = None
        try:
            if not (stage / "herstel.json").is_file():
                if _same_tree(stage) and all(
                    p.name == "herstel.tmp" for p in stage.iterdir()
                ):
                    shutil.rmtree(stage)
                continue
            moves = _read_moves(stage, roots)
            name = next(iter(moves)).name
            if (stage / "verwijderd").is_file():
                _finish(stage, moves)
                continue
            with ExitStack() as locks:
                for folder in sorted(moves):
                    locks.enter_context(production_lock(folder))
                _restore(stage, moves)
                if (stage / "bewaar").is_file():
                    (next(iter(moves)) / MARKER).unlink(missing_ok=True)
                _clear_pending(stage, moves)
                shutil.rmtree(stage)
        except (OSError, ValueError) as error:
            logger.warning("Run nog niet opgeruimd of hersteld in %s: %s", stage, error)
            if not (stage / "verwijderd").is_file():
                conflicts.append(name or "Onbekende run")
    return sorted(set(conflicts))


def remove(plan: Removal, staging: Path) -> dict:
    """Verplaats eerst alle onderdelen en maak verwijderen pas daarna definitief."""
    initial = plan.moves()
    _preflight(initial)
    committed = False
    try:
        with ExitStack() as locks:
            for folder in sorted(initial):
                locks.enter_context(production_lock(folder))
            path = plan.directory / "run.toml"
            if not path.is_file() or drainage_input.checksum(path) != plan.revision:
                raise ValueError("De run is gewijzigd. Open Verwijderen opnieuw.")
            moves = plan.moves()
            response = preview(plan, with_size=True)
            stage = Path(mkdtemp(prefix="run-", dir=staging))
            temporary = stage / "herstel.tmp"
            temporary.write_text(
                json.dumps([(str(folder), names) for folder, names in moves.items()]),
                encoding="utf-8",
            )
            temporary.rename(stage / "herstel.json")
            try:
                for folder in moves:
                    with (folder / PENDING).open("x", encoding="utf-8") as marker:
                        marker.write(stage.name)
                for index, (folder, names) in enumerate(moves.items()):
                    (stage / str(index)).mkdir()
                    for name in names:
                        try:
                            (folder / name).rename(stage / str(index) / name)
                        except PermissionError as error:
                            raise OpenPackageError(
                                f"{name} is open in QGIS. Sluit het project in QGIS en kies opnieuw Verwijderen."
                            ) from error
                # Een bestand kan tussen de eerste controle en de verplaatsing zijn geopend.
                for index in range(len(moves)):
                    for file in _entries(stage / str(index)):
                        _check_file_available(file)
                if plan.retained:
                    (stage / "bewaar").touch()
                    (plan.directory / MARKER).write_text(
                        f"Run {plan.name} is verwijderd op {datetime.now().astimezone():%d-%m-%Y}.\n"
                        "De gedeelde bestanden blijven bewaard omdat andere runs ze gebruiken.\n",
                        encoding="utf-8",
                    )
                (stage / "verwijderd").touch()
                committed = True
            except BaseException:
                _restore(stage, moves)
                if (stage / "bewaar").is_file():
                    (plan.directory / MARKER).unlink(missing_ok=True)
                _clear_pending(stage, moves)
                shutil.rmtree(stage)
                raise
    except OSError as error:
        if not committed:
            raise
        logger.warning(
            "Het slot van de verwijderde run wordt later opgeruimd: %s", error
        )
        response["cleanup_pending"] = True
        return response
    try:
        _finish(stage, moves)
    except OSError as error:
        logger.warning("Verwijderde run wordt later opgeruimd in %s: %s", stage, error)
        response["cleanup_pending"] = True
    return response
