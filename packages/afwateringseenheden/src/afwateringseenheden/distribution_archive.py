"""Leg de scenario-invoer vast en controleer bestanden van de basisrun."""

import json
from contextlib import closing
from hashlib import file_digest, sha256
from pathlib import Path
from shutil import copy2
from sqlite3 import DatabaseError, connect

from .classificatiebron import BASIS_BESTAND

RASTER_SIDECARS = (".msk", ".aux.xml")


def checksum(path: Path) -> str:
    """Bereken de SHA-256 van het bestand."""
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def snapshot_package(source: Path, destination: Path) -> None:
    """Kopieer ook vastgelegde wijzigingen uit een eventueel SQLite-WAL."""
    try:
        with closing(
            connect(source.resolve().as_uri() + "?mode=ro", uri=True)
        ) as original:
            with closing(connect(destination)) as saved:
                original.backup(saved)
    except DatabaseError as error:
        raise ValueError(
            f"Kan geen consistente kopie maken van {source}. {error}"
        ) from error


def _raster_files(path: Path) -> dict[str, Path]:
    files = {"": path}
    for suffix in RASTER_SIDECARS:
        sidecar = Path(f"{path}{suffix}")
        if sidecar.exists():
            files[suffix] = sidecar
    return files


def snapshot_raster(source: Path, target: Path) -> Path:
    """Kopieer het GeoTIFF en controleer of raster en zijbestanden gelijk bleven."""
    files = _raster_files(source)
    before = {suffix: checksum(path) for suffix, path in files.items()}
    for suffix, path in files.items():
        saved = Path(f"{target}{suffix}")
        copy2(path, saved)
        if checksum(saved) != before[suffix]:
            raise ValueError(f"Afvoerraster gewijzigd tijdens vastleggen: {path}")
    after = {suffix: checksum(path) for suffix, path in _raster_files(source).items()}
    if before != after:
        raise ValueError(
            f"Afvoerraster of zijbestand gewijzigd tijdens vastleggen: {source}"
        )
    return target


def basis_manifest(path: Path) -> dict[str, str]:
    """Leg de inhoud vast van de basisbestanden die de berekening lezen."""
    names = [
        "run.json",
        "watersysteem.gpkg",
        "afwateringseenheden.gpkg",
        "berekening/tegels/tiles.gpkg",
    ]
    metadata = json.loads((path / "run.json").read_text(encoding="utf-8-sig"))
    if (
        metadata.get("kunstwerkclassificaties") is not None
        or (path / BASIS_BESTAND).is_file()
    ):
        names.append(BASIS_BESTAND)
    manifest = {}
    for name in names:
        source = path / name
        manifest[name] = checksum(source)
        # Een voltooide basisrun gebruikt bestandsversies op schijf.
        if Path(f"{source}-wal").is_file() and Path(f"{source}-wal").stat().st_size:
            raise ValueError(
                f"Basisbestand heeft nog wijzigingen in SQLite-WAL: {source}"
            )
    return manifest


def manifest_hash(manifest: dict[str, str]) -> str:
    """Identificeer een basisversie onafhankelijk van locatie en volgorde."""
    return sha256(json.dumps(manifest, sort_keys=True).encode("utf-8")).hexdigest()
