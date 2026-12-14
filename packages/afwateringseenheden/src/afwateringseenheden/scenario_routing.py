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
from .management_link import link_management, management_point_passages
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
        for source, targets in self.graph.items():
            for target in targets:
                edge = source, target
                if (
                    edge not in self.blocked
                    and not _zero(self.rules.get(edge))
                    and external.get(edge, 1) != 0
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
        if explicit & passages:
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
) -> ScenarioRouting:
    """Gebruik dezelfde gekoppelde passages voor gebieden en stationaire afvoer."""
    graph = downstream(network)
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
                None if fixed else scenario.code,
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
                    "passages": json.dumps(sorted(edges)),
                    "geometry": geometry,
                }
            )
    elif not fixed and distribution is not None:
        linked = None
        if isinstance(distribution, ManagementInput):
            linked = link_management(
                distribution, scenario, network, graph, gpd.GeoDataFrame(), tolerance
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
