"""Verwerk de brandlaagkeuzes van de Runmaker."""

from pathlib import Path

import pyogrio
from afwateringseenheden.config import Brandlaag, BrandlagenConfig
from pyproj import Transformer
from shapely import (
    get_coordinates,
    get_num_coordinates,
    get_parts,
    get_rings,
    get_type_id,
    union_all,
)
from shapely.geometry import box, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform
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


def preview_area(values: dict) -> BaseGeometry | None:
    """Snijd het kaartvenster uit het gekozen gebied in WGS84."""
    window = box(*values["window"]) if values.get("window") else None
    if not values.get("areas"):
        return window
    areas = [shape(area) for area in values["areas"]]
    area = union_all(areas)
    if not area.is_valid:
        area = area.buffer(0)
    return area if window is None else area.intersection(window)


def preview_mask(area: BaseGeometry | None, crs: str) -> BaseGeometry | None:
    """Zet de kaartselectie om naar het coördinatenstelsel van de bron."""
    if area is None:
        return None
    if not crs:
        raise ValueError("Het coördinatenstelsel ontbreekt.")
    return transform(Transformer.from_crs(4326, crs, always_xy=True).transform, area)


def preview_geometry(path: Path, layer: str, area: BaseGeometry | None = None):
    """Lees voor de webkaart alleen de geometrie in WGS84."""
    if area is not None and area.is_empty:
        return get_parts([])
    info = pyogrio.read_info(path, layer=layer)
    mask = preview_mask(area, info["crs"])
    frame = pyogrio.read_dataframe(path, layer=layer, columns=[], mask=mask)
    shapes = frame.geometry.dropna()
    return get_parts(shapes[~shapes.is_empty].to_crs(4326).array)


def preview_lines(parts, *, polygons: bool = True, allow_empty: bool = False) -> dict:
    """Groepeer de coördinaten per lijn en ring zonder per object GeoJSON te bouwen."""
    kinds = get_type_id(parts)
    lines = parts[kinds == 1]
    polygon = polygons and bool((kinds == 3).any())
    if polygon:
        if len(lines):
            raise ValueError("Kies een laag met alleen lijnen of alleen vlakken.")
        lines = get_rings(parts[kinds == 3])
    if not len(lines) and not allow_empty:
        raise ValueError("Deze laag bevat geen lijnen of vlakken om te tonen.")
    # Alleen voor het kaartvoorbeeld. Acht decimalen is op de kaart kleiner dan een pixel.
    return {
        "coordinates": get_coordinates(lines).round(8).tolist(),
        "lengths": get_num_coordinates(lines).tolist(),
        "polygon": polygon,
    }


def custom_layer_preview(
    path: Path, layer: str, area: BaseGeometry | None = None
) -> dict:
    """Lees alleen geometrie voor de kaart, onafhankelijk van de rekeninvoer."""
    if path.suffix.lower() != ".gpkg" or layer not in custom_layer_names(path):
        raise ValueError("Kies een lijn- of vlaklaag uit het GeoPackage.")
    return preview_lines(
        preview_geometry(path, layer, area), allow_empty=area is not None
    )
