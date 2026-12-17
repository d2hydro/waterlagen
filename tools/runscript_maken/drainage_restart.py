"""Begin na een onderbroken productie met gewijzigde invoer schoon in dezelfde runmap."""

import json
from hashlib import sha256
from pathlib import Path
from tempfile import mkdtemp

from afwateringseenheden.runmaker_draft import is_runmaker_draft
from afwateringseenheden.runmaker_package import check_writable_package

from .drainage_results import check_local_path

# Alleen uitvoer van stap 1. Instellingen, invoer en exports blijven op hun plek.
_OUTPUTS = (
    "berekening",
    "watersysteem.gpkg",
    "brandlagen.gpkg",
    "controle.gpkg",
    "signaalkaart.gpkg",
    "afwateringseenheden.gpkg",
    "productie.log",
    "run.json",
)


def interrupted_revision(folder: Path) -> str | None:
    """Herken uitsluitend een onderbroken poging van deze run."""
    manifest = folder / "run.json"
    if not manifest.is_file():
        return None
    check_local_path(manifest)
    content = manifest.read_bytes()
    record = json.loads(content.decode("utf-8-sig"))
    if (
        not isinstance(record, dict)
        or record.get("dataset") != "afwateringseenheden"
        or record.get("scope") != folder.parent.name
        or record.get("run_id") != folder.name
        or record.get("status") not in ("running", "failed")
    ):
        return None
    return sha256(content).hexdigest()


def archive_interrupted(folder: Path, expected: str) -> None:
    """Zet tussenresultaten onder het productieslot apart, zonder ze te kopiëren."""
    if not expected or interrupted_revision(folder) != expected:
        raise ValueError(
            "De vorige berekening is intussen gewijzigd. Open de run opnieuw."
        )
    for name in _OUTPUTS:
        check_local_path(folder / name)
        if name.endswith(".gpkg"):
            check_writable_package(folder / name, "Starten")
    archive = Path(mkdtemp(prefix=".onderbroken-", dir=folder.parent))
    moved = []
    try:
        for name in _OUTPUTS:
            source = folder / name
            if source.exists():
                source.rename(archive / name)
                moved.append(name)
        if not is_runmaker_draft(folder):
            raise ValueError(
                f"De runmap bevat onbekende bestanden. Controleer {folder}."
            )
    except BaseException:
        for name in reversed(moved):
            (archive / name).rename(folder / name)
        archive.rmdir()
        raise
    print(f"De vorige poging staat in {archive}. Stap 1 begint opnieuw.", flush=True)
