"""Lees de vijf beheerlagen en verbind een gekozen waterverdeling met de afvoerkaart."""

from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from math import fsum, isfinite
from pathlib import Path
from sqlite3 import DatabaseError, connect
from tempfile import TemporaryDirectory
from typing import SupportsFloat, SupportsIndex

import geopandas as gpd
import pandas as pd
import pyogrio
from shapely import get_point
from shapely.geometry import LineString, Point
from waterlagen._geopandas import read_file

from .discharge_rules import prepare_intake_links
from .specific_discharge import Flow, Passage, Rule
from .upstream_network import DrainageNetwork

POINT = "verdeelpunt"
GROUP = "verdeelgroep"
RELATION = "verdeelrelatie"
SCENARIO = "scenario"
RULE = "verdeelregel"
_TEXT = "string"
_NUMBER = "float64"
_INTEGER = "Int64"
_OBJECT = {"code": _TEXT, "naam": _TEXT, "bron": _TEXT, "toelichting": _TEXT}
_SPATIAL = {
    POINT: (
        "Point",
        {
            "verdeelpuntid": _TEXT,
            **_OBJECT,
            "soortverdeelpunt": _TEXT,
            "bronrol": _TEXT,
            "objecttype": _TEXT,
            "nen3610id": _TEXT,
            "waterbeheercode": _TEXT,
            "aansluiting": _TEXT,
            "grensbestemming": _TEXT,
            "segment_id": _INTEGER,
            "naar_segment": _INTEGER,
            "bron_id": _TEXT,
            "uit_bron_id": _TEXT,
        },
    ),
    GROUP: ("Point", {"verdeelgroepid": _TEXT, **_OBJECT}),
    RELATION: (
        "LineString",
        {
            "verdeelrelatieid": _TEXT,
            **_OBJECT,
            "vanverdeelpuntid": _TEXT,
            "naarverdeelpuntid": _TEXT,
            "verdeelgroepid": _TEXT,
        },
    ),
}
_TABLES = {
    SCENARIO: {
        "scenarioid": _TEXT,
        "code": _TEXT,
        "naam": _TEXT,
        "toelichting": _TEXT,
        "belastingtype": _TEXT,
        "mm_per_dag": _NUMBER,
        "rasterpad": _TEXT,
        "rasterpercentage": _NUMBER,
    },
    RULE: {
        "verdeelregelid": _TEXT,
        "scenarioid": _TEXT,
        "verdeelrelatieid": _TEXT,
        "verdeelpuntid": _TEXT,
        "toestand": _TEXT,
        "soortverdeelregel": _TEXT,
        "debiet": _NUMBER,
        "percentage": _NUMBER,
        "maximumdebiet": _NUMBER,
        "prioriteit": _INTEGER,
        "toelichting": _TEXT,
        "herkomst": _TEXT,
    },
}


def create_water_distribution(path: Path, *, crs: str = "EPSG:28992") -> Path:
    """Maak een leeg GeoPackage met vijf bewerkbare beheerlagen."""
    path = path.resolve()
    if path.suffix.casefold() != ".gpkg":
        raise ValueError("Kies een bestandsnaam met de extensie .gpkg.")
    if path.exists():
        raise FileExistsError(f"Het beheerbestand bestaat al: {path}")
    with TemporaryDirectory(prefix=".waterverdeling-", dir=path.parent) as work:
        staging = Path(work) / path.name
        for layer, (geometry, fields) in _SPATIAL.items():
            frame = gpd.GeoDataFrame(
                {name: pd.Series(dtype=dtype) for name, dtype in fields.items()},
                geometry=[],
                crs=crs,
            )
            pyogrio.write_dataframe(
                frame,
                staging,
                layer=layer,
                driver="GPKG",
                geometry_type=geometry,
            )
        with closing(connect(staging)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            for layer in _SPATIAL:
                db.execute(f"CREATE UNIQUE INDEX {layer}_id ON {layer} ({layer}id)")
            for layer, fields in _TABLES.items():
                sql_types = {_TEXT: "TEXT", _NUMBER: "REAL", _INTEGER: "INTEGER"}
                columns = [
                    f"{name} {sql_types[dtype]}" for name, dtype in fields.items()
                ]
                constraints = {
                    SCENARIO: ["UNIQUE (scenarioid)", "UNIQUE (code)"],
                    RULE: [
                        "UNIQUE (verdeelregelid)",
                        "UNIQUE (scenarioid, verdeelrelatieid)",
                        "UNIQUE (scenarioid, verdeelpuntid)",
                        "FOREIGN KEY (scenarioid) REFERENCES scenario(scenarioid) ON DELETE CASCADE",
                        "FOREIGN KEY (verdeelrelatieid) REFERENCES verdeelrelatie(verdeelrelatieid)",
                        "FOREIGN KEY (verdeelpuntid) REFERENCES verdeelpunt(verdeelpuntid)",
                        "CHECK ((verdeelrelatieid IS NULL) != (verdeelpuntid IS NULL))",
                    ],
                }
                schema = ", ".join(
                    [
                        "fid INTEGER PRIMARY KEY AUTOINCREMENT",
                        *columns,
                        *constraints[layer],
                    ]
                )
                db.execute(f"CREATE TABLE {layer} ({schema})")
                db.execute(
                    "INSERT INTO gpkg_contents (table_name, data_type, identifier) VALUES (?, 'attributes', ?)",
                    (layer, layer),
                )
        # Een tweede maker kan intussen hetzelfde doel hebben gekozen.
        path.hardlink_to(staging)
    return path


def append_distribution_points(path: Path, points: gpd.GeoDataFrame) -> None:
    """Voeg verdeelpunten toe in de veldvolgorde van de bestaande kaartlaag."""
    fields = pyogrio.read_info(path, layer=POINT)["fields"]
    ordered_points = points.reindex(columns=[*fields, points.geometry.name])
    pyogrio.write_dataframe(ordered_points, path, layer=POINT, append=True)


def _text(value: object) -> str:
    return "" if pd.isna(value) else str(value).strip()


def _number(
    value: str | bytes | SupportsFloat | SupportsIndex | None,
    field: str,
    *,
    maximum: float | None = None,
) -> float | None:
    if value is None or pd.isna(value):
        return None
    try:
        result = float(value)
    except (ValueError, TypeError) as error:
        raise ValueError(f"Ongeldige waarde voor {field}: {value!r}") from error
    if not isfinite(result) or result < 0 or maximum is not None and result > maximum:
        raise ValueError(f"Ongeldige waarde voor {field}: {value!r}")
    return result


def _index(frame: pd.DataFrame, field: str) -> pd.DataFrame:
    result = frame.copy()
    result[field] = result[field].map(_text)
    if result[field].eq("").any() or result[field].duplicated().any():
        raise ValueError(f"Vul een unieke, blijvende {field} in.")
    return result.set_index(field, drop=False)


@dataclass(frozen=True)
class Scenario:
    identifier: str
    code: str
    name: str
    constant: float | None
    raster: Path | None
    raster_percentage: float

    def metadata(self) -> dict[str, str | float | None]:
        """Beschrijf de geselecteerde belasting in de uitvoering."""
        return {
            "scenarioid": self.identifier,
            "code": self.code,
            "naam": self.name,
            "belastingtype": "constant" if self.raster is None else "raster",
            "mm_per_dag": self.constant,
            "rasterpad": str(self.raster) if self.raster is not None else None,
            "rasterpercentage": self.raster_percentage,
            "eenheid": "mm/dag",
        }


@dataclass(frozen=True)
class WaterDistribution:
    points: gpd.GeoDataFrame
    groups: gpd.GeoDataFrame
    relations: gpd.GeoDataFrame
    scenarios: pd.DataFrame
    rules: pd.DataFrame

    def select(self, selection: str, origin: Path) -> Scenario:
        """Kies één scenario en los de beheerreferentie van zijn belasting op."""
        rows = self.scenarios.loc[
            self.scenarios.scenarioid.eq(selection) | self.scenarios.code.eq(selection)
        ]
        if len(rows) != 1:
            choices = ", ".join(
                f"{row.code} ({row.scenarioid})" for row in self.scenarios.itertuples()
            )
            raise ValueError(
                f"Scenariokeuze {selection!r} is ongeldig of dubbelzinnig. Keuzes: {choices or 'geen'}."
            )
        row = rows.iloc[0]
        constant = _number(row.mm_per_dag, "mm_per_dag")
        percentage = _number(row.rasterpercentage, "rasterpercentage")
        raster_path = _text(row.rasterpad)
        if (
            _text(row.belastingtype) == "constant"
            and constant is not None
            and not raster_path
            and percentage is None
        ):
            return Scenario(
                row.scenarioid, row.code, _text(row.naam), constant, None, 100.0
            )
        if _text(row.belastingtype) == "raster" and raster_path and constant is None:
            raster = (origin.parent / raster_path).resolve()
            return Scenario(
                row.scenarioid,
                row.code,
                _text(row.naam),
                None,
                raster,
                100.0 if percentage is None else percentage,
            )
        raise ValueError(
            f"Scenario {row.code} vereist één volledig ingevulde constante of rasterbelasting."
        )


def read_water_distribution(
    path: Path, *, selection: str | None = None
) -> WaterDistribution:
    """Valideer het beheerbestand en desgewenst alleen de gekozen regels."""
    frames = {}
    try:
        for layer, fields in _TABLES.items():
            with closing(connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                frame = pd.read_sql_query(f"SELECT * FROM {layer}", db)
            if set(fields) - set(frame):
                raise ValueError(
                    f"Ontbrekende velden in {layer}: {', '.join(sorted(set(fields) - set(frame)))}."
                )
            frames[layer] = _index(frame, layer + "id")
        for layer, (geometry, fields) in _SPATIAL.items():
            frame = read_file(path, layer=layer)
            # Oudere generieke pakketten hebben nog geen afzonderlijke bronrol.
            if layer == POINT and "bronrol" not in frame:
                frame["bronrol"] = None
            if set(fields) - set(frame):
                raise ValueError(
                    f"Ontbrekende velden in {layer}: {', '.join(sorted(set(fields) - set(frame)))}."
                )
            if (
                not frame.crs
                or not frame.geom_type.eq(geometry).all()
                or frame.geometry.is_empty.any()
                or not frame.geometry.is_valid.all()
            ):
                raise ValueError(
                    f"Laag {layer} vereist geldige geometrieën van type {geometry} en een CRS."
                )
            frames[layer] = _index(frame, layer + "id")
    except (OSError, RuntimeError, DatabaseError, pd.errors.DatabaseError) as error:
        raise ValueError(f"Kan het beheerbestand {path} niet lezen. {error}") from error

    points, groups, relations = frames[POINT], frames[GROUP], frames[RELATION]
    scenarios, rules = frames[SCENARIO], frames[RULE]
    scenarios = _index(scenarios, "code")
    if selection in {"alles_open", "inlaten_dicht"}:
        rules = rules.iloc[:0]
        relations = relations.iloc[:0]
    elif selection is not None:
        chosen = scenarios.loc[
            scenarios.code.eq(selection) | scenarios.scenarioid.eq(selection)
        ]
        if len(chosen) != 1:
            raise ValueError(
                f"Scenariokeuze {selection!r} is ongeldig of dubbelzinnig."
            )
        rules = rules.loc[rules.scenarioid.isin(chosen.scenarioid)]
        relations = relations.loc[
            relations.verdeelrelatieid.isin(rules.verdeelrelatieid)
        ]
    if points.crs != groups.crs or points.crs != relations.crs:
        raise ValueError("De drie kaartlagen vereisen hetzelfde CRS.")
    for row in relations.itertuples():
        source, target = _relation_ends(row, points, groups)
        geom = row.geometry
        if (
            not (geom.length > 0)
            or Point(geom.coords[0]).distance(source) > 0.001
            or Point(geom.coords[-1]).distance(target) > 0.001
        ):
            raise ValueError(
                f"Pijl {row.verdeelrelatieid} moet van het bronpunt naar het doelpunt lopen."
            )
    targets = set()
    for row in rules.itertuples():
        scenario = _text(row.scenarioid)
        relation, point = _text(row.verdeelrelatieid), _text(row.verdeelpuntid)
        if scenario not in scenarios.scenarioid.values or bool(relation) == bool(point):
            raise ValueError(
                f"Regel {row.verdeelregelid} vereist één scenario en één gericht doel."
            )
        if (
            relation
            and relation not in relations.index
            or point
            and point not in points.index
        ):
            raise ValueError(f"Onbekend doel voor regel {row.verdeelregelid}.")
        key = (scenario, relation, point)
        if key in targets:
            raise ValueError(
                f"Dubbele afspraak voor {relation or point} in scenario {scenario}."
            )
        targets.add(key)
        _routing_rule(row)
    return WaterDistribution(points, groups, relations, scenarios, rules)


def _relation_ends(
    row, points: gpd.GeoDataFrame, groups: gpd.GeoDataFrame
) -> tuple[Point, Point]:
    source = _text(row.vanverdeelpuntid)
    target = _text(row.naarverdeelpuntid)
    group = _text(row.verdeelgroepid)
    if (
        sum(map(bool, (source, target, group))) != 2
        or source == target
        or source
        and source not in points.index
        or target
        and target not in points.index
        or group
        and group not in groups.index
    ):
        raise ValueError(f"Ongeldige uiteinden voor relatie {row.verdeelrelatieid}.")
    start = points.at[source, "geometry"] if source else groups.at[group, "geometry"]
    end = points.at[target, "geometry"] if target else groups.at[group, "geometry"]
    return start, end


def _routing_rule(row) -> Rule:
    kind = _text(row.soortverdeelregel) or "rest"
    state = _text(row.toestand)
    error = f"Ongeldige instellingen voor regel {row.verdeelregelid}."
    if state not in {"open", "dicht", "begrensd"} or kind not in {
        "rest",
        "debiet",
        "percentage",
    }:
        raise ValueError(error)
    demand = _number(row.debiet, "debiet")
    percentage = _number(row.percentage, "percentage", maximum=100)
    maximum = _number(row.maximumdebiet, "maximumdebiet")
    priority = _number(row.prioriteit, "prioriteit")
    if (
        (kind == "debiet") != (demand is not None)
        or (kind == "percentage") != (percentage is not None)
        or state == "begrensd"
        and maximum is None
        or priority is not None
        and (
            not priority.is_integer()
            or kind != "debiet"
            and (maximum is None or _text(row.soortverdeelregel))
        )
    ):
        raise ValueError(error)
    if kind == "percentage":
        assert percentage is not None
        return Rule("percentage", percentage, maximum)
    if kind == "debiet":
        assert demand is not None
        return Rule("debiet", demand, maximum, int(priority or 0))
    if maximum is not None and not _text(row.soortverdeelregel):
        return Rule("maximum", maximum, priority=int(priority or 0))
    return Rule("rest", 0.0, maximum)


@dataclass(frozen=True)
class ManagedRelation:
    identifier: str
    code: str
    rule_id: str | None
    state: str
    input_kind: str | None
    rule: Rule | None
    edge: Passage | None
    source_point: str
    target_point: str
    group: str
    boundary: str
    geometry: LineString


@dataclass(frozen=True)
class ManagedRouting:
    relations: tuple[ManagedRelation, ...]
    groups: dict[str, int]
    group_points: gpd.GeoDataFrame
    controlled: set[int]
    boundaries: dict[Passage, str]
    links: list[dict]
    intake_remainders: set[int]
    intake_without_split: set[int]
    external_supply: dict[Passage, float]
    virtual_passages: set[Passage]
    external_at_start: dict[int, float]
    group_intakes: dict[int, int]
    explicit_zero_passages: set[Passage]


def _network_end(
    network: DrainageNetwork,
    points: gpd.GeoDataFrame,
    point_id: str,
    end: str,
    links: list[dict],
) -> int:
    row = points.loc[point_id]
    number = _number(row.segment_id, "segment_id")
    if _text(row.aansluiting) != end or number is None or not number.is_integer():
        raise ValueError(
            f"Verdeelpunt {point_id} vereist aansluiting '{end}' op een bevestigd segment."
        )
    segment = int(number)
    _check_segment(network, segment, _text(row.bron_id), point_id)
    line = network.segments.at[segment, "geometry"]
    endpoint = Point(line.coords[-1 if end != "begin" else 0])
    links.append(
        {
            "verdeelpuntid": point_id,
            "code": _text(row.code),
            "aansluiting": end,
            "segment_id": segment,
            "bron_id": _text(network.segments.at[segment, "bron_id"]),
            "afstand_m": row.geometry.distance(endpoint),
            "geometry": endpoint,
        }
    )
    return segment


def _check_segment(
    network: DrainageNetwork, segment: int, bron_id: str, point_id: str
) -> None:
    if segment not in network.segments.index:
        raise ValueError(
            f"Segment {segment} van {point_id} komt niet voor in deze basisrun."
        )
    if bron_id and bron_id != _text(network.segments.at[segment, "bron_id"]):
        raise ValueError(
            f"Segment {segment} van {point_id} heeft een gewijzigde bron-ID."
        )


def _begin_intake_link(
    network: DrainageNetwork,
    point: pd.Series,
    starts: gpd.GeoSeries,
    tolerance: float,
    rule: Rule,
    state: str,
) -> dict:
    """Koppel een inname aan één gericht begin en toets de lokale toevoer."""
    link = {
        "verdeelpuntid": point.verdeelpuntid,
        "code": _text(point.code),
        "bronrol": _text(point.bronrol),
        "aansluiting": "te beoordelen",
        "q_aangeboden_m3s": rule.value if rule.kind == "debiet" else None,
        "q_aanvoer_extern_m3s": 0.0,
        "geometry": point.geometry,
    }
    source_id = _text(point.bron_id)
    if _text(point.segment_id):
        number = _number(point.segment_id, "segment_id")
        if number is None or not number.is_integer() or int(number) not in starts.index:
            return link | {
                "reden": "Het gekozen beginsegment ontbreekt in deze basisrun."
            }
        target = int(number)
        if source_id and _text(network.segments.at[target, "bron_id"]) != source_id:
            return link | {
                "reden": "De bron-ID van het gekozen beginsegment is gewijzigd."
            }
    else:
        nearby = starts.iloc[
            starts.sindex.query(point.geometry, predicate="dwithin", distance=tolerance)
        ]
        candidates = [
            segment
            for segment in nearby.index
            if not source_id
            or _text(network.segments.at[segment, "bron_id"]) == source_id
        ]
        if len(candidates) != 1:
            if not candidates:
                return link | {
                    "reden": "Er ontbreekt een bevestigde passage of eenduidig beginsegment."
                }
            segments = ", ".join(map(str, sorted(candidates)))
            return link | {
                "reden": f"Meerdere beginsegmenten passen bij de inname: {segments}."
            }
        target = int(candidates[0])
    begin = starts.at[target]
    link.update(
        segment_id=target,
        bron_id=_text(network.segments.at[target, "bron_id"]),
        afstand_m=point.geometry.distance(begin),
        geometry=begin,
    )
    if network.parents.get(target):
        return link | {
            "reden": "Het beginsegment heeft een voedende tak in het rekennetwerk. Bevestig de fysieke passage."
        }
    if rule.kind != "debiet":
        return link | {
            "reden": "Een inname zonder voedende tak vereist een vast debiet in m³/s."
        }
    received = 0.0 if state == "dicht" else rule.value
    if rule.maximum is not None:
        received = min(received, rule.maximum)
    return link | {
        "aansluiting": "begin",
        "bronaanname": "Voldoende extern aanbod bij een inname zonder lokale voedende tak.",
        "q_aanvoer_extern_m3s": received,
    }


def apply_water_distribution(
    data: WaterDistribution,
    scenario: Scenario,
    network: DrainageNetwork,
    graph: dict[int, set[int]],
    blocked: set[Passage],
    routing_rules: dict[Passage, Rule],
    *,
    local_flows: dict[int, Flow] | None = None,
    tolerance: float = 0.0,
) -> ManagedRouting:
    """Vervang regionale uitgangen door actieve relaties en leg grensafgifte vast."""
    selected = data.rules.loc[data.rules.scenarioid.map(_text).eq(scenario.identifier)]
    points = data.points.to_crs(network.crs)
    groups = data.groups.to_crs(network.crs)
    relations = data.relations.to_crs(network.crs)
    next_node = min(0, min(graph, default=0)) - 1
    group_nodes: dict[str, int] = {}
    links: list[dict] = []
    resolved: dict[tuple[str, str], int] = {}

    def new_node() -> int:
        nonlocal next_node
        node = next_node
        next_node -= 1
        graph[node] = set()
        return node

    def endpoint(point_id: str, end: str) -> int:
        key = point_id, end
        if key not in resolved:
            resolved[key] = _network_end(network, points, point_id, end, links)
        return resolved[key]

    recorded: list[ManagedRelation] = []
    controlled: set[int] = set()
    boundaries: dict[Passage, str] = {}
    diversions: set[int] = set()
    group_intakes: dict[int, int] = {}
    virtual_edges: set[Passage] = set()
    explicit_zero_passages: set[Passage] = set()
    physical_controls: dict[Passage, tuple[str, Rule, str]] = {}
    physical_links: dict[Passage, dict] = {}
    external_supply: dict[Passage, float] = {}
    supply_edges: set[Passage] = set()
    relation_rules = {}
    starts = None
    begin_links = defaultdict(list)
    discharges: defaultdict[int, float] = defaultdict(float)
    for row in selected.itertuples():
        rule = _routing_rule(row)
        relation_id = _text(row.verdeelrelatieid)
        state = _text(row.toestand)
        if rule.kind == "percentage" and rule.value == 0:
            state = "dicht"
        if relation_id:
            relation_rules[relation_id] = (
                _text(row.verdeelregelid),
                state,
                _text(row.soortverdeelregel) or None,
                rule,
            )
            continue
        point_id = _text(row.verdeelpuntid)
        role = _text(points.at[point_id, "bronrol"])
        connection = _text(points.at[point_id, "aansluiting"])
        external = role in {"externe bron", "aanvullen"}
        category = _text(points.at[point_id, "soortverdeelpunt"]).casefold()
        if external and category == "lozing" and connection == "lozing":
            segment = int(points.at[point_id, "segment_id"])
            _check_segment(
                network, segment, _text(points.at[point_id, "bron_id"]), point_id
            )
            value = 0.0 if state == "dicht" else rule.value
            discharges[segment] += value
            links.append(
                {
                    "verdeelpuntid": point_id,
                    "code": _text(points.at[point_id, "code"]),
                    "bronrol": role,
                    "aansluiting": "lozing",
                    "segment_id": segment,
                    "q_aangeboden_m3s": rule.value,
                    "q_aanvoer_extern_m3s": value,
                    "geometry": points.at[point_id, "geometry"],
                }
            )
            continue
        if external and connection == "begin":
            if starts is None:
                starts = get_point(network.segments.geometry, 0)
            link = _begin_intake_link(
                network, points.loc[point_id], starts, tolerance, rule, state
            )
            links.append(link)
            if link["aansluiting"] == "begin":
                begin_links[link["segment_id"]].append(link)
            continue
        expected_connection = "bron" if external else "passage"
        reason = ""
        if external and connection != expected_connection:
            reason = (
                "Bevestig de externe herkomst, beschikbare aanvoer en gerichte passage."
            )
        elif connection != expected_connection:
            reason = "Er ontbreekt een bevestigde gerichte passage. Controleer de ligging van het punt."
        if reason:
            links.append(
                {
                    "verdeelpuntid": point_id,
                    "code": _text(points.at[point_id, "code"]),
                    "bronrol": role,
                    "aansluiting": "te beoordelen",
                    "reden": reason,
                    "geometry": points.at[point_id, "geometry"],
                }
            )
            continue
        source = endpoint(point_id, expected_connection)
        destination = _number(points.at[point_id, "naar_segment"], "naar_segment")
        if destination is None or not destination.is_integer():
            raise ValueError(
                f"Verdeelpunt {point_id} vereist een bevestigd naar_segment."
            )
        target = int(destination)
        _check_segment(
            network, target, _text(points.at[point_id, "uit_bron_id"]), point_id
        )
        if target not in graph[source]:
            raise ValueError(
                f"De passage van {point_id} komt niet voor in deze richting."
            )
        edge = source, target
        links[-1].update(
            code=_text(points.at[point_id, "code"]),
            bronrol=role,
            soortverdeelpunt=category,
            naar_segment=target,
            uit_bron_id=_text(network.segments.at[target, "bron_id"]),
        )
        if rule.kind == "debiet" and state != "dicht" and not external:
            links[-1]["vraag_m3s"] = rule.value
        if edge in physical_controls or edge in supply_edges:
            raise ValueError(f"Meerdere regels voor passage {source} → {target}.")
        if external:
            if state != "dicht" and rule.kind != "debiet":
                raise ValueError(
                    f"Bevestigde externe bron {point_id} vereist een debiet in m³/s."
                )
            supply = 0.0 if state == "dicht" else rule.value
            if rule.maximum is not None:
                supply = min(supply, rule.maximum)
            # Een aanvulling is pas bekend als de regionale passage is berekend.
            supply_edges.add(edge)
            if role != "aanvullen":
                external_supply[edge] = supply
            links[-1].update(
                q_aangeboden_m3s=rule.value if rule.kind == "debiet" else None,
                q_aanvoer_extern_m3s=external_supply.get(edge),
                bronaanname="Vul alleen het tekort aan."
                if role == "aanvullen"
                else "Bevestigde externe herkomst en voldoende aanbod.",
            )
            continue
        physical_controls[edge] = point_id, rule, state
        physical_links[edge] = links[-1]
        continue

    linked_boundaries = set()
    for relation in relations.itertuples():
        relation_id = _text(relation.verdeelrelatieid)
        if relation_id not in relation_rules:
            continue
        rule_id, state, input_kind, relation_rule = relation_rules[relation_id]
        source_point = _text(relation.vanverdeelpuntid)
        target_point = _text(relation.naarverdeelpuntid)
        group_id = _text(relation.verdeelgroepid)
        boundary = ""
        source_segment = endpoint(source_point, "einde") if source_point else None
        target_segment = None
        if target_point:
            target_row = points.loc[target_point]
            if _text(target_row.aansluiting) == "grens":
                boundary = _text(target_row.grensbestemming) or "overig"
                if boundary not in {"rws", "overig"}:
                    raise ValueError(
                        f"Ongeldige grensbestemming voor verdeelpunt {target_point}."
                    )
                if not pd.isna(target_row.segment_id) or not pd.isna(
                    target_row.naar_segment
                ):
                    raise ValueError(
                        f"Grenspunt {target_point} mag geen rekennetwerksegment aanwijzen."
                    )
                if target_point not in linked_boundaries:
                    linked_boundaries.add(target_point)
                    links.append(
                        {
                            "verdeelpuntid": target_point,
                            "code": _text(target_row.code),
                            "aansluiting": "grens",
                            "grensbestemming": boundary,
                            "geometry": target_row.geometry,
                        }
                    )
            else:
                target_segment = endpoint(target_point, "begin")
        if source_segment is not None and source_segment == target_segment:
            raise ValueError(f"Relatie {relation_id} heeft een circulaire aansluiting.")

        relation_edge = None
        if relation_rule is not None and state != "dicht":
            if group_id and group_id not in group_nodes:
                group_nodes[group_id] = new_node()
                controlled.add(group_nodes[group_id])
            if source_segment is not None:
                source = source_segment
                controlled.add(source)
            else:
                source = group_nodes[group_id]
            if boundary:
                target = new_node()
            elif target_segment is not None:
                target = target_segment
            else:
                target = group_nodes[group_id]
            relation_edge = source, target
            if source_segment is not None:
                if (
                    group_id
                    and target_segment is None
                    and not boundary
                    and relation_rule.kind in {"percentage", "debiet", "maximum"}
                ):
                    if source in group_intakes or source in diversions:
                        raise ValueError(
                            f"Relatie {relation_id} deelt een andere actieve aanvoerroute."
                        )
                    group_intakes[source] = target
                else:
                    if source in group_intakes:
                        raise ValueError(
                            f"Relatie {relation_id} deelt een andere actieve aanvoerroute."
                        )
                    diversions.add(source)
            if relation_edge in virtual_edges:
                raise ValueError(
                    f"Relatie {relation_id} heeft een dubbele aansluiting."
                )
            virtual_edges.add(relation_edge)
            routing_rules[relation_edge] = relation_rule
            if _explicit_zero(relation_rule):
                explicit_zero_passages.add(relation_edge)
            if boundary:
                boundaries[relation_edge] = (
                    "afgifte_rws" if boundary == "rws" else "afgifte_grens"
                )
        recorded.append(
            ManagedRelation(
                relation_id,
                _text(relation.code),
                rule_id,
                state,
                input_kind,
                relation_rule,
                relation_edge,
                source_point,
                target_point,
                group_id,
                boundary,
                relation.geometry,
            )
        )

    external_at_start = {}
    receiving_relations = {target for _, target in virtual_edges}
    for target, begin_connections in begin_links.items():
        reason = ""
        if len(begin_connections) > 1:
            codes = ", ".join(
                sorted(
                    link["code"] or link["verdeelpuntid"] for link in begin_connections
                )
            )
            reason = f"Meerdere innamen delen beginsegment {target}: {codes}."
        elif target in receiving_relations:
            reason = (
                f"Een actieve verdeelrelatie levert water op beginsegment {target}."
            )
        if reason:
            for link in begin_connections:
                link.update(
                    aansluiting="te beoordelen",
                    bronaanname=None,
                    q_aanvoer_extern_m3s=0.0,
                    reden=reason,
                )
        else:
            external_at_start[target] = begin_connections[0]["q_aanvoer_extern_m3s"]

    for segment, value in discharges.items():
        external_at_start[segment] = external_at_start.get(segment, 0.0) + value

    point_rules = {
        edge: entry
        for edge, entry in physical_controls.items()
        if edge[0] not in diversions
    }
    intakes = []
    for edge, (point_id, rule, state) in point_rules.items():
        category = _text(points.at[point_id, "soortverdeelpunt"]).casefold()
        role = _text(points.at[point_id, "bronrol"])
        regulates_split = category == "inlaat" or (
            category == "doorlaat" and role == "verdeling"
        )
        if regulates_split and (
            state == "dicht" or rule.kind in {"debiet", "maximum", "percentage"}
        ):
            intakes.append(
                (point_id, edge, Rule("debiet", 0.0) if state == "dicht" else rule)
            )

    intake_links, shared = (
        prepare_intake_links(
            network,
            graph,
            blocked,
            intakes,
            local_flows or {},
        )
        if intakes
        else ([], set())
    )
    intake_without_split = {
        link.intake[0] for link in intake_links if link.without_split
    }
    intake_remainders = set(intake_without_split)
    proposals: dict[Passage, list[tuple[str, Rule]]] = defaultdict(list)
    shared_demand_points = set()
    for intake_link in intake_links:
        if intake_link.review_splits:
            split_segments = ", ".join(
                map(str, sorted({source for source, _ in intake_link.review_splits}))
            )
            candidate_text = ", ".join(
                f"{source} → {target}" for source, target in intake_link.review_splits
            )
            physical_links[intake_link.intake].update(
                koppelstatus="te beoordelen",
                regelprobleem=True,
                splitsingssegmenten=split_segments,
                kandidaattakken=candidate_text,
                kandidaat_passages=intake_link.review_splits,
                vraag_m3s=intake_link.rule.value,
                reden=(
                    f"Bovenstroomse verdeling ter beoordeling bij splitsingen {split_segments}. "
                    f"Mogelijke takken {candidate_text}. {intake_link.review_reason} De bevestigde fysieke passage wordt lokaal toegepast."
                ),
            )
        if intake_link.arms:
            shared_demand_points.add(intake_link.point_id)
            physical_links[intake_link.intake].update(
                koppelstatus="gelijke verdeling aangenomen",
                splitsingssegmenten=", ".join(
                    str(arm.edge[0]) for arm in intake_link.arms
                ),
                kandidaattakken=", ".join(
                    f"{arm.edge[0]} → {arm.edge[1]}" for arm in intake_link.arms
                ),
                verdeelarmen=intake_link.arms,
                vraag_m3s=intake_link.rule.value,
                q_lokaal_aanloop_m3s=fsum(arm.local.known for arm in intake_link.arms),
                verdelingsaanname="Gelijke delen van het debiet bij de inlaat, met aftrek van lokale afvoer per aanvoerarm.",
            )
        if not intake_link.at_split:
            continue
        intake_remainders.add(intake_link.intake[0])
        for edge in intake_link.splits:
            if edge[0] not in diversions:
                proposals[edge].append(
                    (intake_link.point_id, intake_link.request_at(edge))
                )

    shared_codes: dict[int, set[str]] = defaultdict(set)
    for intake_link in intake_links:
        for source, _ in intake_link.splits:
            if source in shared and intake_link.at_split:
                shared_codes[source].add(
                    _text(points.at[intake_link.point_id, "code"])
                    or intake_link.point_id
                )

    applied_proposals: set[tuple[str, Passage]] = set()
    for edge, candidates in proposals.items():
        direct = point_rules.get(edge)
        reason = ""
        involved = {point_id for point_id, _ in candidates}
        if direct:
            involved.add(direct[0])
        codes = ", ".join(
            sorted(
                {
                    _text(points.at[point_id, "code"]) or point_id
                    for point_id in involved
                }
            )
        )
        if edge[0] in shared:
            names = ", ".join(sorted(shared_codes[edge[0]]))
            reason = (
                f"Werkt niet: de regels van {names} kunnen bij splitsing {edge[0]} "
                "niet samen. De splitsing blijft vrij."
            )
        elif (
            direct
            or len({rule for _, rule in candidates}) != 1
            or len(candidates) > 1
            and bool(involved & shared_demand_points)
        ):
            reason = f"Afgeleide tak {edge[0]} → {edge[1]} blijft vrij van afgeleide regels. Strijdige regels van {codes}."
        if reason:
            for point_id, _ in candidates:
                links.append(
                    {
                        "verdeelpuntid": point_id,
                        "code": _text(points.at[point_id, "code"]),
                        "aansluiting": "te beoordelen",
                        "segment_id": edge[0],
                        "naar_segment": edge[1],
                        "reden": reason,
                        "regelprobleem": True,
                        "geometry": points.at[point_id, "geometry"],
                    }
                )
        else:
            controlled.add(edge[0])
            routing_rules[edge] = candidates[0][1]
            applied_proposals.update((point_id, edge) for point_id, _ in candidates)

    for link in physical_links.values():
        arms = link.get("verdeelarmen")
        if arms:
            applied = tuple(
                arm.edge
                for arm in arms
                if (link["verdeelpuntid"], arm.edge) in applied_proposals
            )
            link["toegepaste_passages"] = applied
            if len(applied) != len(arms):
                link["koppelstatus"] = "te beoordelen"
                link["regelprobleem"] = True
                link["reden"] = (
                    "Een deel van de gelijke verdeling vervalt door een andere actieve afspraak."
                )

    split_intakes = {link.intake for link in intake_links if link.at_split}
    for edge, (_, rule, state) in point_rules.items():
        controlled.add(edge[0])
        if _explicit_zero(rule):
            explicit_zero_passages.add(edge)
        if state == "dicht":
            blocked.add(edge)
        else:
            blocked.discard(edge)
            if edge not in split_intakes or rule.kind != "percentage":
                routing_rules[edge] = rule
    for source in diversions:
        blocked.update((source, target) for target in graph[source])
    for source, target in virtual_edges:
        graph[source].add(target)
        blocked.discard((source, target))
    for source in controlled:
        total = fsum(
            percentage_rule.value
            for target in graph[source]
            if (source, target) not in blocked
            and group_intakes.get(source) != target
            and (percentage_rule := routing_rules.get((source, target))) is not None
            and percentage_rule.kind == "percentage"
        )
        if total > 100.0 + 1e-10:
            raise ValueError(
                f"De percentages bij segment of groep {source} tellen op tot meer dan 100%."
            )
    return ManagedRouting(
        tuple(recorded),
        group_nodes,
        groups,
        controlled,
        boundaries,
        links,
        intake_remainders,
        intake_without_split,
        external_supply,
        virtual_edges,
        external_at_start,
        group_intakes,
        explicit_zero_passages,
    )


def _explicit_zero(rule: Rule) -> bool:
    return rule.maximum == 0 or (rule.kind != "rest" and rule.value == 0)
