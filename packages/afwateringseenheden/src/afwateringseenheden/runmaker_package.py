"""Inhoud van Runmaker-GeoPackages met een consistente SQLite-leestransactie."""

import hashlib
import marshal
import sqlite3
import sys
import time
from collections import deque
from contextlib import closing
from pathlib import Path

from .windows_file_use import programs_using

# Bewaar alleen bewezen paren. Bij elke controle lezen we de tabellen opnieuw.
_VERIFIED: deque[tuple[str, str]] = deque(maxlen=32)


def _content(
    path: Path, *, layers: tuple[str, ...] | None = None, immutable: bool = False
) -> str:
    """Lees één SQLite-momentopname, inclusief vastgelegde wijzigingen in het WAL."""
    uri = path.resolve().as_uri() + "?mode=ro"
    if immutable:
        # Alleen voor vergelijking met de bytes van een oude bestandscontrole.
        uri += "&immutable=1"
    digest = hashlib.sha256(b"waterlagen-model-v1" if layers else b"waterlagen-gpkg-v1")
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        tables = {
            r[0]
            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if layers is None:
            layers = tuple(
                sorted(
                    name
                    for name in tables
                    if not name.startswith(("rtree_", "sqlite_", "gpkg_"))
                    and name not in {"layer_styles", "qgis_projects"}
                )
            )
        for name in layers:
            if name not in tables:
                continue
            # Vaste tabelnamen, expliciete volgorde. Binair per rij zodat NULL,
            # tekst, getallen en geometrie ondubbelzinnig gescheiden blijven.
            quoted = name.replace('"', '""')
            digest.update(
                marshal.dumps(
                    (name, db.execute(f'PRAGMA table_info("{quoted}")').fetchall()), 2
                )
            )
            for row in db.execute(f'SELECT * FROM "{quoted}" ORDER BY rowid'):
                digest.update(marshal.dumps(row, 2))
        if {"gpkg_geometry_columns", "gpkg_spatial_ref_sys"} <= tables:
            for name in layers:
                spatial = db.execute(
                    "SELECT g.*, s.* FROM gpkg_geometry_columns g "
                    "LEFT JOIN gpkg_spatial_ref_sys s USING (srs_id) "
                    "WHERE g.table_name=? ORDER BY g.column_name",
                    (name,),
                ).fetchall()
                digest.update(marshal.dumps(spatial, 2))
    return digest.hexdigest()


def _legacy_matches(path: Path, header: bytes, expected: str) -> bool:
    """Herken een oude bestandshash ook na het openen/sluiten in WAL-modus.

    SQLite verandert daarbij de journaalmodus, teller, geldigheidsteller
    en schrijversversie. Alleen een exacte SHA-256-match met de oorspronkelijke
    bytes is bewijs. De bron zelf blijft altijd ongemoeid.
    """
    major, minor, patch = sqlite3.sqlite_version_info
    writer = (major * 1000000 + minor * 1000 + patch).to_bytes(4, "big")
    count = int.from_bytes(header[24:28], "big")
    hashes = [hashlib.sha256(header)]
    for changes in (1, 2):
        old = bytearray(header)
        if changes == 1:
            old[18:20] = b"\x01\x01" if header[18:20] == b"\x02\x02" else b"\x02\x02"
        old[24:28] = old[92:96] = ((count - changes) % 2**32).to_bytes(4, "big")
        for version in {header[96:100], writer}:
            old[96:100] = version
            hashes.append(hashlib.sha256(old))
    with path.open("rb") as stream:
        stream.seek(100)
        while chunk := stream.read(1024 * 1024):
            for digest in hashes:
                digest.update(chunk)
    return any(digest.hexdigest() == expected for digest in hashes)


def package_identity(
    path: Path, expected: str | None = None, *, layers: tuple[str, ...] | None = None
) -> str:
    """Behoud de eerder vastgelegde identiteit als die aantoonbaar nog klopt."""
    with path.open("rb") as stream:
        header = stream.read(100)
    if not header.startswith(b"SQLite format 3\x00"):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    page_size = int.from_bytes(header[16:18], "big")
    if page_size == 1:
        page_size = 65536
    if len(header) != 100 or not page_size or path.stat().st_size % page_size:
        raise ValueError(
            f"De inhoud van het afwateringsmodel is gewijzigd of beschadigd: {path}"
        )
    try:
        actual = _content(path, layers=layers)
        if expected and actual != expected:
            if (expected, actual) in _VERIFIED:
                return expected
            if not _legacy_matches(path, header, expected):
                return actual
            # Een bestandshash alleen mist eventuele al vastgelegde WAL-rijen.
            if _content(path, layers=layers, immutable=True) == actual:
                _VERIFIED.append((expected, actual))
                return expected
        return actual
    except sqlite3.Error as error:
        raise ValueError(
            f"Kan het afwateringsmodel niet lezen. Rond eventuele bewerkingen in QGIS af en probeer opnieuw: {path}"
        ) from error


def copy_package(source: Path, target: Path) -> str:
    """Kopieer ook opgeslagen wijzigingen die nog in het WAL staan."""
    from .distribution_archive import snapshot_package

    snapshot_package(source, target)
    with closing(sqlite3.connect(target)) as db:
        db.execute("PRAGMA journal_mode=DELETE").fetchone()
    return package_identity(target)


class OpenPackageError(ValueError):
    """De gewenste schrijfactie kan de open kaartbron beschadigen."""


def _in_use_on_windows(path: Path) -> bool:
    """Vraag alleen een leeshandle zonder delen. Schrijf of verwijder niets."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    open_file.restype = wintypes.HANDLE
    close_file = kernel.CloseHandle
    close_file.argtypes = [wintypes.HANDLE]
    close_file.restype = wintypes.BOOL
    handle = open_file(str(path), 0x80000000, 0, None, 3, 0, None)
    if handle == wintypes.HANDLE(-1).value:
        error = ctypes.get_last_error()
        if error in (32, 33):
            return True
        raise ctypes.WinError(error)
    close_file(handle)
    return False


def package_in_use(
    path: Path, action: str, *, fallback: str | None = None
) -> OpenPackageError:
    """Noem de programma's die Windows bij het bestand aantreft."""
    programs = programs_using(path)
    if programs:
        names = (
            " en ".join((", ".join(programs[:-1]), programs[-1]))
            if len(programs) > 1
            else programs[0]
        )
        instruction = (
            "Wacht tot de controle klaar is"
            if programs == ["deze Runmaker"]
            else "Sluit het bestand daar"
        )
        return OpenPackageError(
            f"{path.name} is in gebruik door {names}. {instruction} en kies opnieuw {action}."
        )
    return OpenPackageError(
        fallback
        or f"{path.name} is in gebruik. Sluit het bestand in QGIS of een ander "
        f"programma en kies opnieuw {action}."
    )


def sqlite_in_use(error: sqlite3.Error) -> bool:
    """Herken ook uitgebreide SQLite-foutcodes voor een bezet bestand."""
    code = getattr(error, "sqlite_errorcode", None)
    return code is not None and (code & 0xFF) in (
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
    )


def check_writable_package(path: Path, action: str) -> None:
    """Controleer voor het vervangen of SQLite het GeoPackage kan vrijgeven."""
    helpers = [Path(f"{path}{suffix}") for suffix in ("-wal", "-shm", "-journal")]
    if any(item.is_symlink() for item in helpers):
        raise ValueError(f"Ongeldige verwijzing bij {path.name}.")

    fallback = None
    for delay in (0, 0.15, 0.35, 0.65):
        if delay:
            time.sleep(delay)
        if path.is_file() and _in_use_on_windows(path):
            fallback = None
            continue
        remaining = [item.name for item in helpers if item.exists()]
        if not remaining:
            return

        if path.is_file():
            try:
                # SQLite kan een achtergebleven WAL zelf afhandelen bij sluiten.
                with closing(
                    sqlite3.connect(
                        path.resolve().as_uri() + "?mode=rw", uri=True, timeout=0.3
                    )
                ) as db:
                    db.execute("SELECT count(*) FROM sqlite_master").fetchone()
            except sqlite3.Error as cause:
                if sqlite_in_use(cause):
                    fallback = None
                    continue
                raise OpenPackageError(
                    f"SQLite kan {path.name} met zijn hulpbestanden niet openen. {cause}"
                ) from cause
            remaining = [item.name for item in helpers if item.exists()]
            if not remaining:
                return

        fallback = (
            f"Bij {path.name} blijven SQLite-hulpbestanden staan "
            f"({', '.join(remaining)}). Rond een eventuele bewerking af "
            f"en kies opnieuw {action}."
        )

    raise package_in_use(path, action, fallback=fallback)
