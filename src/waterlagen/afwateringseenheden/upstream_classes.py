"""Link optional intake classifications to directed passages in one production."""

import json
from collections import defaultdict
from hashlib import file_digest
from pathlib import Path

import geopandas as gpd
import pandas as pd
from shapely.geometry import Point
from shapely.ops import nearest_points

from .classificatiebron import (
    BASIS_BESTAND,
    CLASS_LAYER,
    lees_classificaties,
    normaliseer_klassen,
)
from .objects import read_puntobjecten
from .upstream_network import CompletedRun
from .upstream_source_check import closest_structures, nearest_reference

CLASSIFICATION_POLICY = "directe-passages-v2"
_BRANCH_CHOICE_REASON = "Op dit knooppunt beginnen meerdere afgaande waterlopen."


def structures(run: CompletedRun) -> gpd.GeoDataFrame:
    """Load the selected authorities' source objects, including unconnected objects."""
    params = run.metadata["parameters"]
    codes = str(params.get("waterbeheercode") or "").split(",")
    codes = [v.strip() for v in codes if v.strip()]
    own = params.get("eigen_hydamo")
    source = run.metadata.get("inputs", {}).get("hydamo", {}).get("path")
    frames = []
    for path, replacement in ((source, False), (own, True)):
        if not path or (
            not replacement and own and not params.get("overige_waterschappen")
        ):
            continue
        if not Path(path).is_file():
            raise ValueError(f"HyDAMO-bron van de run ontbreekt: {path}")
        frame = read_puntobjecten(
            Path(path),
            spatial_selection=run.coverage,
            spatial_selection_crs=run.network.crs,
            own_authority=codes[0] if replacement and len(codes) == 1 else None,
            waterbeheercodes=codes
            if replacement or not params.get("overige_waterschappen")
            else None,
        )
        if not replacement and own:
            frame = frame[~frame.waterbeheercode.isin(codes)]
        frames.append(frame)
    if frames:
        frame = gpd.GeoDataFrame(
            pd.concat(frames, ignore_index=True), crs=frames[0].crs
        )
        frame = frame.rename(
            columns={"objecttype": "kunstwerktype", "code": "kunstwerkcode"}
        ).to_crs(run.network.crs)
    else:
        frame = gpd.GeoDataFrame(geometry=[], crs=run.network.crs)
    fields = [
        "waterbeheercode",
        "kunstwerktype",
        "kunstwerkcode",
        "nen3610id",
        "naam",
        "geometry",
    ]
    return frame.reindex(columns=fields)


def _value(row: pd.Series, key: str) -> str:
    value = row.get(key)
    return "" if pd.isna(value) else str(value).strip()


def _confirmed(row: pd.Series, field: str) -> bool:
    return _value(row, field).lower() in {"true", "1", "1.0"}


def _connections(run: CompletedRun, point: Point) -> gpd.GeoDataFrame:
    rows = run.network.connections
    nearby = rows.sindex.query(point.buffer(run.tolerance), predicate="intersects")
    return rows.iloc[nearby]


def _segment_start(run: CompletedRun, segment: int) -> Point:
    return Point(run.network.segments.at[segment, "geometry"].coords[0])


def _touching_outlets(
    run: CompletedRun, point: Point, downstream_segments: set[int]
) -> set[int]:
    return {
        target
        for target in downstream_segments
        if _segment_start(run, target).distance(point) <= 1e-6
    }


def _at_object(rows: gpd.GeoDataFrame, obj: pd.Series) -> gpd.GeoDataFrame:
    nen = _value(obj, "nen3610id")
    kind = _value(obj, "kunstwerktype").lower()
    if nen:
        key = kind + ":" + nen.removeprefix("NL.WBHCODE.")
        return rows.loc[rows.kunstwerk_bron_id.eq(key)]
    return rows.loc[
        rows.objecttype.eq(kind)
        & rows.kunstwerk_code.eq(_value(obj, "kunstwerkcode"))
        & rows.kunstwerk_waterbeheercode.eq(_value(obj, "waterbeheercode"))
    ]


def _missing_object_reason(
    objects: gpd.GeoDataFrame,
    point: Point,
    kind: str,
    code: str,
    authority: str,
    nen: str,
    radius: str,
    describe_missing: bool,
) -> str:
    label = kind or "stuw of gemaal"
    qualifier = " met dit HyDAMO-ID" if nen else ""
    reason = (
        f"Geen HyDAMO-{label}{qualifier} binnen {radius} m." if describe_missing else ""
    )
    field, value = ("nen3610id", nen) if nen else ("kunstwerkcode", code)
    if value:
        matches = objects[
            objects[field].astype("string").str.casefold().eq(value.casefold())
        ]
        if kind:
            matches = matches[matches.kunstwerktype.str.casefold().eq(kind)]
        if authority:
            matches = matches[matches.waterbeheercode.astype("string").eq(authority)]
        if len(matches) == 1:
            obj = matches.iloc[0]
            distance = obj.geometry.distance(point)
            if distance > 0:
                name = f"{obj.kunstwerktype} {_value(obj, 'kunstwerkcode')}".strip()
                reason += (
                    f" {name[0].upper()}{name[1:]} ligt {distance:.0f} m verderop."
                )
    return reason.strip()


def incoming_segments(run: CompletedRun, obj: pd.Series) -> list[int]:
    """Get incoming ends of confirmed object nodes, also at terminal pump nodes."""
    rows = _at_object(_connections(run, obj.geometry), obj)
    incoming = {
        segment
        for row in rows.itertuples()
        for segment in run.network.incoming_at_end[
            (row.geometry.x, row.geometry.y, row.van_segment)
        ]
    }
    return sorted(incoming)


def _point_label(row: pd.Series, position: int) -> str:
    name = _value(row, "naam")
    code = _value(row, "kunstwerkcode") or _value(row, "bron_kunstwerkcode")
    fid = _value(row, "bron_fid")
    identifier = f"bronrij {fid}" if fid else _value(row, "punt_id")
    label = " · ".join(
        dict.fromkeys(value for value in (name, code, identifier) if value)
    )
    return f"{label or f'Punt {position + 1}'} ({row.classificatie})"


def assess(
    run: CompletedRun, points: gpd.GeoDataFrame, objects: gpd.GeoDataFrame | None = None
) -> tuple[gpd.GeoDataFrame, set[tuple[int, int]]]:
    """Link the points and close every directly connected outlet at each intake."""
    if points.crs is None or "classificatie" not in points:
        raise ValueError("Puntenlaag vereist een CRS en het veld classificatie.")
    frame = points.to_crs(run.network.crs).reset_index(drop=True)
    if not frame.geometry.geom_type.eq("Point").all() or frame.geometry.is_empty.any():
        raise ValueError("Elke classificatie vereist een puntlocatie.")
    normaliseer_klassen(frame, "classificatie")
    if objects is None:
        objects = structures(run)
    # Recalculate these distances as numbers, including after importing older GeoPackages.
    for field in ("hydamo_afstand_m", "bgt_afstand_m"):
        frame[field] = pd.Series(float("nan"), index=frame.index, dtype="float64")
    points_by_edge: dict[tuple[int, int], list[int]] = defaultdict(list)
    radius = f"{run.tolerance:.2f}".replace(".", ",")
    for index, row in frame.iterrows():
        if not row.classificatie:
            frame.at[index, "beoordelingsreden"] = row.klasse_opmerking
            frame.at[index, "bronmelding"] = ""
            frame.at[index, "koppelstatus"] = "overgeslagen"
            frame.at[index, "kandidaten"] = "[]"
            frame.at[index, "passages"] = "[]"
            frame.at[index, "bronrun"] = run.identity
            continue
        near = objects.iloc[
            objects.sindex.query(
                row.geometry, predicate="dwithin", distance=run.tolerance
            )
        ]
        local_objects = near
        kind, code, authority, nen = (
            _value(row, k)
            for k in ("kunstwerktype", "kunstwerkcode", "waterbeheercode", "nen3610id")
        )
        kind = (kind or _value(row, "bron_type")).casefold()
        generic = kind in {"", "punt", "regelmiddel"}
        if kind == "gemaal beheerregister":
            kind = "gemaal"
        elif kind in {"duiker", "sifon", "hevel", "duikersifonhevel"}:
            kind = "duiker/sifon/hevel"
        for field, value in (
            ("kunstwerktype", kind),
            ("waterbeheercode", authority),
            ("nen3610id", nen),
        ):
            if value:
                near = near.loc[
                    near[field].astype(str).str.casefold().eq(value.casefold())
                ]
        source = _value(row, "koppelbron")
        selected_id = nen if source == "HyDAMO" else _value(row, "bgt_id")
        evidence, unavailable = {}, []
        selected = None
        ambiguous = False
        if generic or near.empty or source:
            match_reference = not source and kind not in {"stuw", "gemaal"}
            evidence, unavailable = nearest_reference(
                run,
                row.geometry,
                local_objects,
                source or ("HyDAMO" if nen else ""),
                selected_id or nen,
                source_code=code if match_reference else "",
                hydamo_kind=kind if match_reference and not generic else "",
            )
            if match_reference:
                reference = evidence.get("HyDAMO")
                if (
                    reference
                    and (generic or reference.kind == kind)
                    and (not nen or reference.identifier == nen)
                ):
                    ambiguous = reference.ambiguous
                    if (
                        not ambiguous
                        and pd.notna(reference.identifier)
                        and reference.identifier
                    ):
                        selected = reference
                        source = "HyDAMO"
                        if not _value(row, "bron_kunstwerkcode"):
                            frame.at[index, "bron_kunstwerkcode"] = code or None
                        if not _value(row, "bron_type"):
                            frame.at[index, "bron_type"] = (
                                _value(row, "kunstwerktype") or None
                            )
                        frame.at[index, "koppelbron"] = source
                        frame.at[index, "kunstwerktype"] = selected.kind
                        frame.at[index, "kunstwerkcode"] = selected.code
                        frame.at[index, "nen3610id"] = selected.identifier
            else:
                reference = evidence.get(source)
                if reference and selected_id and reference.identifier == selected_id:
                    selected = reference
        if selected and source == "HyDAMO":
            near = local_objects.loc[local_objects.nen3610id.eq(selected.identifier)]
        elif len(near) > 1 and not (
            source or ambiguous or _confirmed(row, "bevestigd")
        ):
            near = closest_structures(near, row.geometry)
            ambiguous = len(near) > 1
        identified = (
            len(near) == 1
            and not ambiguous
            and (not source or source == "HyDAMO" and selected is not None)
        )
        point = near.iloc[0].geometry if identified else row.geometry
        if selected:
            point = nearest_points(row.geometry, selected.geometry)[1]
        nearby_rows = _connections(run, point)
        linked = (
            _at_object(nearby_rows, near.iloc[0])
            if identified
            else nearby_rows.iloc[0:0]
        )
        if selected and linked.empty:
            # At a line or polygon use the node on the chosen structure when available.
            on_structure = nearby_rows.geometry.distance(selected.geometry).le(1e-6)
            if on_structure.any():
                nearby_rows = nearby_rows.loc[on_structure]
        site_distances: dict[frozenset[tuple[int, int]], float] = {}
        object_ends = set()
        for connection in (linked if not linked.empty else nearby_rows).itertuples():
            end = (connection.geometry.x, connection.geometry.y, connection.van_segment)
            distance = connection.geometry.distance(point)
            if not linked.empty or distance <= 1e-6:
                object_ends.add(end)
            passages = run.network.passages_at_end[end]
            if passages:
                site_distances[passages] = min(
                    distance, site_distances.get(passages, distance)
                )
        sites = set(site_distances)
        if selected and len(sites) > 1:
            # Use the nearest network node to the location on the linked structure.
            nearest_distance = min(site_distances.values())
            sites = {
                site
                for site, distance in site_distances.items()
                if distance <= nearest_distance + 1e-6
            }
        candidates: set[tuple[int, int]] = set().union(*sites)
        manual = not source and _confirmed(row, "bevestigd")
        location_only = not (nen or code or kind or ambiguous)
        network_candidates = candidates
        # A structure node can group endpoints metres apart. Prefer outlets
        # starting at the structure itself, allowing only coordinate round-off.
        downstream_segments = {target for _, target in candidates}
        touching = _touching_outlets(run, point, downstream_segments)
        if touching:
            candidates = {edge for edge in candidates if edge[1] in touching}
        active: set[tuple[int, int]] = set()
        requested = set()
        if manual and _value(row, "bronrun") == run.identity:
            requested = {
                (int(source), int(target))
                for source, target in json.loads(_value(row, "passages") or "[]")
            }
        possible_sites = [
            candidates.intersection(edges)
            for edges in sites
            if not candidates.isdisjoint(edges)
        ]
        if len(possible_sites) > 1 and requested:
            possible_sites = [edges for edges in possible_sites if requested <= edges]
        site = possible_sites[0] if len(possible_sites) == 1 else set()
        known_site = not ambiguous and (
            selected is not None
            or not linked.empty
            or (not source and location_only and len(near) <= 1)
            or (identified and bool(touching))
        )
        if row.classificatie == "Inlaat":
            # A saved branch selection may identify the site, but never limits
            # the outlets closed at that site. Recompute from the current run.
            if known_site or (requested and requested <= site):
                active = site
        elif requested and requested <= network_candidates:
            active = requested
            candidates = candidates | requested
        elif not manual and known_site and len({target for _, target in site}) == 1:
            active = site
        source_note = ""
        if near.empty and not evidence and (not active or not generic):
            if not run.coverage.covers(row.geometry):
                source_note = "Het punt ligt buiten de dekking van deze run."
            elif len(unavailable) == 2:
                source_note = "HyDAMO en BGT konden niet volledig worden gecontroleerd."
            elif unavailable:
                checked = "HyDAMO" if "BGT" in unavailable else "BGT"
                source_note = (
                    f"Geen {checked}-kunstwerk binnen {radius} m gevonden. "
                    f"{unavailable[0]} niet volledig gecontroleerd."
                )
            else:
                source_note = (
                    f"Geen kunstwerk binnen {radius} m gevonden in HyDAMO of BGT."
                )
        reason = ""
        if not active:
            if source and selected is None:
                reason = "Het gekozen object met dit ID is niet meer bij het bronpunt gevonden."
            elif ambiguous:
                reason = "Meerdere HyDAMO-kunstwerken liggen even dicht bij dit punt."
            elif generic and not nen and not selected and source_note:
                reason = ""
            elif near.empty and not generic and not selected:
                reason = _missing_object_reason(
                    objects,
                    row.geometry,
                    kind,
                    code,
                    authority,
                    nen,
                    radius,
                    not source_note,
                )
            elif len(near) > 1:
                reason = f"{len(near)} passende HyDAMO-kunstwerken binnen {radius} m."
            elif nearby_rows.empty:
                reason = f"Binnen {radius} m is geen knooppunt waar waterloopsegmenten op elkaar aansluiten."
            elif (
                not candidates
                and object_ends
                and object_ends <= run.network.divide_ends
            ):
                reason = "Dit punt ligt op een waterscheiding. De waterlopen stromen hier volgens de kaart uit elkaar."
            elif not candidates:
                reason = "Hier is geen doorgaande afvoerverbinding."
            elif identified and linked.empty and not touching:
                obj = near.iloc[0]
                name = f"{obj.kunstwerktype} {_value(obj, 'kunstwerkcode')}".strip()
                reason = f"De waterloopverbinding bij dit punt vermeldt {name} niet."
            elif len(sites) > 1:
                reason = f"Bij dit punt liggen {len(sites)} verschillende netwerkknooppunten."
            elif generic and not selected and not location_only and evidence:
                reason = "Koppel dit punt aan het gevonden kunstwerk."
            elif manual:
                reason = "De opgeslagen passage is op dit punt niet teruggevonden."
            else:
                reason = _BRANCH_CHOICE_REASON
        frame.at[index, "bronmelding"] = source_note
        for source in ("HyDAMO", "BGT"):
            item = evidence.get(source)
            prefix = source.lower()
            frame.at[index, prefix + "_id_nabij"] = item.identifier if item else None
            frame.at[index, prefix + "_type_nabij"] = item.kind if item else None
            frame.at[index, prefix + "_code_nabij"] = item.code if item else None
            frame.at[index, prefix + "_afstand_m"] = item.distance if item else None
        conflict_passages = active
        if row.classificatie != "Inlaat" and not manual and known_site:
            # One known site can oppose an intake before an open branch is chosen.
            conflict_passages = site
        for edge in conflict_passages:
            points_by_edge[edge].append(index)
        frame.at[index, "kandidaten"] = json.dumps(sorted(candidates))
        frame.at[index, "passages"] = json.dumps(sorted(active))
        frame.at[index, "bronrun"] = run.identity
        status = "gekoppeld"
        if not active:
            status = "te beoordelen" if row.classificatie == "Inlaat" else "ongekoppeld"
        frame.at[index, "koppelstatus"] = status
        frame.at[index, "beoordelingsreden"] = reason
        if identified and (
            not location_only or not linked.empty or active and touching
        ):
            frame.at[index, "nen3610id"] = near.iloc[0].nen3610id
    inlets = set(frame.index[frame.classificatie.eq("Inlaat")])
    applied = _mark_conflicts(frame, inlets, points_by_edge)
    blocked = {
        edge
        for edge, indices in points_by_edge.items()
        if applied.intersection(indices)
    }
    return frame, blocked


def _mark_conflicts(
    frame: gpd.GeoDataFrame,
    inlets: set[int],
    points_by_edge: dict[tuple[int, int], list[int]],
) -> set[int]:
    conflicting: dict[int, set[int]] = defaultdict(set)
    for indices in points_by_edge.values():
        affected = set(indices)
        if affected & inlets and affected - inlets:
            for index in affected:
                conflicting[index].update(affected)
    for index, neighbours in conflicting.items():
        labels = [_point_label(frame.loc[other], other) for other in sorted(neighbours)]
        frame.at[index, "beoordelingsreden"] = (
            "Tegenstrijdige klassen bij dezelfde doorgang. Controleer "
            + ", ".join(labels)
            + "."
        )
        frame.at[index, "koppelstatus"] = "te beoordelen"
    return inlets.difference(conflicting)


def _candidates_belong_to_one_site(
    run: CompletedRun, point: Point, candidates: set[tuple[int, int]]
) -> bool:
    connections = _connections(run, point)
    sites = {
        run.network.passages_at_end[end]
        for end in zip(
            connections.geometry.x,
            connections.geometry.y,
            connections.van_segment,
            strict=True,
        )
    }
    matching = [site for site in sites if not candidates.isdisjoint(site)]
    return len(matching) == 1 and candidates <= matching[0]


def _saved_location_is_unambiguous(
    run: CompletedRun, row: pd.Series, candidates: set[tuple[int, int]]
) -> bool:
    # A legacy source note could take precedence over the network assessment.
    # Only points supplied by location alone can rely on the network here.
    if (
        _value(row, "beoordelingsreden")
        or not _value(row, "bronmelding")
        or _confirmed(row, "bevestigd")
    ):
        return False
    object_fields = (
        "nen3610id",
        "bgt_id",
        "kunstwerkcode",
        "kunstwerktype",
        "bron_type",
        "koppelbron",
    )
    if any(_value(row, field) for field in object_fields):
        return False
    return _candidates_belong_to_one_site(run, row.geometry, candidates)


def _matches_automatic_hydamo_link(row: pd.Series, inlet: pd.Series) -> bool:
    if (
        not _value(row, "nen3610id")
        or _value(row, "koppelbron") not in {"", "HyDAMO"}
        or _value(row, "bronmelding")
        or _confirmed(row, "bevestigd")
        or _confirmed(inlet, "bevestigd")
        or not row.geometry.equals(inlet.geometry)
    ):
        return False
    selectors = (
        "nen3610id",
        "koppelbron",
        "kunstwerktype",
        "bron_type",
        "kunstwerkcode",
        "waterbeheercode",
    )
    return all(
        _value(row, field).casefold() == _value(inlet, field).casefold()
        for field in selectors
    )


def _saved_outlets_share_a_site(
    run: CompletedRun, point: Point, candidates: set[tuple[int, int]]
) -> bool:
    outlets = {target for _, target in candidates}
    if any(target not in run.network.segments.index for target in outlets):
        return False
    # The source object may be some distance from the input point. An automatic
    # intake at the same location already confirmed these saved passages.
    junction = _segment_start(run, min(outlets))
    return (
        point.distance(junction) <= run.tolerance
        and _touching_outlets(run, junction, outlets) == outlets
        and _candidates_belong_to_one_site(run, junction, candidates)
    )


def _review_saved_conflicts(run: CompletedRun, points: gpd.GeoDataFrame) -> None:
    if not {"kandidaten", "beoordelingsreden", "bronmelding"} <= set(points):
        return
    inlets = points.classificatie.eq("Inlaat") & points.koppelstatus.eq("gekoppeld")
    unresolved = points.classificatie.isin(["Doorlaat", "Uitlaat"]) & (
        points.koppelstatus.eq("ongekoppeld")
    )
    if not inlets.any() or not unresolved.any():
        return
    inlet_indices = set(points.index[inlets])
    points_by_edge: dict[tuple[int, int], list[int]] = defaultdict(list)
    for index, passages in points.loc[inlets, "passages"].items():
        for source, target in json.loads(passages):
            points_by_edge[int(source), int(target)].append(index)
    for index, row in points.loc[unresolved].dropna(subset=["kandidaten"]).iterrows():
        candidates = {
            (int(source), int(target)) for source, target in json.loads(row.kandidaten)
        }
        overlap = candidates.intersection(points_by_edge)
        if not overlap:
            continue
        # This legacy reason records a known site with no chosen outlet.
        branch_choice = _value(
            row, "beoordelingsreden"
        ) == _BRANCH_CHOICE_REASON and not _value(row, "bronmelding")
        known_site = branch_choice or _saved_location_is_unambiguous(
            run, row, candidates
        )
        if not known_site:
            supporting_inlets = inlet_indices.intersection(
                *(points_by_edge.get(edge, ()) for edge in candidates)
            )
            known_site = any(
                _matches_automatic_hydamo_link(row, points.loc[inlet])
                for inlet in supporting_inlets
            ) and _saved_outlets_share_a_site(run, row.geometry, candidates)
        if known_site:
            for edge in overlap:
                points_by_edge[edge].append(index)
    _mark_conflicts(points, inlet_indices, points_by_edge)


def basisclassificaties(
    run: CompletedRun, objects: gpd.GeoDataFrame | None = None
) -> tuple[gpd.GeoDataFrame | None, set[tuple[int, int]]]:
    """Lees de vastgelegde afvoerbeslissingen uit de geopende basisrun."""
    info = run.metadata.get("kunstwerkclassificaties")
    if info is None:
        return None, set()
    if info.get("bestand") != BASIS_BESTAND or info.get("laag") != CLASS_LAYER:
        raise ValueError("Ongeldige verwijzing naar inlaten en doorlaten in run.json.")
    path = run.path / BASIS_BESTAND
    if not path.is_file():
        raise ValueError(
            f"Het bestand met inlaten en doorlaten van de basisrun ontbreekt: {path}"
        )
    if info.get("sha256"):
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != info["sha256"]:
                raise ValueError(
                    f"De inlaten en doorlaten van de basisrun zijn gewijzigd: {path}"
                )
    points = lees_classificaties(path, CLASS_LAYER, "classificatie")
    evaluated = {"bronrun", "passages", "koppelstatus"} <= set(points)
    if not evaluated or not points.bronrun.eq(run.identity).all():
        return assess(run, points, objects)
    points = points.to_crs(run.network.crs)
    if info.get("koppelbeleid") != CLASSIFICATION_POLICY:
        _review_saved_conflicts(run, points)
    inlets = points.classificatie.eq("Inlaat") & points.koppelstatus.eq("gekoppeld")
    blocked = {
        (int(source), int(target))
        for passages in points.loc[inlets, "passages"]
        for source, target in json.loads(passages)
    }
    return points, blocked
