"""Verbind vrije primaire waterloopeinden en leg de keuze vast."""

import math
from collections import Counter

import geopandas as gpd
import pandas as pd
from shapely import get_point
from shapely.geometry import LineString
from waterlagen.logger import get_logger

DEFAULT_WATERLOOP_SNAPAFSTAND = 1.0
GAP_CONNECTION = "waterloop_aansluiting"
CONTROL_LAYER = "waterloop_aansluitingen"

logger = get_logger(__name__)


def validate_snapafstand(distance: float) -> None:
    """Controleer dat de snapafstand eindig en ten minste nul is."""
    if not math.isfinite(distance) or distance < 0:
        raise ValueError("Kies een waterloop-snapafstand van minimaal 0 m.")


def _controls(rows: list[dict], crs) -> gpd.GeoDataFrame:
    fields = {
        "van_segment": "int64",
        "naar_segment": "Int64",
        "afstand_m": "float64",
        "status": "string",
        "kandidaten": "string",
        "reden": "string",
    }
    attributes = {
        field: pd.array([row[field] for row in rows], dtype=dtype)
        for field, dtype in fields.items()
    }
    return gpd.GeoDataFrame(
        attributes, geometry=[row["geometry"] for row in rows], crs=crs
    )


def connect_waterloop_ends(
    segments: gpd.GeoDataFrame,
    connections: gpd.GeoDataFrame,
    structures: gpd.GeoDataFrame,
    distance: float,
    *,
    structure_tolerance: float,
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """Verbind vrije einden en maak één controlepunt per onderzocht einde."""
    validate_snapafstand(distance)
    crs = segments.crs
    if distance == 0 or segments.empty:
        return connections, _controls([], crs)
    if not crs or not crs.is_projected or crs.axis_info[0].unit_conversion_factor != 1:
        raise ValueError("Waterlopen verbinden vereist een CRS met meters.")

    key_to_id = {key: i for i, key in enumerate(segments.segment_key, start=1)}
    starts = list(get_point(segments.geometry, 0))
    ends = list(get_point(segments.geometry, -1))
    start_locations = {point.wkb for point in starts}
    end_locations = {point.wkb for point in ends}
    linked_starts, linked_ends = set(), set()
    for connection in connections.itertuples(index=False):
        for key in (connection.van_segment_key, connection.naar_segment_key):
            index = key_to_id[key] - 1
            start, end = starts[index], ends[index]
            delta_start = start.distance(connection.geometry)
            delta_end = end.distance(connection.geometry)
            if delta_start <= delta_end:
                linked_starts.add(start.wkb)
            if delta_end <= delta_start:
                linked_ends.add(end.wkb)
    free_starts = [
        i
        for i, point in enumerate(starts)
        if point.wkb not in end_locations and point.wkb not in linked_starts
    ]
    free_ends = [
        i
        for i, point in enumerate(ends)
        if point.wkb not in start_locations and point.wkb not in linked_ends
    ]
    start_points = gpd.GeoSeries([starts[i] for i in free_starts], crs=crs)
    end_points = gpd.GeoSeries([ends[i] for i in free_ends], crs=crs)
    left, right = start_points.sindex.query(
        end_points, predicate="dwithin", distance=distance
    )
    candidates: dict[int, list[tuple[int, float]]] = {}
    for pair_end, pair_start in zip(left, right, strict=True):
        before, after = free_ends[pair_end], free_starts[pair_start]
        if before != after:
            candidates.setdefault(before, []).append(
                (after, ends[before].distance(starts[after]))
            )
    candidate_counts = Counter(
        after for choices in candidates.values() for after, _ in choices
    )

    points = structures.geometry.to_crs(crs) if not structures.empty else None
    protected_start = segments.get(
        "duiker_knip_start", pd.Series(False, index=segments.index)
    )
    protected_end = segments.get(
        "duiker_knip_eind", pd.Series(False, index=segments.index)
    )
    protected_start = protected_start.fillna(False).to_numpy(dtype=bool)
    protected_end = protected_end.fillna(False).to_numpy(dtype=bool)

    links, controls = [], []
    for before, choices in sorted(candidates.items()):
        choices.sort(key=lambda choice: (choice[1], choice[0]))
        after, gap_m = choices[0]
        anchor = ends[before]
        multiple_ends = candidate_counts[after] > 1
        multiple_starts = len(choices) > 1
        control = {
            "van_segment": before + 1,
            "naar_segment": None,
            "afstand_m": gap_m,
            "status": "te beoordelen",
            "kandidaten": ", ".join(
                f"{i + 1} ({dist:.6g} m)".replace(".", ",") for i, dist in choices
            ),
            "reden": "Meerdere passende beginnen binnen de gekozen afstand."
            if multiple_starts
            else "Meerdere vrije uiteinden komen bij hetzelfde begin uit.",
            "geometry": anchor,
        }
        if not multiple_starts and not multiple_ends:
            gap = LineString([anchor, starts[after]])
            structure_nearby = points is not None and len(
                points.sindex.query(
                    gap, predicate="dwithin", distance=structure_tolerance
                )
            )
            if protected_end[before] or protected_start[after] or structure_nearby:
                control["reden"] = "Mogelijke kunstwerkpassage bij deze aansluiting."
            else:
                upstream = segments.iloc[before]
                downstream = segments.iloc[after]
                links.append(
                    {
                        "van_segment_key": upstream.segment_key,
                        "naar_segment_key": downstream.segment_key,
                        "van_bron_id": upstream.bron_id,
                        "naar_bron_id": downstream.bron_id,
                        "verbindingstype": GAP_CONNECTION,
                        "geometry": anchor,
                    }
                )
                control.update(
                    naar_segment=after + 1,
                    status="verbonden",
                    kandidaten=None,
                    reden="Eén passend vrij begin binnen de gekozen afstand.",
                )
        controls.append(control)
    if links:
        added = gpd.GeoDataFrame(links, geometry="geometry", crs=crs)
        connections = pd.concat([connections, added], ignore_index=True)
    logger.info(
        "Waterloopaansluitingen binnen %s m: %s verbonden en %s te beoordelen",
        distance,
        len(links),
        len(controls) - len(links),
    )
    return connections, _controls(controls, crs)
