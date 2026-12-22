"""Atomic publication with bounded retries for temporary file access failures."""

import hashlib
import json
import mmap
import os
import re
import sys
from io import FileIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep

from waterlagen.logger import get_logger

logger = get_logger(__name__)


def _direct_reader(path: Path) -> FileIO:
    """Open een bestaand bestand op Windows zonder de systeembestandsbuffer."""
    if sys.platform != "win32":
        raise OSError("Directe lezing vereist Windows.")
    import _winapi
    import msvcrt

    # GENERIC_READ, deel alleen voor lezen, OPEN_EXISTING, FILE_FLAG_NO_BUFFERING
    handle = _winapi.CreateFile(str(path), 0x80000000, 1, 0, 3, 0x20000000, 0)
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise
    return FileIO(descriptor, "rb")


def _aligned_digest(stream: FileIO, size: int) -> str:
    """Lees hele sectoren in uitgelijnd geheugen en hash alle bestandsbytes."""
    block_size = 4 * 1024 * 1024
    digest = hashlib.sha256()
    with mmap.mmap(-1, block_size) as buffer, memoryview(buffer) as data:
        remaining = size
        while remaining:
            received = stream.readinto(buffer)
            if received is None or received != min(block_size, remaining):
                raise OSError("Afwijkende bloklengte bij directe lezing.")
            digest.update(data[:received])
            remaining -= received
    return digest.hexdigest()


def sha256_file(path: Path) -> str:
    """Bereken de SHA-256 van het hele bestand."""
    direct_tiff = (
        path.suffix.lower() == ".tif"
        and os.getenv("WATERLAGEN_TIFF_DIRECT_LEZEN") == "1"
    )
    direct_archive = (
        os.getenv("WATERLAGEN_ARCHIEF_DIRECT_LEZEN") == "1"
        and path.parent.name == path.name[:2]
        and re.fullmatch(r"[a-f0-9]{64}", path.name) is not None
    )
    if direct_tiff or direct_archive:
        with _direct_reader(path) as direct:
            before = os.fstat(direct.fileno())
            result = _aligned_digest(direct, before.st_size)
            after = path.stat()
            if (
                not os.path.samestat(before, after)
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
            ):
                raise ValueError(f"Bestand gewijzigd tijdens hashcontrole: {path.name}")
            return result
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path: Path, payload: object, *, newline: str | None = None) -> None:
    """Schrijf een manifest atomair naast het doelbestand."""
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
            newline=newline,
        )
        replace_file(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def replace_file(source: Path, target: Path) -> None:
    """Replace a file, retrying permission/sharing failures for at most 10 seconds.

    Parameters
    ----------
    source, target : pathlib.Path
        Closed temporary file and final destination. Persistent errors retain
        the original Windows exception and leave both files untouched here.
    """
    for attempt in range(11):
        try:
            source.replace(target)
            return
        except PermissionError as error:
            if attempt == 10:
                logger.error(
                    "File replacement still denied after 10 retries: %s -> %s; "
                    "winerror=%s errno=%s: %s",
                    source,
                    target,
                    getattr(error, "winerror", None),
                    error.errno,
                    error,
                )
                error.add_note(
                    f"Could not publish {source} as {target} after 10 retries. "
                    "Check open file handles, read-only attributes and folder permissions."
                )
                raise
            logger.warning(
                "File replacement denied; retry %s/10 in 1 second: %s -> %s; "
                "winerror=%s errno=%s: %s",
                attempt + 1,
                source,
                target,
                getattr(error, "winerror", None),
                error.errno,
                error,
            )
            sleep(1)
