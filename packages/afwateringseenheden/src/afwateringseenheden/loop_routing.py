"""Laat doorgaande afvoer langs een aantoonbare retourtak in een fysieke lus lopen."""

import json
from collections import defaultdict
from heapq import heappop, heappush
from math import hypot, isclose, isfinite
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
from pyogrio.errors import DataLayerError, DataSourceError
from shapely.geometry import LineString, Point

from .specific_discharge import Passage, Rule, _groups
from .upstream_network import CompletedRun, DrainageNetwork

CONTROL_LAYER = "lusafvoer"


def _text(value: object) -> str:
    return "" if pd.isna(value) else str(value).strip()


def read_culvert_codes(run: CompletedRun, identifiers: set[str]) -> dict[str, str]:
    """Lees de beheerdercodes uit de vastgelegde HyDAMO-bron, voor zover beschikbaar."""
    layer = "duikersifonhevel"
    source = run.metadata.get("inputs", {}).get("hydamo") or {}
    path = source.get("path")
    selected = {
        f"NL.WBHCODE.{identifier.removeprefix(layer + ':')}": identifier
        for identifier in identifiers
        if identifier.startswith(layer + ":")
    }
    if not path or not selected:
        return {}
    database = run.path / Path(path)
    try:
        version = database.stat()
        if version.st_size != source.get(
            "size", version.st_size
        ) or version.st_mtime_ns != source.get("mtime_ns", version.st_mtime_ns):
            return {}
        expressions = ", ".join(
            "'" + value.replace("'", "''") + "'" for value in sorted(selected)
        )
        rows = pyogrio.read_dataframe(
            database,
            layer=layer,
            columns=["nen3610id", "code"],
            where=f"nen3610id IN ({expressions})",
            read_geometry=False,
        )
    except (OSError, DataLayerError, DataSourceError):
        return {}
    if "code" not in rows:
        return {}
    return {
        selected[row.nen3610id]: _text(row.code)
        for row in rows.itertuples(index=False)
        if _text(row.code)
    }


def _identifiers(row: pd.Series, field: str) -> set[str]:
    value = _text(row.get(field))
    if not value:
        return set()
    try:
        identifiers = json.loads(value)
    except ValueError:
        return set()
    if not isinstance(identifiers, list):
        return set()
    return {identifier for identifier in identifiers if isinstance(identifier, str)}


def _culvert_on_branch(
    segments,
    physical: dict[int, set[int]],
    start: int,
) -> tuple[set[str], set[str], int | None]:
    row = segments.loc[start]
    direct = _identifiers(row, "duiker_ids")
    if direct:
        return direct, set(), start
    adjacent = _identifiers(row, "aansluit_duiker_ids")
    if not adjacent:
        return set(), set(), None
    branch = start
    visited = {start}
    while len(physical[branch]) == 1:
        branch = next(iter(physical[branch]))
        if branch in visited or segments.at[branch, "bron_id"] != row.bron_id:
            break
        visited.add(branch)
        actual = _identifiers(segments.loc[branch], "duiker_ids") & adjacent
        if actual:
            return actual, adjacent - actual, branch
    return set(), adjacent, None


def _direction_cosine(
    before: LineString, after: LineString, distance: float
) -> float | None:
    first = before.interpolate(max(0.0, before.length - distance))
    junction = Point(before.coords[-1])
    outgoing = Point(after.coords[0])
    last = after.interpolate(min(after.length, distance))
    a = junction.x - first.x, junction.y - first.y
    b = last.x - outgoing.x, last.y - outgoing.y
    scale = hypot(*a) * hypot(*b)
    return (a[0] * b[0] + a[1] * b[1]) / scale if scale else None


def _category(row: pd.Series) -> str:
    return (
        _text(row.get("categorieoppwaterlichaam")) or _text(row.get("brandcategorie"))
    ).casefold()


def _evidence(
    main: pd.Series,
    side: pd.Series,
    source: pd.Series,
    main_turn: float | None,
    side_turn: float | None,
    main_culvert: bool,
    side_culvert: bool,
    uncertain_culvert: bool,
) -> tuple[bool, str]:
    main_category, side_category = _category(main), _category(side)
    main_primary = main_category == "primair" and side_category in {
        "secundair",
        "tertiair",
    }
    side_primary = side_category == "primair" and main_category in {
        "secundair",
        "tertiair",
    }
    main_straight = main_turn is not None and main_turn >= 0.7
    side_straight = side_turn is not None and side_turn >= 0.7
    side_reverses = side_turn is not None and side_turn <= 0
    incoming_id = _text(source.bron_id)
    same_source = (
        bool(incoming_id)
        and _text(main.bron_id) == incoming_id
        and _text(side.bron_id) != incoming_id
    )
    if main_turn is None or side_turn is None:
        return (
            False,
            "De gerichte aansluiting van een tak is niet uit de geometrie af te leiden.",
        )
    if main_turn <= 0:
        return (
            False,
            "De mogelijke hoofdtak buigt terug en heeft onvoldoende richtingsbewijs.",
        )
    if side_primary or main_culvert or (side_straight and not main_straight):
        return (
            False,
            "Broncategorie, kunstwerken of geometrie wijzen niet eenduidig naar de doorgaande uitgang.",
        )
    if uncertain_culvert:
        return (
            False,
            "Er is een duikeraansluiting, maar die kan niet eenduidig worden bevestigd op de tak.",
        )
    if side_culvert and (same_source or main_straight and side_reverses):
        return (
            True,
            "De doorgaande uitgang zet de waterloop voort. De teruglopende tak voert via een bevestigde duiker.",
        )
    if main_primary and (main_straight or same_source and main_turn > 0):
        return (
            True,
            "De doorgaande uitgang is primair en de teruglopende tak is expliciet van een lagere categorie.",
        )
    return (
        False,
        "De doorgaande uitgang en retourtak zijn met de brongegevens onvoldoende te onderscheiden.",
    )


def _main_path(
    source: int,
    main: int,
    members: set[int],
    incoming: dict[int, set[int]],
    segments: gpd.GeoDataFrame,
) -> str:
    path = [source]
    current = source
    while len(incoming[current]) == 1:
        previous = next(iter(incoming[current]))
        if previous not in members or previous in path:
            break
        row = segments.loc[previous]
        if _identifiers(row, "duiker_ids") or _identifiers(row, "aansluit_duiker_ids"):
            break
        path.append(previous)
        current = previous
    return " → ".join(map(str, (*reversed(path), main)))


def _shortest_route_choices(
    members: set[int],
    physical: dict[int, set[int]],
    incoming: dict[int, set[int]],
    segments: gpd.GeoDataFrame,
) -> list[tuple[int, int, int]]:
    """Kies per splitsing de kortste gerichte route naar de enige lusuitgang."""
    exits = [
        (source, target) for source in members for target in physical[source] - members
    ]
    if len(exits) != 1:
        return []
    exit_source, exit_target = exits[0]
    lengths = segments.loc[list(members), "geometry"].length
    if not all(isfinite(length) and length > 0 for length in lengths):
        return []

    # Reken vanaf de uitgang terug. De uitgaande tak is voor alle routes gelijk.
    distances = {exit_source: 0.0}
    queue = [(0.0, exit_source)]
    while queue:
        distance, target = heappop(queue)
        if distance != distances[target]:
            continue
        candidate = distance + lengths[target]
        for source in incoming[target] & members:
            if candidate < distances.get(source, float("inf")):
                distances[source] = candidate
                heappush(queue, (candidate, source))

    choices: list[tuple[int, int, int]] = []
    for source in sorted(members):
        costs = {
            target: lengths[target] + distances[target]
            for target in sorted(physical[source] & members)
        }
        if source == exit_source:
            costs[exit_target] = 0.0
        best = min(costs, key=costs.__getitem__)
        choices.extend(
            (source, best, target)
            for target, cost in costs.items()
            if not isclose(cost, costs[best], rel_tol=0.0, abs_tol=1e-8)
        )
    return choices


def _returns_to_split(source, side, physical, protected):
    """Toets of de zijtak ongestuurd naar dezelfde splitsing terugloopt."""
    if source in protected:
        return False
    seen = set()
    while side != source:
        if side in protected or side in seen or len(physical[side]) != 1:
            return False
        seen.add(side)
        side = next(iter(physical[side]))
    return True


def prefer_main_routes(
    network: DrainageNetwork,
    graph: dict[int, set[int]],
    blocked: set[Passage],
    routing_rules: dict[Passage, Rule],
    uncertain: set[int],
    outlets: set[Passage],
    boundary_routes: set[Passage],
    virtual: set[Passage],
    *,
    tolerance: float,
    managed_controls: set[int] | None = None,
    prefer_shortest: bool = False,
) -> tuple[set[Passage], list[dict]]:
    """Kies hoogstens één aantoonbare doorgaande route per fysieke lus."""
    protected_nodes = uncertain | (managed_controls or set())
    shortest_protected = protected_nodes | {source for source, _ in routing_rules}
    shortest_protected |= {
        node for passage in outlets | boundary_routes | virtual for node in passage
    }
    disabled = blocked | virtual
    boundary = outlets | boundary_routes
    physical = {
        source: {target for target in targets if (source, target) not in disabled}
        for source, targets in graph.items()
        if source in network.segments.index
    }
    inside = {
        source: {target for target in targets if (source, target) not in boundary}
        for source, targets in physical.items()
    }
    incoming = defaultdict(set)
    for source, targets in inside.items():
        for target in targets:
            incoming[target].add(source)

    closed = set()
    findings = []
    segments = network.segments
    for component in _groups(inside):
        if len(component) < 2:
            continue
        members = set(component)
        checks = []
        for source in component:
            if len(physical[source]) != 2:
                continue
            returns = inside[source] & members
            exits = physical[source] - members
            if len(returns) != 1 or len(exits) != 1:
                continue
            main, side = next(iter(exits)), next(iter(returns))
            source_row, main_row, side_row = (
                segments.loc[source],
                segments.loc[main],
                segments.loc[side],
            )
            main_ids, main_possible, _ = _culvert_on_branch(segments, physical, main)
            side_ids, side_possible, structure = _culvert_on_branch(
                segments, physical, side
            )
            main_turn = _direction_cosine(
                source_row.geometry, main_row.geometry, tolerance
            )
            side_turn = _direction_cosine(
                source_row.geometry, side_row.geometry, tolerance
            )
            accepted, reason = _evidence(
                main_row,
                side_row,
                source_row,
                main_turn,
                side_turn,
                bool(main_ids),
                len(side_ids) == 1,
                bool(main_possible or side_possible or len(side_ids) > 1),
            )
            if source in protected_nodes or any(
                (source, target) in routing_rules for target in graph[source]
            ):
                accepted = False
                reason = "De opgegeven verdeelregel op de keuzeknoop gaat voor de lusaanname."
            identifiers = side_ids or side_possible or main_ids or main_possible
            lookups = {"duikersifonhevel": "HyDAMO", "bgt": "BGT", "bgt_duiker": "BGT"}
            origin = ", ".join(
                sorted(
                    {
                        lookups.get(item.split(":")[0].casefold(), "basisrun")
                        for item in identifiers
                    }
                )
            )
            checks.append(
                {
                    "lusgroep": min(component),
                    "splitsing_segment_id": source,
                    "hoofdtak_segment_id": main,
                    "retour_segment_id": side,
                    "duiker_segment_id": structure,
                    "hoofdtak_bron_id": _text(main_row.bron_id),
                    "retour_bron_id": _text(side_row.bron_id),
                    "hoofdtak_broncode": _text(main_row.get("code")),
                    "retour_broncode": _text(side_row.get("code")),
                    "hoofdtak_categorie": _category(main_row) or None,
                    "retour_categorie": _category(side_row) or None,
                    "kunstwerk_id": ", ".join(sorted(identifiers)) or None,
                    "hoofdtak_kunstwerk_ids": ", ".join(
                        sorted(main_ids or main_possible)
                    )
                    or None,
                    "retour_kunstwerk_ids": ", ".join(sorted(side_ids or side_possible))
                    or None,
                    "bewijs": "bevestigd"
                    if len(side_ids) == 1 or len(main_ids) == 1
                    else "vermoed"
                    if identifiers
                    else None,
                    "bron": origin or "categorie en topologie in basisrun",
                    "hoofdrichting": _main_path(
                        source, main, members, incoming, segments
                    ),
                    "retourrichting": f"{source} → {side}",
                    "koppelstatus": "toegepast" if accepted else "te beoordelen",
                    "reden": reason,
                    "geometry": Point(source_row.geometry.coords[-1]),
                }
            )
        applied = [check for check in checks if check["koppelstatus"] == "toegepast"]
        if len(applied) == 1:
            check = applied[0]
            closed.add((check["splitsing_segment_id"], check["retour_segment_id"]))
        elif len(applied) > 1:
            for check in applied:
                check.update(
                    koppelstatus="te beoordelen",
                    reden="De lus heeft meer dan één aannemelijke doorgaande uitgang.",
                )
        elif prefer_shortest:
            choices = _shortest_route_choices(members, physical, incoming, segments)
            by_passage = {
                (check["splitsing_segment_id"], check["retour_segment_id"]): check
                for check in checks
            }
            regulated = not members.isdisjoint(shortest_protected)
            for source, main, side in choices:
                if regulated and not _returns_to_split(
                    source, side, physical, shortest_protected
                ):
                    continue
                closed.add((source, side))
                route_check = by_passage.get((source, side))
                if route_check is None:
                    route_check = {
                        "lusgroep": min(component),
                        "splitsing_segment_id": source,
                        "hoofdtak_segment_id": main,
                        "retour_segment_id": side,
                        "kunstwerk_id": None,
                        "bewijs": None,
                        "hoofdrichting": f"{source} -> {main}",
                        "retourrichting": f"{source} -> {side}",
                        "geometry": Point(segments.at[source, "geometry"].coords[-1]),
                    }
                    checks.append(route_check)
                route_check.update(
                    koppelstatus="toegepast",
                    bron="segmentlengtes in basisrun",
                    reden=(
                        "De ongeregelde zijtak komt terug op dezelfde splitsing; de geregelde lusroute blijft open."
                        if regulated
                        else "Afvoer volgt de kortste open route naar de enige lusuitgang."
                    ),
                )
        findings.extend(checks)
    return closed, findings
