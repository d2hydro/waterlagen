"""Maak zoekindexen voor afwateringsgebieden en hun waterlopen."""

import sqlite3
from contextlib import closing
from pathlib import Path

from .runmaker_package import OpenPackageError, check_writable_package, sqlite_in_use

_INDEXES = {table: f"idx_{table}_doel_id" for table in ("afvoergebied", "waterlopen")}


def index_area_results(path: Path, *, existing: bool = False) -> None:
    """Indexeer doel_id. Een geopend of alleen-lezen resultaat blijft bruikbaar."""
    uri = path.resolve(strict=True).as_uri()
    with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as db:
        schema = {
            name
            for (name,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'index')"
            )
        }
    needed = [
        (table, index)
        for table, index in _INDEXES.items()
        if table in schema and index not in schema
    ]
    if not needed:
        return
    try:
        if existing:
            check_writable_package(path, "QGIS-project maken")
        with (
            closing(sqlite3.connect(uri + "?mode=rw", uri=True, timeout=0.3)) as db,
            db,
        ):
            db.execute("BEGIN EXCLUSIVE")
            for table, name in needed:
                db.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table}(doel_id)")
    except OpenPackageError:
        if not existing:
            raise
    except sqlite3.OperationalError as error:
        code = getattr(error, "sqlite_errorcode", 0) & 0xFF
        if not existing or not (
            sqlite_in_use(error)
            or code in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN)
        ):
            raise
