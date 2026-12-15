"""Leg de scenario-invoer vast en controleer bestanden van de basisrun."""

import json
from contextlib import closing
from hashlib import file_digest, sha256
from pathlib import Path
from sqlite3 import DatabaseError, connect

import rasterio

from .classificatiebron import BASIS_BESTAND

RASTER_SIDECARS = (".msk", ".aux.xml")


def checksum(path: Path) -> str:
    """Bereken de SHA-256 van het bestand."""
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def copy_with_checksum(source: Path, target: Path) -> str:
    """Kopieer een bestand en bereken de SHA-256 van dezelfde bytes."""
    digest = sha256()
    with source.open("rb") as original, target.open("xb") as saved:
        while chunk := original.read(1024 * 1024):
            saved.write(chunk)
            digest.update(chunk)
    return digest.hexdigest()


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


def raster_file_pairs(
    source: Path, target: Path, *, include_overviews: bool = False
) -> dict[str, tuple[Path, Path]]:
    """Koppel GeoTIFF en zijbestanden aan de bijbehorende namen op de doellocatie."""
    files = {"": (source, target)}
    suffixes = (*RASTER_SIDECARS, ".ovr") if include_overviews else RASTER_SIDECARS
    for suffix in suffixes:
        original = Path(f"{source}{suffix}")
        if original.is_file():
            files[suffix] = (original, Path(f"{target}{suffix}"))
    worldfiles = [(".tfw", ".tfw"), (".wld", ".wld")]
    if source.suffix and target.suffix:
        worldfiles.append((source.suffix.lower() + "w", target.suffix.lower() + "w"))
    for source_suffix, target_suffix in worldfiles:
        for suffix in (source_suffix, source_suffix.upper()):
            original = source.with_suffix(suffix)
            if original.is_file():
                files[target_suffix] = (original, target.with_suffix(target_suffix))
                break
    return files


def verify_raster_georeference(source: Path, target: Path) -> None:
    """Controleer de effectieve rasterligging en het CRS na kopiëren."""
    with (
        rasterio.open(source, driver="GTiff") as original,
        rasterio.open(target, driver="GTiff") as saved,
    ):
        if original.transform != saved.transform or original.crs != saved.crs:
            raise ValueError(
                f"De ligging of het CRS van {source} verandert bij kopiëren. "
                "Exporteer het raster als GeoTIFF met ingebouwde georeferentie."
            )


def snapshot_raster(source: Path, target: Path) -> Path:
    """Kopieer het GeoTIFF en controleer of raster en zijbestanden gelijk bleven."""
    capture_raster(source, target)
    return target


def capture_raster(
    source: Path, target: Path, *, include_overviews: bool = False
) -> dict[str, str]:
    """Kopieer het raster met zijn zijbestanden en geef hun gecontroleerde hashes."""
    files = raster_file_pairs(source, target, include_overviews=include_overviews)
    # Leg alle bronbestanden vast voordat de eerste kopie begint.
    before = {key: checksum(path) for key, (path, _) in files.items()}
    copied = {
        key: copy_with_checksum(path, saved) for key, (path, saved) in files.items()
    }
    after = {
        key: checksum(path)
        for key, (path, _) in raster_file_pairs(
            source, target, include_overviews=include_overviews
        ).items()
    }
    if before != copied or copied != after:
        raise ValueError(
            f"Afvoerraster of zijbestand gewijzigd tijdens vastleggen: {source}"
        )
    verify_raster_georeference(source, target)
    return copied


def basis_manifest(
    path: Path, *, include_classifications: bool = True
) -> dict[str, str]:
    """Leg de inhoud vast van de basisbestanden die de berekening lezen."""
    if path.is_file():
        names = [path.name]
        path = path.parent
    else:
        names = [
            "run.json",
            "watersysteem.gpkg",
            "afwateringseenheden.gpkg",
            "berekening/tegels/tiles.gpkg",
        ]
        if include_classifications:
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
