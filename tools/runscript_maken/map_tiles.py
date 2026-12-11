"""Haal uitsluitend zichtbare kaarttegels op en hergebruik ze lokaal."""

import math
import threading
import time
from pathlib import Path

import requests
from pyproj import CRS, Transformer

SOURCES = {
    "streets": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    "aerial": "https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0/Actueel_orthoHR/EPSG:3857/{z}/{x}/{y}.jpeg",
}
for variant, style in (("brt", "standaard"), ("grijs", "grijs")):
    SOURCES[variant] = (
        f"https://service.pdok.nl/brt/achtergrondkaart/wmts/v2_0/{style}/EPSG:3857/{{z}}/{{x}}/{{y}}.png"
    )
MAX_LEVEL = {"streets": 19, "aerial": 21, "brt": 19, "grijs": 19}
MERCATOR_HALF = math.pi * 6378137
LIMIT = threading.Semaphore(4)


def tile_layout(
    provider: str, bounds: list[float], size: list[int], crs: CRS
) -> list[dict]:
    """Place visible Web Mercator tiles in the projected analysis map."""
    if provider not in MAX_LEVEL or len(bounds) != 4 or len(size) != 2:
        raise ValueError("Ongeldige kaartachtergrond.")
    left, bottom, right, top = map(float, bounds)
    width, height = map(int, size)
    if not all(map(math.isfinite, (left, bottom, right, top))) or not (
        left < right and bottom < top and 0 < width <= 8192 and 0 < height <= 8192
    ):
        raise ValueError("Ongeldige kaartuitsnede.")

    to_mercator = Transformer.from_crs(crs, 3857, always_xy=True)
    west, south, east, north = to_mercator.transform_bounds(
        left, bottom, right, top, densify_pts=7, errcheck=True
    )
    resolution = max((east - west) / width, (north - south) / height)
    if not math.isfinite(resolution) or resolution <= 0:
        return []
    world = 2 * MERCATOR_HALF
    level = max(
        0, min(MAX_LEVEL[provider], math.ceil(math.log2(world / (256 * resolution))))
    )
    count = 2**level
    span = world / count
    xmin = max(0, math.floor((west + MERCATOR_HALF) / span))
    xmax = min(count - 1, math.ceil((east + MERCATOR_HALF) / span) - 1)
    ymin = max(0, math.floor((MERCATOR_HALF - north) / span))
    ymax = min(count - 1, math.ceil((MERCATOR_HALF - south) / span) - 1)

    to_map = Transformer.from_crs(3857, crs, always_xy=True)
    tiles = []
    for y in range(ymin, ymax + 1):
        for x in range(xmin, xmax + 1):
            tile_left = x * span - MERCATOR_HALF
            tile_top = MERCATOR_HALF - y * span
            px, py = to_map.transform(
                [tile_left, tile_left + span, tile_left],
                [tile_top, tile_top, tile_top - span],
                errcheck=True,
            )
            tiles.append(
                {"z": level, "x": x, "y": y, "corners": list(zip(px, py, strict=True))}
            )
    return tiles


def tile(cache: Path, provider: str, level: int, x: int, y: int) -> tuple[bytes, str]:
    """Lees een OSM- of PDOK-tegel; download geen tegels buiten de kaartvraag."""
    if provider not in SOURCES or not (
        0 <= level <= MAX_LEVEL[provider] and 0 <= x < 2**level and 0 <= y < 2**level
    ):
        raise ValueError("Ongeldige kaarttegel.")
    target = cache / provider / str(level) / str(x) / f"{y}.tile"
    lifetime = 86400 if provider == "aerial" else 7 * 86400
    with LIMIT:
        if not target.exists() or time.time() - target.stat().st_mtime > lifetime:
            response = requests.get(
                SOURCES[provider].format(z=level, x=x, y=y),
                timeout=20,
                headers={
                    "User-Agent": "Waterlagen-RunMaken/1.0 (+https://d2hydro.github.io/waterlagen/)",
                    "Referer": "https://d2hydro.github.io/waterlagen/",
                },
            )
            response.raise_for_status()
            content = response.content
            if not response.headers.get("Content-Type", "").startswith(
                "image/"
            ) or not content.startswith((b"\x89PNG", b"\xff\xd8")):
                raise ValueError("Kaartbron gaf geen afbeelding.")
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_suffix(f".{threading.get_ident()}.tmp")
            try:
                temporary.write_bytes(content)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        content = target.read_bytes()
    return content, "image/png" if content.startswith(b"\x89PNG") else "image/jpeg"
