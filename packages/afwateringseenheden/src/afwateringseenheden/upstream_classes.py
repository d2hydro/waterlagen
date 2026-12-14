"""Link optional intake classifications to directed passages in one production."""

import json
from collections import defaultdict
from hashlib import file_digest
from pathlib import Path

import geopandas as gpd
import pandas as pd
from shapely.geometry import Point
from shapely.ops import nearest_points
from waterlagen.logger import get_logger

from .classificatiebron import (
    BASIS_BESTAND,
    CLASS_LAYER,
    lees_classificaties,
    normaliseer_klassen,
)
from .objects import read_puntobjecten
from .upstream_network import CompletedRun
from .upstream_source_check import closest_structures, nearest_reference

logger = get_logger(__name__)

_NEARBY_NODES = "Bij dit punt liggen "
_MULTIPLE_OUTLETS = "Op dit knooppunt beginnen meerdere afgaande waterlopen."


class MissingHydamoSource(ValueError):
    """Signal that source-dependent operations require a missing input file."""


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
            raise MissingHydamoSource(f"HyDAMO-bron van de run ontbreekt: {path}")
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
                reason = (
                    f"{_NEARBY_NODES}{len(sites)} verschillende netwerkknooppunten."
                )
            elif generic and not selected and not location_only and evidence:
                reason = "Koppel dit punt aan het gevonden kunstwerk."
            elif manual:
                reason = "De opgeslagen passage is op dit punt niet teruggevonden."
            else:
                reason = _MULTIPLE_OUTLETS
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


def basisclassificaties(
    run: CompletedRun, objects: gpd.GeoDataFrame | None = None
) -> tuple[gpd.GeoDataFrame | None, set[tuple[int, int]]]:
    """Lees de vastgelegde afvoerbeslissingen uit de geopende basisrun."""
    path = run.path / BASIS_BESTAND
    info = run.metadata.get("kunstwerkclassificaties")
    if info is None:
        if path.is_file():
            return lees_opgeslagen_classificaties(run, path, objects)
        return None, set()
    if info.get("bestand") != BASIS_BESTAND or info.get("laag") != CLASS_LAYER:
        raise ValueError("Ongeldige verwijzing naar inlaten en doorlaten in run.json.")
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
    return lees_opgeslagen_classificaties(run, path, objects)


def _saved_structure_id(row: pd.Series) -> str:
    if _value(row, "koppelbron") == "BGT":
        identifier = _value(row, "bgt_id")
        return f"bgt:{identifier.casefold()}" if identifier else ""
    identifier = _value(row, "nen3610id").casefold().removeprefix("nl.wbhcode.")
    return f"hydamo:{identifier}" if identifier else ""


def _saved_structure_location(
    objects: gpd.GeoDataFrame, point: Point, tolerance: float
) -> Point | None:
    nearby = objects.loc[objects.geometry.distance(point).le(tolerance)]
    locations = closest_structures(nearby, point).geometry.drop_duplicates()
    return locations.iloc[0] if len(locations) == 1 else None


def _saved_network_site(
    run: CompletedRun, point: Point, nearby: gpd.GeoDataFrame, *, nearest: bool
) -> tuple[tuple[float, float], frozenset[tuple[int, int]]] | None:
    # Resolve the site before intersecting saved candidates. An overlapping
    # candidate alone cannot distinguish between different nearby nodes.
    sites = {}
    for connection in nearby.itertuples():
        xy = (connection.geometry.x, connection.geometry.y)
        passages = run.network.passages_at_end[(*xy, connection.van_segment)]
        if passages:
            sites[xy, passages] = connection.geometry.distance(point)
    if not sites:
        return None
    closest = min(sites.values()) if nearest else run.tolerance
    candidates = [
        site for site, distance in sites.items() if distance <= closest + 1e-6
    ]
    touching = _touching_outlets(
        run, point, {target for _, passages in candidates for _, target in passages}
    )
    if touching:
        candidates = [
            (xy, passages)
            for xy, passages in candidates
            if any(target in touching for _, target in passages)
        ]
    return candidates[0] if len(candidates) == 1 else None


def _saved_open_passages(
    run: CompletedRun,
    row: pd.Series,
    inlet_passages: dict[tuple[int, int], list[int]],
    points: gpd.GeoDataFrame,
    objects: gpd.GeoDataFrame | None,
) -> set[tuple[int, int]]:
    if _confirmed(row, "bevestigd"):
        return set()
    try:
        candidates = set(map(tuple, json.loads(_value(row, "kandidaten") or "[]")))
    except (TypeError, ValueError):
        return set()
    opposing = candidates.intersection(inlet_passages)
    if not opposing:
        return set()

    # A recorded ID needs corroboration by the network or a linked intake.
    identifier = _saved_structure_id(row)
    location_only = not any(
        _value(row, field)
        for field in (
            "koppelbron",
            "kunstwerktype",
            "kunstwerkcode",
            "waterbeheercode",
            "bron_type",
            "bron_kunstwerkcode",
            "bgt_id",
            "hydamo_id_nabij",
        )
    )
    if not identifier and not location_only:
        return set()
    point = row.geometry
    kind = _value(row, "kunstwerktype").casefold()
    structure_location = None
    known_objects = None
    if (
        objects is not None
        and not objects.empty
        and identifier.startswith("hydamo:")
        and kind in {"stuw", "gemaal"}
    ):
        ids = (
            objects.nen3610id.astype("string")
            .str.casefold()
            .str.removeprefix("nl.wbhcode.")
        )
        known_objects = objects.loc[
            ids.eq(identifier.removeprefix("hydamo:")) & objects.kunstwerktype.eq(kind)
        ]
        structure_location = _saved_structure_location(
            known_objects, point, run.tolerance
        )
        if structure_location is not None:
            point = structure_location
    nearby = _connections(run, point)
    linked = nearby.iloc[0:0]
    if identifier.startswith("hydamo:") and "kunstwerk_bron_id" in nearby:
        key = f"{kind}:{identifier.removeprefix('hydamo:')}"
        linked = nearby.loc[
            nearby.kunstwerk_bron_id.astype("string").str.casefold().eq(key)
        ]
    site = _saved_network_site(
        run, point, nearby if linked.empty else linked, nearest=bool(identifier)
    )
    if site is None:
        return set()

    if identifier and linked.empty:
        reason = _value(row, "beoordelingsreden")
        # Older assessments recorded why an open class was left unlinked.
        # Preserve evidence of a separate or unresolved structure.
        if (
            structure_location is None
            and reason
            and reason != _MULTIPLE_OUTLETS
            and not reason.startswith(_NEARBY_NODES)
        ):
            return set()
        # A grouped structure's node can carry another structure's ID. Use
        # the matching intake's location and its already linked passages.
        matching_inlets = set()
        for index in {index for edge in opposing for index in inlet_passages[edge]}:
            inlet = points.loc[index]
            if _saved_structure_id(inlet) != identifier or _confirmed(
                inlet, "bevestigd"
            ):
                continue
            if structure_location is not None:
                inlet_location = _saved_structure_location(
                    known_objects, inlet.geometry, run.tolerance
                )
                if inlet_location is not None and inlet_location.equals(
                    structure_location
                ):
                    matching_inlets.add(index)
            elif known_objects is None:
                inlet_site = _saved_network_site(
                    run, inlet.geometry, _connections(run, inlet.geometry), nearest=True
                )
                if inlet_site == site:
                    matching_inlets.add(index)
        opposing = {
            edge
            for edge in opposing
            if matching_inlets.intersection(inlet_passages[edge])
        }
    _, passages = site
    touching = _touching_outlets(run, point, {target for _, target in passages})
    return {edge for edge in opposing & passages if not touching or edge[1] in touching}


def lees_opgeslagen_classificaties(
    run: CompletedRun, path: Path, objects: gpd.GeoDataFrame | None = None
) -> tuple[gpd.GeoDataFrame, set[tuple[int, int]]]:
    """Lees de vastgelegde passages en controleer ze op tegenstrijdige klassen."""
    points = lees_classificaties(
        path, CLASS_LAYER, "classificatie", require_recognized=False
    )
    if not points.empty and not {"passages", "koppelstatus"}.intersection(points):
        return assess(run, points, objects)
    points = points.to_crs(run.network.crs)
    if points.empty:
        return points, set()
    if not {"bronrun", "passages", "koppelstatus"} <= set(points):
        raise ValueError(f"Onvolledige inlaatbeoordelingen in {path}.")
    if not points.bronrun.fillna("").eq(run.identity).all():
        raise ValueError(
            f"De opgeslagen inlaatbeoordelingen horen bij een andere basisrun: {path}."
        )
    statuses = {"gekoppeld", "te beoordelen", "ongekoppeld", "overgeslagen"}
    points_by_edge: dict[tuple[int, int], list[int]] = defaultdict(list)
    inlet_passages: dict[tuple[int, int], list[int]] = defaultdict(list)
    for row in points.itertuples():
        if row.koppelstatus not in statuses:
            raise ValueError(
                f"Ongeldige koppelstatus bij punt {row.punt_id} in {path}."
            )
        error = f"Ongeldige opgeslagen passages bij punt {row.punt_id} in {path}."
        try:
            values = json.loads(row.passages)
            passages = {(source, target) for source, target in values}
        except (TypeError, ValueError) as cause:
            raise ValueError(error) from cause
        if not isinstance(values, list) or any(
            type(source) is not int or type(target) is not int
            for source, target in passages
        ):
            raise ValueError(error)
        if passages:
            restored = run.network.old_structure_passages.get(
                (str(getattr(row, "kunstwerkcode", "")), frozenset(passages))
            )
            if restored is not None:
                encoded = json.dumps(sorted(restored))
                candidates = getattr(row, "kandidaten", None)
                if isinstance(candidates, str) and candidates == row.passages:
                    points.at[row.Index, "kandidaten"] = encoded
                passages = restored
                points.at[row.Index, "passages"] = encoded
        if any(
            source not in run.network.parents.get(target, ())
            for source, target in passages
        ):
            raise ValueError(error)
        if row.koppelstatus == "gekoppeld":
            if not passages or not row.classificatie:
                raise ValueError(error)
            for edge in passages:
                points_by_edge[edge].append(row.Index)
                if row.classificatie == "Inlaat":
                    inlet_passages[edge].append(row.Index)
    if not inlet_passages:
        return points, set()

    open_points = points.loc[
        points.koppelstatus.eq("ongekoppeld")
        & points.classificatie.isin({"Doorlaat", "Uitlaat"})
    ]
    if (
        objects is None
        and "nen3610id" in open_points
        and open_points.nen3610id.notna().any()
    ):
        try:
            objects = structures(run)
        except (OSError, RuntimeError, ValueError) as error:
            logger.debug(
                "Kan de opgeslagen koppelingen alleen met het netwerk toetsen: %s",
                error,
            )
    for index, row in open_points.iterrows():
        for edge in _saved_open_passages(run, row, inlet_passages, points, objects):
            points_by_edge[edge].append(index)
    inlets = set(points.index[points.classificatie.eq("Inlaat")])
    applied = _mark_conflicts(points, inlets, points_by_edge)
    blocked = {
        edge
        for edge, indices in inlet_passages.items()
        if applied.intersection(indices)
    }
    return points, blocked
