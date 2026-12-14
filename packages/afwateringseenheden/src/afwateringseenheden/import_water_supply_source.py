"""Open de bronlaag van de Wateraanvoersysteem-levering."""

from pathlib import Path
from zipfile import ZipFile

SOURCE_LAYER = "Wateraanvoersysteem"


def water_supply_dataset(path: Path) -> str:
    """Geef het GDAL-pad naar een FileGDB op schijf of in een ZIP-archief."""
    path = path.resolve()
    extension = path.suffix.casefold()
    if extension == ".gdb" and path.is_dir():
        return str(path)
    if extension != ".zip" or not path.is_file():
        raise ValueError(f"Kies een bestaande FileGDB of ZIP-levering: {path}")
    with ZipFile(path) as archive:
        geodatabases = {
            member[: member.casefold().index(".gdb/") + 4]
            for member in archive.namelist()
            if ".gdb/" in member.casefold()
        }
    if len(geodatabases) != 1:
        raise ValueError(
            "Het archief moet precies \u00e9\u00e9n FileGDB met Wateraanvoersysteem bevatten."
        )
    return f"/vsizip/{path.as_posix()}/{geodatabases.pop()}"
