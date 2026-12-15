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
from typing import Any, Literal
from xml.etree import ElementTree

from waterlagen._filesystem import replace_file
from waterlagen._run_lock import production_lock, run_is_locked
from waterlagen._run_logging import run_log
from waterlagen.datastore import DataStore
from waterlagen.logger import get_logger
from waterlagen.software_provenance import (
    SoftwareEnvironment,
    SoftwareStep,
    capture_software,
)
from waterlagen.source_provenance import (
    ACQUISITION_MODE,
    ReceiptOperation,
    SourceFile,
    SourceOrigin,
    capture_source_file,
    derived_origin,
    has_source_receipt,
    public_receipt_identity,
    read_evidence,
    sha256_file,
)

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

    def record_output_hashes(self, paths: Collection[Path]) -> None:
        """Leg de bytes vast van tussenproducten die een vervolgrun kan lezen."""
        self.metadata["output_hashes"] = {
            path.resolve().relative_to(self.path).as_posix(): sha256_file(path)
            for path in paths
        }
        self._save()

    @property
    def software(self) -> SoftwareEnvironment | None:
        """Geef het bij aanvang gemeten softwarebewijs van deze productie."""
        proof = self.metadata.get("software_provenance")
        return SoftwareEnvironment.model_validate(proof["software"]) if proof else None

    def record_software_dependency(
        self,
        name: str,
        evidence: SoftwareStep | None,
        *,
        used: dict[str, str] | None = None,
    ) -> None:
        """Bewaar het bewijs van de oorspronkelijke maker van een tussenproduct."""
        self.record_software_dependencies(
            {name: evidence}, used={name: used} if used is not None else None
        )

    def record_software_dependencies(
        self,
        steps: Mapping[str, SoftwareStep | None],
        *,
        used: Mapping[str, dict[str, str]] | None = None,
    ) -> None:
        """Leg de reeds gemaakte tussenstappen in één wijziging vast."""
        proof = self.metadata.get("software_provenance")
        if proof is not None:
            dependencies = proof["dependencies"]
            for name, evidence in steps.items():
                snapshot = (
                    evidence.model_dump(mode="json") if evidence is not None else None
                )
                if name in dependencies and dependencies[name] != snapshot:
                    raise ValueError(
                        f"Vastgelegd softwarebewijs voor {name} wijkt af. Kies een nieuwe --run-id."
                    )
                dependencies[name] = snapshot
                if evidence is not None:
                    input_hashes = (used or {}).get(name, evidence.outputs)
                    recorded = proof["dependency_inputs"].setdefault(name, input_hashes)
                    if recorded != input_hashes:
                        raise ValueError(
                            f"Vastgelegde tussenuitvoer voor {name} wijkt af. Kies een nieuwe --run-id."
                        )
            proof["required_dependencies"] = sorted(dependencies)
            self._save()

    def _finish_software_provenance(self) -> None:
        proof = self.metadata.get("software_provenance")
        if proof is None:
            return
        acquisitions: set[tuple[str, str]] = set()
        for group, records in self.metadata.get("source_files", {}).items():
            for name, metadata in records.items():
                source = SourceFile.model_validate(metadata)
                if source.reference is not None:
                    proof["inputs"][f"{group}/{name}"] = source.reference.sha256
                if source.problem in {
                    "legacy",
                    "unknown_conversion",
                    "missing_download",
                }:
                    proof["dependencies"][f"{group}/{name}"] = None
                for number, acquisition in enumerate(_source_acquisitions(source), 1):
                    key = f"{group}/{name}/ontvangst-{number}"
                    step = acquisition.software
                    if step is None:
                        proof["dependencies"][key] = None
                        continue
                    identity = (
                        public_receipt_identity(acquisition),
                        step.model_dump_json(),
                    )
                    if identity not in acquisitions:
                        acquisitions.add(identity)
                        proof["dependencies"][key] = step.model_dump(mode="json")
                        proof["dependency_inputs"][key] = step.outputs
        proof["required_dependencies"] = sorted(proof["dependencies"])
        proof["outputs"] = self.metadata.get("output_hashes", {})

    def check_source_files(self, labels: Mapping[str, str] | None = None) -> None:
        """Weiger gewijzigde vastgelegde invoer vóór hergebruik en na berekening."""
        hashes: dict[Path, str | None] = {}
        for group, paths in self.metadata.get("source_file_paths", {}).items():
            records = self.metadata["source_files"][group]
            for name, path in paths.items():
                reference = records[name]["reference"]
                expected = reference["sha256"] if reference else None
                current = Path(path)
                if current not in hashes:
                    hashes[current] = (
                        sha256_file(current) if current.is_file() else None
                    )
                if expected != hashes[current]:
                    if labels and (label := labels.get(group)):
                        state = "ontbreekt" if hashes[current] is None else "gewijzigd"
                        raise ValueError(
                            f"{label} {state}: {current}. Kies een nieuwe --run-id."
                        )
                    raise ValueError(
                        f"Vastgelegd bronbestand ontbreekt of is gewijzigd: {current}. Kies een nieuwe --run-id."
                    )

    def record_source_files(
        self,
        store: DataStore,
        group: str,
        paths: Mapping[str, Path | None],
        *,
        local_sources: Collection[str] = (),
        origins: Mapping[str, SourceOrigin] | None = None,
        parents: Mapping[str, dict[str, SourceFile]] | None = None,
        details: Mapping[str, dict[str, str | int]] | None = None,
        operation: Literal["conversion", "selection", "use"] = "use",
        unknown_conversions: Collection[str] = (),
        download_conversions: Collection[str] = (),
        direct_downloads: Collection[str] = (),
    ) -> dict[str, SourceFile]:
        """Leg de werkelijke invoer vast en weiger gewijzigde bytes bij hergebruik."""
        groups = self.metadata.get("source_files")
        if groups is None:
            # Oude runs kunnen doorwerken, met uitsluitend het oorspronkelijke bewijs.
            return {}
        previous = groups.get(group)
        if previous is not None:
            files = {
                name: SourceFile.model_validate(entry)
                for name, entry in previous.items()
            }
            if files.keys() != paths.keys() or any(
                (record.reference.sha256 if record.reference else None)
                != (sha256_file(path) if path is not None and path.is_file() else None)
                for name, record in files.items()
                if (path := paths.get(name)) is not None or record.reference is not None
            ):
                raise ValueError(
                    f"Vastgelegde bronbestanden wijken af voor {group}. Kies een nieuwe --run-id."
                )
            return files

        files = {}
        for name, path in paths.items():
            file_details = dict((details or {}).get(name, {}))
            if path is None or not path.is_file():
                files[name] = SourceFile(operation=operation, details=file_details)
                continue
            chain = dict((parents or {}).get(name, {}))
            local = name in local_sources
            evidence = None if local else read_evidence(path)
            required_receipt: ReceiptOperation | None = None
            if local:
                file_details[ACQUISITION_MODE] = "local"
            elif name in download_conversions:
                required_receipt = "conversion"
            elif name in direct_downloads:
                required_receipt = "download"
            if required_receipt is not None:
                file_details[ACQUISITION_MODE] = required_receipt
            elif evidence is not None:
                file_details[ACQUISITION_MODE] = evidence.operation
            missing_receipt = required_receipt is not None and not has_source_receipt(
                evidence, required_receipt
            )
            if evidence is not None and not missing_receipt:
                chain["acquisition"] = evidence
            origin = (origins or {}).get(name, SourceOrigin())
            if "acquisition" in chain:
                origin = chain["acquisition"].origin
            elif chain and origin.archive_allowed is None:
                origin = origin.model_copy(
                    update={
                        "archive_allowed": derived_origin(
                            chain.values()
                        ).archive_allowed
                    }
                )
            unknown_conversion = name in unknown_conversions or (
                missing_receipt and required_receipt == "conversion"
            )
            file = capture_source_file(
                store,
                path,
                origin=origin,
                operation="conversion" if unknown_conversion else operation,
                parents=chain,
                details=file_details,
                unknown_conversion=unknown_conversion,
            )
            if missing_receipt and required_receipt == "download":
                file = file.model_copy(update={"problem": "missing_download"})
            files[name] = file
        groups[group] = {
            name: entry.model_dump(mode="json") for name, entry in files.items()
        }
        self.metadata.setdefault("source_file_paths", {})[group] = {
            name: str(path.resolve())
            for name, path in paths.items()
            if path is not None
        }
        self._save()
        return files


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
    track_source_files: bool = False,
    source_labels: Mapping[str, str] | None = None,
    software_store: DataStore | None = None,
    software_parameters: Mapping[str, object] | None = None,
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
            if track_source_files:
                metadata["source_files"] = {}
        run = ProductionRun(path, metadata)
        if software_store is not None:
            _check_run_software(
                run,
                software_store,
                new=not (resume or overwrite),
                parameters={
                    **{
                        name: value
                        for name, value in parameters.items()
                        if name not in ("datastore", "ahn_override", "landuse_override")
                    },
                    **(software_parameters or {}),
                },
            )
        run.check_source_files(source_labels)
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
                run.check_source_files(source_labels)
                if software_store is not None:
                    _check_run_software(run, software_store, new=False)
        except BaseException as error:
            run.metadata.update(status="failed", error=str(error))
            run._save()
            raise
        else:
            run._finish_software_provenance()
            run.metadata["status"] = "complete"
            run._save()


def _check_run_software(
    run: ProductionRun,
    store: DataStore,
    *,
    new: bool,
    parameters: dict[str, object] | None = None,
) -> None:
    recorded = run.software
    if not new and recorded is None:
        return  # Geef een oudere run geen bewijs uit de huidige installatie.
    actual = capture_software(store, "wswo-lagen", "waterlagen")
    if recorded is None:
        run.metadata["software_provenance"] = SoftwareStep(
            name=run.metadata["dataset"],
            software=actual,
            parameters=parameters or {},
        ).model_dump(mode="json")
    elif (
        recorded.runtime != actual.runtime
        or {
            name: (package.version, package.content_sha256)
            for name, package in recorded.packages.items()
        }
        != {
            name: (package.version, package.content_sha256)
            for name, package in actual.packages.items()
        }
        or bool(recorded.bundle) != bool(actual.bundle)
        or (
            recorded.bundle
            and actual.bundle
            and (
                recorded.bundle.model_dump(
                    exclude={"problem", "manifest_sha256", "archive_sha256"}
                )
                != actual.bundle.model_dump(
                    exclude={"problem", "manifest_sha256", "archive_sha256"}
                )
            )
        )
    ):
        raise ValueError(
            f"De daadwerkelijk gebruikte software is veranderd voor '{run.path}'. Kies een nieuwe --run-id."
        )
    elif (
        recorded.bundle
        and actual.bundle
        and actual.bundle.problem
        and not recorded.bundle.problem
    ):
        raise ValueError(
            f"Het productiepakket is gewijzigd of niet meer controleerbaar. {actual.bundle.problem}"
        )


def _source_acquisitions(source: SourceFile) -> Iterator[SourceFile]:
    if acquisition := source.parents.get("acquisition"):
        yield acquisition
    for role, parent in source.parents.items():
        if role != "acquisition":
            yield from _source_acquisitions(parent)
