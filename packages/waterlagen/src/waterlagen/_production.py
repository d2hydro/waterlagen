"""Shared output folders and explicit reuse for production entry points."""

import argparse
import hashlib
import json
import re
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from waterlagen._filesystem import replace_file
from waterlagen._run_lock import production_lock, run_is_locked
from waterlagen._run_logging import run_log
from waterlagen.logger import get_logger

logger = get_logger(__name__)


def default_run_id() -> str:
    """Return a UTC production timestamp, suitable as a directory name."""
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def validate_run_options(run_id: str | None, *, resume: bool, overwrite: bool) -> None:
    """Reject implicit reuse and ambiguous or unsafe folder names."""
    if resume and overwrite:
        raise ValueError("Gebruik --resume óf --overwrite, niet beide")
    if (resume or overwrite) and run_id is None:
        raise ValueError("--resume en --overwrite vereisen een expliciete --run-id")
    if run_id is not None:
        reserved = {"CON", "PRN", "AUX", "NUL"}
        reserved.update(
            f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)
        )
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", run_id)
            or run_id.upper() in reserved
        ):
            raise ValueError(
                "Run-ID: gebruik 1–100 letters, cijfers, underscores of koppeltekens; geen pad of gereserveerde naam"
            )


def add_run_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the same production-folder controls to each script's CLI."""
    parser.add_argument(
        "--run-id", help="Runnaam; standaard een nieuwe UTC-tijdstempel"
    )
    reuse = parser.add_mutually_exclusive_group()
    reuse.add_argument(
        "--resume",
        action="store_true",
        help="Hervat een bestaande, compatibele --run-id",
    )
    reuse.add_argument(
        "--overwrite",
        action="store_true",
        help="Bereken uitvoer van een bestaande, compatibele --run-id opnieuw",
    )


def _file_identity(path: Path, ancestors: tuple[Path, ...] = ()) -> dict[str, object]:
    """Record local input identity without hashing large geospatial datasets."""
    path = path.resolve()
    identity: dict[str, object] = {"path": str(path)}
    if not path.is_file():
        identity["exists"] = False
        return identity
    if path.suffix.lower() == ".vrt":
        if path in ancestors:
            raise ValueError(f"Cyclische VRT-bronverwijzing: {path}")
        content = path.read_bytes()
        identity["sha256"] = hashlib.sha256(content).hexdigest()
        references = []
        for element in ElementTree.fromstring(content).iter("SourceFilename"):
            reference = Path(element.text or "")
            if element.get("relativeToVRT") == "1":
                reference = path.parent / reference
            references.append(_file_identity(reference, (*ancestors, path)))
        identity["sources"] = references
    else:
        stat = path.stat()
        identity.update(size=stat.st_size, mtime_ns=stat.st_mtime_ns)
    return identity


def _local_source(path: Path) -> dict[str, object]:
    return {"kind": "local", "origin": "unknown", "path": str(path.resolve())}


@dataclass
class ProductionRun:
    """One run's directory and provenance; inputs are checked before output reuse."""

    path: Path
    metadata: dict[str, Any]

    def _save(self) -> None:
        self.metadata["updated"] = datetime.now(UTC).isoformat()
        temporary = self.path / "run.tmp.json"
        temporary.write_text(
            json.dumps(self.metadata, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        replace_file(temporary, self.path / "run.json")

    def record_inputs(
        self,
        sources: Mapping[str, Path | None],
        *,
        local_sources: Collection[str] = (),
    ) -> None:
        """Validate paths, sizes and modification times before producing outputs.

        VRTs use content hashes and include their referenced local files.
        Missing optional inputs are recorded explicitly. A changed input requires
        a new run ID, including when outputs would otherwise be overwritten.
        Explicit local overrides carry an unknown origin separately from their
        filesystem identity.
        """
        inputs = {
            name: _file_identity(path) if path is not None else None
            for name, path in sorted(sources.items())
        }
        previous = self.metadata.get("inputs")
        if previous is not None and previous != inputs:
            raise ValueError(
                f"Runfolder '{self.path}' heeft andere bronbestanden. Kies een nieuwe --run-id; bestaande uitvoer is niet hergebruikt."
            )
        self.metadata["inputs"] = inputs
        for name in sorted(local_sources):
            path = sources[name]
            if path is not None:
                self._set_source(name, _local_source(path))
        self._save()

    def _set_source(self, name: str, provenance: dict[str, object]) -> None:
        recorded = self.metadata.setdefault("source_provenance", {})
        if name in recorded and recorded[name] != provenance:
            raise ValueError(
                f"Runfolder '{self.path}' heeft andere bronherkomst voor {name}. "
                "Kies een nieuwe --run-id."
            )
        recorded[name] = provenance

    def record_source(self, name: str, provenance: dict[str, object]) -> None:
        """Pin source provenance separately from the format of derived inputs."""
        self._set_source(name, provenance)
        self._save()

    def record_local_source(self, name: str, path: Path) -> None:
        """Record a local override whose source is unspecified."""
        self.record_source(name, _local_source(path))


def validate_run_target(
    processed_data_dir: Path,
    dataset: str,
    scope: str,
    run_id: str | None,
    *,
    resume: bool,
    overwrite: bool,
    prepared: Callable[[Path], bool] | None = None,
) -> None:
    """Reject an invalid destination before any source downloads or refreshes."""
    validate_run_options(run_id, resume=resume, overwrite=overwrite)
    if run_id is None:
        return
    path = processed_data_dir / dataset / scope / run_id
    if (
        not resume
        and not overwrite
        and path.exists()
        and not (prepared and prepared(path))
    ):
        raise ValueError(
            f"Runfolder '{path}' bestaat al. Gebruik --resume om verder te gaan, "
            "of kies een nieuwe --run-id."
        )
    if (resume or overwrite) and not (path / "run.json").is_file():
        raise ValueError(
            f"Runfolder '{path}' heeft geen run.json. Kies een nieuwe --run-id."
        )
    if run_is_locked(path):
        raise ValueError(
            f"Runfolder '{path}' is vergrendeld; er is mogelijk nog een productie actief."
        )


@contextmanager
def production_run(
    processed_data_dir: Path,
    dataset: str,
    scope: str,
    *,
    run_id: str | None = None,
    resume: bool = False,
    overwrite: bool = False,
    parameters: dict[str, object],
    producer: str = "waterlagen",
    prepared: Callable[[Path], bool] | None = None,
    validate_owned_input: Callable[[Path], None] | None = None,
) -> Iterator[ProductionRun]:
    """Create or explicitly reuse ``dataset/scope/run_id`` under processed data.

    Reuse requires matching parameters, software version and recorded inputs.
    Overwrite permits rebuilding outputs, not changing a run's identity. Existing
    directories require an explicit preparation check. No outputs are deleted.
    """
    validate_run_options(run_id, resume=resume, overwrite=overwrite)
    run_id = run_id or default_run_id()
    target = processed_data_dir / dataset / scope / run_id
    path = target.resolve()
    if validate_owned_input is not None and (
        target.absolute() != path
        or any(
            (path / name).resolve() != path / name
            for name in (".run.guard", ".run.lock", "run.json")
        )
    ):
        raise ValueError(f"Runfolder '{target}' verwijst naar een andere locatie.")
    source_package = "waterlagen"
    source_version = version(source_package)
    producer_version = (
        source_version if producer == source_package else version(producer)
    )
    packages = {
        "producer": {"name": producer, "version": producer_version},
        "source_data": {"name": source_package, "version": source_version},
    }
    identity = {
        "dataset": dataset,
        "scope": scope,
        "run_id": run_id,
        "software_version": producer_version,
        "parameters": parameters,
    }
    adopting = False
    if resume or overwrite:
        if not (path / "run.json").is_file():
            raise ValueError(
                f"Runfolder '{path}' heeft geen run.json. Kies een nieuwe --run-id; oude uitvoermappen worden niet automatisch gemigreerd."
            )
    else:
        try:
            path.mkdir(parents=True, exist_ok=False)
        except FileExistsError as error:
            if not (prepared and prepared(path)):
                raise ValueError(
                    f"Runfolder '{path}' bestaat al. Kies een andere --run-id, of gebruik --resume of --overwrite met dezelfde instellingen."
                ) from error
            adopting = True
    with production_lock(path):
        if validate_owned_input is not None:
            validate_owned_input(path)
        if adopting and not (prepared and prepared(path)):
            raise ValueError(f"Runfolder '{path}' is intussen in gebruik genomen.")
        if resume or overwrite:
            metadata = json.loads((path / "run.json").read_text(encoding="utf-8"))
            if (
                any(metadata.get(key) != value for key, value in identity.items())
                or metadata.get("packages", packages) != packages
            ):
                raise ValueError(
                    f"Runfolder '{path}' heeft andere instellingen, software of mapping-CSV. Kies een nieuwe --run-id."
                )
        else:
            metadata = {
                **identity,
                "packages": packages,
                "created": datetime.now(UTC).isoformat(),
            }
        run = ProductionRun(path, metadata)
        run.metadata.update(
            status="running",
            mode="overwrite" if overwrite else "resume" if resume else "new",
        )
        run.metadata.pop("error", None)
        run._save()
        logger.info("Productie-uitvoermap: %s", path)
        if overwrite:
            logger.info("Productiemodus: Overschrijven")
        elif resume:
            logger.info("Productiemodus: Hervatten")
        try:
            with run_log(path):
                yield run
        except BaseException as error:
            run.metadata.update(status="failed", error=str(error))
            run._save()
            raise
        else:
            run.metadata["status"] = "complete"
            run._save()
