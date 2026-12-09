"""Read the production's tile cores as a single D8 grid, including donor patches."""

from collections import defaultdict, deque
from contextlib import ExitStack
from functools import lru_cache
from math import floor

import numpy as np
import pyogrio
import rasterio
from rasterio.features import rasterize, shapes
from rasterio.transform import from_origin
from rasterio.windows import Window
from shapely import union_all
from shapely.geometry import Point, box, shape
from shapely.geometry.base import BaseGeometry

from waterlagen._geopandas import read_file

from .upstream_network import CompletedRun

BLOCK = 128
NAMES = ("hydroobject_segment", "subcatchments", "ldd")
# Look at each neighbour and check its PCRaster direction towards this cell.
NEIGHBOURS = [
    (dr, dc, 5 + 3 * dr - dc) for dr in (-1, 0, 1) for dc in (-1, 0, 1) if dr or dc
]


class NoTargetCell(ValueError):
    """The selected segment owns no suitable raster target at the chosen location."""


class RunGrid(ExitStack):
    """Provide one owner per grid cell across buffered and corrected tile rasters."""

    def __init__(self, run: CompletedRun) -> None:
        super().__init__()
        self.run = run
        self.res = run.resolution
        self.left, _, _, self.top = run.tiles.total_bounds
        self.open_rasters: dict[tuple[str, str], rasterio.io.DatasetReader] = {}
        # Caches are per analysis and released when files are closed.
        self.block = lru_cache(maxsize=160)(self._block)
        self.callback(self.block.cache_clear)
        control = run.path / "controle.gpkg"
        self.donors = None
        if (
            control.exists()
            and "aanvulling_buurtegels" in pyogrio.list_layers(control)[:, 0]
        ):
            self.donors = read_file(
                control, layer="aanvulling_buurtegels", columns=["bron_tegel"]
            ).to_crs(run.network.crs)

    def xy(self, row: int, col: int) -> Point:
        return Point(
            self.left + (col + 0.5) * self.res, self.top - (row + 0.5) * self.res
        )

    def index(self, pt: Point) -> tuple[int, int]:
        return floor((self.top - pt.y) / self.res), floor((pt.x - self.left) / self.res)

    def transform(self, br: int, bc: int):
        return from_origin(
            self.left + bc * BLOCK * self.res,
            self.top - br * BLOCK * self.res,
            self.res,
            self.res,
        )

    def _dataset(self, tile: str, name: str):
        key = (tile, name)
        if key not in self.open_rasters:
            path = self.run.tile_dir / tile / (name + ".tif")
            ds = self.enter_context(rasterio.open(path))
            t = ds.transform
            if (
                ds.crs != self.run.network.crs
                or not t.is_rectilinear
                or not np.allclose([t.a, t.e, t.b, t.d], [self.res, -self.res, 0, 0])
                or any(
                    abs(v - round(v)) > 1e-6
                    for v in ((t.c - self.left) / self.res, (self.top - t.f) / self.res)
                )
            ):
                raise ValueError(
                    f"Tegelraster heeft afwijkend CRS of rasteruitlijning: {path}"
                )
            ref = self.open_rasters.get((tile, NAMES[0]))
            if ref and (ds.transform != ref.transform or ds.shape != ref.shape):
                raise ValueError(f"Tegelrasters verschillen in omvang: {path}")
            self.open_rasters[key] = ds
        return self.open_rasters[key]

    def _block(self, br: int, bc: int) -> np.ndarray:
        transform = self.transform(br, bc)
        x, y = transform.c, transform.f
        bounds = box(x, y - BLOCK * self.res, x + BLOCK * self.res, y)
        result = np.zeros((3, BLOCK, BLOCK), dtype=np.int32)
        owners = [
            (str(i), self.run.tiles.geometry.iloc[pos])
            for pos in self.run.tiles.sindex.query(bounds, predicate="intersects")
            for i in [self.run.tiles.index[pos]]
        ]
        if self.donors is not None:
            donors = self.donors.iloc[
                self.donors.sindex.query(bounds, predicate="intersects")
            ]
            owners.extend(zip(donors.bron_tegel, donors.geometry, strict=True))
        for tile, geometry in owners:
            if not geometry.intersection(bounds).area:
                continue
            mask = rasterize(
                [(geometry, 1)], out_shape=(BLOCK, BLOCK), transform=transform
            ).astype(bool)
            for layer, name in enumerate(NAMES):
                ds = self._dataset(tile, name)
                row, col = ds.index(x + self.res / 2, y - self.res / 2)
                window = Window(col, row, BLOCK, BLOCK)
                read = ds.read(1, window=window, boundless=True, masked=True).filled(0)
                result[layer, mask] = read[mask]
        return result

    def values(self, row: int, col: int) -> np.ndarray:
        return self.block(row // BLOCK, col // BLOCK)[:, row % BLOCK, col % BLOCK]

    def snap(self, segment: int, point: Point, whole: bool) -> Point:
        line = self.run.network.segments.at[segment, "geometry"]
        fid = self.run.network.raster_ids[segment]

        def candidates(anchor: Point):
            row, col = self.index(anchor)
            found = []
            for r in range(row - 2, row + 3):
                for c in range(col - 2, col + 3):
                    pt = self.xy(r, c)
                    distance = anchor.distance(pt)
                    if (
                        distance <= self.run.tolerance + 1e-8
                        and self.values(r, c)[0] == fid
                    ):
                        found.append((distance, r, c, pt))
            return found

        if whole:
            # At a shared endpoint the next segment may own the closest raster cell.
            for station in np.arange(line.length, -self.res, -self.res):
                found = candidates(line.interpolate(max(0, station)))
                if found:
                    return max(found, key=lambda a: (line.project(a[3]), -a[0]))[3]
        else:
            found = candidates(point)
            if found:
                return min(found, key=lambda a: a[:3])[3]
        raise NoTargetCell(
            f"Geen geschikte doelcel voor segment {segment} bij {point.wkt}."
        )

    def local_area(self, segment: int, cell: Point):
        """Trace reverse D8 to the goal, stopping before another unit or channel."""
        fid = self.run.network.raster_ids[segment]
        start = self.index(cell)
        queue = deque([start])
        seen = {start}
        by_block: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
        while queue:
            row, col = queue.popleft()
            by_block[(row // BLOCK, col // BLOCK)].append((row % BLOCK, col % BLOCK))
            for dr, dc, code in NEIGHBOURS:
                r, c = row + dr, col + dc
                if (r, c) in seen:
                    continue
                channel, unit, ldd = self.values(r, c)
                if ldd == code and unit == fid and (channel == 0 or channel == fid):
                    seen.add((r, c))
                    queue.append((r, c))
        pieces: list[BaseGeometry] = []
        for (br, bc), cells in by_block.items():
            mask = np.zeros((BLOCK, BLOCK), dtype=np.uint8)
            rows, cols = zip(*cells, strict=True)
            mask[rows, cols] = 1
            pieces.extend(
                shape(g)
                for g, _ in shapes(
                    mask, mask=mask.astype(bool), transform=self.transform(br, bc)
                )
            )
        return union_all(pieces)
