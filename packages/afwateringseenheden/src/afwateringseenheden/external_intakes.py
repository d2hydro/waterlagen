"""Herken externe aanvoer bij inlaten en doorlaten."""

from collections import defaultdict

import pandas as pd
import pyogrio
from shapely.geometry import Point

from .model import CONNECTIONS_LAYER, SEGMENTS_LAYER, run_network_path


def _free_end(segments, incoming, outgoing, source, target):
    seen = set()
    while source not in seen and outgoing[source] == {target}:
        seen.add(source)
        parents = incoming[source]
        if not parents:
            line = segments.at[source]
            start, end = Point(line.coords[0]), Point(line.coords[-1])
            child = segments.at[target]
            a, b = start.distance(child), end.distance(child)
            if abs(a - b) < 1e-6:
                return None
            return start if a > b else end
        if len(parents) != 1:
            return None
        target, source = source, next(iter(parents))
    return None


def external_intake_targets(run, links, graph, blocked, rules):
    """Zoek vaste debietvragen aan een onvertakte route naar extern water."""
    candidates = []
    for link in links:
        role = link.get("bronrol")
        is_throughflow = (
            role == "verdeling" and link.get("soortverdeelpunt") == "doorlaat"
        )
        if link.get("aansluiting") != "passage" or (
            role != "inname" and not is_throughflow
        ):
            continue
        edge = link["segment_id"], link["naar_segment"]
        rule = rules.get(edge)
        if (
            rule
            and rule.kind == "debiet"
            and rule.value > 0
            and edge not in blocked
            and graph[edge[0]] == {edge[1]}
        ):
            candidates.append((link, edge, rule))
    if not candidates:
        return {}

    file = run.path / "watersysteem.gpkg"
    network_file = run_network_path(run.path)
    if not file.is_file() or not network_file.is_file():
        return {}
    layers = set(pyogrio.list_layers(network_file)[:, 0])
    if not {SEGMENTS_LAYER, CONNECTIONS_LAYER} <= layers:
        return {}
    layer = "hydroobject_primair"
    if layer not in pyogrio.list_layers(file)[:, 0]:
        return {}
    fields = set(pyogrio.read_info(file, layer=layer)["fields"])
    if "waterbeheercode" not in fields:
        return {}
    if (
        "waterbeheercode"
        not in pyogrio.read_info(network_file, layer=SEGMENTS_LAYER)["fields"]
    ):
        return {}
    managers = (
        pyogrio.read_dataframe(
            network_file,
            layer=SEGMENTS_LAYER,
            columns=["waterbeheercode"],
            read_geometry=False,
        )
        .waterbeheercode.dropna()
        .astype(str)
        .str.strip()
    )
    if managers.empty:
        return {}
    refs = pyogrio.read_dataframe(
        file,
        layer=layer,
        columns=sorted(fields & {"waterbeheercode", "naam", "bron_id"}),
    )
    codes = refs.waterbeheercode.astype("string").str.strip()
    refs = refs[codes.notna() & codes.ne("") & ~codes.isin(managers.unique())].to_crs(
        run.network.crs
    )
    if refs.empty:
        return {}

    # De fysieke verbindingen kunnen ook een aanvoerlijn bevatten die de
    # rekenroutering wegens de digitaliseerrichting niet als ouder gebruikt.
    edges = pyogrio.read_dataframe(
        network_file,
        layer=CONNECTIONS_LAYER,
        columns=["van_segment", "naar_segment"],
        read_geometry=False,
    )
    incoming, outgoing = defaultdict(set), defaultdict(set)
    for source, target in edges[["van_segment", "naar_segment"]].itertuples(
        index=False, name=None
    ):
        incoming[target].add(source)
        outgoing[source].add(target)
    targets = {}
    for link, edge, rule in candidates:
        point = _free_end(run.network.segments.geometry, incoming, outgoing, *edge)
        if point is None:
            continue
        positions = refs.sindex.query(
            point, predicate="dwithin", distance=run.tolerance
        )
        names = {}
        for ref in refs.iloc[positions].itertuples():
            name = getattr(ref, "naam", None)
            if pd.isna(name) or not str(name).strip():
                name = getattr(ref, "bron_id", None)
            if pd.isna(name) or not str(name).strip():
                name = f"object {ref.Index}"
            name = str(name).strip()
            key = str(ref.waterbeheercode).strip(), name.casefold()
            distance = point.distance(ref.geometry)
            if key not in names or distance < names[key][1]:
                names[key] = (name, distance)
        if not names:
            continue
        source_managers = {code for code, _ in names}
        if len(source_managers) > 1:
            options = ", ".join(
                sorted(f"{name} ({code})" for (code, _), (name, _) in names.items())
            )
            link.update(
                koppelstatus="te beoordelen",
                reden=f"Meerdere externe bronwaterlopen bij het aanvoeruiteinde: {options}.",
            )
            continue
        if len(names) == 1:
            name, distance = next(iter(names.values()))
            metres = f"{distance:.2f}".replace(".", ",")
            link["bronaanname"] = (
                f"Externe aanvoer uit {name} aangenomen; afstand tot de bronlijn {metres} m."
            )
        else:
            options = ", ".join(sorted(name for name, _ in names.values()))
            manager = next(iter(source_managers))
            link["bronaanname"] = (
                f"Externe aanvoer aangenomen bij waterbeheerder {manager}; mogelijke bronwaterlopen: {options}."
            )
        targets[edge] = rule.value
    return targets
