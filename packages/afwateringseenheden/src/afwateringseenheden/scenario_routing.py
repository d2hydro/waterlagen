"""Pas één gekozen scenario toe op het gerichte modelnetwerk."""

import json
from collections import defaultdict
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
from shapely.geometry import Point

from .management_input import (
    ManagementInput,
    default_scenario_load,
    managed_input,
    text,
)
from .management_link import (
    _Connections,
    closing_point,
    link_management,
    management_point_passages,
)
from .specific_discharge import Flow, Passage, Rule, downstream
from .upstream_network import DrainageNetwork
from .water_distribution import (
    ManagedRouting,
    Scenario,
    WaterDistribution,
    apply_water_distribution,
)

DEFAULT_SCENARIOS = {"alles_open", "inlaten_dicht"}
VISPASSAGE_DECISIONS = "vispassages"


def area_scenario(
    network: DrainageNetwork,
    vispassages: gpd.GeoDataFrame | None,
    selection: str,
    distribution_path: Path | None,
    tolerance: float,
) -> "ScenarioRouting":
    """Lees de gekozen gebiedsregels zonder de afvoerbelasting te gebruiken."""
    data = (
        managed_input(distribution_path, selection=selection)
        if distribution_path is not None
        else None
    )
    code = selection
    identifier = selection
    if data is not None and selection not in DEFAULT_SCENARIOS:
        chosen = data.scenarios.loc[
            data.scenarios.code.eq(selection) | data.scenarios.scenarioid.eq(selection)
        ].iloc[0]
        code = chosen.code
        identifier = chosen.scenarioid
    constant, _ = default_scenario_load(code)
    return prepare_scenario(
        network,
        vispassages,
        Scenario(identifier, code, code, constant, None, 100),
        data,
        tolerance,
    )


@dataclass(frozen=True)
class ScenarioRouting:
    """Bewaar de doorgangen, kwantitatieve regels en controles van één scenario."""

    graph: dict[int, set[int]]
    blocked: set[Passage]
    rules: dict[Passage, Rule]
    managed: ManagedRouting | None
    uncertain: set[int]
    uncertain_supply: set[int]
    decisions: list[dict]
    fish: gpd.GeoDataFrame

    @cached_property
    def area_parents(self) -> dict[int, set[int]]:
        """Volg fysieke doorgangen en verdeelgroepen die water kunnen doorgeven."""
        parents: dict[int, set[int]] = defaultdict(set)
        external = self.managed.external_supply if self.managed is not None else {}
        # Een nul bij een aanvulling of lozing sluit de doorgaande waterloop niet.
        additive = {
            (row.get("segment_id"), row.get("naar_segment"))
            for row in (self.managed.links if self.managed else ())
            if row.get("bronrol") == "aanvullen"
            or row.get("soortverdeelpunt") == "lozing"
        }
        for source, targets in self.graph.items():
            for target in targets:
                edge = source, target
                if (
                    edge not in self.blocked
                    and not _zero(self.rules.get(edge))
                    and (edge in additive or external.get(edge, 1) != 0)
                ):
                    parents[target].add(source)
        return parents

    def select(
        self, network: DrainageNetwork, targets: list[int]
    ) -> dict[int, int | None]:
        """Kies de bijdragende fysieke segmenten voor de afwateringsgebieden."""
        selected = network.select(targets, set(), parents=self.area_parents)
        return {
            segment: next_segment
            for segment, next_segment in selected.items()
            if segment in network.segments.index
        }


def _zero(rule: Rule | None) -> bool:
    return rule is not None and (
        rule.maximum == 0 or rule.kind != "rest" and rule.value == 0
    )


def _technical_passages(
    distribution: WaterDistribution,
    network: DrainageNetwork,
    graph: dict[int, set[int]],
) -> list[tuple[str, str, set[Passage], Point]]:
    result = []
    for row in distribution.points.to_crs(network.crs).itertuples():
        kind = text(row.soortverdeelpunt).casefold()
        if not kind and text(row.bronrol) in {"inname", "rijkswaterinlaat"}:
            kind = "inlaat"
        passages = set()
        if (
            text(row.aansluiting) in {"passage", "bron"}
            and pd.notna(row.segment_id)
            and pd.notna(row.naar_segment)
        ):
            source, target = int(row.segment_id), int(row.naar_segment)
            if (
                source == row.segment_id
                and target == row.naar_segment
                and target in graph.get(source, ())
                and (
                    not text(row.bron_id)
                    or text(row.bron_id) == text(network.segments.at[source, "bron_id"])
                )
                and (
                    not text(row.uit_bron_id)
                    or text(row.uit_bron_id)
                    == text(network.segments.at[target, "bron_id"])
                )
            ):
                passages.add((source, target))
        result.append((text(row.code), kind, passages, row.geometry))
    return result


def _rule_explanation(reason: str) -> str:
    """Verkort de melding zonder de uitkomst van de berekening te wijzigen."""
    if "geen voedende tak" in reason:
        return "Geen aanvoer aan het begin van de waterloop."
    if "Tegenstrijdige klassen" in reason:
        return "Dezelfde doorgang moet tegelijk open en dicht zijn."
    if reason.endswith("De lozing is niet toegevoegd."):
        if "meerdere ontvangende waterlopen" in reason:
            return "Lozing vervalt omdat meerdere waterlopen mogelijk zijn."
    if reason.startswith("Een deel van de gelijke verdeling vervalt"):
        return "Een andere regel vervangt een deel van de gelijke verdeling."
    return reason


def _rule_problems(name: str, reasons: list[str]) -> list[str]:
    """Noem dezelfde strijdige regel maar één keer per punt en scenario."""
    conflicts = set()
    notes = []
    for reason in reasons:
        names = _conflicting_rules(reason)
        if names:
            conflicts.update(names)
        else:
            notes.append(_rule_explanation(reason))
    if conflicts:
        others = sorted(conflicts - {name})
        if others:
            codes = " en ".join(filter(None, [", ".join(others[:-1]), others[-1]]))
            notes.append(f"Regel vervalt waar die botst met {codes}.")
        else:
            notes.append("De regels bij deze splitsing botsen.")
    return list(dict.fromkeys(notes))


def _conflicting_rules(reason: str) -> list[str]:
    if "Strijdige regels van " in reason:
        names = reason.split("Strijdige regels van ")[-1].removesuffix(".")
    elif (
        reason.startswith("Werkt niet: de regels van ") and " bij splitsing " in reason
    ):
        names = (
            reason.removeprefix("Werkt niet: de regels van ")
            .split(" bij splitsing ")[0]
            .removesuffix(" kunnen")
        )
    else:
        return []
    return names.split(", ")


class PointReview:
    """Gebruik dezelfde scenariobesluiten als de berekening, met een vaste ruimtelijke index."""

    def __init__(self, network: DrainageNetwork, tolerance: float, fish=None) -> None:
        self.network = network
        self.fish = fish
        self.lookup = _Connections(
            network, downstream(network), gpd.GeoDataFrame(), tolerance
        )

    def _explain_passages(
        self, point: pd.Series, edges: set[Passage], function: str
    ) -> tuple[str, bool]:
        """Een kaartkeuze mag alleen een bestaande stroomrichting volgen."""
        name = point.code
        if len(edges) > 1:
            sources = {a for a, _ in edges}
            targets = {b for _, b in edges}
            if len(targets) == 1:
                return (
                    f"Kies de aanvoer uit {len(sources)} waterlopen.",
                    True,
                )
            if len(sources) == 1:
                return (
                    f"Kies de afvoer uit {len(targets)} waterlopen.",
                    True,
                )
            return (
                f"Bij {name} zijn {len(edges)} routes mogelijk.",
                True,
            )
        if not edges:
            connections = self.network.connections
            if {"kunstwerk_code", "van_eindzijde", "naar_eindzijde"} <= set(
                connections
            ):
                nearby = connections.sindex.query(
                    point.geometry, predicate="dwithin", distance=self.lookup.tolerance
                )
                pairs = [
                    row
                    for row in connections.iloc[nearby].itertuples()
                    if text(row.kunstwerk_code).casefold() == name.casefold()
                ]
                if len(pairs) == 1 and pairs[0].van_segment != pairs[0].naar_segment:
                    sides = {pairs[0].van_eindzijde, pairs[0].naar_eindzijde}
                    if sides == {"begin"}:
                        return (
                            f"Volgens de bron stromen beide waterlopen van {name} af.",
                            False,
                        )
                    if sides == {"eind"}:
                        return (
                            f"Volgens de bron stromen beide waterlopen naar {name} toe.",
                            False,
                        )
            distance = f"{self.lookup.tolerance:.2f}".replace(".", ",")
            if not self.network.segments.sindex.query(
                point.geometry, predicate="dwithin", distance=self.lookup.tolerance
            ).size:
                # Een losse keuze van de ontvangende waterloop kan bij verdelen
                # de ontbrekende aanvoertak binnen de zoekafstand niet vervangen.
                if function.casefold() == "verdelen":
                    return (
                        f"Geen waterloop binnen {distance} m van deze locatie.",
                        False,
                    )
                return (
                    f"Geen waterloop binnen {distance} m.",
                    True,
                )
            return (
                f"Geen doorgaande verbinding binnen {distance} m.",
                True,
            )
        return f"Controleer bij {name} welke waterloop het water ontvangt.", True

    def route(self, data: ManagementInput, code: str) -> ScenarioRouting:
        """Gebruik voor beide schermen dezelfde regels en de geladen netwerkindex."""
        return prepare_scenario(
            self.network,
            self.fish,
            Scenario(code, code, code, None, None, 100),
            data,
            self.lookup.tolerance,
            lookup=self.lookup,
        )

    def check(self, data: ManagementInput, scenarios: list[str]) -> dict:
        points = data.points.to_crs(self.network.crs)
        results = {}
        for code in scenarios:
            selected: dict[str, dict] = {}
            rules = {r.code: r for r in data.point_rules if r.scenario == code}
            problems: dict[str, list[str]] = {}
            routing = self.route(data, code)
            for item in routing.decisions:
                name = text(item.get("code"))
                if name not in points.index or "te beoordelen" not in (
                    item.get("koppelstatus"),
                    item.get("aansluiting"),
                ):
                    continue
                point = points.loc[name]
                row = selected.setdefault(name, {"status": "telt mee"})
                reason = item.get("reden", "")
                if item.get("ontvanger_fout"):
                    # Een lozing heeft alleen een ontvangende lijn nodig, geen passage.
                    row.update(
                        status="geen waterloop",
                        selectable=True,
                        reden=item["ontvanger_fout"],
                        candidates=[],
                    )
                    continue
                if item.get("regelprobleem") or point.classificatie == "lozing":
                    problems.setdefault(name, []).append(reason)
                    continue
                rule = rules.get(name)
                if code == "inlaten_dicht":
                    point = closing_point(point)
                edges = self.lookup.passages(
                    point,
                    rule.source if rule else point.van_waterloop,
                    rule.target if rule else point.naar_waterloop,
                )
                candidates = [
                    {
                        "source": int(a),
                        "target": int(b),
                        "van": text(self.network.segments.at[a, "bron_id"]),
                        "naar": text(self.network.segments.at[b, "bron_id"]),
                    }
                    for a, b in sorted(edges)
                ]
                reason, selectable = self._explain_passages(
                    point, edges, rule.function if rule else text(point.functie)
                )
                row.update(
                    selectable=selectable,
                    status="kies waterloop" if len(edges) > 1 else "geen waterloop",
                    reden=reason,
                    candidates=candidates,
                )
            for name, reasons in problems.items():
                notes = _rule_problems(name, reasons)
                selected[name].update(reasons=notes, issue=" ".join(notes))
            results[code] = selected
        return results


def model_vispassages(
    routes: gpd.GeoDataFrame | None, explicit: set[Passage], crs
) -> tuple[set[Passage], gpd.GeoDataFrame]:
    """Sluit bewezen ingangen tenzij een expliciet punt hun route regelt."""
    if routes is None or routes.empty:
        return set(), gpd.GeoDataFrame(geometry=[], crs=crs)
    decisions = routes.copy()
    decisions["herkenning"] = routes.reden
    decisions["status"] = "dicht"
    decisions["reden"] = (
        "Bewezen vispassage zonder expliciete invoer. Ingang standaard gesloten."
    )
    open_entrances = set()
    default_entrances = set()
    for index, row in decisions.iterrows():
        entrances = {tuple(edge) for edge in json.loads(row.ingangen)}
        passages = {tuple(edge) for edge in json.loads(row.verbindingen)}
        # Een oude basis kan de nevenfunctie van de stuw als enig bewijs bevatten.
        # Laat die aanwijzing nooit zelfstandig een netwerkingang blokkeren.
        if str(row.bron).strip().casefold() != "bgt":
            decisions.loc[index, ["status", "reden"]] = (
                "open",
                "Geen BGT-vispassage op deze tak vastgelegd. De gewone scenarioregels gelden.",
            )
        elif explicit & passages:
            open_entrances.update(entrances)
            decisions.loc[index, ["status", "reden"]] = (
                "open",
                "Expliciet opgenomen in Waterverdeling. De gewone scenarioregels gelden.",
            )
        else:
            default_entrances.update(entrances)
    blocked = default_entrances - open_entrances
    return blocked, decisions


def prepare_scenario(
    network: DrainageNetwork,
    vispassages: gpd.GeoDataFrame | None,
    scenario: Scenario,
    distribution: WaterDistribution | ManagementInput | None,
    tolerance: float,
    *,
    local_flows: dict[int, Flow] | None = None,
    lookup: _Connections | None = None,
) -> ScenarioRouting:
    """Gebruik dezelfde gekoppelde passages voor gebieden en stationaire afvoer."""
    # Groepen voegen virtuele takken toe. Houd de index van het fysieke netwerk onveranderd.
    graph = (
        downstream(network)
        if lookup is None
        else {key: targets.copy() for key, targets in lookup.downstream.items()}
    )
    fixed = scenario.code in DEFAULT_SCENARIOS
    points = []
    if (
        scenario.code == "inlaten_dicht"
        or vispassages is not None
        and not vispassages.empty
    ):
        if isinstance(distribution, ManagementInput):
            points = management_point_passages(
                distribution,
                network,
                graph,
                tolerance,
                scenario.code,
                lookup=lookup,
            )
        elif distribution is not None:
            points = _technical_passages(distribution, network, graph)
    # Een punt moet op één passage wijzen om de standaard vispassageregel te wijzigen.
    explicit = {edge for _, _, edges, _ in points if len(edges) == 1 for edge in edges}
    blocked, fish = model_vispassages(vispassages, explicit, network.crs)
    decisions = []
    rules: dict[Passage, Rule] = {}
    managed = None
    uncertain: set[int] = set()
    uncertain_supply: set[int] = set()
    if scenario.code == "inlaten_dicht":
        if not any(kind == "inlaat" for _, kind, _, _ in points):
            raise ValueError(
                "Inlaten dicht vereist minstens één inlaat in Waterverdeling."
            )
        open_points = set().union(
            *(edges for _, kind, edges, _ in points if kind in {"doorlaat", "uitlaat"})
        )
        for code, kind, edges, geometry in points:
            if kind != "inlaat":
                continue
            conflicts = edges & open_points
            if edges and not conflicts:
                blocked.update(edges)
            details = (
                "Tegenstrijdige klassen bij dezelfde doorgang."
                if conflicts
                else "Inlaat niet eenduidig gekoppeld aan een gerichte passage."
                if not edges
                else "Inlaat gesloten in Inlaten dicht."
            )
            decisions.append(
                {
                    "code": code,
                    "koppelstatus": "te beoordelen"
                    if conflicts or not edges
                    else "dicht",
                    "reden": details,
                    "regelprobleem": bool(conflicts),
                    "passages": json.dumps(sorted(edges)),
                    "geometry": geometry,
                }
            )
    elif not fixed and distribution is not None:
        linked = None
        if isinstance(distribution, ManagementInput):
            linked = link_management(
                distribution,
                scenario,
                network,
                graph,
                gpd.GeoDataFrame(),
                tolerance,
                lookup=lookup,
            )
            distribution = linked.distribution
            uncertain = linked.uncertain
            uncertain_supply = linked.uncertain_supply
        managed = apply_water_distribution(
            distribution,
            scenario,
            network,
            graph,
            blocked,
            rules,
            local_flows=local_flows,
            tolerance=tolerance,
        )
        if linked is not None:
            managed.links.extend(linked.notices)
        decisions = managed.links
    closed_passages = blocked | {edge for edge, rule in rules.items() if _zero(rule)}
    for index, row in fish.iterrows():
        entrances = {tuple(edge) for edge in json.loads(row.ingangen)}
        passages = {tuple(edge) for edge in json.loads(row.verbindingen)}
        explicit_passages = explicit & passages
        if row.status == "open" and (
            entrances <= closed_passages
            or explicit_passages
            and explicit_passages <= closed_passages
        ):
            fish.loc[index, ["status", "reden"]] = (
                "dicht",
                "Expliciet opgenomen in Waterverdeling. Gesloten door de gekozen scenarioregel.",
            )
        elif row.status == "dicht" and not entrances <= blocked:
            fish.loc[index, ["status", "reden"]] = (
                "open",
                "Deze ingang wordt gedeeld met een open vispassage.",
            )
    return ScenarioRouting(
        graph, blocked, rules, managed, uncertain, uncertain_supply, decisions, fish
    )


def scenario_decisions(
    routing: ScenarioRouting, *, include_discharge: bool
) -> gpd.GeoDataFrame:
    """Geef de controles die voor de gekozen analyse worden gepubliceerd."""
    fields = [
        "code",
        "aansluiting",
        "segment_id",
        "naar_segment",
        "passages",
        "koppelstatus",
        "reden",
        "geometry",
    ]
    if include_discharge:
        fields.insert(-1, "q_aanvoer_extern_m3s")
    return gpd.GeoDataFrame(
        [{field: row.get(field) for field in fields} for row in routing.decisions],
        columns=fields,
        geometry="geometry",
        crs=routing.fish.crs,
    )


def write_scenario_decisions(
    path: Path, routing: ScenarioRouting | None, *, include_discharge: bool = True
) -> None:
    """Bewaar de toegepaste vispassagekeuzes en gekoppelde scenarioregels."""
    if routing is None:
        return
    if not routing.fish.empty:
        pyogrio.write_dataframe(routing.fish, path, layer=VISPASSAGE_DECISIONS)
    if routing.decisions:
        decisions = scenario_decisions(routing, include_discharge=include_discharge)
        pyogrio.write_dataframe(decisions, path, layer="scenarioregels")
