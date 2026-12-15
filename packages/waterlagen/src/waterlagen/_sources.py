"""Explicit download policy and identity checks for prepared source caches."""

import json
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path

from waterlagen._download_evidence import collect_download
from waterlagen._run_lock import cache_lock
from waterlagen.datastore import DataStore
from waterlagen.logger import get_logger
from waterlagen.software_provenance import (
    SoftwareEnvironment,
    SoftwareStep,
    capture_software,
)
from waterlagen.source_provenance import (
    SourceFile,
    SourceOrigin,
    sha256_file,
    write_json,
)

logger = get_logger(__name__)


@dataclass
class SourcePreparation:
    """Share download decisions with nested productions without refreshing twice."""

    refresh: bool = False
    offline: bool = False
    prepared: set[Path] = field(default_factory=set)
    store: DataStore | None = None
    _software: SoftwareEnvironment | None = field(default=None, init=False)

    def download_software(self) -> SoftwareEnvironment | None:
        """Meet software eenmaal voor deze bronvoorbereiding en haar downloads."""
        if self.store is not None and self._software is None:
            self._software = capture_software(self.store, "waterlagen")
        return self._software

    def software_step(self, name: str, **parameters: object) -> SoftwareStep | None:
        """Geef een stap met de software die deze bronbewerking uitvoert."""
        software = self.download_software()
        return (
            SoftwareStep(name=name, software=software, parameters=parameters)
            if software
            else None
        )

    def ensure(
        self,
        path: Path,
        download: Callable[[], object],
        *,
        origin: SourceOrigin = SourceOrigin(),
    ) -> Path:
        """Reuse a source, or execute its explicit download and verify the result."""
        path = Path(path).resolve()
        if path in self.prepared:
            return path
        if path.is_file() and not self.refresh:
            logger.info("Bron hergebruiken: %s", path)
        else:
            if self.offline:
                raise FileNotFoundError(
                    f"Bron ontbreekt of moet vernieuwd worden: {path}; offline actief"
                )
            if self.store is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
            lock = cache_lock(path) if self.store is not None else nullcontext()
            with lock:
                if self.refresh or not path.is_file():
                    logger.info("Bron ophalen: %s", path)
                    with collect_download(self.store, origin, self.download_software()):
                        download()
            if not path.is_file():
                raise FileNotFoundError(
                    f"Download heeft het verwachte bestand niet gemaakt: {path}"
                )
        self.prepared.add(path)
        return path


def prepare_cached(
    target: Path,
    inputs: dict[str, Path],
    prepare: Callable[[], object],
    *,
    companions: tuple[Path, ...] = (),
    refresh: bool = False,
    migration_paths: dict[str, dict[str, object]] | None = None,
    software: SoftwareStep | None = None,
) -> Path:
    """Rebuild a derived cache when inputs change; record identity after success."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with cache_lock(target):
        input_hashes = _input_hashes(inputs)
        location_manifest = target.with_name(target.name + ".inputs.json")
        manifest = (
            target.with_name(target.name + ".sha256.json")
            if migration_paths is not None
            else location_manifest
        )
        previous = _read_manifest(manifest)
        outputs = (target, *companions)
        if (
            not refresh
            and all(path.is_file() for path in outputs)
            and previous
            == {
                "inputs": input_hashes,
                "outputs": {path.name: sha256_file(path) for path in outputs},
            }
        ):
            logger.info("Voorbereide bron hergebruiken: %s", target)
        else:
            logger.info("Bron voorbereiden: %s", target)
            prepare()
            if not all(path.is_file() for path in outputs):
                raise FileNotFoundError(
                    f"Voorbereide bron ontbreekt: {target} of bijbestand"
                )
            if input_hashes != _input_hashes(inputs):
                raise ValueError(
                    f"Invoer is veranderd tijdens bronvoorbereiding: {target}"
                )
            output_hashes = {path.name: sha256_file(path) for path in outputs}
            evidence_path = target.with_name(target.name + ".software.json")
            if software is None:
                evidence_path.unlink(missing_ok=True)
            else:
                recorded = software.model_copy(
                    update={
                        "inputs": {
                            name: digest
                            for name, digest in input_hashes.items()
                            if digest is not None
                        },
                        "outputs": output_hashes,
                    }
                )
                write_json(evidence_path, recorded.model_dump(mode="json"))
            write_json(manifest, {"inputs": input_hashes, "outputs": output_hashes})
        if (
            migration_paths is not None
            and _read_manifest(location_manifest) != migration_paths
        ):
            # Oudere VRT's hebben het oorspronkelijke rasterpad nodig bij migratie.
            write_json(location_manifest, migration_paths)
    return target


def _read_manifest(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def cached_software(
    target: Path, *, migration_paths: bool = False
) -> SoftwareStep | None:
    """Lees eerder vastgelegd cachebewijs voor de bijbehorende in- en uitvoer."""
    manifest_suffix = ".sha256.json" if migration_paths else ".inputs.json"
    identity = _read_manifest(target.with_name(target.name + manifest_suffix))
    payload = _read_manifest(target.with_name(target.name + ".software.json"))
    if not isinstance(identity, dict) or not isinstance(payload, dict):
        return None
    try:
        step = SoftwareStep.model_validate(payload)
        expected = identity["inputs"]
        if (
            step.inputs
            != {name: digest for name, digest in expected.items() if digest is not None}
            or step.outputs != identity["outputs"]
        ):
            return None
        for filename, digest in step.outputs.items():
            path = target.parent / filename
            if (
                Path(filename).name != filename
                or not path.is_file()
                or sha256_file(path) != digest
            ):
                return None
    except (ValueError, KeyError, AttributeError):
        return None
    return step


def _input_hashes(inputs: dict[str, Path]) -> dict[str, str | None]:
    return {
        name: sha256_file(path) if path.is_file() else None
        for name, path in inputs.items()
    }


def source_options(
    preparation: SourcePreparation | None,
    *,
    refresh_sources: bool,
    offline: bool,
    resume: bool,
    overwrite: bool,
    store: DataStore | None = None,
) -> SourcePreparation:
    """Reject refresh for existing runs before touching source files."""
    preparation = preparation or SourcePreparation(refresh_sources, offline)
    if preparation.refresh and (resume or overwrite or preparation.offline):
        raise ValueError(
            "Bronnen vernieuwen vereist een nieuwe run zonder --resume, --overwrite of --offline"
        )
    if store is not None:
        if preparation.store is not store:
            preparation._software = None
        preparation.store = store
    return preparation


def verify_cached_derivation(
    target: Path,
    sources: dict[str, SourceFile],
    *,
    companions: tuple[Path, ...] = (),
) -> bool:
    """Controleer de ouder- en uitvoerhashes van een voorbereide cache."""
    manifest = target.with_name(target.name + ".inputs.json")
    recorded = _read_manifest(manifest)
    if not isinstance(recorded, dict):
        return False
    expected = {
        "inputs": {
            name: source.reference.sha256 if source.reference is not None else None
            for name, source in sources.items()
        },
        "outputs": {path.name: sha256_file(path) for path in (target, *companions)},
    }
    return recorded == expected
