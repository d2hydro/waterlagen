"""Connect unambiguous gaps between primary hydroobject segments."""

import math
from collections import Counter, defaultdict

import geopandas as gpd
import pandas as pd
from shapely import get_point
from shapely.geometry import LineString, Point
from waterlagen.logger import get_logger

from .lines import (
    ENDPOINT_GAP_M,
    _prepare_puntobjecten,
    _puntattributen,
    connection_end_sides,
)
from .model import connected_segment_groups

logger = get_logger(__name__)

PRIMARY_ENDPOINT_GAP_M = 2.0
ENDPOINT_GAP_CONTROLS = "primaire_aansluitingen"
LEGACY_GAP_CONNECTION = "waterloop_aansluiting"


def validate_snapafstand(distance: float) -> None:
    """Require a finite, nonnegative snap distance in metres."""
    if not math.isfinite(distance) or distance < 0:
        raise ValueError("Kies een waterloop-snapafstand van minimaal 0 m.")


def repair_primary_endpoint_gaps(
    segments: gpd.GeoDataFrame,
    connections: gpd.GeoDataFrame,
    points: gpd.GeoDataFrame,
    *,
    tolerance: float,
    distance_m: float = PRIMARY_ENDPOINT_GAP_M,
    unmatched_culverts: gpd.GeoDataFrame | None = None,
    culvert_tolerance: float = 0.5,
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """Connect unique gaps and report each inspected end-to-start candidate."""
    connections, attached, structures = _record_endpoint_sides(segments, connections)
    findings: list[dict[str, object]] = []
    additions: list[dict[str, object]] = []
    if (
        distance_m > 0
        and not segments.empty
        and segments.crs
        and segments.crs.is_projected
        and segments.crs.axis_info[0].unit_conversion_factor == 1
    ):
        keys = segments.segment_key.tolist()
        origins = segments.bron_id.tolist()
        starts = gpd.GeoSeries(get_point(segments.geometry, 0), crs=segments.crs)
        ends = gpd.GeoSeries(get_point(segments.geometry, -1), crs=segments.crs)
        point_index = _prepare_puntobjecten(points).sindex
        culvert_index = (
            unmatched_culverts.sindex if unmatched_culverts is not None else None
        )
        node_members = _junction_members(connections)
        candidates = {}
        # Inspect nearby starts from each end. Either endpoint can have a
        # competing connection, even if its own opposite candidate is unique.
        end_rows, start_rows = starts.sindex.query(
            ends, predicate="dwithin", distance=distance_m
        )
        at_structure = _structure_endpoints(segments, starts, ends, structures)
        for i, j in zip(end_rows, start_rows, strict=True):
            start, end = starts.iloc[j], ends.iloc[i]
            source_end, target_start = (keys[i], "eind"), (keys[j], "begin")
            source_used, target_used = source_end in attached, target_start in attached
            if i == j or end == start or (source_used and target_used):
                continue
            protected = source_end in at_structure or target_start in at_structure
            distance = end.distance(start)
            if (
                (source_used or target_used)
                and not protected
                and distance > ENDPOINT_GAP_M
            ):
                continue
            if not protected:
                protected = bool(
                    point_index.query(
                        LineString([end, start]),
                        predicate="dwithin",
                        distance=tolerance,
                    ).size
                )
            if not protected and culvert_index is not None:
                protected = bool(
                    set(
                        culvert_index.query(
                            end, predicate="dwithin", distance=culvert_tolerance
                        )
                    )
                    & set(
                        culvert_index.query(
                            start, predicate="dwithin", distance=culvert_tolerance
                        )
                    )
                )
            # Several ends at the same existing junction represent one candidate.
            # The stored tree supplies a representative to attach the new edge.
            source_node = node_members.get((end, *source_end), keys[i])
            target_node = node_members.get((start, *target_start), keys[j])
            pair = (source_node, target_node)
            if pair not in candidates or (keys[i], keys[j]) == pair:
                candidates[pair] = (i, j, distance, protected)

        from_count = Counter(source for source, _ in candidates)
        to_count = Counter(target for _, target in candidates)
        for (source, target), (i, j, distance, protected) in sorted(candidates.items()):
            start, end = starts.iloc[j], ends.iloc[i]
            midpoint = LineString([end, start]).interpolate(0.5, normalized=True)
            if protected or from_count[source] > 1 or to_count[target] > 1:
                findings.append(
                    {
                        "van_segment_key": keys[i],
                        "naar_segment_key": keys[j],
                        "afstand_m": distance,
                        "status": "te beoordelen",
                        "reden": (
                            "mogelijke_kunstwerkpassage"
                            if protected
                            else "meerdere_passende_aansluitingen"
                        ),
                        "geometry": midpoint,
                    }
                )
                continue
            findings.append(
                {
                    "van_segment_key": keys[i],
                    "naar_segment_key": keys[j],
                    "afstand_m": distance,
                    "status": "verbonden",
                    "reden": None,
                    "geometry": midpoint,
                }
            )
            # Preserve the former submillimetre junction repair. Put its
            # connection at the existing node so the branches stay grouped.
            anchor = midpoint
            if (keys[i], "eind") in attached:
                anchor = end
            elif (keys[j], "begin") in attached:
                anchor = start
            additions.append(
                {
                    **_puntattributen(None),
                    "van_segment_key": keys[i],
                    "naar_segment_key": keys[j],
                    "van_bron_id": origins[i],
                    "naar_bron_id": origins[j],
                    "van_eindzijde": "eind",
                    "naar_eindzijde": "begin",
                    "geometry": anchor,
                }
            )
    if additions:
        extra = gpd.GeoDataFrame(additions, geometry="geometry", crs=segments.crs)
        connections = pd.concat([connections, extra], ignore_index=True)
    controls = gpd.GeoDataFrame(
        findings,
        columns=[
            "van_segment_key",
            "naar_segment_key",
            "afstand_m",
            "status",
            "reden",
            "geometry",
        ],
        geometry="geometry",
        crs=segments.crs,
    ).astype({"afstand_m": "float64"})
    logger.info(
        "Verbonden primaire aansluitingen binnen %s m: %s. Voor controle: %s.",
        distance_m,
        len(additions),
        len(controls) - len(additions),
    )
    return connections, controls


def _record_endpoint_sides(
    segments: gpd.GeoDataFrame, connections: gpd.GeoDataFrame
) -> tuple[gpd.GeoDataFrame, set[tuple[str, str]], set[tuple[str, str]]]:
    """Retain existing sides and mark endpoints already attached to the network."""
    connections = connections.copy()
    attached: set[tuple[str, str]] = set()
    structures: set[tuple[str, str]] = set()
    lines = segments.set_index("segment_key").geometry
    for direction in ("van", "naar"):
        side_field = f"{direction}_eindzijde"
        keys = connections[f"{direction}_segment_key"]
        if side_field not in connections:
            recorded = []
            for key, point in zip(keys, connections.geometry, strict=True):
                sides = connection_end_sides(lines.at[key], point)
                recorded.append("beide" if len(sides) == 2 else sides[0])
            connections[side_field] = pd.Series(
                recorded, index=connections.index, dtype="object"
            )
        for key, side, structure in zip(
            keys, connections[side_field], connections.objecttype.notna(), strict=True
        ):
            sides = ("begin", "eind") if side == "beide" else (side,)
            attached.update((key, side) for side in sides)
            if structure:
                structures.update((key, side) for side in sides)
    return connections, attached, structures


def _junction_members(
    connections: gpd.GeoDataFrame,
) -> dict[tuple[Point, str, str], str]:
    """Identify incident segment sides connected within each existing junction."""
    at_point: dict[Point, list[tuple[str, str]]] = defaultdict(list)
    endpoint_sides: dict[tuple[Point, str], set[str]] = defaultdict(set)
    for row in connections.itertuples(index=False):
        point = row.geometry
        at_point[point].append((row.van_segment_key, row.naar_segment_key))
        for key, side in (
            (row.van_segment_key, row.van_eindzijde),
            (row.naar_segment_key, row.naar_eindzijde),
        ):
            endpoint_sides[point, key].update(
                ("begin", "eind") if side == "beide" else (side,)
            )
    representatives = {}
    for point, edges in at_point.items():
        for group in connected_segment_groups(edges):
            ordered = list(
                dict.fromkeys(key for edge in edges for key in edge if key in group)
            )
            for side in ("begin", "eind"):
                members = [key for key in ordered if side in endpoint_sides[point, key]]
                if members:
                    representatives.update(
                        {(point, key, side): members[0] for key in members}
                    )
    return representatives


def _structure_endpoints(
    segments: gpd.GeoDataFrame,
    starts: gpd.GeoSeries,
    ends: gpd.GeoSeries,
    structures: set[tuple[str, str]],
) -> set[tuple[str, str]]:
    """Protect culvert cuts and every endpoint at a registered structure location."""
    protected: set[Point] = set()
    for side, endpoints, flag in (
        ("begin", starts, "duiker_knip_start"),
        ("eind", ends, "duiker_knip_eind"),
    ):
        cuts = (
            segments[flag].fillna(False)
            if flag in segments
            else [False] * len(segments)
        )
        protected.update(
            point
            for key, point, cut in zip(
                segments.segment_key, endpoints, cuts, strict=True
            )
            if cut or (key, side) in structures
        )
    return {
        (key, side)
        for side, endpoints in (("begin", starts), ("eind", ends))
        for key, point in zip(segments.segment_key, endpoints, strict=True)
        if point in protected
    }
