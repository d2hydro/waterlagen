"""Recognize directed fish-passage branches during base production."""

import json
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, replace
from pathlib import Path

import geopandas as gpd
import pandas as pd
from shapely import Point, box, get_point
from waterlagen._geopandas import read_file
from waterlagen.logger import get_logger

from .model import CONNECTIONS_LAYER, SEGMENTS_LAYER, VISPASSAGES_LAYER
from .omweg_bronnen import BGT_DISTANCE, OmwegBronnen
from .omwegen import (
    AFSTAND_M,
    OmwegNetwerk,
    _reachable,
    Route,
    find_parallel_routes,
    protect_shared_entrances,
    route_geometry,
)
from .upstream_network import DrainageNetwork

logger = get_logger(__name__)
_REFERENCE_TYPES = {"stuw", "gemaal", "sluis"}


@dataclass(frozen=True)
class VispassageSelection:
    """Proven directed branches and locations needing inspection."""

    routes: gpd.GeoDataFrame
    controls: gpd.GeoDataFrame


@dataclass(frozen=True)
class _BgtMatch:
    identifier: str
    segments: frozenset[int]
    distance: float
    location: Point


def _match_objects(
    segments: gpd.GeoDataFrame, bgt: gpd.GeoDataFrame | None
) -> list[_BgtMatch]:
    """Koppel elk BGT-object aan alle even nabije segmenten binnen de zoekafstand."""
    if bgt is None or bgt.empty:
        return []
    matches = []
    spatial = segments.sindex
    for row in bgt.itertuples():
        geometry = row.geometry
        if geometry is None or geometry.is_empty:
            continue
        _, distances = spatial.nearest(
            geometry, max_distance=BGT_DISTANCE, return_distance=True
        )
        distance = float(distances[0]) if distances.size else float("inf")
        nearest: frozenset[int] = frozenset()
        if distances.size:
            indices = spatial.query(
                geometry, predicate="dwithin", distance=distance + 1e-6
            )
            nearest = frozenset(segments.iloc[indices].segment_id)
        identifier = str(row.id) if pd.notna(row.id) else f"FID {row.Index}"
        matches.append(
            _BgtMatch(identifier, nearest, distance, geometry.representative_point())
        )
    return matches


def _branch_at_segment(
    network: DrainageNetwork, index: OmwegNetwerk, segment: int
) -> Route | None:
    """Volg een onvertakte waterloop van de eerste splitsing tot de eerste samenkomst."""
    chain = deque([segment])
    seen = {segment}
    length = index.lengths[segment]
    for reverse in (True, False):
        steps = network.parents if reverse else index.children
        opposite = index.children if reverse else network.parents
        current = segment
        while length <= AFSTAND_M:
            neighbours = steps.get(current, set())
            if len(neighbours) != 1:
                return None
            other = next(iter(neighbours))
            if other in seen:
                return None
            if len(opposite[other]) > 1:
                if reverse:
                    split = other
                else:
                    merge = other
                break
            seen.add(other)
            if reverse:
                chain.appendleft(other)
            else:
                chain.append(other)
            length += index.lengths[other]
            current = other
        else:
            return None
    if split == merge or split in seen:
        return None
    return Route(
        tuple(chain), frozenset({(split, chain[0])}), frozenset({merge}), length
    )


def _bgt_branches(
    network: DrainageNetwork,
    index: OmwegNetwerk,
    matches: list[_BgtMatch],
    protected: set[tuple[int, int]],
) -> dict[tuple[int, ...], Route]:
    """Controleer of naast de BGT-tak een zelfstandige doorgaande route overblijft."""
    result = {}
    marked = {seg for match in matches for seg in match.segments}
    structures = {
        edge
        for key, edges in index.physical_structures.items()
        if key.partition(":")[0].casefold() in _REFERENCE_TYPES
        for edge in edges
    }
    for match in matches:
        if not match.segments:
            continue
        route = _branch_at_segment(network, index, min(match.segments))
        if not route or not match.segments.issubset(route.segments):
            continue
        if route.passages & structures or route.segments in result:
            continue
        ((split, _),) = route.entrances
        (merge,) = route.meetings
        forbidden = set(route.segments) | {split}

        def other_branches(node, forbidden=forbidden):
            return (
                child
                for child in index.children.get(node, ())
                if child not in marked
                and child not in forbidden
                and (node, child) not in protected
            )

        reachable = _reachable(
            other_branches(split), other_branches, index.lengths, AFSTAND_M
        )
        if merge in reachable:
            result[route.segments] = route
    return result


def _candidate_routes(network: DrainageNetwork, index: OmwegNetwerk) -> list[Route]:
    # De nevenfunctie van een stuw zegt niets over de ligging van de vistrap.
    routes: dict[tuple[int, ...], Route] = {}
    for key, direct in index.physical_structures.items():
        if key.partition(":")[
            0
        ].casefold() not in _REFERENCE_TYPES or not index.exact_structures.get(key):
            continue
        for route in find_parallel_routes(network, index, direct, direct):
            # Several ordinary structures can reveal the same branch from
            # different approaches. Assess that branch and all its access together.
            previous = routes.get(route.segments)
            if previous is not None:
                route = replace(
                    route,
                    entrances=route.entrances | previous.entrances,
                    meetings=route.meetings | previous.meetings,
                    incomplete=route.incomplete or previous.incomplete,
                    shared_outlet=route.shared_outlet or previous.shared_outlet,
                )
            routes[route.segments] = route
    return list(routes.values())


def recognize_vispassages(
    network: DrainageNetwork, sources: OmwegBronnen
) -> VispassageSelection:
    """Record only branches with exclusive source evidence and a safe entrance."""
    index = OmwegNetwerk.from_network(network)
    matches = _match_objects(network.segments, sources.bgt)
    routes = _candidate_routes(network, index)
    # Een nevenfunctie bij een stuw kan verwijzen naar de vistrap ernaast.
    # Bescherm de ingangen van bekende parallelle routes, niet elke stuw.
    protected = {edge for route in routes for edge in route.entrances}
    discovered = _bgt_branches(network, index, matches, protected)
    # Een reeds beoordeelde ingang blijft onder de bestaande gedeelde-routecontroles vallen.
    known = {segment for route in routes for segment in route.segments}
    routes.extend(
        route for route in discovered.values() if known.isdisjoint(route.segments)
    )
    by_segment = defaultdict(list)
    for match in matches:
        if match.segments:
            by_segment[min(match.segments)].append(match)
    segment_uses = Counter(seg for route in routes for seg in route.segments)
    candidates = []
    for route in routes:
        geometry = route_geometry(network, route)
        shared_segments = frozenset(
            seg for seg in route.segments if segment_uses[seg] > 1
        )
        evidence_rows = [
            match
            for seg in route.segments
            for match in by_segment[seg]
            if match.segments <= set(route.segments) - shared_segments
        ]
        if evidence_rows:
            source = "BGT"
            reason = " ".join(
                f"Vispassage {match.identifier} op {match.distance:.2f} m van deze omweg."
                for match in evidence_rows
            )
        else:
            source, reason = "", sources.no_evidence_reason()
        status = "dicht" if source else "te beoordelen"
        if route.incomplete:
            status = "te beoordelen"
            reason = "De ingang heeft te veel mogelijke routes voor een eenduidige afsluiting."
        elif route.shared_outlet:
            status = "te beoordelen"
            reason = "De ingang geeft ook toegang tot een zelfstandige tak."
        candidates.append(
            (
                dict(
                    ingangen=json.dumps(sorted(route.entrances)),
                    verbindingen=json.dumps(sorted(route.passages)),
                    bron=source,
                    reden=reason,
                    status=status,
                    geometry=geometry,
                ),
                route,
            )
        )
    # Bij BGT-vlakken op beide takken mag een splitsing niet volledig sluiten.
    closed = {
        edge
        for record, route in candidates
        if record["status"] == "dicht"
        for edge in route.entrances
    }
    for record, route in candidates:
        if record["status"] == "dicht" and any(
            all((a, b) in closed for b in index.children[a]) for a, _ in route.entrances
        ):
            record.update(
                status="te beoordelen", reden="Geen open tak over bij deze splitsing."
            )
    closing = protect_shared_entrances(candidates)
    fields = ["ingangen", "verbindingen", "bron", "reden", "geometry"]
    proven = gpd.GeoDataFrame(
        [record for record, _ in closing],
        columns=fields,
        geometry="geometry",
        crs=network.crs,
    )
    controls = [
        {
            "bron": record["bron"],
            "reden": record["reden"],
            "geometry": get_point(network.segments.geometry.loc[route.segments[0]], 0),
        }
        for record, route in candidates
        if record["status"] != "dicht"
    ]
    confirmed = {
        s: route for _, route in closing for s in route.segments if segment_uses[s] == 1
    }
    for match in matches:
        if match.segments:
            found = confirmed.get(min(match.segments))
            if found and match.segments.issubset(found.segments):
                continue
            if len(match.segments) > 1:
                reason = "Meerdere waterloopsegmenten liggen even dichtbij en horen niet bij één bewezen vispassage."
            else:
                reason = (
                    "Geen eenduidige parallelle route met een eigen ingang gevonden."
                )
        else:
            reason = f"Geen waterloop binnen {BGT_DISTANCE:g} m."
        controls.append(
            dict(
                bron="BGT",
                reden=f"{match.identifier}: {reason}",
                geometry=match.location,
            )
        )
    connections = network.connections
    if "kunstwerk_bron_id" in connections:
        for key in sorted(sources.visstuwen):
            sites = connections.loc[connections.kunstwerk_bron_id.eq(key)].geometry
            controls.extend(
                {
                    "bron": "HyDAMO/GKW",
                    "reden": (
                        f"{sources.visstuwen[key]} Deze nevenfunctie bepaalt niet welke tak sluit."
                    ),
                    "geometry": site,
                }
                for site in sites.drop_duplicates()
            )
    return VispassageSelection(
        proven,
        gpd.GeoDataFrame(
            controls,
            columns=["bron", "reden", "geometry"],
            geometry="geometry",
            crs=network.crs,
        ),
    )


def recognize_model_vispassages(
    network_path: Path, metadata: dict, tolerance: float
) -> VispassageSelection:
    """Read the numbered basis network and evaluate the recorded source indications."""
    segments = read_file(network_path, layer=SEGMENTS_LAYER, fid_as_index=True)
    connections = read_file(network_path, layer=CONNECTIONS_LAYER)
    network = DrainageNetwork(segments, connections)
    extent = box(*segments.total_bounds).buffer(tolerance)
    sources = OmwegBronnen.from_sources(metadata, extent, network.crs, tolerance)
    result = recognize_vispassages(network, sources)
    logger.info(
        "%s: %d eenduidige vispassageroutes, %d locaties te beoordelen",
        VISPASSAGES_LAYER,
        len(result.routes),
        len(result.controls),
    )
    return result
