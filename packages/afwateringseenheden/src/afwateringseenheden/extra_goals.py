"""Read extra drainage goals and split the prepared primary network at their positions."""

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import shapely
from pyproj import Transformer
from pyproj.exceptions import ProjError
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import substring
from waterlagen._geopandas import read_file
from waterlagen.logger import get_logger
from waterlagen.settings import settings

from .duikers import _frame_identity
from .lines import (
    POSITION_TOLERANCE,
    _puntattributen,
    _to_project_crs,
    _unique_internal_positions,
    connection_end_sides,
)
from .model import connected_segment_groups

logger = get_logger(__name__)
EXTRA_GOALS = "extra_afwateringsdoelen"
EXTRA_GOAL_DISTANCE_M = 2.0
Endpoint = tuple[str, str]
Node = tuple[float, float, int]


@dataclass(frozen=True)
class ExtraGoals:
    """Keep the resolved source selection and validated point geometries together."""

    path: Path
    layer: str
    points: gpd.GeoDataFrame
    sha256: str

    def identity(self) -> dict[str, str]:
        """Identify the selected layer and its FIDs and geometries."""
        return {
            "path": str(self.path),
            "layer": self.layer,
            "sha256": self.sha256,
        }


def extra_goal_layers(path: Path) -> tuple[list[str], bool]:
    """List selectable layers and indicate whether an explicit choice is required."""
    try:
        layers = pyogrio.list_layers(path)
        if path.suffix.casefold() != ".gpkg" or not len(layers):
            raise ValueError(f"{path.name}: kies een GeoPackage met een puntenlaag.")
        if pyogrio.read_info(path, layer=0)["driver"] != "GPKG":
            raise ValueError(f"{path.name}: kies een GeoPackage met een puntenlaag.")
    except (OSError, RuntimeError) as error:
        raise ValueError(f"{path.name}: kan het GeoPackage niet lezen.") from error
    names = [
        name
        for name, kind in layers
        if kind and kind.split()[0] in {"Point", "Unknown"}
    ]
    if not names:
        raise ValueError(f"{path.name}: het GeoPackage bevat geen puntenlaag.")
    return names, len(layers) > 1


def resolve_goal_layer(path: Path, layer: str | None, layer_option: str) -> str:
    """Check the selected layer without reading point geometries."""
    layers, requires_layer = extra_goal_layers(path)
    if layer is None and requires_layer:
        raise ValueError(
            f"{path.name}: kies een puntenlaag met {layer_option} "
            f"({', '.join(layers)})."
        )
    layer = layers[0] if layer is None else layer
    if layer not in layers:
        raise ValueError(f"{path.name}: {layer} is geen puntenlaag.")
    return layer


def read_extra_goals(
    path: Path,
    layer: str | None = None,
    *,
    layer_option: str = "--extra-afwateringsdoelen-laag",
    attributes: tuple[str, ...] = (),
    area: BaseGeometry | None = None,
) -> ExtraGoals:
    """Read an unambiguous GeoPackage point layer and validate its CRS and points."""
    path = path.resolve()
    layer = resolve_goal_layer(path, layer, layer_option)
    label = f"{path.name} · {layer}"
    bounds = None
    if area is not None:
        info = pyogrio.read_info(path, layer=layer)
        if not info["crs"]:
            raise ValueError(f"{label}: het coördinatenstelsel ontbreekt.")
        if info["features"] == 0:
            raise ValueError(f"{label}: de puntenlaag is leeg.")
        # Behoud ook doelen die net over de grens aan een waterloop kunnen liggen.
        area = area.buffer(EXTRA_GOAL_DISTANCE_M)
        if area.is_empty:
            raise ValueError(f"{label}: het gekozen gebied is leeg.")
        transform = Transformer.from_crs(settings.crs, info["crs"], always_xy=True)
        bounds = transform.transform_bounds(*area.bounds)
    try:
        points = read_file(
            path, layer=layer, columns=list(attributes), fid_as_index=True, bbox=bounds
        )
    except (OSError, RuntimeError) as error:
        raise ValueError(f"{label}: kan de puntenlaag niet lezen.") from error
    if points.empty and area is not None:
        projected = points.to_crs(settings.crs)
    else:
        projected = _validated_points(points, label)
    if area is not None:
        shapely.prepare(area)
        inside = shapely.intersects(area, projected.geometry.array)
        points = points.loc[inside].sort_index()
        projected = projected.loc[points.index]
        logger.info(
            "%s: %d punten in het rekengebied inclusief %g m rand.",
            label,
            len(points),
            EXTRA_GOAL_DISTANCE_M,
        )
    if area is not None and projected.empty and layer_option == "--puntenlaag":
        raise ValueError(
            f"{label}: geen punten in het gekozen gebied of binnen 2 m van de grens."
        )
    return ExtraGoals(path, layer, projected, _frame_identity(points.sort_index()))


def _validated_points(points: gpd.GeoDataFrame, label: str) -> gpd.GeoDataFrame:
    if points.crs is None:
        raise ValueError(f"{label}: het coördinatenstelsel ontbreekt.")
    if points.empty:
        raise ValueError(f"{label}: de puntenlaag is leeg.")
    invalid = points.geom_type.ne("Point") | points.geometry.is_empty
    if invalid.any():
        raise ValueError(
            f"{label}: geef een geldig punt op voor FID {points.index[invalid][0]}."
        )
    try:
        projected = _to_project_crs(points, name=label)
    except ProjError as error:
        raise ValueError(
            f"{label}: kan de punten niet omzetten naar {settings.crs}."
        ) from error
    projected.geometry = projected.geometry.force_2d()
    invalid = ~projected.geometry.is_valid
    if invalid.any():
        raise ValueError(
            f"{label}: geef een geldig punt op voor FID {points.index[invalid][0]}."
        )
    return projected


def split_at_extra_goals(
    segments: gpd.GeoDataFrame,
    connections: gpd.GeoDataFrame,
    goals: gpd.GeoDataFrame,
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """Split only the nearest primary segment and retain existing network connections."""
    goals = _validated_points(goals, "Extra afwateringsdoelen")
    lines = segments.set_index("segment_key").geometry
    positions: dict[str, list[float]] = defaultdict(list)
    nodes = None
    # Vraag alle nabije segmenten in één keer op. Behoud ook gelijke afstanden.
    point_ids, line_ids = segments.sindex.query(
        goals.geometry, predicate="dwithin", distance=EXTRA_GOAL_DISTANCE_M, sort=True
    )
    hits, starts, counts = np.unique(point_ids, return_index=True, return_counts=True)
    missing = np.ones(len(goals), dtype=bool)
    missing[hits] = False
    rejected = goals.loc[missing].geometry
    controls = gpd.GeoDataFrame(
        {"bron_fid": rejected.index, "reden": "geen_primaire_waterloop_binnen_2_m"},
        geometry=rejected.reset_index(drop=True),
        crs=segments.crs,
    )
    findings = []
    for pos, start, count in zip(hits, starts, counts, strict=True):
        fid = goals.index[pos]
        point = goals.geometry.iat[pos]
        candidates = segments.iloc[line_ids[start : start + count]]
        distances = candidates.geometry.distance(point)
        nearest = candidates.loc[(distances - distances.min()) <= POSITION_TOLERANCE]
        if len(nearest) == 1:
            key = nearest.segment_key.iloc[0]
            positions[key].append(lines.at[key].project(point))
            continue

        # Equidistant branches only agree when their projections identify one
        # existing node. A crossing or coincident endpoints may be disjoint.
        if nodes is None:
            nodes = _network_nodes(lines, connections)
        common_nodes = set.intersection(
            *(
                _projected_nodes(row.segment_key, row.geometry, point, nodes)
                for row in nearest.itertuples()
            )
        )
        if len(common_nodes) != 1:
            findings.append((fid, "meerdere_even_nabije_waterlopen", point))

    if findings:
        ambiguous = gpd.GeoDataFrame(
            findings, columns=["bron_fid", "reden", "geometry"], crs=segments.crs
        )
        controls = gpd.GeoDataFrame(pd.concat([controls, ambiguous], ignore_index=True))
        controls = (
            controls.set_index("bron_fid")
            .reindex(goals.index[goals.index.isin(controls.bron_fid)])
            .rename_axis("bron_fid")
            .reset_index()
        )
    cuts = {}
    for key, distances in positions.items():
        internal = _unique_internal_positions(
            distances, line_length=lines.at[key].length
        )
        if internal:
            cuts[key] = internal
    logger.info(
        "Knip primaire waterlopen op %s locaties voor %s extra doelen. %s punten vragen controle.",
        sum(map(len, cuts.values())),
        len(goals),
        len(controls),
    )
    if cuts:
        segments, connections = _cut_segments(segments, lines, connections, cuts)
    return segments, connections, controls


def _projected_nodes(
    key: str, line: LineString, point: Point, nodes: dict[Endpoint, set[Node]]
) -> set[Node]:
    position = line.project(point)
    result: set[Node] = set()
    if position <= POSITION_TOLERANCE:
        result.update(nodes.get((key, "begin"), ()))
    if line.length - position <= POSITION_TOLERANCE:
        result.update(nodes.get((key, "eind"), ()))
    return result


def _network_nodes(
    lines: gpd.GeoSeries, connections: gpd.GeoDataFrame
) -> dict[Endpoint, set[Node]]:
    edges = defaultdict(list)
    for row in connections.itertuples(index=False):
        point = row.geometry
        source, target = row.van_segment_key, row.naar_segment_key
        for start in connection_end_sides(lines.at[source], point):
            for end in connection_end_sides(lines.at[target], point):
                edges[point.x, point.y].append(((source, start), (target, end)))
    nodes: dict[Endpoint, set[Node]] = defaultdict(set)
    for (x, y), node_edges in edges.items():
        for component, group in enumerate(connected_segment_groups(node_edges)):
            for endpoint in group:
                nodes[endpoint].add((x, y, component))
    return nodes


def _cut_segments(
    segments: gpd.GeoDataFrame,
    lines: gpd.GeoSeries,
    connections: gpd.GeoDataFrame,
    cuts: dict[str, list[float]],
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    parts = []
    links = []
    replacements: dict[Endpoint, str] = {}
    for record in segments.to_dict("records"):
        key = record["segment_key"]
        if key not in cuts:
            parts.append(record)
            continue
        line = record["geometry"]
        bounds = [0.0, *cuts[key], line.length]
        keys = [f"{key}.{n}" for n in range(1, len(bounds))]
        replacements[key, "begin"] = keys[0]
        replacements[key, "eind"] = keys[-1]
        for n, (start, end) in enumerate(zip(bounds[:-1], bounds[1:], strict=True)):
            part = record | {
                "segment_key": keys[n],
                "geometry": substring(line, start, end),
            }
            for column, outer in (
                ("duiker_knip_start", n == 0),
                ("duiker_knip_eind", n == len(keys) - 1),
            ):
                if column in part:
                    part[column] = bool(part[column]) and outer
            parts.append(part)
        for n, cut in enumerate(cuts[key]):
            links.append(
                {
                    **_puntattributen(None),
                    "van_segment_key": keys[n],
                    "naar_segment_key": keys[n + 1],
                    "van_bron_id": record["bron_id"],
                    "naar_bron_id": record["bron_id"],
                    "van_eindzijde": "eind",
                    "naar_eindzijde": "begin",
                    "geometry": line.interpolate(cut),
                }
            )

    # Distances to the shorter pieces can give a different side at a displaced
    # structure. Record the original sides and refer to the outside pieces.
    for record in connections.to_dict("records"):
        point = record["geometry"]
        source, target = record["van_segment_key"], record["naar_segment_key"]
        source_sides = connection_end_sides(lines.at[source], point)
        target_sides = connection_end_sides(lines.at[target], point)
        source_parts = _edge_parts(source, source_sides, replacements)
        target_parts = _edge_parts(target, target_sides, replacements)
        for source_key, source_side in source_parts:
            for target_key, target_side in target_parts:
                links.append(
                    record
                    | {
                        "van_segment_key": source_key,
                        "naar_segment_key": target_key,
                        "van_eindzijde": source_side,
                        "naar_eindzijde": target_side,
                    }
                )
    return (
        gpd.GeoDataFrame(parts, geometry="geometry", crs=segments.crs),
        gpd.GeoDataFrame(links, geometry="geometry", crs=connections.crs),
    )


def _edge_parts(
    key: str, sides: tuple[str, ...], replacements: dict[Endpoint, str]
) -> list[Endpoint]:
    if (key, "begin") in replacements:
        return [(replacements[key, side], side) for side in sides]
    return [(key, "beide" if len(sides) == 2 else sides[0])]
