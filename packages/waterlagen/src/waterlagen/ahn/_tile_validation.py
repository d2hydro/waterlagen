"""Validate AHN terrain TIFFs once per file and sidecar identity."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from math import isfinite
from pathlib import Path

import numpy as np
import rasterio
from affine import Affine
from rasterio.enums import MaskFlags
from rasterio.errors import RasterioError

from waterlagen._crs import same_crs
from waterlagen.ahn.gti import HeightBand, IndexSheet, raster_files, snapshot_files
from waterlagen.logger import get_logger
from waterlagen.raster.grid import RasterGrid

logger = get_logger(__name__)

# Bump when validation rules or the stored metadata change.
VALIDATION_VERSION = 2
Bounds = tuple[float, float, float, float]


class InvalidTile(ValueError):
    """The TIFF cannot be used as an AHN terrain source."""


class InvalidGrid(InvalidTile):
    """The tile grid does not match the terrain product."""


@dataclass(frozen=True)
class TileValidation:
    """The grid, height band and normalization facts observed during validation."""

    path: Path
    identities: dict[str, dict[str, object]]
    grid: RasterGrid
    band: HeightBand
    explicit_mask: bool
    needs_cleanup: bool

    def index_sheet(
        self,
        name: str,
        location: str,
        generation: int,
        *,
        download_url: str | None = None,
        opaque: bool = True,
    ) -> IndexSheet:
        """Describe the validated tile for a GTI without reading the TIFF."""
        identity = self.identities[str(self.path)]
        size, modified_ns = identity["size"], identity["mtime_ns"]
        assert isinstance(size, int) and isinstance(modified_ns, int)
        return IndexSheet(
            self.path,
            self.grid,
            self.band,
            name,
            location,
            generation,
            download_url,
            opaque,
            self.explicit_mask,
            size,
            modified_ns,
        )


def _check_kilometer_grid(
    path: Path, grid: RasterGrid, expected: Bounds | None
) -> None:
    if expected is not None and (grid.resolution != 0.5 or grid.bounds != expected):
        raise InvalidGrid(
            f"AHN-tegel heeft onjuiste RD-kilometergrenzen of rasterindeling: {path}"
        )


def tile_identity(path: Path) -> dict[str, dict[str, object]]:
    """Record the same files and sidecars as the pinned production selection."""
    return snapshot_files([], raster_files(path))


def validate_tile(path: Path, expected: Bounds | None = None) -> TileValidation:
    """Read every full-resolution data block and any explicit mask."""
    path = path.resolve()
    identities = tile_identity(path)
    if identities[str(path)].get("exists") is False:
        raise FileNotFoundError(path)

    logger.info("AHN-tegel volledig controleren: %s", path)
    try:
        with rasterio.open(path) as source:
            transform = source.transform
            if (
                source.driver != "GTiff"
                or source.count != 1
                or source.width <= 0
                or source.height <= 0
                or not (isfinite(transform.a) and transform.a > 0)
                or (transform.b, transform.d, transform.e) != (0, 0, -transform.a)
                or not (isfinite(transform.c) and isfinite(transform.f))
                or source.crs is None
                or not (
                    source.crs.to_epsg() == 7415 or same_crs(source.crs, "EPSG:28992")
                )
            ):
                raise InvalidGrid(
                    f"AHN-tegel heeft onjuiste RD-rasterindeling of CRS: {path}"
                )
            band = HeightBand.from_raster(source)
            if (
                np.dtype(band.dtype).kind not in "iuf"
                or not isfinite(band.scale)
                or band.scale == 0
                or not isfinite(band.offset)
            ):
                raise InvalidTile(f"AHN-tegel heeft onbruikbare hoogtecodering: {path}")
            grid = RasterGrid(
                tuple(source.bounds),
                transform.a,
                source.crs.to_string(),
                source.width,
                source.height,
                transform,
            )
            explicit_mask = bool(
                set(source.mask_flag_enums[0]) - {MaskFlags.nodata, MaskFlags.all_valid}
            )
            needs_cleanup = (
                explicit_mask or band.nodata is None or not isfinite(band.nodata)
            )
            _check_kilometer_grid(path, grid, expected)
            floating = np.issubdtype(band.dtype, np.floating)
            for _, window in source.block_windows(1):
                values = source.read(1, window=window)
                if explicit_mask:
                    source.read_masks(1, window=window)
                if floating and not needs_cleanup and not np.isfinite(values).all():
                    needs_cleanup = True
    except (OSError, RasterioError) as error:
        raise InvalidTile(f"AHN-tegel is onleesbaar: {path}: {error}") from error

    if tile_identity(path) != identities:
        raise InvalidTile(f"AHN-tegel is gewijzigd tijdens validatie: {path}")
    return TileValidation(path, identities, grid, band, explicit_mask, needs_cleanup)


class TileValidationCache:
    """Persist proof beside the editable GTIs, including metadata they omit."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def validate(self, path: Path, expected: Bounds | None = None) -> TileValidation:
        """Reuse matching proof or fully validate the current file."""
        path = path.resolve()
        identities = tile_identity(path)
        if identities[str(path)].get("exists") is False:
            raise FileNotFoundError(path)
        row = self.connection.execute(
            "SELECT identity, metadata FROM tegel WHERE path = ? AND version = ?",
            (str(path), VALIDATION_VERSION),
        ).fetchone()
        if row is not None and json.loads(row[0]) == identities:
            metadata = json.loads(row[1])
            grid = metadata["grid"]
            grid["bounds"] = tuple(grid["bounds"])
            grid["transform"] = Affine(*grid["transform"])
            tile = TileValidation(
                path,
                identities,
                RasterGrid(**grid),
                HeightBand(**metadata["band"]),
                metadata["explicit_mask"],
                metadata["needs_cleanup"],
            )
            _check_kilometer_grid(path, tile.grid, expected)
            return tile
        tile = validate_tile(path, expected)
        self.record(tile)
        return tile

    def record(self, tile: TileValidation) -> None:
        """Save the facts tied to the exact identity observed by validation."""
        metadata = {
            "grid": asdict(tile.grid) | {"transform": list(tile.grid.transform)[:6]},
            "band": asdict(tile.band),
            "explicit_mask": tile.explicit_mask,
            "needs_cleanup": tile.needs_cleanup,
        }
        self.connection.execute(
            "INSERT OR REPLACE INTO tegel (path, version, identity, metadata) "
            "VALUES (?, ?, ?, ?)",
            (
                str(tile.path),
                VALIDATION_VERSION,
                json.dumps(tile.identities),
                json.dumps(metadata),
            ),
        )

    def normalized_path(self, key: str) -> Path | None:
        """Find a prepared copy with unchanged file and sidecar identities."""
        row = self.connection.execute(
            "SELECT path, identity FROM normalisatie WHERE key = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        path = Path(row[0])
        identities = tile_identity(path)
        if identities[str(path)].get(
            "exists"
        ) is not False and identities == json.loads(row[1]):
            return path
        return None

    def record_normalization(self, key: str, path: Path) -> None:
        """Remember the file identities of a successfully prepared copy."""
        self.connection.execute(
            "INSERT OR REPLACE INTO normalisatie (key, path, identity) VALUES (?, ?, ?)",
            (key, str(path), json.dumps(tile_identity(path))),
        )


@contextmanager
def open_validation_cache(cache: Path) -> Iterator[TileValidationCache]:
    """Open the shared register, with short transactions for independent runs."""
    cache.mkdir(parents=True, exist_ok=True)
    with closing(
        sqlite3.connect(
            cache / "ahn-tegelvalidatie.sqlite3", timeout=30, isolation_level=None
        )
    ) as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS tegel ("
            "path TEXT PRIMARY KEY, version INTEGER NOT NULL, "
            "identity TEXT NOT NULL, metadata TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS normalisatie ("
            "key TEXT PRIMARY KEY, path TEXT NOT NULL, identity TEXT NOT NULL)"
        )
        yield TileValidationCache(connection)
