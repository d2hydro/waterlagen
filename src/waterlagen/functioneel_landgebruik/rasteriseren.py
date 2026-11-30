"""Teken een bronlaag in het raster; latere lagen overschrijven eerdere lagen."""

from collections import defaultdict

import geopandas as gpd
import numpy as np
import shapely
from affine import Affine
from rasterio import enums, features
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry


def rasterize_features(
    raster: np.ndarray,
    data: gpd.GeoDataFrame,
    transform: Affine,
    *,
    value_column: str = "code",
    all_touched: bool = True,
) -> np.ndarray:
    """Rasterize features in place, including explicit NoData codes.

    Parameters
    ----------
    raster : numpy.ndarray
        Existing raster; intersecting cells are overwritten in source row order.
    data : geopandas.GeoDataFrame
        Geometry and class codes. Missing codes and empty geometries are skipped.
        An explicit code 0 is written, clearing previous land use in those cells.
    transform : affine.Affine
        Transform of the supplied raster.
    value_column : str, optional
        Name of the column containing numeric class codes.
    all_touched : bool, optional
        Include every cell touched by a geometry, by default True.

    Returns
    -------
    numpy.ndarray
        The supplied array, modified in place.
    """
    if data.empty:
        return raster

    valid = data.dropna(subset=[value_column, "geometry"])
    if valid.empty:
        return raster

    shapes: list[tuple[BaseGeometry, int]] = [
        (geometry, int(code))
        for geometry, code in zip(valid.geometry, valid[value_column], strict=True)
        if not geometry.is_empty
    ]
    if not shapes:
        return raster

    features.rasterize(
        shapes,
        out=raster,
        transform=transform,
        all_touched=all_touched,
        merge_alg=enums.MergeAlg.replace,
    )
    return raster


def _area_winner(
    cell: Polygon,
    tree: shapely.STRtree,
    geometries: np.ndarray,
    codes: np.ndarray,
    highest_touched: int,
) -> int:
    """Choose the largest covered area per code, counting overlaps once."""
    parts: dict[int, list[BaseGeometry]] = defaultdict(list)
    for index in tree.query(cell):
        geometry = geometries[index]
        if not geometry.is_valid:
            geometry = shapely.make_valid(geometry)
        clipped = cell.intersection(geometry)
        if clipped.area > 0:
            parts[int(codes[index])].append(clipped)
    best = (0.0, highest_touched)
    for code, pieces in parts.items():
        area = pieces[0].area if len(pieces) == 1 else shapely.union_all(pieces).area
        best = max(best, (area, code))
    return best[1]


def rasterize_roads(
    raster: np.ndarray, roads: gpd.GeoDataFrame, transform: Affine
) -> np.ndarray:
    """Burn all touched road cells, resolving competing codes by centre then area."""
    roads = roads.dropna(subset=["code", "geometry"])
    roads = roads.loc[~roads.geometry.is_empty].sort_values("code")
    if roads["code"].nunique() < 2:
        return rasterize_features(raster, roads, transform)

    # Opposite burn orders give the lowest and highest touched code at each cell.
    lowest = raster.copy()
    rasterize_features(lowest, roads.iloc[::-1], transform)
    rasterize_features(raster, roads, transform)
    rows, cols = np.nonzero(lowest != raster)
    if not rows.size:
        return raster

    geometries = roads.geometry.to_numpy()
    codes = roads["code"].to_numpy()
    tree = shapely.STRtree(geometries)
    x, y = transform * (cols + 0.5, rows + 0.5)
    centres = shapely.points(x, y)
    point_ids, road_ids = tree.query(centres, predicate="intersects")
    centre_codes = np.full(rows.size, -1, dtype=np.int16)
    centre_codes[point_ids] = codes[road_ids]
    boundary = ~shapely.contains(geometries[road_ids], centres[point_ids])
    ambiguous = boundary | (codes[road_ids] != centre_codes[point_ids])
    centre_codes[point_ids[ambiguous]] = -1

    clear = centre_codes >= 0
    raster[rows[clear], cols[clear]] = centre_codes[clear]
    for row, col in zip(rows[~clear], cols[~clear], strict=True):
        cell = Polygon(
            [
                transform * (col, row),
                transform * (col + 1, row),
                transform * (col + 1, row + 1),
                transform * (col, row + 1),
            ]
        )
        raster[row, col] = _area_winner(
            cell, tree, geometries, codes, int(raster[row, col])
        )
    return raster
