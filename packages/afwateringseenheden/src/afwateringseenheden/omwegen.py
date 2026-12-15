"""Detect and assess directed routes around a classified intake."""

import json
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from heapq import heappop, heappush
from math import dist
from pathlib import Path
from typing import TYPE_CHECKING

import geopandas as gpd
import pandas as pd
import pyogrio
from shapely import line_merge, union_all
from shapely.geometry.base import BaseGeometry
from waterlagen._geopandas import read_file

if TYPE_CHECKING:
    from .upstream_network import CompletedRun, DrainageNetwork

OMWEGEN_LAYER = "omwegen"
OMWEG_BELEID = "gerichte-omwegen-v1"
AFSTAND_M = 250.0
_MAX_ROUTE_STATES = 8192
Passage = tuple[int, int]


def _value(row: pd.Series, name: str) -> str:
    value = row.get(name)
    return "" if pd.isna(value) else str(value).strip()


def _edges(value: str) -> set[Passage]:
    return {(int(a), int(b)) for a, b in json.loads(value or "[]")}


def _reference(row: pd.Series) -> str:
    return _value(row, "nen3610id") or _value(row, "bgt_id") or _value(row, "punt_id")


def _bool(value: object) -> bool | None:
    if pd.isna(value):
        return None
    label = str(value).strip().lower()
    if not label:
        return None
    if label in {"1", "1.0", "true", "ja", "dicht", "sluiten"}:
        return True
    if label in {"0", "0.0", "false", "nee", "open", "open laten"}:
        return False
    raise ValueError(f"Ongeldige omwegkeuze '{value}'. Gebruik 1, 0 of leeg.")


def read_omwegen(
    path: Path, layer: str = OMWEGEN_LAYER, field: str | None = None
) -> gpd.GeoDataFrame | None:
    """Read a saved route layer or an explicitly selected line layer."""
    if layer == OMWEGEN_LAYER and layer not in pyogrio.list_layers(path)[:, 0]:
        return None
    rows = read_file(path, layer=layer)
    if (
        rows.crs is None
        or not (
            rows.geom_type.isin({"LineString", "MultiLineString"})
            & ~rows.geometry.is_empty
        ).all()
    ):
        raise ValueError("De omweglijnen hebben een geldig CRS en lijngeometrie nodig.")
    selected = "omweg_dicht" if field is None else field
    if field and field not in rows:
        raise ValueError(f"Omwegattribuut '{field}' ontbreekt in laag {layer}.")
    rows["omweg_dicht"] = pd.array(
        [_bool(value) for value in rows.get(selected, [None] * len(rows))],
        dtype="boolean",
    )
    return rows


@dataclass(frozen=True)
class Route:
    """One branch between an inlet's upstream side and downstream network."""

    segments: tuple[int, ...]
    entrances: frozenset[Passage]
    meetings: frozenset[int]
    length: float
    incomplete: bool = False
    shared_outlet: bool = False

    @property
    def passages(self) -> set[Passage]:
        return (
            set(self.entrances)
            | set(zip(self.segments, self.segments[1:]))
            | {(self.segments[-1], end) for end in self.meetings}
        )


@dataclass
class OmwegNetwerk:
    """Cache geometry lengths, children and identified directed structures."""

    lengths: dict[int, float]
    children: dict[int, set[int]]
    structures: dict[str, set[Passage]]
    exact_structures: dict[str, set[Passage]]
    physical_structures: dict[str, set[Passage]]

    @classmethod
    def from_run(cls, run: "CompletedRun") -> "OmwegNetwerk":
        return cls.from_network(run.network)

    @classmethod
    def from_network(cls, network: "DrainageNetwork") -> "OmwegNetwerk":
        """Index directed passages by source ID and upstream segment."""
        children: dict[int, set[int]] = defaultdict(set)
        for child, parents in network.parents.items():
            for parent in parents:
                children[parent].add(child)
        structures: dict[str, set[Passage]] = defaultdict(set)
        exact_structures: dict[str, set[Passage]] = defaultdict(set)
        physical_structures: dict[str, set[Passage]] = defaultdict(set)
        records = network.connections
        if "kunstwerk_bron_id" in records:
            for row in records.loc[records.kunstwerk_bron_id.notna()].itertuples():
                start, end = int(row.van_segment), int(row.naar_segment)
                at_node = network.passages_at_end.get(
                    (row.geometry.x, row.geometry.y, start), frozenset()
                )
                key = str(row.kunstwerk_bron_id)
                physical_structures[key].update(at_node)
                for passage in ((start, end), (end, start)):
                    if passage in at_node and passage[::-1] not in at_node:
                        exact_structures[key].add(passage)
                # The older, classified-intake analysis also closes the
                # other feeders leading to the same downstream segment.
                if end in network.parents.get(start, ()):
                    start, end = end, start
                if start in network.parents.get(end, ()):
                    expanded = network.passages_at_end.get(
                        (row.geometry.x, row.geometry.y, start),
                        frozenset({(start, end)}),
                    )
                    structures[key].update((a, b) for a, b in expanded if b == end)
        return cls(
            network.segments.length.to_dict(),
            children,
            structures,
            exact_structures,
            physical_structures,
        )


def _reachable(starts, next_nodes, lengths, limit, *, reverse=False):
    distances = {}
    queue = [(0.0, node) for node in sorted(starts)]
    while queue:
        travelled, node = heappop(queue)
        if node in distances or travelled > limit:
            continue
        distances[node] = travelled
        for successor in next_nodes(node):
            step = lengths[successor if reverse else node]
            if successor not in distances and travelled + step <= limit:
                heappush(queue, (travelled + step, successor))
    return distances


def _branches(entry, entrances, below, after, lengths, remaining, limit):
    """Enumerate bounded simple paths without conflating branches at the same join."""
    pending = [((entry,), 0.0)]
    branches: dict[tuple[int, ...], tuple[set[int], float]] = {}
    visited = 0
    shared_outlet = False
    while pending and visited < _MAX_ROUTE_STATES:
        trail, travelled = pending.pop()
        visited += 1
        tail = trail[-1]
        if tail in after:
            meetings, _ = branches.setdefault(trail[:-1], (set(), travelled))
            meetings.add(tail)
            continue
        departure = travelled + lengths[tail]
        for successor in sorted(below(tail), reverse=True):
            if successor in trail:
                continue
            if departure + remaining.get(successor, float("inf")) <= limit:
                pending.append(((*trail, successor), departure))
            else:
                shared_outlet = True
    return [
        Route(
            segments,
            frozenset(entrances),
            frozenset(meetings),
            distance,
            incomplete=bool(pending),
            shared_outlet=shared_outlet,
        )
        for segments, (meetings, distance) in branches.items()
    ]


def find_routes(
    run: "CompletedRun",
    direct: set[Passage],
    blocked: set[Passage],
    limit: float = AFSTAND_M,
) -> list[Route]:
    """Find local split and rejoin routes while excluding a return through the inlet."""
    return find_parallel_routes(run.network, run.omweg_netwerk, direct, blocked, limit)


def find_parallel_routes(
    drainage: "DrainageNetwork",
    network: OmwegNetwerk,
    direct: set[Passage],
    blocked: set[Passage],
    limit: float = AFSTAND_M,
) -> list[Route]:
    """Find directed alternatives to a group of passages in the vector network."""
    if not direct:
        return []
    upstream = {source for source, _ in direct}
    downstream = {target for _, target in direct}

    def parents(node):
        return (
            s
            for s in drainage.parents.get(node, ())
            if s not in downstream and (s, node) not in blocked
        )

    def children(node):
        return (s for s in network.children.get(node, ()) if (node, s) not in blocked)

    before = _reachable(upstream, parents, network.lengths, limit)

    # A downstream search can reach part of the upstream network through a loop.
    # A route that only "rejoins" after that return is not a bypass.
    def below(node):
        return (s for s in children(node) if s not in before)

    after = _reachable(downstream - before.keys(), below, network.lengths, limit)
    by_entry: dict[int, set[Passage]] = defaultdict(set)
    for start in before:
        for entry in below(start):
            if entry not in after:
                by_entry[entry].add((start, entry))

    def reverse_below(node):
        return (
            source
            for source in drainage.parents.get(node, ())
            if source not in before and (source, node) not in blocked
        )

    remaining = _reachable(after, reverse_below, network.lengths, limit, reverse=True)
    routes = []
    for entry, entrances in sorted(by_entry.items()):
        if entry in remaining:
            routes.extend(
                _branches(
                    entry, entrances, below, after, network.lengths, remaining, limit
                )
            )
    return routes


def _direct_passages(run, points, blocked):
    """Expand positively identified intake passages and retain explicit open passages."""
    if points.empty:
        return points, blocked, set()
    assessed = points.copy()
    classified = points.classificatie
    protected = set().union(
        *(
            _edges(_value(row, "passages"))
            for _, row in points.loc[
                classified.isin({"Doorlaat", "Uitlaat"})
            ].iterrows()
        )
    )
    closed = blocked.copy()
    for i, row in points.loc[
        classified.eq("Inlaat") & points.koppelstatus.eq("gekoppeld")
    ].iterrows():
        if not (active := _edges(_value(row, "passages")) & blocked):
            continue
        identifier = _value(row, "nen3610id")
        kind = _value(row, "kunstwerktype").casefold()
        if kind == "gemaal beheerregister":
            kind = "gemaal"
        elif kind in {"duiker", "sifon", "hevel", "duikersifonhevel"}:
            kind = "duiker/sifon/hevel"
        key = kind + ":" + identifier.removeprefix("NL.WBHCODE.")
        linked = run.omweg_netwerk.structures.get(key, set())
        if identifier and active & linked:
            active |= linked - protected
            assessed.at[i, "passages"] = json.dumps(sorted(active))
            closed.update(active)
    return assessed, closed, protected


def route_geometry(network: "DrainageNetwork", route: Route) -> BaseGeometry:
    """Return the geometry of the branch between its split and rejoin."""
    return line_merge(union_all(network.segments.loc[list(route.segments)].geometry))


def _record(run, point: pd.Series, route: Route) -> dict:
    geometry = route_geometry(run.network, route)
    reference = _reference(point)
    passages = json.dumps(sorted(route.entrances))
    identity = sha256(
        f"{run.identity}|{reference}|{passages}|{route.segments}|{sorted(route.meetings)}".encode()
    )
    identity.update(geometry.wkb)
    x, y, *_ = run.network.segments.at[route.segments[0], "geometry"].coords[0]
    end_x, end_y, *_ = run.network.segments.at[route.segments[-1], "geometry"].coords[
        -1
    ]
    return {
        "omweg_id": identity.hexdigest()[:24],
        "inlaat_id": reference,
        "punt_id": _value(point, "punt_id"),
        "inlaat": _value(point, "kunstwerkcode") or _value(point, "naam") or reference,
        "bronrun": run.identity,
        "ingangen": passages,
        "lengte_m": round(route.length, 2),
        "afsluit_x": x,
        "afsluit_y": y,
        "samenkomst_x": end_x,
        "samenkomst_y": end_y,
        "omweg_dicht": None,
        "handmatig_beoordelen": False,
        "overgenomen": False,
        "keuzeconflict": False,
        "status": "te beoordelen",
        "bron": "",
        "reden": "",
        "geometry": geometry,
    }


def _same_direction(row: pd.Series, candidate: dict, tolerance: float) -> bool:
    fields = ("afsluit_x", "afsluit_y", "samenkomst_x", "samenkomst_y")
    if any(pd.isna(row.get(field)) for field in fields):
        return False
    start_x, start_y, end_x, end_y = (float(row[field]) for field in fields)
    start, end = (start_x, start_y), (end_x, end_y)
    new_start = candidate["afsluit_x"], candidate["afsluit_y"]
    new_end = candidate["samenkomst_x"], candidate["samenkomst_y"]
    direct = dist(start, new_start), dist(end, new_end)
    reverse = dist(start, new_end) + dist(end, new_start)
    return max(direct) <= tolerance and sum(direct) < reverse


def _find_saved(run, candidates, row):
    reference = _value(row, "inlaat_id")
    key = _value(row, "omweg_id")
    shape = row.geometry
    exact = [
        i
        for i, (record, _) in enumerate(candidates)
        if key == record["omweg_id"] and shape.equals(record["geometry"])
    ]
    if exact:
        return exact[0]
    # A saved choice specifies a directed route. A loose line can be
    # matched spatially because the selected network provides its direction.
    recorded = key or _value(row, "bronrun") or _value(row, "ingangen")
    tolerance = min(run.tolerance, 1.0)
    nearby = [
        i
        for i, (record, _) in enumerate(candidates)
        if (not reference or reference == record["inlaat_id"])
        and shape.hausdorff_distance(record["geometry"]) <= tolerance
        and (not recorded or reference and _same_direction(row, record, tolerance))
    ]
    return nearby[0] if len(nearby) == 1 else None


def _match_choices(run, candidates, saved):
    choices: dict[int, set[bool]] = defaultdict(set)
    review = set()
    unmatched = []
    if saved is not None:
        for _, row in saved.to_crs(run.network.crs).iterrows():
            index = _find_saved(run, candidates, row)
            value = _bool(row.get("omweg_dicht"))
            if index is None:
                unresolved = row.to_dict()
                unresolved.update(
                    status="te beoordelen",
                    omweg_dicht=value,
                    overgenomen=False,
                    ingangen=None,
                    bgt_beschikbaar=None,
                    hydamo_beschikbaar=None,
                    reden="Ingelezen omweg niet eenduidig gekoppeld aan een inlaat en tak.",
                )
                unmatched.append(unresolved)
            elif _bool(row.get("keuzeconflict")):
                choices[index].update({True, False})
            elif value is not None:
                choices[index].add(value)
            elif _bool(row.get("handmatig_beoordelen")):
                review.add(index)
    return choices, review, unmatched


def write_omwegen(path: Path, omwegen: gpd.GeoDataFrame | None) -> None:
    """Append the evaluated decisions to an already prepared GeoPackage."""
    if omwegen is not None and (
        not omwegen.empty or OMWEGEN_LAYER in pyogrio.list_layers(path)[:, 0]
    ):
        pyogrio.write_dataframe(
            omwegen,
            path,
            layer=OMWEGEN_LAYER,
            driver="GPKG",
            geometry_type="MultiLineString",
            promote_to_multi=True,
        )


def assess_omwegen(
    run: "CompletedRun",
    points: gpd.GeoDataFrame,
    blocked: set[Passage],
    saved: gpd.GeoDataFrame | None = None,
) -> tuple[gpd.GeoDataFrame, set[Passage], gpd.GeoDataFrame]:
    """Apply validated route decisions to the same network used by the calculation."""
    points, direct, protected = _direct_passages(run, points, blocked)
    by_identity: dict[str, tuple[dict, Route]] = {}
    if not points.empty:
        for _, point in points.loc[
            points.classificatie.eq("Inlaat") & points.koppelstatus.eq("gekoppeld")
        ].iterrows():
            passages = _edges(_value(point, "passages")) & direct
            for route in find_routes(run, passages, direct):
                record = _record(run, point, route)
                by_identity.setdefault(record["omweg_id"], (record, route))
    candidates = list(by_identity.values())
    imported, pending_review, unmatched = _match_choices(run, candidates, saved)
    for i, (record, route) in enumerate(candidates):
        sources = run.omweg_bronnen
        choices = imported.get(i, set())
        choice = next(iter(choices)) if len(choices) == 1 else None
        record.update(
            omweg_dicht=choice,
            overgenomen=choice is not None,
            keuzeconflict=len(choices) > 1,
            handmatig_beoordelen=not choices and i in pending_review,
            bgt_beschikbaar=sources.bgt is not None,
            hydamo_beschikbaar=sources.hydamo_available,
        )
        if route.passages & protected:
            record["status"] = "open"
            record["reden"] = "Een Doorlaat of Uitlaat houdt deze verbinding open."
        elif record["keuzeconflict"]:
            record["reden"] = "Tegenstrijdige opgeslagen keuzes voor dezelfde omweg."
        elif choice is False:
            record.update(status="open", reden="Uit de selectie verwijderd.")
        elif route.incomplete:
            record["reden"] = (
                "De ingang heeft te veel mogelijke routes voor een eenduidige afsluiting."
            )
        elif route.shared_outlet:
            record["reden"] = "De ingang geeft ook toegang tot een zelfstandige tak."
        elif choice is True:
            record.update(status="dicht", reden="Opgeslagen afsluiting overgenomen.")
        elif record["handmatig_beoordelen"]:
            record["reden"] = "Ingelezen omweg zonder opgeslagen keuze."
        else:
            evidence, reason = sources.evidence(run, route, record["geometry"])
            record.update(
                status="dicht" if evidence else "te beoordelen",
                bron=evidence,
                reden=reason,
            )

    # A shared entrance must remain available to an explicitly open or still
    # uncertain branch. Apply all decisions together, independent of row order.
    closing = protect_shared_entrances(candidates)
    effective = direct.union(*(route.entrances for _, route in closing))
    records = [record for record, _ in candidates] + unmatched
    features = gpd.GeoDataFrame(
        records, geometry=[r["geometry"] for r in records], crs=run.network.crs
    )
    for field in ("omweg_dicht", "bgt_beschikbaar", "hydamo_beschikbaar"):
        features[field] = pd.array(
            features.get(field, [None] * len(features)), dtype="boolean"
        )
    return points, effective, features


def protect_shared_entrances(
    candidates: list[tuple[dict, Route]],
) -> list[tuple[dict, Route]]:
    """Retain entrances that also give access to a route that should stay open."""
    open_edges = set().union(
        *(route.passages for record, route in candidates if record["status"] != "dicht")
    )
    closing = [
        (record, route) for record, route in candidates if record["status"] == "dicht"
    ]
    while conflicts := [
        (record, route) for record, route in closing if route.entrances & open_edges
    ]:
        for record, route in conflicts:
            record.update(
                status="te beoordelen",
                reden="De ingang wordt ook gebruikt door een open omweg.",
            )
            open_edges.update(route.passages)
        closing = [
            (record, route) for record, route in closing if record["status"] == "dicht"
        ]
    return closing
