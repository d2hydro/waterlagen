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
                    with collect_download(self.store, origin):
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
            write_json(
                manifest,
                {
                    "inputs": input_hashes,
                    "outputs": {path.name: sha256_file(path) for path in outputs},
                },
            )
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
