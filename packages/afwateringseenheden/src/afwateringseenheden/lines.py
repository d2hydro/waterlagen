"""Prepare and split primary HyDAMO hydroobjecten into a watersysteem."""

import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TypeVar

import geopandas as gpd
import pandas as pd
from shapely import force_2d, get_coordinates, get_point
from shapely.geometry import LineString, MultiLineString, MultiPoint, Point
from shapely.ops import split, substring
from waterlagen._crs import same_crs
from waterlagen.logger import get_logger
from waterlagen.settings import settings

logger = get_logger(__name__)

POSITION_TOLERANCE = 1e-9
ENDPOINT_GAP_M = 0.001


@dataclass(frozen=True)
class WatersysteemResult:
    """Prepared primary hydroobject segments and point-induced connections.

    ``hydroobject_segmenten`` contains primary source lines split at internal
    point locations and subsequently, by the workflow, at the requested maximum
    length. ``hydroobject_verbinding`` contains a directed, minimal connection
    tree between final ``segment_key`` values at each hydrological node. A
    segment ending at a node is ``van_segment_key`` and a segment starting there
    is ``naar_segment_key``. At a node with multiple incoming and
    outgoing segments, the lexicographically first segment of each direction
    is the deterministic main route. Connection geometries are always
    two-dimensional Points at a shared segment endpoint or at the puntobject
    that connects endpoints of distinct source hydroobjects.

    Attributes
    ----------
    hydroobject_segmenten, hydroobject_verbinding : geopandas.GeoDataFrame
        Complete prepared target-context segments and their connections.
    hydroobject_primair_bron : geopandas.GeoDataFrame, optional
        Full primary source context when culverts were supplied, retained for
        secondary connectivity independently of primary burn eligibility.
    hydroobject_primair_delen : geopandas.GeoDataFrame, optional
        All primary pieces, including excluded culvert routes of non-target
        authorities. ``brandgeschikt`` selects the primary burn geometry.
    duiker_controle : geopandas.GeoDataFrame, optional
        Unmatched or ambiguous culverts with provenance, reason and distances.
    preparation_signature : str, optional
        Identity of parallel-route inputs, settings and target schema/style,
        including preparation without culverts.
    duiker_signature : str, optional
        Input/settings identity used for snapshot reuse. None denotes the
        legacy preparation without culverts.
    extra_goal_controls : geopandas.GeoDataFrame, optional
        Unmatched and ambiguous extra goals, with source FID and reason.
    endpoint_gap_controls : geopandas.GeoDataFrame, optional
        Primary endpoint gaps requiring inspection, with candidates and distance.
    """

    hydroobject_segmenten: gpd.GeoDataFrame
    hydroobject_verbinding: gpd.GeoDataFrame
    hydroobject_primair_bron: gpd.GeoDataFrame | None = None
    hydroobject_primair_delen: gpd.GeoDataFrame | None = None
    duiker_controle: gpd.GeoDataFrame | None = None
    duiker_signature: str | None = None
    preparation_signature: str | None = None
    extra_goal_controls: gpd.GeoDataFrame | None = None
    endpoint_gap_controls: gpd.GeoDataFrame | None = None


def connection_end_sides(line: LineString, point: Point) -> tuple[str, ...]:
    """Return the connected ends at a possibly displaced connection point."""
    begin = Point(line.coords[0]).distance(point)
    end = Point(line.coords[-1]).distance(point)
    if begin == end:
        return ("begin", "eind")
    return ("begin",) if begin < end else ("eind",)


@dataclass(frozen=True)
class _Endpoint:
    """Represent one directed segment endpoint at a hydrological node."""

    segment_key: str
    bron_id: str
    direction: str
    geometry: Point


def _validate_tolerance(tolerance: float) -> None:
    """Validate the maximum point-to-line distance used for snapping."""
    if tolerance < 0:
        raise ValueError("tolerance must not be negative")


def _source_identifier(row: pd.Series, index: object) -> str:
    """Return the most useful non-empty source identifier for a feature."""
    for column in ("bron_id", "globalid", "code"):
        value = row.get(column)
        if value is not None and not pd.isna(value) and str(value).strip():
            return str(value)
    return str(index)


def _ensure_bron_id(features: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Add stable source identifiers without discarding existing attributes."""
    result = features.copy()
    result["bron_id"] = [
        _source_identifier(row, index) for index, row in result.iterrows()
    ]
    return result


def _to_project_crs(features: gpd.GeoDataFrame, *, name: str) -> gpd.GeoDataFrame:
    """Require a CRS and transform source data to the configured project CRS."""
    if features.crs is None:
        raise ValueError(f"{name} has no CRS")
    if same_crs(features.crs, settings.crs):
        return features.copy()
    logger.info("Transforming %s from %s to %s", name, features.crs, settings.crs)
    return features.to_crs(settings.crs)


def _prepare_hydroobjecten(hydroobjecten: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Transform, validate, and explode lines while preserving source identifiers."""
    source = _to_project_crs(hydroobjecten, name="hydroobjecten")
    records: list[dict[str, object]] = []
    for index, row in source.iterrows():
        geometry = row.geometry
        if geometry is None or geometry.is_empty or not geometry.is_valid:
            logger.warning(
                "Skipping invalid or empty hydroobject geometry at index %s", index
            )
            continue
        geometry = force_2d(geometry)
        if isinstance(geometry, MultiLineString):
            logger.warning("Exploding MultiLineString hydroobject at index %s", index)
            geometries: Iterable[LineString] = geometry.geoms
        elif isinstance(geometry, LineString):
            geometries = (geometry,)
        else:
            raise ValueError(
                "hydroobjecten must contain LineString or MultiLineString geometries; "
                f"index {index} has {geometry.geom_type}"
            )
        for line in geometries:
            if line.is_empty or line.length == 0:
                logger.warning("Skipping empty hydroobject line at index %s", index)
                continue
            record = row.drop(labels="geometry").to_dict()
            record["bron_id"] = _source_identifier(row, index)
            record["geometry"] = line
            records.append(record)

    if not records:
        result = source.iloc[0:0].copy()
    else:
        result = gpd.GeoDataFrame(records, geometry="geometry", crs=settings.crs)
    return _ensure_bron_id(result).reset_index(drop=True)


def _prepare_puntobjecten(puntobjecten: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Transform and validate point geometry while preserving relevant fields."""
    source = _to_project_crs(puntobjecten, name="puntobjecten")
    records: list[dict[str, object]] = []
    for index, row in source.iterrows():
        geometry = row.geometry
        if geometry is None or geometry.is_empty or not geometry.is_valid:
            logger.warning(
                "Skipping invalid or empty puntobject geometry at index %s", index
            )
            continue
        geometry = force_2d(geometry)
        if not isinstance(geometry, Point):
            raise ValueError(
                "puntobjecten must contain Point geometries; "
                f"index {index} has {geometry.geom_type}"
            )
        record = row.drop(labels="geometry").to_dict()
        record.setdefault("objecttype", "puntobject")
        record["geometry"] = geometry
        records.append(record)

    if not records:
        result = source.iloc[0:0].copy()
        if "objecttype" not in result.columns:
            result["objecttype"] = pd.Series(dtype="object")
    else:
        result = gpd.GeoDataFrame(records, geometry="geometry", crs=settings.crs)
    return _ensure_bron_id(result).reset_index(drop=True)


def _empty_verbindingen() -> gpd.GeoDataFrame:
    """Return an empty connection layer with its stable public schema."""
    return gpd.GeoDataFrame(
        {
            "van_segment_key": pd.Series(dtype="object"),
            "naar_segment_key": pd.Series(dtype="object"),
            "van_bron_id": pd.Series(dtype="object"),
            "naar_bron_id": pd.Series(dtype="object"),
            "objecttype": pd.Series(dtype="object"),
            "punt_bron_id": pd.Series(dtype="object"),
            "punt_code": pd.Series(dtype="object"),
            "punt_naam": pd.Series(dtype="object"),
            "waterbeheercode": pd.Series(dtype="object"),
        },
        geometry=gpd.GeoSeries([], crs=settings.crs),
        crs=settings.crs,
    )


def _unique_internal_positions(
    positions: Iterable[float],
    *,
    line_length: float,
) -> list[float]:
    """Keep sorted, unique positions that lie strictly inside a source line."""
    unique_positions: list[float] = []
    for position in sorted(positions):
        if math.isclose(position, 0.0, abs_tol=POSITION_TOLERANCE):
            continue
        if math.isclose(position, line_length, abs_tol=POSITION_TOLERANCE):
            continue
        if unique_positions and math.isclose(
            position,
            unique_positions[-1],
            abs_tol=POSITION_TOLERANCE,
        ):
            continue
        unique_positions.append(position)
    return unique_positions


def split_hydroobjecten_at_points(
    hydroobjecten: gpd.GeoDataFrame,
    puntobjecten: gpd.GeoDataFrame,
    *,
    tolerance: float,
) -> WatersysteemResult:
    """Split hydroobjecten at nearby points and derive inter-line connections.

    A point is projected to each LineString at distance no greater than
    ``tolerance``. Internal, unique projected positions split the source line.
    Endpoint positions are intentionally not split. Connections are derived
    after the final length segmentation, because only then every connection can
    refer to final ``segment_key`` values.

    Parameters
    ----------
    hydroobjecten : geopandas.GeoDataFrame
        LineString or MultiLineString source features. Missing source IDs are
        derived safely from ``globalid``, ``code``, or the row index.
    puntobjecten : geopandas.GeoDataFrame
        Point source features. Relevant point attributes are copied to derived
        connection records.
    tolerance : float
        Maximum projected point-to-line distance in project-CRS units.

    Returns
    -------
    WatersysteemResult
        Split source lines and deterministic point-induced connections, both in
        ``settings.crs``.
    """
    _validate_tolerance(tolerance)
    lines = _prepare_hydroobjecten(hydroobjecten)
    points = _prepare_puntobjecten(puntobjecten)
    if lines.empty or points.empty:
        return WatersysteemResult(lines, _empty_verbindingen())

    line_index = lines.sindex
    events_by_line: dict[int, list[float]] = defaultdict(list)
    unmatched_points = 0
    for point_position, point in enumerate(points.geometry):
        query_geometry = point if tolerance == 0 else point.buffer(tolerance)
        candidate_positions = line_index.query(query_geometry, predicate="intersects")
        matched = False
        for line_position in candidate_positions:
            line = lines.geometry.iloc[line_position]
            distance_to_line = point.distance(line)
            if distance_to_line > tolerance:
                continue
            projected_distance = line.project(point)
            events_by_line[line_position].append(projected_distance)
            matched = True
        if not matched:
            unmatched_points += 1

    if unmatched_points:
        logger.warning(
            "Ignored %s puntobjecten outside hydroobject tolerance %s",
            unmatched_points,
            tolerance,
        )

    records: list[dict[str, object]] = []
    split_point_count = 0
    for line_position, (_, row) in enumerate(lines.iterrows()):
        line = row.geometry
        positions = _unique_internal_positions(
            events_by_line[line_position],
            line_length=line.length,
        )
        if positions:
            parts = [
                part
                for part in split(
                    line,
                    MultiPoint([line.interpolate(position) for position in positions]),
                ).geoms
                if isinstance(part, LineString)
                and not part.is_empty
                and part.length > 0
            ]
            split_point_count += len(positions)
        else:
            parts = [line]
        for part in parts:
            record = row.drop(labels="geometry").to_dict()
            for column, endpoint in (
                ("duiker_knip_start", 0),
                ("duiker_knip_eind", -1),
            ):
                if column in record:
                    record[column] = (
                        bool(record[column])
                        and part.coords[endpoint] == line.coords[endpoint]
                    )
            record["geometry"] = part
            records.append(record)

    segmenten = gpd.GeoDataFrame(records, geometry="geometry", crs=settings.crs)
    logger.info(
        "Split %s hydroobjecten at %s point locations into %s segments",
        len(lines),
        split_point_count,
        len(segmenten),
    )
    return WatersysteemResult(segmenten, _empty_verbindingen())


def _puntattributen(puntobject: pd.Series | None) -> dict[str, object]:
    """Return stable connection attributes for an optional causing pointobject."""
    if puntobject is None:
        return {
            "objecttype": None,
            "punt_bron_id": None,
            "punt_code": None,
            "punt_naam": None,
            "waterbeheercode": None,
        }
    return {
        "objecttype": puntobject.get("objecttype"),
        "punt_bron_id": puntobject.get("bron_id"),
        "punt_code": puntobject.get("code"),
        "punt_naam": puntobject.get("naam"),
        "waterbeheercode": puntobject.get("waterbeheercode"),
    }


def _nearest_puntobject(
    connection_point: Point,
    puntobjecten: gpd.GeoDataFrame,
    point_index,
    *,
    tolerance: float,
    assigned_junctions: dict[int, bytes | None],
) -> pd.Series | None:
    """Return the nearest point object available for this junction."""
    if puntobjecten.empty:
        return None
    query_geometry = (
        connection_point if tolerance == 0 else connection_point.buffer(tolerance)
    )
    candidate_positions = point_index.query(query_geometry, predicate="intersects")
    junction = connection_point.wkb
    candidates = [
        (connection_point.distance(puntobjecten.geometry.iloc[position]), position)
        for position in candidate_positions
        if assigned_junctions.get(position, junction) == junction
        and connection_point.distance(puntobjecten.geometry.iloc[position]) <= tolerance
    ]
    if not candidates:
        return None
    _, position = min(
        candidates,
        key=lambda candidate: (
            candidate[0],
            str(puntobjecten.iloc[candidate[1]].get("bron_id")),
        ),
    )
    return puntobjecten.iloc[position]


def _directed_connection_pairs(
    endpoints: Iterable[_Endpoint],
) -> list[tuple[_Endpoint, _Endpoint]]:
    """Create a deterministic directed tree for the segments at one node.

    Each segment contributes at most one endpoint. A node with ``n`` segments
    yields exactly ``n - 1`` pairs. Where multiple incoming and outgoing
    segments meet, the lowest segment ID in each direction forms the main
    route; the other incoming segments connect to the main outgoing segment.
    When all segments have the same direction, the lowest segment ID is the
    deterministic tree root. This is a topological fallback because the source
    geometries do not provide an incoming-to-outgoing relation at that node.
    This provides stable output for hydrologically ambiguous junctions without
    creating every possible pair.
    """
    direction_order = {"incoming": 0, "outgoing": 1}
    by_segment: dict[str, _Endpoint] = {}
    for endpoint in sorted(
        endpoints,
        key=lambda endpoint: (
            endpoint.segment_key,
            direction_order[endpoint.direction],
        ),
    ):
        by_segment.setdefault(endpoint.segment_key, endpoint)

    incoming = sorted(
        (
            endpoint
            for endpoint in by_segment.values()
            if endpoint.direction == "incoming"
        ),
        key=lambda endpoint: endpoint.segment_key,
    )
    outgoing = sorted(
        (
            endpoint
            for endpoint in by_segment.values()
            if endpoint.direction == "outgoing"
        ),
        key=lambda endpoint: endpoint.segment_key,
    )
    if incoming and outgoing:
        main_incoming = incoming[0]
        main_outgoing = outgoing[0]
        return [(main_incoming, endpoint) for endpoint in outgoing] + [
            (endpoint, main_outgoing) for endpoint in incoming[1:]
        ]
    if incoming:
        main_incoming = incoming[0]
        return [(endpoint, main_incoming) for endpoint in incoming[1:]]
    if outgoing:
        main_outgoing = outgoing[0]
        return [(main_outgoing, endpoint) for endpoint in outgoing[1:]]
    return []


StructurePassages = dict[tuple[str, frozenset[tuple[int, int]]], set[tuple[int, int]]]


_SegmentKey = TypeVar("_SegmentKey", int, str)
_XY = tuple[float, float]


def _exact_connector_pairs(
    lines: dict[_SegmentKey, LineString], anchor: _XY
) -> list[tuple[_SegmentKey, _SegmentKey, _XY]]:
    """Find two exact junctions joined by a segment at a structure."""
    ends = {key: (line.coords[0], line.coords[-1]) for key, line in lines.items()}
    sites = {min(pair, key=lambda xy: math.dist(xy, anchor)) for pair in ends.values()}
    if len(sites) != 2 or anchor not in sites:
        return []
    if sum(set(pair) == sites for pair in ends.values()) != 1:
        return []

    pairs: list[tuple[_SegmentKey, _SegmentKey, _XY]] = []
    for xy in sorted(sites):
        incoming = [key for key, (_, end) in ends.items() if end == xy]
        outgoing = [key for key, (start, _) in ends.items() if start == xy]
        if min(len(incoming), len(outgoing)) != 1 or set(incoming) & set(outgoing):
            return []
        pairs.extend((a, b, xy) for a in incoming for b in outgoing)
    return pairs


def restore_exact_structure_nodes(
    segments: gpd.GeoDataFrame,
    connections: gpd.GeoDataFrame,
    *,
    numbered: bool,
    old_passages: StructurePassages | None = None,
) -> gpd.GeoDataFrame:
    """Keep both ends of a connector when a structure point combines two exact junctions."""
    if connections.empty or "objecttype" not in connections:
        return connections
    works = connections.loc[connections.objecttype.isin(("gemaal", "stuw"))]
    if works.empty:
        return connections
    segment = "segment_id" if numbered else "segment_key"
    source, target = (
        ("van_segment", "naar_segment")
        if numbered
        else ("van_segment_key", "naar_segment_key")
    )
    id_field = "kunstwerk_bron_id" if numbered else "punt_bron_id"
    if id_field not in works:
        return connections
    segments = segments.set_index(segment, drop=False)
    removed = []
    restored = []
    # Only inspect rows of the same structure written at the same point.
    for _, rows in works.groupby([id_field, works.geometry.to_wkb()], sort=False):
        if len(rows) < 2:
            continue
        ids = set(rows[source]) | set(rows[target])
        if len(ids) != len(rows) + 1:
            continue
        anchor = rows.geometry.iloc[0].coords[0]
        lines = {i: segments.at[i, "geometry"] for i in sorted(ids)}
        pairs = _exact_connector_pairs(lines, anchor)
        if not pairs:
            continue
        removed.extend(rows.index)
        template = rows.iloc[0].to_dict()
        if old_passages is not None and pd.notna(template.get("kunstwerk_code")):
            # Previously this entire cluster was interpreted at the structure XY.
            incoming, outgoing = [], []
            for key, line in lines.items():
                start = math.dist(line.coords[0], anchor)
                end = math.dist(line.coords[-1], anchor)
                if end <= start:
                    incoming.append(key)
                if start <= end:
                    outgoing.append(key)
            old = frozenset((a, b) for a in incoming for b in outgoing if a != b)
            code = str(template["kunstwerk_code"])
            corrected = {(a, b) for a, b, xy in pairs if xy == anchor}
            old_passages[code, old] = corrected
            # A saved choice can cover every feeder of one specific receiving branch.
            for target_id in {b for _, b in corrected}:
                previous = frozenset(edge for edge in old if edge[1] == target_id)
                if previous and previous != old:
                    old_passages[code, previous] = {
                        edge for edge in corrected if edge[1] == target_id
                    }
        for a, b, xy in pairs:
            record = template.copy()
            if xy != anchor:
                for column in record:
                    if column.startswith(("kunstwerk_", "punt_")) or column in (
                        "objecttype",
                        "waterbeheercode",
                    ):
                        record[column] = None
            record.update({source: a, target: b, "geometry": Point(xy)})
            if not numbered:
                record.update(
                    van_bron_id=segments.at[a, "bron_id"],
                    naar_bron_id=segments.at[b, "bron_id"],
                )
            restored.append(record)
    if not restored:
        return connections
    exact = gpd.GeoDataFrame(restored, geometry="geometry", crs=connections.crs)
    combined = pd.concat([connections.drop(index=removed), exact], ignore_index=True)
    # Adjacent structures can both restore the same physical junction. Keep its tagged row.
    keys = [source, target, "geometry"]
    tagged = combined[id_field].notna()
    ordered = combined.loc[tagged].index.append(combined.loc[~tagged].index)
    duplicates = combined.loc[ordered].duplicated(keys)
    redundant = duplicates.index[duplicates & ~tagged.loc[ordered]]
    return combined.drop(index=redundant).reset_index(drop=True)


def connect_near_endpoints(
    segments: gpd.GeoDataFrame, connections: gpd.GeoDataFrame, *, numbered: bool
) -> gpd.GeoDataFrame:
    """Connect unambiguous end-to-start gaps of at most 1 mm in a metric network."""
    if (
        segments.empty
        or not segments.crs
        or segments.crs.axis_info[0].unit_conversion_factor != 1
    ):
        return connections
    segment = "segment_id" if numbered else "segment_key"
    source, target = (
        ("van_segment", "naar_segment")
        if numbered
        else ("van_segment_key", "naar_segment_key")
    )
    starts = list(map(tuple, get_coordinates(get_point(segments.geometry, 0))))
    ends = list(map(tuple, get_coordinates(get_point(segments.geometry, -1))))
    ids = list(segments[segment])
    endpoints = dict(zip(ids, zip(starts, ends, strict=True), strict=True))
    sites = sorted(set(starts) | set(ends))
    points = gpd.GeoSeries.from_xy(*zip(*sites, strict=True), crs=segments.crs)
    left, right = points.sindex.query(
        points, predicate="dwithin", distance=ENDPOINT_GAP_M
    )
    neighbours = defaultdict(set)
    distinct = left != right
    for i, j in zip(left[distinct], right[distinct], strict=True):
        neighbours[sites[i]].add(sites[j])
    if not neighbours:
        return connections

    incoming, outgoing = defaultdict(list), defaultdict(list)
    for key, (start, end) in endpoints.items():
        outgoing[start].append(key)
        incoming[end].append(key)
    protected: set[tuple[float, float]] = set()
    for flag, locations in (("duiker_knip_start", starts), ("duiker_knip_eind", ends)):
        if flag in segments:
            protected.update(
                xy
                for xy, cut in zip(locations, segments[flag].fillna(False), strict=True)
                if cut
            )

    # Keep registered structures and connections at displaced structure points intact.
    attached = set()
    for row in connections.itertuples(index=False):
        anchor = (row.geometry.x, row.geometry.y)
        for key in (getattr(row, source), getattr(row, target)):
            start, end = endpoints[key]
            if start not in neighbours and end not in neighbours:
                continue
            xy = min((start, end), key=lambda point: math.dist(point, anchor))
            attached.add(xy)
            if xy != anchor or pd.notna(getattr(row, "objecttype", None)):
                protected.add(xy)

    origins = segments.set_index(segment)["bron_id"] if not numbered else None
    additions = []
    for xy, adjacent in neighbours.items():
        if len(adjacent) != 1:
            continue
        other = next(iter(adjacent))
        if xy >= other or len(neighbours[other]) != 1 or {xy, other} & protected:
            continue
        if xy in attached and other in attached:
            continue
        # A loose endpoint may join one existing node. Do not bridge two networks
        # through a tiny connector or combine several unconnected groups.
        members = {pos: set(incoming[pos] + outgoing[pos]) for pos in (xy, other)}
        if members[xy] & members[other] or any(
            len(keys) != 1 for pos, keys in members.items() if pos not in attached
        ):
            continue
        for upstream, downstream in ((xy, other), (other, xy)):
            if not incoming[upstream] or not outgoing[downstream]:
                continue
            a, b = min(incoming[upstream]), min(outgoing[downstream])
            anchor = upstream if upstream in attached else downstream
            record = {source: a, target: b, "geometry": Point(anchor)}
            if origins is not None:
                record.update(van_bron_id=origins.at[a], naar_bron_id=origins.at[b])
            additions.append(record)
    if not additions:
        return connections
    logger.info("Added %s connections across gaps of at most 1 mm", len(additions))
    extra = gpd.GeoDataFrame(additions, geometry="geometry", crs=connections.crs)
    return pd.concat([connections, extra], ignore_index=True)


def create_hydroobject_verbindingen(
    hydroobject_segmenten: gpd.GeoDataFrame,
    puntobjecten: gpd.GeoDataFrame,
    *,
    tolerance: float,
    for_complex_detection: bool = False,
    connect_legacy_gaps: bool = True,
) -> gpd.GeoDataFrame:
    """Create directed Point connections between final hydroobject segments.

    A segment ending at a node becomes ``van_segment_key``; a segment starting at
    that node becomes ``naar_segment_key``. Each hydrological node with
    ``n`` participating segments receives exactly ``n - 1`` connection records.
    A node with multiple incoming and multiple outgoing segments is
    hydrologically ambiguous. Its lexicographically first incoming and outgoing
    segment form a deterministic main route; every other incoming segment joins
    that outgoing segment, while the main incoming segment connects to every
    outgoing segment. If all segments have the same direction, the lowest
    segment ID is the deterministic tree root because no incoming-to-outgoing
    relation can be inferred from the source geometries.

    Shared segment endpoints always form a node. A pointobject within
    ``tolerance`` additionally forms a node for endpoints from distinct source
    hydroobjects, preserving attributes of the point that caused that
    connection. Geometric crossings without shared endpoints or a supporting
    pointobject do not create a connection. Internal line cuts and max-length
    cuts are therefore represented without creating all pairwise combinations.
    For flow routing, a point near a junction shared by different source
    hydroobjects can label the nearest existing junction, without merging it
    with neighbouring endpoints. Equidistant junctions remain unlabelled.
    A point can still connect loose endpoints when no such junction exists.
    Complex detection uses the original grouping to select drainage targets.
    Flow routing keeps exact junctions on either end of a connector distinct.
    With ``connect_legacy_gaps``, it also connects gaps of at most 1 mm.
    """
    _validate_tolerance(tolerance)
    segmenten = _prepare_hydroobjecten(hydroobject_segmenten)
    if "segment_key" not in segmenten.columns:
        raise ValueError("hydroobject_segmenten has no segment_key column")
    punten = _prepare_puntobjecten(puntobjecten)
    if segmenten.empty:
        return _empty_verbindingen()

    endpoint_records: list[dict[str, object]] = []
    for _, segment in segmenten.iterrows():
        line = segment.geometry
        for coordinate, direction in (
            (line.coords[0], "outgoing"),
            (line.coords[-1], "incoming"),
        ):
            endpoint_records.append(
                {
                    "segment_key": str(segment["segment_key"]),
                    "bron_id": str(segment["bron_id"]),
                    "direction": direction,
                    "duikergrens": bool(
                        segment.get(
                            "duiker_knip_start"
                            if direction == "outgoing"
                            else "duiker_knip_eind",
                            False,
                        )
                    ),
                    "geometry": Point(coordinate),
                }
            )
    endpoints = gpd.GeoDataFrame(
        endpoint_records,
        geometry="geometry",
        crs=settings.crs,
    )
    endpoint_index = endpoints.sindex
    endpoint_groups: defaultdict[bytes, list[int]] = defaultdict(list)
    for position, endpoint in enumerate(endpoints.geometry):
        endpoint_groups[endpoint.wkb].append(position)

    point_index = punten.sindex if not punten.empty else None
    records: list[dict[str, object]] = []
    connection_keys: set[tuple[str, str, bytes]] = set()

    def add_connection(
        first_endpoint: _Endpoint,
        second_endpoint: _Endpoint,
        connection_point: Point,
        puntobject: pd.Series | None,
    ) -> None:
        first_segment = first_endpoint.segment_key
        second_segment = second_endpoint.segment_key
        if first_segment == second_segment:
            return
        connection_key = (
            first_segment,
            second_segment,
            connection_point.wkb,
        )
        if connection_key in connection_keys:
            return
        connection_keys.add(connection_key)
        record = {
            "van_segment_key": first_segment,
            "naar_segment_key": second_segment,
            "van_bron_id": first_endpoint.bron_id,
            "naar_bron_id": second_endpoint.bron_id,
            "geometry": connection_point,
        }
        record.update(_puntattributen(puntobject))
        records.append(record)

    def add_node_connections(
        positions: Iterable[int],
        connection_point: Point,
        puntobject: pd.Series | None,
    ) -> None:
        node_endpoints = [
            _Endpoint(
                segment_key=str(endpoints.iloc[position]["segment_key"]),
                bron_id=str(endpoints.iloc[position]["bron_id"]),
                direction=str(endpoints.iloc[position]["direction"]),
                geometry=endpoints.geometry.iloc[position],
            )
            for position in positions
        ]
        for first_endpoint, second_endpoint in _directed_connection_pairs(
            node_endpoints
        ):
            add_connection(
                first_endpoint,
                second_endpoint,
                connection_point,
                puntobject,
            )

    point_nodes: list[tuple[list[int], pd.Series]] = []
    point_node_positions: set[int] = set()
    assigned_junctions: dict[int, bytes | None] = {}
    if point_index is not None:
        for point_position, puntobject in punten.iterrows():
            point = puntobject.geometry
            query_geometry = point if tolerance == 0 else point.buffer(tolerance)
            candidate_positions = endpoint_index.query(
                query_geometry,
                predicate="intersects",
            )
            matching_positions = [
                position
                for position in candidate_positions
                if point.distance(endpoints.geometry.iloc[position]) <= tolerance
                and not endpoints.iloc[position]["duikergrens"]
            ]
            source_ids = {
                str(endpoints.iloc[position]["bron_id"])
                for position in matching_positions
            }
            if len(source_ids) < 2:
                continue
            locations: dict[bytes, list[int]] = defaultdict(list)
            for position in matching_positions:
                locations[endpoints.geometry.iloc[position].wkb].append(position)

            # A point object can identify an existing junction, but must not
            # subsume its neighbouring junctions or the short pieces between them.
            if not for_complex_detection and any(
                endpoints.iloc[positions]["bron_id"].nunique() > 1
                for positions in locations.values()
                if len(positions) > 1
            ):
                nearby = sorted(
                    (point.distance(endpoints.geometry.iloc[positions[0]]), location)
                    for location, positions in locations.items()
                    if len(positions) > 1
                )
                nearest_distance, nearest_location = nearby[0]
                tied = len(nearby) > 1 and math.isclose(
                    nearest_distance,
                    nearby[1][0],
                    rel_tol=0.0,
                    abs_tol=POSITION_TOLERANCE,
                )
                assigned_junctions[point_position] = None if tied else nearest_location
                continue
            if len(locations) == 1:
                continue
            point_nodes.append((matching_positions, puntobject))
            point_node_positions.update(matching_positions)

    for positions in endpoint_groups.values():
        if point_node_positions.intersection(positions):
            continue
        segment_keys = {
            str(endpoints.iloc[position]["segment_key"]) for position in positions
        }
        if len(segment_keys) < 2:
            continue
        connection_point = endpoints.geometry.iloc[positions[0]]
        puntobject = (
            _nearest_puntobject(
                connection_point,
                punten,
                point_index,
                tolerance=tolerance,
                assigned_junctions=assigned_junctions,
            )
            if point_index is not None
            else None
        )
        original_positions = [
            position
            for position in positions
            if not endpoints.iloc[position]["duikergrens"]
        ]
        add_node_connections(original_positions, connection_point, puntobject)
        cut_sources = {
            endpoints.iloc[position]["bron_id"]
            for position in positions
            if endpoints.iloc[position]["duikergrens"]
        }
        for source in cut_sources:
            same_source = [
                position
                for position in positions
                if endpoints.iloc[position]["bron_id"] == source
            ]
            add_node_connections(same_source, connection_point, None)

    for positions, puntobject in point_nodes:
        add_node_connections(positions, puntobject.geometry, puntobject)

    if records:
        verbindingen = gpd.GeoDataFrame(records, geometry="geometry", crs=settings.crs)
    else:
        verbindingen = _empty_verbindingen()
    if not for_complex_detection:
        verbindingen = restore_exact_structure_nodes(
            segmenten, verbindingen, numbered=False
        )
        if connect_legacy_gaps:
            verbindingen = connect_near_endpoints(
                segmenten, verbindingen, numbered=False
            )
    logger.info(
        "Created %s unique connections between %s hydroobject segments",
        len(verbindingen),
        len(segmenten),
    )
    return verbindingen


def split_hydroobjecten_by_length(
    hydroobjecten: gpd.GeoDataFrame,
    *,
    max_length: float,
) -> gpd.GeoDataFrame:
    """Split lines into equal-length segments no longer than ``max_length``.

    The number of segments is the smallest integer that keeps each segment at
    or below ``max_length``. The source line length is then divided equally
    over those segments. Source fields and ``bron_id`` are retained.
    ``segment_key`` is based on the source identifier and a deterministic,
    one-based sequence number.
    """
    if max_length <= 0:
        raise ValueError("max_length must be greater than zero")
    lines = _prepare_hydroobjecten(hydroobjecten)
    if lines.empty:
        lines["segment_key"] = pd.Series(dtype="object")
        return lines

    records: list[dict[str, object]] = []
    segment_numbers: defaultdict[str, int] = defaultdict(int)
    for index, row in lines.iterrows():
        line = row.geometry
        source_id = _source_identifier(row, index)
        segment_count = math.ceil(line.length / max_length)
        segment_length = line.length / segment_count
        for segment_index in range(segment_count):
            start = segment_index * segment_length
            end = min(start + segment_length, line.length)
            segment = substring(line, start, end)
            if (
                not isinstance(segment, LineString)
                or segment.is_empty
                or segment.length == 0
            ):
                continue
            segment_numbers[source_id] += 1
            record = row.drop(labels="geometry").to_dict()
            if "duiker_knip_start" in record:
                record["duiker_knip_start"] = (
                    bool(record["duiker_knip_start"]) and segment_index == 0
                )
                record["duiker_knip_eind"] = (
                    bool(record["duiker_knip_eind"])
                    and segment_index == segment_count - 1
                )
            record["segment_key"] = f"{source_id}:{segment_numbers[source_id]:04d}"
            record["geometry"] = segment
            records.append(record)

    if not records:
        result = lines.iloc[0:0].copy()
        result["segment_key"] = pd.Series(dtype="object")
        return result
    result = gpd.GeoDataFrame(records, geometry="geometry", crs=settings.crs)
    if (result.geometry.length > max_length + POSITION_TOLERANCE).any():
        raise ValueError("Hydroobject segment exceeds max_length")
    logger.info(
        "Split %s hydroobjecten by max_length %s into %s segments",
        len(lines),
        max_length,
        len(result),
    )
    return result
