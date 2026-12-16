"""Vergelijk de rekengegevens van een zelfstandig afwateringsmodel."""

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from afwateringseenheden.model import (
    CONNECTIONS_LAYER,
    COVERAGE_LAYER,
    SEGMENTS_LAYER,
    UNITS_LAYER,
    VISPASSAGES_LAYER,
)
from afwateringseenheden.runmaker_package import package_identity

_LAYERS = (
    UNITS_LAYER,
    SEGMENTS_LAYER,
    CONNECTIONS_LAYER,
    COVERAGE_LAYER,
    VISPASSAGES_LAYER,
    "metadata",
)


def model_identity(path: Path, expected: str | None = None) -> str:
    """Vergelijk alleen de lagen die voor het rekenmodel van belang zijn."""
    return package_identity(path, expected, layers=_LAYERS)


def copy_verified_model(source: Path, target: Path, expected: str) -> None:
    """Maak voor de berekening en de overdracht dezelfde getoetste modelkopie."""
    from afwateringseenheden.distribution_archive import snapshot_package

    if model_identity(source, expected) != expected:
        raise ValueError(
            "De inhoud van het afwateringsmodel is gewijzigd. Open de run opnieuw."
        )
    with source.open("rb") as stream:
        wal_mode = stream.read(20)[18:20] == b"\x02\x02"
    if wal_mode or Path(f"{source}-wal").exists():
        # Neem vastgelegde WAL-wijzigingen mee en lever één zelfstandig bestand.
        snapshot_package(source, target)
        with closing(sqlite3.connect(target)) as db:
            db.execute("PRAGMA journal_mode=DELETE").fetchone()
    else:
        shutil.copyfile(source, target)
    if model_identity(target, expected) != expected:
        raise ValueError(
            "De inhoud van het afwateringsmodel is gewijzigd tijdens het kopiëren. Start opnieuw."
        )
