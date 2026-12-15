"""Verwerk de brandlaagkeuzes van de Runmaker."""

from pathlib import Path

from afwateringseenheden.config import Brandlaag, BrandlagenConfig
from waterlagen._crs import read_layer_crs_info


def brand_config(brand: dict) -> BrandlagenConfig:
    """Zet de actieve lagen en branddiepte uit een run om naar rekeninvoer."""
    layers = []
    for entry in brand.get("layers", []):
        if entry["on"]:
            layers.append(
                Brandlaag(
                    bron=entry["bron"],
                    brandwaarde=entry.get("value"),
                    prioriteit=entry.get("prio"),
                )
            )
    for entry in brand.get("own", []):
        if entry["on"]:
            if not entry.get("path"):
                raise ValueError("Kies een GeoPackage voor de eigen brandlaag.")
            layers.append(
                Brandlaag(
                    path=Path(entry["path"]),
                    layer=entry["layer"],
                    brandwaarde=entry.get("value"),
                    prioriteit=entry.get("prio"),
                )
            )
    return BrandlagenConfig(
        tuple(layers), geisoleerde_branddiepte_m=brand.get("iso", 10)
    )


def custom_layer_names(path: Path) -> list[str]:
    """Lees alleen de metadata van lokale lijn- en vlaklagen met een CRS."""
    if not path.is_file():
        raise ValueError(f"GeoPackage niet gevonden: {path}")
    try:
        infos = read_layer_crs_info(path)
    except (ValueError, OSError, RuntimeError) as error:
        raise ValueError(f"Kan dit GeoPackage niet lezen: {path}") from error
    names = [
        info.layer
        for info in infos
        if info.crs
        and any(
            kind in (info.geometry_type or "") for kind in ("LineString", "Polygon")
        )
    ]
    if not names:
        raise ValueError(
            "Kies een GeoPackage met lijnen of vlakken en een bekend coördinatenstelsel."
        )
    return names
