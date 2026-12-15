"""Koppel ontvangen bytes aan het gevalideerde bestand dat de download oplevert."""

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import unquote, urlsplit

from waterlagen.datastore import DataStore
from waterlagen.software_provenance import SoftwareEnvironment, SoftwareStep
from waterlagen.source_provenance import (
    SourceFile,
    SourceOrigin,
    capture_source_file,
    evidence_path,
    preferred_existing_evidence,
    sha256_file,
    write_json,
)


@dataclass
class _Download:
    store: DataStore
    origin: SourceOrigin
    software: SoftwareEnvironment | None = None
    inputs: dict[str, SourceFile] = field(default_factory=dict)


_active: ContextVar[_Download | None] = ContextVar("download_evidence", default=None)


@contextmanager
def collect_download(
    store: DataStore | None,
    origin: SourceOrigin,
    software: SoftwareEnvironment | None = None,
) -> Iterator[None]:
    """Verzamel bewijs voor één download met de bijbehorende interne datastore."""
    token = _active.set(
        _Download(store, origin, software) if store is not None else None
    )
    try:
        yield
    finally:
        _active.reset(token)


def collecting_download() -> bool:
    """Geef aan of originele HTTP-responses voor deze download nodig zijn."""
    return _active.get() is not None


def update_download_origin(**fields: str | None) -> None:
    """Voeg versie- of peildatumgegevens van de daadwerkelijke download toe."""
    if active := _active.get():
        active.origin = active.origin.model_copy(
            update={name: value for name, value in fields.items() if value is not None}
        )


def _origin_for_url(
    origin: SourceOrigin, url: str, filename: str | None
) -> SourceOrigin:
    return origin.model_copy(
        update={
            "download_url": url,
            "downloaded_at": datetime.now(UTC),
            "original_filename": filename
            or Path(unquote(urlsplit(url).path)).name
            or None,
        }
    )


def record_download_input(
    path: Path,
    *,
    url: str | None = None,
    filename: str | None = None,
    details: dict[str, str | int] | None = None,
) -> None:
    """Registreer het origineel vóór extractie, omzetting of selectie."""
    if active := _active.get():
        origin = (
            _origin_for_url(active.origin, url, filename)
            if url is not None
            else SourceOrigin(original_filename=filename or path.name)
        )
        key = f"input_{len(active.inputs) + 1}"
        active.inputs[key] = capture_source_file(
            active.store,
            path,
            operation="download" if url else "use",
            origin=origin,
            details=details,
        )


def record_http_input(
    content: bytes,
    *,
    url: str,
    filename: str | None = None,
    query: str | None = None,
) -> None:
    """Registreer de oorspronkelijke bytes van een gevalideerde HTTP-response."""
    if _active.get() is None:
        return
    with NamedTemporaryFile(delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(content)
    try:
        details: dict[str, str | int] | None = (
            {"query_sha256": hashlib.sha256(query.encode()).hexdigest()}
            if query
            else None
        )
        record_download_input(temporary, url=url, filename=filename, details=details)
    finally:
        temporary.unlink(missing_ok=True)


def install_download(
    temporary: Path,
    target: Path,
    *,
    url: str,
    conversion: str | None = None,
    filename: str | None = None,
) -> None:
    """Plaats gevalideerde bytes nadat het bijbehorende ontvangstbewijs is geschreven."""
    active = _active.get()
    if active is None:
        temporary.replace(target)
        return

    origin = (
        active.origin.model_copy(update={"original_filename": filename})
        if conversion
        else _origin_for_url(active.origin, url, filename)
    )
    evidence = capture_source_file(
        active.store,
        temporary,
        origin=origin,
        parents=active.inputs,
        operation="conversion" if conversion else "download",
        details={"conversion": conversion} if conversion else None,
        unknown_conversion=bool(conversion and not active.inputs),
        reference_path=target,
    )
    reference = evidence.reference
    if reference is None:
        raise ValueError(f"Bronverwijzing ontbreekt: {target}")
    # Een CRS-controle kan de ontvangen bytes op het tijdelijke pad intact laten.
    evidence = evidence.with_verified_location(reference)
    if active.software is not None:
        step = SoftwareStep(
            name=f"Ontvangst {origin.source or target.name}",
            software=active.software,
            parameters={"conversion": conversion},
            inputs={
                name: parent.reference.sha256
                for name, parent in active.inputs.items()
                if parent.reference is not None
            },
            outputs={"file": reference.sha256},
        )
        evidence = evidence.model_copy(update={"software": step})

    if preferred_existing_evidence(target, evidence) is not None:
        return
    same_bytes = target.is_file() and sha256_file(target) == reference.sha256
    receipt = evidence_path(target, reference.sha256)
    receipt.parent.mkdir(exist_ok=True)
    write_json(receipt, evidence.model_dump(mode="json"))
    # Bij een onderbreking selecteert de lezer nog steeds het bewijs van de aanwezige bytes.
    if not same_bytes:
        temporary.replace(target)
