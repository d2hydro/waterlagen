"""Read AHN publication lists and compare them with the official sheet grids."""

import gzip
import json
import re
import time
import zlib
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from functools import cached_property, lru_cache
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Literal
from urllib.parse import urljoin, urlsplit

import geopandas as gpd
import requests
import shapely
from shapely.geometry import box, shape
from shapely.geometry.base import BaseGeometry

from waterlagen._crs import same_crs
from waterlagen._http import get
from waterlagen.ahn.api_config import AHN6_DTM_URL, AHNService
from waterlagen.logger import get_logger

logger = get_logger(__name__)

DATA = Path(__file__).with_name("bladindex")
BASE_URL = "https://basisdata.nl/hwh-portal/20230609_tmp/links/nationaal/Nederland/"
PDOK_URL = "https://service.pdok.nl/rws/ahn/atom/downloads/dtm_05m/kaartbladindex.json"
MAX_AGE = 24 * 3600
AHNVersion = Literal[4, 5, 6]
_refresh_lock = Lock()


class Product(StrEnum):
    AHN4_TOP = "ahn4-top"
    AHN5_TOP = "ahn5-top"
    AHN4_KM = "ahn4-km"
    AHN5_KM = "ahn5-km"
    AHN6_KM = "ahn6-km"

    @property
    def kilometer(self) -> bool:
        return self.value.endswith("-km")

    @property
    def url(self) -> str:
        if self == Product.AHN4_TOP:
            return PDOK_URL
        suffix = "_KM" if self.kilometer else ""
        return BASE_URL + self.value[:4].upper() + suffix + "_DTM05.json"

    @property
    def filename_pattern(self) -> str:
        return {
            Product.AHN4_TOP: r"M_[A-Z0-9]+",
            Product.AHN5_TOP: r"\d{4}_M_[A-Z0-9]+",
            Product.AHN4_KM: r"AHN4_M_\d+_\d+",
            Product.AHN5_KM: r"AHN5_M_\d+_\d+",
            Product.AHN6_KM: r"AHN6_\d{4}_M_\d+_\d+",
        }[self]


FIXED: dict[AHNVersion, Product] = {
    4: Product.AHN4_TOP,
    5: Product.AHN5_TOP,
    6: Product.AHN6_KM,
}
KILOMETER: dict[AHNVersion, Product] = {
    4: Product.AHN4_KM,
    5: Product.AHN5_KM,
    6: Product.AHN6_KM,
}


def sheet_location(tile: str) -> str:
    """Return the RD coordinate key shared by planning and published filenames."""
    x, y = tile.rsplit("_M_", 1)[-1].split("_")
    return f"{int(x)}_{int(y)}"


def kilometer_bounds(location: str) -> tuple[int, int, int, int]:
    """Return the full raster bounds from the southwest kilometer coordinates."""
    x, y = map(int, location.split("_"))
    return x, y, x + 1000, y + 1000


def _top_location(bounds: tuple[float, float, float, float]) -> str:
    return "_".join(str(round(coordinate)) for coordinate in bounds)


def _date(checked: float) -> str:
    return datetime.fromtimestamp(checked, UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Publication:
    checked: float
    etag: str
    product: Product
    urls: dict[str, str]
    locations: dict[str, str]

    @cached_property
    def by_location(self) -> dict[str, str]:
        """Index the newest published survey for each RD location."""
        return {self.locations[tile]: tile for tile in sorted(self.urls)}

    @property
    def fresh(self) -> bool:
        return 0 <= time.time() - self.checked < MAX_AGE


def _validate(publication: Publication) -> Publication:
    if (
        not isfinite(publication.checked)
        or not 0 < publication.checked <= time.time() + 300
    ):
        raise ValueError("Ongeldige controledatum")
    if not publication.urls or publication.urls.keys() != publication.locations.keys():
        raise ValueError("Lege of onvolledige publicatielijst")
    if not isinstance(publication.etag, str):
        raise ValueError("Ongeldige ETag")
    for tile, url in publication.urls.items():
        parsed = urlsplit(url)
        if (
            not re.fullmatch(publication.product.filename_pattern, tile)
            or parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or Path(parsed.path).name.upper() != tile + ".TIF"
        ):
            raise ValueError(f"Ongeldige publicatie voor {publication.product}: {tile}")
        location = publication.locations[tile]
        if publication.product.kilometer:
            if location != sheet_location(tile) or any(
                value % 1000 for value in kilometer_bounds(location)
            ):
                raise ValueError(f"Ongeldige kilometerlocatie: {tile}")
        else:
            bounds = tuple(map(int, location.split("_")))
            if len(bounds) != 4 or bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
                raise ValueError(f"Ongeldige TOP-locatie: {tile}")
    return publication


@lru_cache(maxsize=15)
def _read(path: Path, modified: int, product: Product) -> Publication:
    data = json.loads(gzip.decompress(path.read_bytes()))
    if path.name == "publicatie-ahn6.json.gz":
        if data["url"] != Product.AHN6_KM.url:
            raise ValueError("Onbekende herkomst van de oude AHN6-publicatielijst")
        names = data["tiles"]
        urls = data.get("urls", {})
        return _validate(
            Publication(
                data["checked"],
                data["etag"],
                product,
                {name: urls.get(name, AHN6_DTM_URL + name + ".TIF") for name in names},
                {name: sheet_location(name) for name in names},
            )
        )
    if data["product"] != product:
        raise ValueError(f"Verkeerd AHN-product: {data['product']}")
    return _validate(
        Publication(
            data["checked"],
            data["etag"],
            product,
            data["urls"],
            data["locations"],
        )
    )


def publication(cache: Path, product: Product = Product.AHN6_KM) -> Publication:
    """Read the most recent validated local or bundled list for a product."""
    candidates = []
    sources = [cache / f"publicatie-{product}.json.gz", DATA / f"{product}.json.gz"]
    if product == Product.AHN6_KM:
        sources.append(cache / "publicatie-ahn6.json.gz")
    for path in sources:
        try:
            candidates.append(_read(path, path.stat().st_mtime_ns, product))
        except FileNotFoundError:
            continue
        except (
            OSError,
            EOFError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            zlib.error,
        ) as error:
            logger.warning("Ongeldige AHN-publicatielijst %s: %s", path, error)
    if not candidates:
        raise FileNotFoundError(f"Geen geldige AHN-publicatielijst voor {product}.")
    return max(candidates, key=lambda item: item.checked)


def parse_publication(
    product: Product,
    url: str,
    data: dict,
    etag: str,
    checked: float,
) -> Publication:
    """Validate publisher metadata and identify each tile by its RD location."""
    if data["type"] != "FeatureCollection" or data["crs"]["properties"]["name"] != (
        "urn:ogc:def:crs:EPSG::28992"
    ):
        raise ValueError(f"Ongeldige RD-bladgrenzen in de lijst voor {product}")
    urls: dict[str, str] = {}
    locations: dict[str, str] = {}
    for feature in data["features"]:
        field = "url" if product == Product.AHN4_TOP else "file"
        tile_url = urljoin(url, feature["properties"][field])
        filename = Path(urlsplit(tile_url).path).name.upper()
        if not filename.endswith(".TIF"):
            raise ValueError(f"Ongeldige tegelnaam voor {product}: {filename}")
        tile = filename[:-4]
        geometry = shape(feature["geometry"])
        if geometry.is_empty or geometry.geom_type not in {"Polygon", "MultiPolygon"}:
            raise ValueError(f"Ongeldige bladgeometrie: {tile}")
        if product.kilometer:
            location = sheet_location(tile)
            if geometry.bounds != kilometer_bounds(location):
                raise ValueError(f"Onjuiste RD-grenzen in publicatielijst: {tile}")
        else:
            location = _top_location(geometry.bounds)
        if tile in urls and (urls[tile] != tile_url or locations[tile] != location):
            raise ValueError(f"Tegenstrijdige publicaties voor {tile}")
        urls[tile] = tile_url
        locations[tile] = location
    return _validate(Publication(checked, etag, product, urls, locations))


def write_publication(target: Path, current: Publication) -> None:
    """Replace a publication cache only after successfully writing it."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_bytes(
            gzip.compress(json.dumps(asdict(current)).encode(), mtime=0)
        )
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def refresh(
    cache: Path,
    progress: Callable[[str], None],
    *,
    product: Product = Product.AHN6_KM,
    force: bool = False,
) -> Publication:
    """Revalidate a product list daily, retaining the last date during outages."""
    with _refresh_lock:
        try:
            previous = publication(cache, product)
        except FileNotFoundError:
            previous = None
        if previous is not None and previous.fresh and not force:
            return previous
        headers = {"If-None-Match": previous.etag} if previous and previous.etag else {}
        try:
            with get(
                product.url, headers=headers, stream=True, timeout=(8, 25)
            ) as response:
                if response.status_code == 304 and previous is not None:
                    current = replace(previous, checked=time.time())
                else:
                    response.raise_for_status()
                    progress("download")
                    current = parse_publication(
                        product,
                        response.url,
                        response.json(),
                        response.headers.get("ETag", ""),
                        time.time(),
                    )
        except (
            requests.RequestException,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ) as error:
            if force or previous is None:
                raise ValueError(
                    f"AHN-publicatielijst voor {product} ophalen mislukt: {error}"
                ) from error
            logger.warning(
                "AHN-publicatielijst voor %s van %s gebruikt na mislukte controle: %s",
                product,
                _date(previous.checked),
                error,
            )
            return previous
        write_publication(cache / f"publicatie-{product}.json.gz", current)
        return current


def available_publication(
    cache: Path,
    product: Product,
    *,
    offline: bool,
    force: bool = False,
) -> Publication:
    """Get the publication stand for a specific product and source policy."""
    if not offline:
        return refresh(cache, lambda _: None, product=product, force=force)
    local = publication(cache, product)
    logger.warning(
        "AHN-publicatielijst voor %s van %s gebruikt (offline)",
        product,
        _date(local.checked),
    )
    return local


@lru_cache(maxsize=2)
def _grid(filename: str) -> gpd.GeoDataFrame:
    return gpd.read_parquet(DATA / filename)


def _selected(filename: str, geometry: BaseGeometry) -> gpd.GeoDataFrame:
    grid = _grid(filename)
    hits = grid.sindex.query(geometry, predicate="intersects")
    candidates = grid.iloc[hits]
    return candidates.loc[~shapely.touches(geometry, candidates.geometry.array)]


def required(geometry: BaseGeometry, product: Product) -> dict[str, str]:
    """Map required unique RD locations to their identifiers on the official grid."""
    if product.kilometer:
        km = _selected("kilometer.parquet", geometry)
        locations = (sheet_location(tile) for tile in km.tile_id)
        return {location: location for location in locations}
    top = _selected("top.parquet", geometry)
    return {
        _top_location(geom.bounds): tile
        for tile, geom in zip(top.tile_id, top.geometry, strict=True)
    }


def tile_geometry(product: Product, location: str) -> BaseGeometry:
    """Return the complete raster footprint for a selected RD location."""
    if product.kilometer:
        return box(*kilometer_bounds(location))
    left, bottom, right, top = map(int, location.split("_"))
    return box(left, bottom, right, top)


def tile_index(
    publication: Publication,
    locations: list[str],
    version: AHNVersion,
) -> gpd.GeoDataFrame:
    """Build the download index for the selected published RD locations."""
    product = publication.product
    field = AHNService(
        service="ahn_pdok" if product == Product.AHN4_TOP else "ahn_nl",
    ).download_url_field(ahn_version=version)
    tiles = [publication.by_location[location] for location in locations]
    names = tiles
    if product == Product.AHN5_TOP:
        # Keep the filenames used by direct downloads of the standard TOP product.
        names = [tile.split("_", 1)[1] for tile in tiles]
    return gpd.GeoDataFrame(
        {field: [publication.urls[tile] for tile in tiles]},
        geometry=[tile_geometry(product, location) for location in locations],
        index=names,
        crs=28992,
    )


def as_rd(geometry: BaseGeometry, crs: str) -> BaseGeometry:
    """Reproject an area to the coordinate system of the AHN sheet grids."""
    if same_crs(crs, "EPSG:28992"):
        return geometry
    return gpd.GeoSeries([geometry], crs=crs).to_crs(28992).iloc[0]


def sheets_for_area(
    geometry: BaseGeometry, crs: str, product: Product
) -> dict[str, str]:
    """Find the unique sheet locations intersecting an area."""
    return required(as_rd(geometry, crs), product)


def missing_sheets_error(
    sheets: Iterable[str], version: AHNVersion | None
) -> ValueError:
    """Report uncovered sheets and the alternative for a fixed generation."""
    source = "AHN" if version is None else f"AHN{version}"
    missing = ", ".join(sorted(set(sheets)))
    message = (
        f"{source} mist benodigde bladen binnen de Nederlandse landsgrens: {missing}."
    )
    if version is not None:
        message += " Kies --ahn-version latest met een nieuwe --run-id."
    return ValueError(message)


def require_full_coverage(
    area: BaseGeometry,
    crs: str,
    footprint: BaseGeometry,
    version: AHNVersion | None,
) -> None:
    """Require the full area to be covered by the union of terrain sheet extents."""
    uncovered = area.difference(footprint)
    if uncovered.area > 0:
        product = Product.AHN6_KM if version is None else FIXED[version]
        missing = sheets_for_area(uncovered, crs, product)
        if missing:
            raise missing_sheets_error(missing.values(), version)
        bounds = ", ".join(
            f"{coordinate:g}" for coordinate in as_rd(uncovered, crs).bounds
        )
        raise missing_sheets_error([f"RD-bereik ({bounds}) zonder bladnummer"], version)


@dataclass(frozen=True)
class SheetCoverage:
    required: dict[str, str]
    publication: Publication

    @cached_property
    def available(self) -> list[str]:
        return sorted(self.required.keys() & self.publication.by_location.keys())

    @cached_property
    def missing(self) -> dict[str, str]:
        return {
            location: self.required[location]
            for location in sorted(
                self.required.keys() - self.publication.by_location.keys()
            )
        }


def coverage(
    cache: Path,
    product: Product,
    needed: dict[str, str],
    *,
    offline: bool,
    force: bool = False,
) -> SheetCoverage:
    """Compare required locations with exactly one publication stand."""
    published = available_publication(cache, product, offline=offline, force=force)
    return SheetCoverage(needed, published)
