"""Herken ongewijzigde analyseresultaten aan hun bestand en SQLite-kop."""

import os
from pathlib import Path


def result_stamp(path: Path) -> list[int] | None:
    """Lees een vingerafdruk zonder de GeoPackage-tabellen te openen."""
    helpers = [Path(f"{path}{suffix}") for suffix in ("-wal", "-shm", "-journal")]
    if any(file.exists() or file.is_symlink() for file in helpers):
        return None

    def attributes(info: os.stat_result) -> list[int]:
        return [
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        ]

    try:
        path_before = attributes(path.stat())
        with path.open("rb") as stream:
            before = attributes(os.fstat(stream.fileno()))
            header = stream.read(100)
            after = attributes(os.fstat(stream.fileno()))
        if (
            before != after
            # Windows geeft voor de handle een ander tijdveld terug dan voor het pad.
            or before[:4] != path_before[:4]
            or path_before != attributes(path.stat())
            or not before[1]
            or len(header) != 100
            or not header.startswith(b"SQLite format 3\x00")
            # In WAL-modus telt de SQLite-kop niet elke wijziging mee.
            or header[18:20] != b"\x01\x01"
            or any(file.exists() or file.is_symlink() for file in helpers)
        ):
            return None
    except OSError:
        return None
    return [*after, int.from_bytes(header[24:28], "big")]
