"""Explicit download policy and identity checks for prepared source caches."""

import json
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile

from waterlagen._download_evidence import collect_download
from waterlagen._filesystem import replace_file
from waterlagen._production import _file_identity
from waterlagen._run_lock import cache_lock
from waterlagen.datastore import DataStore
from waterlagen.logger import get_logger
from waterlagen.source_provenance import SourceFile, SourceOrigin, sha256_file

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
) -> Path:
    """Rebuild a derived cache when inputs change; record identity after success."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with cache_lock(target):
        input_hashes = _input_hashes(inputs)
        manifest = target.with_name(target.name + ".inputs.json")
        try:
            previous = json.loads(manifest.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            previous = None
        outputs = (target, *companions)
        if not refresh and all(path.is_file() for path in outputs):
            current = {
                "inputs": input_hashes,
                "outputs": {path.name: sha256_file(path) for path in outputs},
            }
            if previous == current:
                logger.info("Voorbereide bron hergebruiken: %s", target)
                return target
            if previous == {
                name: _file_identity(path) for name, path in inputs.items()
            }:
                logger.info(
                    "Voorbereide bron hergebruiken zonder historisch inhoudsbewijs: %s",
                    target,
                )
                return target
        logger.info("Bron voorbereiden: %s", target)
        prepare()
        if not all(path.is_file() for path in outputs):
            raise FileNotFoundError(
                f"Voorbereide bron ontbreekt: {target} of bijbestand"
            )
        if input_hashes != _input_hashes(inputs):
            raise ValueError(f"Invoer is veranderd tijdens bronvoorbereiding: {target}")
        identity = {
            "inputs": input_hashes,
            "outputs": {path.name: sha256_file(path) for path in outputs},
        }
        with NamedTemporaryFile(dir=manifest.parent, delete=False) as file:
            temporary = Path(file.name)
        try:
            temporary.write_text(json.dumps(identity, indent=2), encoding="utf-8")
            replace_file(temporary, manifest)
        finally:
            temporary.unlink(missing_ok=True)
    return target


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
    try:
        recorded = json.loads(manifest.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return False
    expected = {
        "inputs": {
            name: source.reference.sha256 if source.reference is not None else None
            for name, source in sources.items()
        },
        "outputs": {path.name: sha256_file(path) for path in (target, *companions)},
    }
    return recorded == expected
