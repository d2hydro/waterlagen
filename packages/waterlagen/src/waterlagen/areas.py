"""Shared input selections; areas never clip production outputs."""

import hashlib
import math
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from pathlib import Path

import geopandas as gpd
import pyogrio
from shapely.geometry import Polygon, box
from shapely.geometry.base import BaseGeometry

from waterlagen._crs import same_crs
from waterlagen._geopandas import read_file
from waterlagen._sources import SourcePreparation
from waterlagen.administratieve_gebieden import (
    DEFAULT_BESTUURLIJKE_GEBIEDEN_YEAR,
    bestuurlijke_gebieden_path,
    download_bestuurlijke_gebieden,
    download_waterschapsgrenzen,
    normaliseer_waterschapsgrenzen,
    read_landsgrens,
    read_waterschapsgrenzen_layer,
)
from waterlagen.administratieve_gebieden.download import WATERSCHAPSGRENZEN_FILENAME
from waterlagen.datastore import DataStore
from waterlagen.settings import settings
from waterlagen.source_provenance import SourceOrigin

# Fixed RD polygons, independent of product, resolution and tile size.
NAMED_AREAS: dict[str, Polygon] = {
    "alkmaar": Polygon(
        [(105000, 510000), (115000, 510000), (115000, 520000), (105000, 520000)]
    ),
    # One square kilometre around the centre, inside a single 5 km and 10 km tile.
    "alkmaar_centrum": Polygon(
        [(111250, 515750), (112250, 515750), (112250, 516750), (111250, 516750)]
    ),
}
NAMED_AREAS_CRS = "EPSG:28992"


class Area(StrEnum):
    """Built-in names retained for Python callers."""

    nederland = "nederland"
    alkmaar = "alkmaar"
    alkmaar_centrum = "alkmaar_centrum"


@dataclass(frozen=True)
class ProductionArea:
    """Resolved input selection in the configured project CRS."""

    value: str
    geometry: BaseGeometry
    crs: str
    boundary_path: Path | None = None
    boundary_layer: str | None = None

    @property
    def identity(self) -> dict[str, str]:
        """Stable run identity, including the actual boundary and CRS."""
        return {
            "name": self.value,
            "crs": self.crs,
            "sha256": hashlib.sha256(self.geometry.normalize().wkb).hexdigest(),
        }


def area_from_bounds(bounds: Sequence[float]) -> ProductionArea:
    """Create a rectangular input selection without performing I/O.

    Parameters
    ----------
    bounds : sequence of float
        Four finite coordinates: xmin, ymin, xmax, ymax, in ``settings.crs``.
        Both maximum coordinates must exceed their minimum.

    Returns
    -------
    ProductionArea
        Bbox polygon with a canonical coordinate-based name. The selection
        does not clip production outputs or change their grids.

    Raises
    ------
    ValueError
        If the coordinates do not describe a finite, nonempty rectangle.
    """
    if len(bounds) != 4:
        raise ValueError("Bounds vereisen vier getallen: xmin ymin xmax ymax")
    try:
        coordinates = tuple(float(value) for value in bounds)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("Bounds moeten eindige getallen zijn") from error
    if not all(math.isfinite(value) for value in coordinates):
        raise ValueError("Bounds moeten eindige getallen zijn")
    coordinates = tuple(0.0 if value == 0 else value for value in coordinates)
    xmin, ymin, xmax, ymax = coordinates
    if xmin >= xmax or ymin >= ymax:
        raise ValueError("Bounds vereisen xmin < xmax en ymin < ymax")
    parts = []
    for value in coordinates:
        # Decimal preserves the shortest round-trippable float representation,
        # while fixed notation keeps names independent of exponent spelling.
        part = format(Decimal(str(value)), "f") if value != 0 else "0"
        if "." in part:
            part = part.rstrip("0").rstrip(".")
        parts.append(part)
    return ProductionArea("_".join(parts), box(*coordinates), settings.crs)


def area_file_layers(path: Path) -> list[str]:
    """List polygon layers in a local GeoPackage or GeoJSON.

    Parameters
    ----------
    path : pathlib.Path
        Existing local GeoPackage or GeoJSON file.

    Returns
    -------
    list of str
        Polygon layers, including layers whose geometry type is unspecified.
    """
    if path.suffix.lower() not in {".gpkg", ".geojson", ".json"}:
        raise ValueError("Kies een GeoPackage (.gpkg) of GeoJSON (.geojson).")
    if not path.is_file():
        raise ValueError(f"Polygoonbestand bestaat niet: {path}")
    try:
        layers = pyogrio.list_layers(path)
    except (pyogrio.errors.DataSourceError, OSError) as error:
        raise ValueError(f"Kan polygoonbestand niet lezen: {path}") from error
    names = [
        str(name)
        for name, kind in layers
        if kind and ("Polygon" in kind or kind == "Unknown")
    ]
    if not names:
        raise ValueError("Het bestand bevat geen polygoonlaag.")
    return names


def _polygon_name(geometry: BaseGeometry) -> str:
    digest = hashlib.sha256(geometry.normalize().wkb).hexdigest()
    return f"polygoon_{digest[:16]}"


def area_from_file(path: Path, *, layer: str | None = None) -> ProductionArea:
    """Read polygons as an input selection, preserving holes and separate parts.

    Parameters
    ----------
    path : pathlib.Path
        Local GeoPackage or GeoJSON. A CRS must be present.
    layer : str, optional
        Polygon layer; required when the file has multiple polygon layers.

    Returns
    -------
    ProductionArea
        Union of all polygons in the layer, transformed to ``settings.crs``.
        The geometry determines the stable area name. Outputs are not clipped.

    Raises
    ------
    ValueError
        If the file, layer, CRS or polygon geometry is missing or invalid.
    """
    names = area_file_layers(path)
    if layer is None:
        if len(names) != 1:
            raise ValueError(
                "Het bestand bevat meerdere polygoonlagen. Kies een laag met --area-layer."
            )
        layer = names[0]
    if layer not in names:
        raise ValueError(f"Polygoonlaag niet gevonden: {layer}")
    try:
        frame = read_file(path, layer=layer)
    except (
        pyogrio.errors.DataSourceError,
        pyogrio.errors.DataLayerError,
        OSError,
    ) as error:
        raise ValueError(f"Kan polygoonlaag niet lezen: {layer}") from error
    if frame.empty or frame.geometry.isna().any() or frame.geometry.is_empty.any():
        raise ValueError(
            "De gebiedslaag bevat geen polygonen of heeft lege geometrieën."
        )
    if (
        not frame.geom_type.isin(["Polygon", "MultiPolygon"]).all()
        or not frame.is_valid.all()
    ):
        raise ValueError("De gebiedslaag moet uitsluitend geldige polygonen bevatten.")
    if frame.crs is None:
        raise ValueError(
            "De gebiedslaag heeft geen CRS. Geef het CRS op in het bronbestand."
        )
    if not same_crs(frame.crs, settings.crs):
        frame = frame.to_crs(settings.crs)
    geometry = frame.geometry.union_all()
    if not geometry.is_valid or geometry.is_empty:
        raise ValueError("De gebiedslaag vormt geen geldig gebied in het project-CRS.")
    return ProductionArea(
        _polygon_name(geometry), geometry, settings.crs, path.resolve(), layer
    )


def parse_authority_codes(value: str) -> tuple[str, ...]:
    """Read one or more comma-separated water authority codes.

    Parameters
    ----------
    value : str
        Numeric codes, for example "12,13".

    Returns
    -------
    tuple of str
        Unique codes in numeric order.
    """
    parts = [part.strip() for part in value.split(",")]
    if any(not part.isascii() or not part.isdigit() for part in parts):
        raise ValueError("Gebruik waterschapscodes met komma's, bijvoorbeeld 12,13.")
    return tuple(sorted({str(int(part)) for part in parts}, key=int))


def area_authority_codes(value: str | Area | ProductionArea) -> tuple[str, ...]:
    """Return the selected authorities, or an empty tuple for another area.

    Parameters
    ----------
    value : str or Area or ProductionArea
        A supported production area.

    Returns
    -------
    tuple of str
        Unique selected authority codes in numeric order.
    """
    name = area_name(value)
    if name.startswith("waterschappen_"):
        return parse_authority_codes(
            name.removeprefix("waterschappen_").replace("_", ",")
        )
    if name.startswith("waterschap_"):
        return parse_authority_codes(name.removeprefix("waterschap_"))
    return ()


def area_name(value: str | Area | ProductionArea) -> str:
    """Validate a known name, authority code or constructed selection without I/O."""
    name = value.value if isinstance(value, ProductionArea) else str(value)
    if name in {"nederland", *NAMED_AREAS}:
        return name
    if isinstance(value, ProductionArea) and not value.geometry.is_empty:
        if (
            value.geometry.geom_type in {"Polygon", "MultiPolygon"}
            and value.geometry.is_valid
            and name == _polygon_name(value.geometry)
        ):
            return name
        rectangle = area_from_bounds(value.geometry.bounds)
        if name == rectangle.value and value.geometry.equals(rectangle.geometry):
            return name
    codes_text = name.removeprefix("waterschap_")
    if name.startswith("waterschappen_"):
        codes_text = name.removeprefix("waterschappen_").replace("_", ",")
    try:
        codes = parse_authority_codes(codes_text)
    except ValueError:
        raise ValueError(
            f"Onbekend gebied: {name}; kies nederland, {', '.join(NAMED_AREAS)} "
            "of waterschapscodes met komma's, bijvoorbeeld 12,13."
        ) from None
    if len(codes) == 1:
        return f"waterschap_{codes[0]}"
    return "waterschappen_" + "_".join(codes)


def resolve_area(
    area: str | Area | ProductionArea, store: DataStore, preparation: SourcePreparation
) -> ProductionArea:
    """Resolve a shared input selection, preparing its boundary when needed.

    Parameters
    ----------
    area : str or Area or ProductionArea
        Named polygon, Nederland, comma-separated water authority codes, or a rectangle made
        with ``area_from_bounds`` or polygon selection from ``area_from_file``.
    store : DataStore
        Source cache locations.
    preparation : SourcePreparation
        Reuse, refresh and offline policy.

    Returns
    -------
    ProductionArea
        Nonempty polygon geometry in ``settings.crs``.
    """
    if isinstance(area, ProductionArea):
        area_name(area)
        if (
            area.geometry.is_empty
            or not area.geometry.is_valid
            or area.geometry.geom_type not in {"Polygon", "MultiPolygon"}
        ):
            raise ValueError("Gebied heeft geen geldige vlakgeometrie")
        if not same_crs(area.crs, settings.crs):
            raise ValueError("Gebieds-CRS verschilt van project-CRS")
        return ProductionArea(
            area_name(area),
            area.geometry,
            settings.crs,
            area.boundary_path,
            area.boundary_layer,
        )
    name = area_name(area)
    path = None
    if name in NAMED_AREAS:
        frame = gpd.GeoDataFrame(geometry=[NAMED_AREAS[name]], crs=NAMED_AREAS_CRS)
    elif name == "nederland":
        path = ensure_land_boundary(store, preparation)
        frame = read_landsgrens(path=path)
    else:
        path = store.administratieve_gebieden_dir / WATERSCHAPSGRENZEN_FILENAME
        preparation.ensure(
            path,
            lambda: download_waterschapsgrenzen(
                download_dir=path.parent, overwrite=preparation.refresh, progress=False
            ),
            origin=SourceOrigin(source="Waterschapsgrenzen", supplier="PDOK"),
        )
        frame = normaliseer_waterschapsgrenzen(read_waterschapsgrenzen_layer(path=path))
        codes = area_authority_codes(name)
        missing = set(codes) - set(frame.waterbeheercode)
        if missing:
            raise ValueError(
                f"Geen gebied gevonden voor waterschapscode(s): {', '.join(sorted(missing, key=int))}"
            )
        # Voeg alleen de gekozen vlakken samen; behoud losse delen en gaten.
        frame = frame.loc[frame.waterbeheercode.isin(codes)]
    if frame.empty or frame.crs is None:
        raise ValueError(f"Geen gebied met geldig CRS gevonden: {name}")
    if not same_crs(frame.crs, settings.crs):
        frame = frame.to_crs(settings.crs)
    geometry = frame.geometry.make_valid().union_all()
    if geometry.is_empty or geometry.geom_type not in {"Polygon", "MultiPolygon"}:
        raise ValueError(f"Gebied heeft geen geldige vlakgeometrie: {name}")
    return ProductionArea(name, geometry, settings.crs, path)


def ensure_land_boundary(store: DataStore, preparation: SourcePreparation) -> Path:
    """Ensure the boundary needed by national raster grids and diagnostics."""
    year = DEFAULT_BESTUURLIJKE_GEBIEDEN_YEAR
    path = bestuurlijke_gebieden_path(
        year, download_dir=store.administratieve_gebieden_dir
    )
    return preparation.ensure(
        path,
        lambda: download_bestuurlijke_gebieden(
            year,
            download_dir=path.parent,
            overwrite=preparation.refresh,
            progress=False,
        ),
        origin=SourceOrigin(
            source="Bestuurlijke Gebieden", supplier="PDOK", version=str(year)
        ),
    )


def resolve_workers(workers: int | None, default: int) -> int:
    """Resolve an optional CLI override; reject non-positive worker counts."""
    value = default if workers is None else workers
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("workers must be a positive integer")
    return value


def select_area_tiles(
    tiles: gpd.GeoDataFrame, area: Area | ProductionArea
) -> gpd.GeoDataFrame:
    """Select complete intersecting cores; never clip or shift the raster grid."""
    if tiles.empty or tiles.tile_id.duplicated().any():
        raise ValueError("Tile index must be nonempty with unique tile IDs")
    if isinstance(area, ProductionArea):
        if not same_crs(tiles.crs, area.crs):
            raise ValueError("Tegel-CRS verschilt van gebieds-CRS")
        geometry = area.geometry
    elif Area(area) == Area.nederland:
        return tiles.sort_values(["ymin", "xmin"]).reset_index(drop=True)
    else:
        geometry = (
            gpd.GeoSeries([NAMED_AREAS[str(area)]], crs=NAMED_AREAS_CRS)
            .to_crs(tiles.crs)
            .iloc[0]
        )
    selected = tiles.loc[
        tiles.geometry.intersects(geometry) & ~tiles.geometry.touches(geometry)
    ]
    if selected.empty:
        raise ValueError("Rooster bevat geen tegels in het geselecteerde gebied")
    return selected.sort_values(["ymin", "xmin"]).reset_index(drop=True)
