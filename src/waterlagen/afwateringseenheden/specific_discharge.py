"""Routeer bekende en onzekere stationaire bijdragen door de gerichte waterlopen."""

from collections import defaultdict
from dataclasses import dataclass, field
from math import fsum
from typing import Literal

from .upstream_network import DrainageNetwork

Passage = tuple[int, int]
RuleKind = Literal["percentage", "debiet", "maximum"]


@dataclass(frozen=True)
class Flow:
    known: float = 0.0
    unknown: bool = False
    assumed: bool = False

    def __add__(self, other: "Flow") -> "Flow":
        return Flow(
            self.known + other.known,
            self.unknown or other.unknown,
            self.assumed or other.assumed,
        )

    @property
    def value(self) -> float | None:
        return None if self.unknown else self.known

    @property
    def map_value(self) -> float | None:
        """Toon de berekende bijdrage als ondergrens bij gedeeltelijk bekende aanvoer."""
        return self.known if self.known > 0 else self.value


@dataclass(frozen=True)
class Rule:
    kind: RuleKind
    value: float


@dataclass(frozen=True)
class RoutingNotice:
    segment: int
    targets: tuple[int, ...]
    reason: str
    input_m3s: float | None
    distribution: str

    def message(self) -> str:
        branches = ", ".join(map(str, self.targets)) or "geen"
        flow = "onbekend" if self.input_m3s is None else f"{self.input_m3s:.6g} m³/s"
        return (
            f"Segment {self.segment} → {branches}, aanvoer {flow}. "
            f"{self.reason} {self.distribution}"
        )


@dataclass
class DischargeResult:
    flows: dict[int, Flow] = field(default_factory=dict)
    passages: dict[Passage, Flow] = field(default_factory=dict)
    loops: list[list[int]] = field(default_factory=list)
    loop_outflows: dict[Passage, Flow] = field(default_factory=dict)  # (lusgroep, uitgaande tak)
    notices: list[RoutingNotice] = field(default_factory=list)
    balance_rows: list[dict] = field(default_factory=list)

    def account(self, category: str, segment: int, flow: Flow) -> None:
        self.balance_rows.append(
            {
                "bestemming": category,
                "segment_id": segment,
                "q_bekend_m3s": flow.known,
                "q_onzeker": flow.unknown,
            }
        )


def downstream(network: DrainageNetwork) -> dict[int, set[int]]:
    """Verzamel de gerichte passages vanaf elk segment."""
    result: dict[int, set[int]] = {
        int(segment): set() for segment in network.segments.index
    }
    for target, sources in network.parents.items():
        for source in sources:
            result[source].add(target)
    return result


def _groups(graph: dict[int, set[int]]) -> list[list[int]]:
    # Kosaraju: eerst eindvolgorde, dan bereikbaarheid in de omgekeerde graaf.
    # De iteratieve zoekstapel ondersteunt ook lange, enkelvoudige waterlopen.
    reverse: dict[int, list[int]] = defaultdict(list)
    for source, targets in graph.items():
        for target in targets:
            reverse[target].append(source)
    finish: list[int] = []
    visited = set()
    for root in graph:
        if root in visited:
            continue
        visited.add(root)
        stack = [(root, iter(sorted(graph[root])))]
        while stack:
            source, pending_targets = stack[-1]
            next_target = next(pending_targets, None)
            if next_target is None:
                finish.append(source)
                stack.pop()
            elif next_target not in visited:
                visited.add(next_target)
                stack.append((next_target, iter(sorted(graph[next_target]))))

    groups = []
    visited.clear()
    for root in reversed(finish):
        if root in visited:
            continue
        group = []
        pending = [root]
        visited.add(root)
        while pending:
            source = pending.pop()
            group.append(source)
            for target in reverse[source]:
                if target not in visited:
                    visited.add(target)
                    pending.append(target)
        groups.append(sorted(group))
    return groups


@dataclass(frozen=True)
class Allocation:
    assigned: dict[int, float]
    unresolved: set[int] = field(default_factory=set)
    notice: str = ""
    assumed_targets: frozenset[int] = frozenset()
    residual_can_grow: bool = False


def _allocate(
    amount: float, targets: tuple[int, ...], rules: dict[int, Rule]
) -> Allocation:
    percentages = {
        target: rule.value / 100
        for target, rule in rules.items()
        if rule.kind == "percentage"
    }
    requests = {
        target: rule.value
        for target, rule in rules.items()
        if rule.kind != "percentage"
    }
    free = sorted(set(targets) - set(rules))
    percentage_sum = fsum(percentages.values())
    if percentage_sum > 1 + 1e-10:
        return Allocation(
            {}, set(targets), "De opgegeven percentages tellen op tot meer dan 100%."
        )
    if len(targets) == 1 and not requests:
        target = targets[0]
        share = percentages.get(target, 1)
        return Allocation({target: amount * share}, residual_can_grow=share < 1)
    if (
        not requests
        and percentage_sum == 0
        and (not percentages or len(percentages) == len(targets))
    ):
        count = len(targets)
        share_label = "50/50" if count == 2 else f"1/{count} per tak"
        return Allocation(
            dict.fromkeys(targets, amount / count),
            notice=f"Geen bruikbare verdeelregel. Gelijke verdeling aangenomen ({share_label}).",
            assumed_targets=frozenset(targets),
        )

    # Fracties worden op de instroom toegepast. Vaste debieten en maxima
    # delen het resterende water evenredig bij een tekort.
    assigned = {target: amount * share for target, share in percentages.items()}
    remaining = max(0.0, amount - fsum(assigned.values()))
    total_requested = fsum(requests.values())
    factor = min(1.0, remaining / total_requested) if total_requested else 1.0
    assigned.update({target: demand * factor for target, demand in requests.items()})
    remaining = max(0.0, amount - fsum(assigned.values()))
    notice = []
    if len({rule.kind for rule in rules.values()}) > 1:
        notice.append("Gemengde regels toegepast.")
    if factor < 1:
        notice.append(
            "Beschikbare afvoer naar verhouding verdeeld over opgegeven debieten of maxima."
        )
    assumed_targets = frozenset()
    if free:
        if len(free) > 1 and percentage_sum < 1:
            notice.append(
                f"Restant gelijk verdeeld over {len(free)} open takken zonder regel (1/{len(free)} per tak)."
            )
            assumed_targets = frozenset(free)
        assigned.update(dict.fromkeys(free, remaining / len(free)))
    elif requests and percentage_sum > 0 and remaining > 1e-12:
        for target, share in percentages.items():
            assigned[target] += remaining * share / percentage_sum
        notice.append("Restant herverdeeld over de percentagetakken.")
    return Allocation(
        assigned,
        notice=" ".join(notice),
        assumed_targets=assumed_targets,
        residual_can_grow=not free
        and percentage_sum < 1
        and not (requests and percentage_sum > 0),
    )


def _route_segment(
    result: DischargeResult,
    segment: int,
    targets: tuple[int, ...],
    rules: dict[int, Rule],
    explicit_uncertainty: bool,
    flow: Flow,
    incoming: dict[int, Flow],
) -> None:
    if explicit_uncertainty:
        allocation = Allocation(
            {},
            set(targets),
            "De aangeleverde verdeelregel kan niet eenduidig worden toegepast.",
        )
    else:
        allocation = _allocate(flow.known, targets, rules)

    extra = max(1.0, flow.known)
    larger = (
        _allocate(flow.known + extra, targets, rules)
        if flow.unknown and not explicit_uncertainty
        else allocation
    )
    residual = max(0.0, flow.known - fsum(allocation.assigned.values()))
    sensitive = larger.residual_can_grow or (
        allocation.unresolved
        and fsum(larger.assigned.values()) - fsum(allocation.assigned.values())
        < extra - 1e-12
    )
    residual_unknown = flow.unknown and bool(sensitive or explicit_uncertainty)
    for target, value in allocation.assigned.items():
        sensitive_branch = larger.assigned.get(target, 0.0) > value
        incoming[target] = Flow(
            value,
            flow.unknown and sensitive_branch,
            (flow.assumed or target in allocation.assumed_targets)
            and (value > 0 or flow.unknown and sensitive_branch),
        )
    for target in allocation.unresolved:
        incoming[target] = Flow(unknown=residual > 0 or residual_unknown)
    if allocation.unresolved:
        result.account("verdeling_onzeker", segment, Flow(residual, residual_unknown))
    elif residual > 1e-12 or residual_unknown:
        result.account("onverdeeld", segment, Flow(residual, residual_unknown))

    if allocation.notice:
        shares = [
            f"{target}: {value:.6g} m³/s bekend"
            for target, value in allocation.assigned.items()
        ]
        if allocation.unresolved:
            shares.append(
                "Onbekend op "
                + ", ".join(str(target) for target in sorted(allocation.unresolved))
            )
        result.notices.append(
            RoutingNotice(
                segment, targets, allocation.notice, flow.value, ", ".join(shares)
            )
        )


def route_discharge(
    graph: dict[int, set[int]],
    local: dict[int, Flow],
    blocked: set[Passage],
    rules: dict[Passage, Rule],
    uncertain: set[int],
    outlets: set[Passage],
    terminal_outlets: set[int] | None = None,
    intake_remainders: set[int] | None = None,
) -> DischargeResult:
    """Bereken de segmentdebieten en boek alleen bestemmingen in de gebiedsbalans.

    Onverdeelde afvoer op een segment uit ``intake_remainders`` is water van
    de aanloop tussen splitsing en inlaat. Het kan in een netwerk met één
    stroomrichting niet terug en staat als ``restant_inlaat`` in de balans.
    """
    result = _route(graph, local, blocked, rules, uncertain, outlets, terminal_outlets)
    for row in result.balance_rows:
        if row["bestemming"] == "onverdeeld" and row["segment_id"] in (intake_remainders or ()):
            row["bestemming"] = "restant_inlaat"
    return result


def _route(
    graph: dict[int, set[int]],
    local: dict[int, Flow],
    blocked: set[Passage],
    rules: dict[Passage, Rule],
    uncertain: set[int],
    outlets: set[Passage],
    terminal_outlets: set[int] | None,
) -> DischargeResult:
    open_graph = {
        source: {target for target in targets if (source, target) not in blocked}
        for source, targets in graph.items()
    }
    # Expliciete uitlaten vormen het einde van het gemodelleerde afvoersysteem.
    internal_graph = {
        source: {target for target in targets if (source, target) not in outlets}
        for source, targets in open_graph.items()
    }
    result = DischargeResult()
    incoming: dict[int, Flow] = defaultdict(Flow)
    terminal_outlets = terminal_outlets or set()

    regulated = uncertain | {
        source for source, target in rules if target in open_graph.get(source, ())
    }
    for group in _groups(internal_graph):
        if len(group) > 1 or group[0] in internal_graph[group[0]]:
            members = set(group)
            exits = sorted(
                {
                    (target, (source, target) in outlets)
                    for source in group
                    for target in open_graph[source]
                    if target not in members or (source, target) in outlets
                }
            )
            # Terminale uitlaten kunnen alleen aan een segment zonder uitgaande
            # passage liggen. Zo'n segment kan niet in een gesloten lus liggen.
            result.loops.append(group)
            net = sum(
                (local.get(segment, Flow()) + incoming[segment] for segment in group),
                Flow(),
            )
            result.flows.update(dict.fromkeys(group, Flow(unknown=True)))
            if len(exits) == 1:
                target, outlet = exits[0]
                if outlet:
                    result.account("uitlaat", group[0], net)
                else:
                    incoming[target] += net
                    result.loop_outflows[group[0], target] = net
            elif not exits:
                result.account("onverdeeld", group[0], net)
            elif members.isdisjoint(regulated) and len({target for target, _ in exits}) == len(exits):
                # Een benedenstroomse waterloop kan vanaf meerdere lussegmenten bereikbaar zijn.
                share = Flow(net.known / len(exits), net.unknown, assumed=net.known > 0 or net.unknown)
                for target, outlet in exits:
                    if outlet:
                        result.account("uitlaat", group[0], share)
                    else:
                        incoming[target] += share
                        result.loop_outflows[group[0], target] = share
                result.notices.append(
                    RoutingNotice(
                        group[0],
                        tuple(target for target, _ in exits),
                        "Lus zonder verdeelregel. Nettoaanvoer gelijk verdeeld over de open uitgangen.",
                        net.value,
                        f"1/{len(exits)} per uitgaande waterloop ({share.known:.6g} m³/s bekend).",
                    )
                )
            else:
                result.account("lusverdeling_onzeker", group[0], net)
                for target, outlet in exits:
                    if not outlet:
                        part = Flow(unknown=net.known > 0 or net.unknown)
                        incoming[target] += part
                        result.loop_outflows[group[0], target] = part
                result.notices.append(
                    RoutingNotice(
                        group[0],
                        tuple(target for target, _ in exits),
                        "Lus met meerdere open uitgangen.",
                        net.value,
                        "De regels of uitlaatfunctie geven geen eenduidige verdeling voor de hele lus.",
                    )
                )
            continue

        segment = group[0]
        flow = local.get(segment, Flow()) + incoming[segment]
        result.flows[segment] = flow
        targets = tuple(sorted(open_graph[segment]))
        if not targets:
            if segment in terminal_outlets:
                category = "uitlaat"
            elif graph[segment]:
                category = "onverdeeld"
            else:
                category = "bestemming_onbekend"
            result.account(category, segment, flow)
            continue

        branch_incoming: dict[int, Flow] = defaultdict(Flow)
        branch_rules = {
            target: rules[segment, target]
            for target in targets
            if (segment, target) in rules
        }
        if len(targets) == 1 and len(graph[segment]) > 1:
            branch_rules = {
                target: rule
                for target, rule in branch_rules.items()
                if rule.kind != "percentage"
            }
        _route_segment(
            result,
            segment,
            targets,
            branch_rules,
            segment in uncertain,
            flow,
            branch_incoming,
        )
        for target, branch_flow in branch_incoming.items():
            result.passages[segment, target] = branch_flow
            if (segment, target) in outlets:
                result.account("uitlaat", segment, branch_flow)
            else:
                incoming[target] += branch_flow
    return result
