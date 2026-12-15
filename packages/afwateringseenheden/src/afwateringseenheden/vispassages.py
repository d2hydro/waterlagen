"""Recognize directed fish-passage branches during base production."""

import json
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

import geopandas as gpd
from shapely import box, get_point
from waterlagen._geopandas import read_file
from waterlagen.logger import get_logger

from .model import CONNECTIONS_LAYER, SEGMENTS_LAYER, VISPASSAGES_LAYER
from .omweg_bronnen import OmwegBronnen
from .omwegen import (
    OmwegNetwerk,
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


def _candidate_routes(
    network: DrainageNetwork, index: OmwegNetwerk, sources: OmwegBronnen
) -> list[Route]:
    # A structure identifies a possible ordinary route, even when the user has
    # not designated it as an inlet. A fish weir cannot be that reference.
    routes: dict[tuple[int, ...], Route] = {}
    for key, direct in index.physical_structures.items():
        if (
            key in sources.visstuwen
            or key.partition(":")[0].casefold() not in _REFERENCE_TYPES
            or not index.exact_structures.get(key)
        ):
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
    routes = _candidate_routes(network, index, sources)
    segment_uses = Counter(seg for route in routes for seg in route.segments)
    passage_uses = Counter(passage for route in routes for passage in route.passages)
    visstuwen_used: set[str] = set()
    candidates = []
    for route in routes:
        geometry = route_geometry(network, route)
        shared_segments = frozenset(
            seg for seg in route.segments if segment_uses[seg] > 1
        )
        source, reason = sources.bgt_evidence(
            network.segments, route, geometry, shared_segments=shared_segments
        )
        exclusive = {
            passage for passage in route.passages if passage_uses[passage] == 1
        }
        # A compact junction can carry the same tag on rows for several branches.
        # Require the entire physical passage group to belong to this route.
        for key, evidence in sources.visstuwen.items():
            if index.exact_structures.get(key, set()) & exclusive and (
                index.physical_structures[key] <= exclusive
            ):
                visstuwen_used.add(key)
                source, reason = "HyDAMO/GKW", evidence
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
    connections = network.connections
    if "kunstwerk_bron_id" in connections:
        for key in sources.visstuwen.keys() - visstuwen_used:
            sites = connections.loc[connections.kunstwerk_bron_id.eq(key)].geometry
            controls.extend(
                {
                    "bron": "HyDAMO/GKW",
                    "reden": (
                        f"{sources.visstuwen[key]} Geen eenduidige parallelle route gevonden."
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
