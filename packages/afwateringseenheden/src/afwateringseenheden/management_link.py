"""Koppel de beheerafspraken aan de gerichte passages van één basisrun."""

import json
from collections import defaultdict
from dataclasses import dataclass
from math import isclose

import geopandas as gpd
import pandas as pd
from shapely import get_point
from shapely.geometry import LineString, Point

from .management_input import (
    ROLES,
    GroupRule,
    ManagementInput,
    PointRule,
    group_conflict,
    identifier,
    text,
)
from .specific_discharge import Passage
from .upstream_network import DrainageNetwork
from .water_distribution import Scenario, WaterDistribution


@dataclass(frozen=True)
class LinkedManagement:
    distribution: WaterDistribution
    notices: list[dict]
    uncertain: set[int]
    uncertain_supply: set[int]


def _selectors(value: str) -> set[str]:
    return {item.strip().casefold() for item in value.split(";") if item.strip()}


class _Connections:
    def __init__(
        self,
        network: DrainageNetwork,
        graph: dict[int, set[int]],
        classes: gpd.GeoDataFrame,
        tolerance: float,
    ) -> None:
        self.tolerance = max(tolerance, 1e-6)
        self.network = network
        self.starts = get_point(network.segments.geometry, 0)
        self.ends = get_point(network.segments.geometry, -1)
        self.downstream = graph
        self.by_waterloop: dict[str, set[int]] = defaultdict(set)
        for segment, source in network.segments.bron_id.items():
            value = text(source).casefold()
            if value:
                self.by_waterloop[value].add(segment)
                self.by_waterloop[value.removeprefix("hydroobject:")].add(segment)
        self.saved: dict[str, list[tuple[Point, set[Passage]]]] = defaultdict(list)
        self.class_reviews: dict[str, list[tuple[Point, str]]] = defaultdict(list)
        if "kunstwerk_code" in network.connections:
            for row in network.connections.itertuples():
                code = text(row.kunstwerk_code).casefold()
                if code:
                    node = row.geometry.x, row.geometry.y, row.van_segment
                    passages = network.passages_at_end[node]
                    edge = row.van_segment, row.naar_segment
                    for source, target in (edge, edge[::-1]):
                        if (source, target) in passages:
                            feeders = {(a, b) for a, b in passages if b == target}
                            self.saved[code].append((row.geometry, feeders))
        if {"kunstwerkcode", "koppelstatus"} <= set(classes):
            for row in classes.itertuples():
                reason = ""
                if text(row.koppelstatus).casefold() in {
                    "te beoordelen",
                    "ongekoppeld",
                    "overgeslagen",
                }:
                    reason = text(getattr(row, "beoordelingsreden", None)) or text(
                        getattr(row, "bronmelding", None)
                    )
                self.class_reviews[text(row.kunstwerkcode).casefold()].append(
                    (row.geometry, reason)
                )
        if {"kunstwerkcode", "passages"} <= set(classes):
            for row in classes.itertuples():
                if text(row.kunstwerkcode) and text(row.passages):
                    edges = {tuple(edge) for edge in json.loads(row.passages)}
                    self.saved[text(row.kunstwerkcode).casefold()].append(
                        (row.geometry, edges)
                    )

    def class_reason(self, point: pd.Series) -> str:
        # Alleen dezelfde kunstwerkcode op dezelfde bronlocatie verklaart dit punt.
        reasons = {
            reason
            for location, reason in self.class_reviews.get(point.code.casefold(), ())
            if location is not None and location.distance(point.geometry) <= 0.001
        }
        return reasons.pop() if len(reasons) == 1 else ""

    def missing_passage(self, rule: PointRule) -> str:
        selectors = [
            code.strip()
            for value in (rule.source, rule.target)
            for code in value.split(";")
            if code.strip()
        ]
        if selectors:
            missing = sorted(
                {code for code in selectors if code.casefold() not in self.by_waterloop}
            )
            if missing:
                return f"De opgegeven waterloopcodes ontbreken in het rekennetwerk ({', '.join(missing)})."
            return (
                "In het rekennetwerk is geen gerichte koppeling gevonden die alle gekozen waterlopen verbindt "
                f"(van {rule.source or 'de puntlocatie'} naar {rule.target or 'de puntlocatie'})."
            )
        return f"Binnen {self.tolerance:g} m van het punt is geen gerichte passage tussen waterlopen gevonden."

    def _segments(self, selectors: set[str]) -> set[int]:
        return set().union(
            *(self.by_waterloop.get(selector, set()) for selector in selectors)
        )

    def _near(self, endpoints: gpd.GeoSeries, point: Point) -> set[int]:
        offsets = endpoints.sindex.query(
            point, predicate="dwithin", distance=self.tolerance
        )
        return set(endpoints.index[offsets])

    def _nearest(self, candidates: set, distance) -> set:
        if not candidates:
            return set()
        distances = {candidate: distance(candidate) for candidate in candidates}
        shortest = min(distances.values())
        return {
            candidate
            for candidate, value in distances.items()
            if isclose(value, shortest, abs_tol=0.01)
        }

    def endpoint(self, row: pd.Series, end: str) -> set[int]:
        ends = self.starts if end == "begin" else self.ends
        selector = (
            text(row.naar_waterloop) if end == "begin" else text(row.van_waterloop)
        )
        selector = selector or text(
            row.van_waterloop if end == "begin" else row.naar_waterloop
        )
        if selector:
            candidates = self._segments(_selectors(selector))
        else:
            candidates = self._near(ends, row.geometry)
            saved = self._saved(row)
            matching = {pair[end == "begin"] for pair in saved} & candidates
            if matching:
                candidates = matching
        return self._nearest(
            candidates, lambda segment: row.geometry.distance(ends.at[segment])
        )

    def _saved(self, row: pd.Series) -> set[Passage]:
        return {
            edge
            for geometry, edges in self.saved[row.code.casefold()]
            if geometry.distance(row.geometry) <= self.tolerance
            for edge in edges
            if edge[1] in self.downstream.get(edge[0], ())
        }

    def inlet_start_passage(self, point: pd.Series) -> set[Passage]:
        """Sluit alleen de vastgelegde stuwpassage naar het gekozen beginsegment."""
        targets = self.endpoint(point, "begin")
        if len(targets) != 1:
            return set()
        matches = {edge for edge in self._saved(point) if edge[1] in targets}
        return matches if len(matches) == 1 else set()

    def passages(
        self, row: pd.Series, source_selector: str, target_selector: str
    ) -> set[Passage]:
        sources = _selectors(source_selector)
        targets = _selectors(target_selector)
        if not (sources or targets):
            if saved := self._saved(row):
                return saved
            near = self._near(self.ends, row.geometry)
            candidates = {
                (source, target)
                for source in near
                for target in self.downstream[source]
                if self.starts.at[target].distance(row.geometry) <= self.tolerance
            }
            return self._nearest(
                candidates, lambda edge: self._distance(row.geometry, edge)
            )
        pairs = set()
        for source in sources or {""}:
            for target in targets or {""}:
                before = (
                    self._segments({source})
                    if source
                    else self._near(self.ends, row.geometry)
                )
                after = (
                    self._segments({target})
                    if target
                    else self._near(self.starts, row.geometry)
                )
                candidates = {
                    (a, b) for a in before for b in self.downstream[a] if b in after
                }
                pairs.update(
                    self._nearest(
                        candidates, lambda edge: self._distance(row.geometry, edge)
                    )
                )
        upstream, downstream = tuple(
            {self._source(edge[index]) for edge in pairs} for index in (0, 1)
        )
        if not self._matched(sources, upstream) or not self._matched(
            targets, downstream
        ):
            return set()
        # Alleen een expliciete kaartkeuze mag gelijknamige segmenten onderscheiden.
        choice = text(row.get("gekozen_passage"))
        if choice and pairs:
            selected = tuple(json.loads(choice))
            if selected in pairs:
                return {selected}
        return pairs

    def receiving_segment(self, point, selector):
        """Een lozing mag ook midden op een waterloop uitkomen."""
        lines = self.network.segments.geometry
        if selector:
            candidates = self._segments(_selectors(selector))
        else:
            candidates = self._near(lines, point.geometry)
        return self._nearest(
            candidates, lambda segment: lines.at[segment].distance(point.geometry)
        )

    def _source(self, segment: int) -> str:
        return text(self.network.segments.at[segment, "bron_id"]).casefold()

    @staticmethod
    def _matched(selectors: set[str], matched: set[str]) -> bool:
        return selectors <= matched | {
            item.removeprefix("hydroobject:") for item in matched
        }

    def _distance(self, point: Point, edge: Passage) -> float:
        return max(
            point.distance(self.ends.at[edge[0]]),
            point.distance(self.starts.at[edge[1]]),
        )


def _frame(rows: list[dict], columns: list[str], key: str, crs) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(rows, columns=[*columns, "geometry"], crs=crs).set_index(
        key, drop=False
    )


def _technical_rule(
    scenario: Scenario,
    point: str | None,
    relation: str | None,
    kind: str,
    value: float | None,
    state: str,
    priority: int | None = None,
) -> dict:
    target = point or relation
    if not target:
        raise ValueError("Een verdeelregel vereist een punt of relatie.")
    return {
        "verdeelregelid": identifier("regel", scenario.identifier, target),
        "scenarioid": scenario.identifier,
        "verdeelpuntid": point,
        "verdeelrelatieid": relation,
        "toestand": "begrensd" if kind == "maximum" and state != "dicht" else state,
        "soortverdeelregel": kind if kind in {"percentage", "debiet", "rest"} else None,
        "debiet": value if kind == "debiet" else None,
        "percentage": value if kind == "percentage" else None,
        "maximumdebiet": value if kind == "maximum" else None,
        "prioriteit": priority,
    }


def closing_point(point: pd.Series) -> pd.Series:
    """Houd een handmatige keuze bij Inlaten dicht los van een groepsuitgang."""
    raw = text(point.get("sluitroute"))
    if not raw:
        return point
    try:
        selection = json.loads(raw)
        if not isinstance(selection, dict) or not text(selection.get("naar")):
            raise ValueError
    except (ValueError, TypeError) as exc:
        raise ValueError(
            f"Ongeldige sluitroute voor {point.code}. Kies opnieuw een waterloop bij Inlaten dicht."
        ) from exc
    selected = point.copy()
    selected["aansluiting"] = "passage"
    selected["van_waterloop"] = text(selection.get("van"))
    selected["naar_waterloop"] = text(selection["naar"])
    selected["gekozen_passage"] = json.dumps(selection.get("passage") or [])
    return selected


def management_point_passages(
    data: ManagementInput,
    network: DrainageNetwork,
    graph: dict[int, set[int]],
    tolerance: float,
    scenario: str,
    *,
    lookup: _Connections | None = None,
) -> list[tuple[str, str, set[Passage], Point]]:
    """Koppel expliciete puntlocaties zonder seizoenswaarden aan het netwerk."""
    lookup = lookup or _Connections(network, graph, gpd.GeoDataFrame(), tolerance)
    rules = {rule.code: rule for rule in data.point_rules if rule.scenario == scenario}
    result = []
    for _, point in data.points.to_crs(network.crs).iterrows():
        kind = text(point.classificatie).casefold()
        if kind == "lozing" or text(point.get("uitgeschakeld")) == "ja":
            continue
        if not kind and text(point.functie).casefold() in {
            "inlaten",
            "rijkswaterinlaat",
        }:
            kind = "inlaat"
        if scenario == "inlaten_dicht" and kind == "inlaat":
            point = closing_point(point)
        passages = set()
        state = text(point.aansluiting).casefold()
        if scenario == "inlaten_dicht" and kind == "inlaat" and state == "begin":
            # De groepsuitgang is het begin van de ontvangende tak. Alleen de
            # referentie sluit de fysieke passage, de groep blijft ongewijzigd.
            passages = lookup.inlet_start_passage(point)
        elif state in {"", "passage", "bron"}:
            rule = rules.get(point.code)
            source = rule.source if rule else text(point.van_waterloop)
            target = rule.target if rule else text(point.naar_waterloop)
            passages = lookup.passages(point, source, target)
            if (
                scenario == "inlaten_dicht"
                and kind == "inlaat"
                and not (source or target)
                and len(passages) > 1
            ):
                passages = set()
        result.append((point.code, kind, passages, point.geometry))
    return result


def link_management(
    data: ManagementInput,
    scenario: Scenario,
    network: DrainageNetwork,
    graph: dict[int, set[int]],
    classes: gpd.GeoDataFrame,
    tolerance: float,
    *,
    lookup: _Connections | None = None,
) -> LinkedManagement:
    """Vertaal de gekozen beheerregels naar bestaande interne rekenobjecten."""
    if lookup is None:
        lookup = _Connections(network, graph, classes, tolerance)
    points = data.points.to_crs(network.crs)
    point_rows: list[dict] = []
    relation_rows: list[dict] = []
    group_rows: list[dict] = []
    rules: list[dict] = []
    notices: list[dict] = []
    uncertain: set[int] = set()
    uncertain_supply: set[int] = set()
    point_ids: dict[Passage | int, str] = {}
    grouped = defaultdict(list)
    for group_rule in data.group_rules:
        if group_rule.scenario == scenario.code:
            grouped[group_rule.group].append(group_rule)
    group_ends: dict[tuple[str, int], GroupRule] = {}
    anchors = gpd.GeoSeries(
        {name: Point(coords) for name, coords in data.group_anchors.items()},
        crs=data.points.crs,
    ).to_crs(network.crs)
    boundary_anchors = gpd.GeoSeries(
        {
            (rule.group, rule.label): Point(rule.anchor)
            for rules in grouped.values()
            for rule in rules
            if rule.anchor
        },
        crs=data.points.crs,
    ).to_crs(network.crs)
    for name, rows in grouped.items():
        _link_group(
            name,
            rows,
            scenario,
            points,
            lookup,
            group_ends,
            point_rows,
            group_rows,
            relation_rows,
            rules,
            anchors.get(name),
            boundary_anchors,
        )

    for rule in data.point_rules:
        if rule.scenario != scenario.code:
            continue
        point = points.loc[rule.code]
        state = text(point.aansluiting).casefold()
        label = f"Scenario {scenario.code}, kunstwerk {rule.code}."
        if rule.state == "te beoordelen" or state == "te beoordelen":
            field = (
                "De scenarioregel"
                if rule.state == "te beoordelen"
                else "De aansluiting"
            )
            reason = (
                rule.review_reason
                or f"{field} staat in het beheerbestand op ‘te beoordelen’."
            )
            basis = lookup.class_reason(point)
            if basis and reason in {
                "Basisstatus ongekoppeld.",
                "Basisstatus te beoordelen.",
            }:
                reason = basis
            elif basis and basis not in reason:
                separator = " " if reason.endswith((".", "!", "?")) else ". "
                reason += separator + basis
            elif not (rule.review_reason or basis):
                reason += " Een nadere reden is niet vastgelegd."
            notices.append(_notice(point, f"{label} {reason}"))
            continue
        external = rule.function in {"externe aanvoer", "aanvullen"}
        is_intake = rule.function in {"inlaten", "rijkswaterinlaat"}
        connected = (
            set()
            if state == "begin"
            else lookup.passages(point, rule.source, rule.target)
        )
        if (
            external
            and text(point.classificatie).casefold() == "lozing"
            and len(connected) != 1
        ):
            targets = lookup.receiving_segment(point, rule.target or rule.source)
            if rule.state == "dicht" or rule.value == 0:
                continue
            if not targets:
                distance = f"{tolerance:.2f}".replace(".", ",")
                reason = (
                    "De gekozen waterloop ontbreekt in het netwerk."
                    if rule.target or rule.source
                    else f"Geen waterloop binnen {distance} m voor deze lozing."
                )
                notices.append(
                    _notice(point, f"{label} {reason} De lozing is niet toegevoegd.")
                    | {"ontvanger_fout": reason}
                )
                continue
            if len(targets) > 1 or rule.state == "onbekend":
                reason = (
                    "Het lozingsdebiet is onbekend."
                    if rule.state == "onbekend"
                    else "Er zijn meerdere ontvangende waterlopen."
                )
                notices.append(
                    _notice(point, f"{label} {reason} De lozing is niet toegevoegd.")
                    | {"regelprobleem": True}
                )
                continue
            segment = targets.pop()
            key = identifier("punt", rule.code, "lozing")
            point_rows.append(
                _point(point, key, "lozing", segment, None, rule.function, lookup)
            )
            rules.append(
                _technical_rule(scenario, key, None, rule.kind, rule.value, rule.state)
            )
            continue
        if (is_intake or external) and not connected and state in {"", "begin"}:
            begin_point = point.copy()
            begin_point["van_waterloop"] = rule.source
            begin_point["naar_waterloop"] = rule.target
            candidates = lookup.endpoint(begin_point, "begin")
            if len(candidates) == 1:
                segment = candidates.pop()
                if network.parents.get(segment):
                    notices.append(
                        _notice(
                            point,
                            f"{label} Het gekozen beginsegment {segment} ontvangt al water van een bovenstroomse tak. De inlaat kan hier niet als afzonderlijk begin worden toegepast.",
                        )
                    )
                    continue
                if not external:
                    if rule.state == "dicht" or rule.value == 0:
                        continue
                    notices.append(
                        _notice(
                            point,
                            f"{label} Dit beginsegment heeft geen voedende tak. Gebruik m³/s altijd om het debiet hier aan te vullen.",
                            segment,
                        )
                        | {"regelprobleem": True}
                    )
                    continue
                if rule.kind != "debiet":
                    raise ValueError(
                        f"Kunstwerk {rule.code}, scenario {scenario.code}: inlaat zonder voedende tak vereist een debiet in m3/s."
                    )
                if group := group_ends.get(("begin", segment)):
                    raise group_conflict(rule.code, group.group, scenario.code)
                _claim(point_ids, segment, rule.code, scenario.code)
                if rule.state == "onbekend":
                    uncertain_supply.add(segment)
                    notices.append(
                        _notice(
                            point,
                            f"Scenario {scenario.code}: de aanvoer bij {rule.code} is onbekend.",
                            segment,
                        )
                    )
                    continue
                key = identifier("punt", rule.code, "begin")
                point_rows.append(
                    _point(point, key, "begin", segment, None, rule.function, lookup)
                )
                rules.append(
                    _technical_rule(
                        scenario, key, None, rule.kind, rule.value or 0, rule.state
                    )
                )
                continue
            if candidates:
                reason = f"Meerdere beginsegmenten komen even dicht bij de inlaat uit ({', '.join(map(str, sorted(candidates)))})."
            else:
                selector = rule.target or rule.source
                if selector:
                    reason = f"Voor de gekozen waterloop ({selector}) is geen beginsegment van de inlaat gevonden."
                else:
                    reason = f"Binnen {lookup.tolerance:g} m van de inlaat is geen beginsegment gevonden."
                if state != "begin":
                    reason = f"{lookup.missing_passage(rule)} {reason}"
            notices.append(_notice(point, f"{label} {reason}"))
            continue
        if not connected:
            if state == "begin":
                reason = f"De aansluiting is een beginpunt. De functie ‘{rule.function}’ vereist hier een gerichte passage."
            else:
                reason = lookup.missing_passage(rule)
                if not (rule.source or rule.target) and (
                    basis := lookup.class_reason(point)
                ):
                    reason = f"{reason} {basis}"
            notices.append(_notice(point, f"{label} {reason}"))
            continue
        if (
            len(connected) > 1
            and rule.state not in {"dicht", "onbekend"}
            and (
                rule.kind != "percentage"
                or external
                or not (rule.source or rule.target)
            )
        ):
            notices.append(
                _notice(
                    point,
                    f"{label} Er zijn {len(connected)} passende passages. De regel geeft geen eenduidige verdeling over deze passages.",
                )
            )
            continue
        for source, target in sorted(connected):
            group = group_ends.get(("einde", source))
            if group and group.kind == "berekend":
                raise group_conflict(rule.code, group.group, scenario.code)
            _claim(point_ids, (source, target), rule.code, scenario.code)
            if rule.state == "onbekend":
                (uncertain_supply if external else uncertain).add(
                    target if external else source
                )
                notices.append(
                    _notice(
                        point,
                        f"Scenario {scenario.code}: de waarde bij {rule.code} is onbekend.",
                        source,
                    )
                    | {"regelprobleem": True}
                )
                continue
            key = identifier("punt", rule.code, str(source), str(target))
            point_rows.append(
                _point(
                    point,
                    key,
                    "bron" if external else "passage",
                    source,
                    target,
                    rule.function,
                    lookup,
                )
            )
            # Een gesloten passage zonder invoerwaarde geeft geen numerieke nul.
            kind = "rest" if rule.value is None and not external else rule.kind
            rules.append(
                _technical_rule(scenario, key, None, kind, rule.value or 0, rule.state)
            )

    distribution = WaterDistribution(
        _frame(
            point_rows,
            [
                "verdeelpuntid",
                "code",
                "naam",
                "aansluiting",
                "segment_id",
                "bron_id",
                "naar_segment",
                "uit_bron_id",
                "bronrol",
                "soortverdeelpunt",
                "grensbestemming",
            ],
            "verdeelpuntid",
            network.crs,
        ),
        _frame(
            group_rows,
            ["verdeelgroepid", "code", "naam", "bron", "toelichting"],
            "verdeelgroepid",
            network.crs,
        ),
        _frame(
            relation_rows,
            [
                "verdeelrelatieid",
                "code",
                "vanverdeelpuntid",
                "naarverdeelpuntid",
                "verdeelgroepid",
            ],
            "verdeelrelatieid",
            network.crs,
        ),
        data.scenarios,
        pd.DataFrame(
            rules,
            columns=[
                "verdeelregelid",
                "scenarioid",
                "verdeelpuntid",
                "verdeelrelatieid",
                "toestand",
                "soortverdeelregel",
                "debiet",
                "percentage",
                "maximumdebiet",
                "prioriteit",
            ],
        ),
    )
    return LinkedManagement(distribution, notices, uncertain, uncertain_supply)


def _claim(points: dict, key: Passage | int, code: str, scenario: str) -> None:
    if key in points:
        raise ValueError(
            f"Kunstwerken {points[key]} en {code}, scenario {scenario}: dezelfde aansluiting of externe aanvoer is dubbel geregeld. Houd één actieve regel."
        )
    points[key] = code


def _notice(point: pd.Series, message: str, segment: int | None = None) -> dict:
    return {
        "verdeelpuntid": identifier("punt", point.code),
        "code": point.code,
        "aansluiting": "te beoordelen",
        "segment_id": segment,
        "reden": message,
        "geometry": point.geometry,
    }


def _point(
    point: pd.Series,
    key: str,
    end: str,
    source: int | None,
    target: int | None,
    function: str,
    lookup: _Connections,
    boundary: str = "",
) -> dict:
    return {
        "verdeelpuntid": key,
        "code": point.code,
        "naam": text(point.waterloop),
        "aansluiting": end,
        "segment_id": source,
        "naar_segment": target,
        "bron_id": lookup.network.segments.at[source, "bron_id"]
        if source is not None
        else None,
        "uit_bron_id": lookup.network.segments.at[target, "bron_id"]
        if target is not None
        else None,
        "bronrol": ROLES.get(function, ""),
        "soortverdeelpunt": text(point.classificatie)
        or ("inlaat" if function in {"inlaten", "rijkswaterinlaat"} else ""),
        "grensbestemming": boundary,
        "geometry": point.geometry,
    }


def _link_group(
    name: str,
    rows: list[GroupRule],
    scenario: Scenario,
    points: gpd.GeoDataFrame,
    lookup: _Connections,
    group_ends: dict[tuple[str, int], GroupRule],
    point_rows: list[dict],
    group_rows: list[dict],
    relation_rows: list[dict],
    rules: list[dict],
    anchor: Point | None,
    boundary_anchors: gpd.GeoSeries,
) -> None:
    group_id = identifier("groep", name)
    geometry = gpd.GeoSeries(
        [points.at[row.code, "geometry"] for row in rows if row.code]
    )
    centre = (
        anchor if anchor is not None else Point(geometry.x.mean(), geometry.y.mean())
    )
    group_rows.append(
        {"verdeelgroepid": group_id, "code": name, "naam": name, "geometry": centre}
    )
    for row in rows:
        key = identifier("groepspunt", name, row.label)
        relation_id = identifier("relatie", name, row.label)
        point = (
            points.loc[row.code]
            if row.code
            else pd.Series(
                {
                    "code": row.label,
                    "waterloop": None,
                    "classificatie": None,
                    "geometry": boundary_anchors.get((name, row.label), centre),
                }
            )
        )
        end = "einde" if row.direction == "in" else "begin"
        segment = None
        if row.boundary:
            end = "grens"
        else:
            candidates = lookup.endpoint(point, end)
            label = f"Groep {name}, kunstwerk {row.code}, aansluiting {row.label}, scenario {scenario.code}"
            if len(candidates) != 1:
                raise ValueError(
                    f"{label}: geen eenduidig {end} op het basisnetwerk gevonden. Controleer het punt en vul de waterloopcode in."
                )
            segment = candidates.pop()
            if (end, segment) in group_ends:
                raise ValueError(
                    f"{label}: dubbele fysieke aansluiting. Kies per richting één groepsaansluiting."
                )
            if row.kind != "dicht" and row.value != 0:
                group_ends[end, segment] = row
        point_rows.append(
            _point(point, key, end, segment, None, "", lookup, row.boundary)
        )
        incoming = row.direction == "in"
        relation_rows.append(
            {
                "verdeelrelatieid": relation_id,
                "code": row.label,
                "vanverdeelpuntid": key if incoming else None,
                "naarverdeelpuntid": None if incoming else key,
                "verdeelgroepid": group_id,
                "geometry": LineString(
                    [point.geometry, centre] if incoming else [centre, point.geometry]
                ),
            }
        )
        kind = "rest" if row.kind in {"berekend", "restant", "standaard"} else row.kind
        rules.append(
            _technical_rule(
                scenario,
                None,
                relation_id,
                kind,
                row.value,
                "dicht" if kind == "dicht" or row.value == 0 else "open",
                priority=row.priority,
            )
        )
