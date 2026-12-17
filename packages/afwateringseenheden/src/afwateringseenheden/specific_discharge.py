"""Routeer bekende en onzekere stationaire bijdragen door de gerichte waterlopen."""

from collections import defaultdict
from dataclasses import dataclass, field
from heapq import heapify, heappop, heappush
from math import fsum, inf, isclose, isfinite
from typing import Literal

from .upstream_network import DrainageNetwork

Passage = tuple[int, int]
RuleKind = Literal["percentage", "debiet", "maximum", "rest"]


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
    maximum: float | None = None
    priority: int = 0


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
    loop_outflows: dict[Passage, Flow] = field(
        default_factory=dict
    )  # (lusgroep, uitgaande tak)
    notices: list[RoutingNotice] = field(default_factory=list)
    balance_rows: list[dict] = field(default_factory=list)

    resolved_multi_loops: set[int] = field(default_factory=set)
    unused_loop_passages: set[Passage] = field(default_factory=set)
    topups: dict[Passage, float] = field(default_factory=dict)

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
    assumed_targets: frozenset[int] = frozenset()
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


def _managed_allocation(
    amount: float,
    targets: tuple[int, ...],
    rules: dict[int, Rule],
    *,
    explicit_group: bool = False,
) -> Allocation:
    assigned: dict[int, float] = {}
    remaining = amount
    requests: dict[tuple[int, int], dict[int, float]] = defaultdict(dict)
    rest: dict[int, float] = {}
    percentages = {
        target: rule for target, rule in rules.items() if rule.kind == "percentage"
    }
    for target, percentage_rule in percentages.items():
        share = amount * percentage_rule.value / 100 if percentage_rule.value else 0.0
        assigned[target] = min(
            share,
            percentage_rule.maximum if percentage_rule.maximum is not None else inf,
        )
    if amount == inf:
        uncapped_fraction = fsum(
            rule.value for rule in percentages.values() if rule.maximum is None
        )
        remaining = inf if uncapped_fraction < 100 else 0.0
    else:
        remaining = max(0.0, amount - fsum(assigned.values()))

    for target in targets:
        rule = rules.get(target)
        if rule is None:
            if explicit_group:
                assigned[target] = 0.0
            else:
                rest[target] = inf
            continue
        maximum = rule.maximum if rule.maximum is not None else inf
        if rule.kind in {"debiet", "maximum"}:
            # Een groep vult eerst vaste vragen en daarna maximale debieten.
            category = int(explicit_group and rule.kind == "maximum")
            requests[category, rule.priority][target] = min(rule.value, maximum)
        elif rule.kind == "rest":
            rest[target] = maximum
    for priority in sorted(requests):
        demands = requests[priority]
        total = fsum(demands.values())
        factor = min(1.0, remaining / total) if total else 1.0
        provided = {target: value * factor for target, value in demands.items()}
        assigned.update(provided)
        remaining = max(0.0, remaining - fsum(provided.values()))

    # Verdeel het restant gelijk. Geef water dat een begrensde tak niet
    # verwerkt aan de overige resttakken.
    has_rest = bool(rest)
    assumed = frozenset(rest) if len(rest) > 1 else frozenset()
    for target in sorted(rest, key=rest.__getitem__):
        share = remaining / len(rest)
        capacity = rest.pop(target)
        assigned[target] = min(share, capacity)
        if remaining != inf:
            remaining = max(0.0, remaining - assigned[target])
    notice = ""
    if not explicit_group and not has_rest and len(requests) == 1 and remaining > 1e-12:
        adjustable = {
            target: (
                rule.maximum - assigned[target] if rule.maximum is not None else inf,
                rule.value,
            )
            for target, rule in percentages.items()
            if rule.value > 0
            and (rule.maximum is None or rule.maximum > assigned[target])
        }
        total_weight = fsum(weight for _, weight in adjustable.values())
        for target in sorted(
            adjustable, key=lambda target: adjustable[target][0] / adjustable[target][1]
        ):
            capacity, weight = adjustable[target]
            extra = min(capacity, remaining * weight / total_weight)
            assigned[target] += extra
            if extra > 1e-12:
                notice = "Restant herverdeeld over de percentagetakken."
            if remaining != inf:
                remaining = max(0.0, remaining - extra)
            total_weight -= weight
        if remaining == inf and any(
            rule.value > 0 and rule.maximum is None for rule in percentages.values()
        ):
            remaining = 0.0
    residual_can_grow = remaining == inf and not any(
        value == inf for target, value in assigned.items() if target not in percentages
    )
    return Allocation(
        assigned,
        notice=notice,
        assumed_targets=assumed,
        residual_can_grow=residual_can_grow,
    )


def _route_segment(
    result: DischargeResult,
    segment: int,
    targets: tuple[int, ...],
    rules: dict[int, Rule],
    explicit_uncertainty: bool,
    flow: Flow,
    incoming: dict[int, Flow],
    *,
    managed: bool,
    explicit_group: bool,
) -> None:
    if explicit_uncertainty:
        allocation = Allocation(
            {},
            set(targets),
            "De aangeleverde verdeelregel kan niet eenduidig worden toegepast.",
        )
    elif managed:
        allocation = _managed_allocation(
            flow.known, targets, rules, explicit_group=explicit_group
        )
    else:
        allocation = _allocate(flow.known, targets, rules)

    extra = max(1.0, flow.known)
    larger = allocation
    if flow.unknown and not explicit_uncertainty:
        if managed:
            larger = _managed_allocation(
                inf, targets, rules, explicit_group=explicit_group
            )
        else:
            larger = _allocate(flow.known + extra, targets, rules)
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
    *,
    managed: set[int] | None = None,
    explicit_groups: set[int] | None = None,
    boundaries: dict[Passage, str] | None = None,
    virtual_passages: set[Passage] | None = None,
    group_intakes: dict[int, int] | None = None,
    loop_lengths: dict[int, float] | None = None,
    minimum_flows: dict[Passage, tuple[str, float]] | None = None,
) -> DischargeResult:
    """Bereken de segmentdebieten en boek alleen bestemmingen in de gebiedsbalans.

    Boek water dat bij een geregelde inlaat achterblijft als ``restant_inlaat``.
    Een restpost voor een hele lus blijft bij de lus.
    """
    explicit_groups = explicit_groups or set()
    result = _route(
        graph,
        local,
        blocked,
        rules,
        uncertain,
        outlets,
        terminal_outlets,
        (managed or set()) | explicit_groups,
        explicit_groups,
        boundaries or {},
        virtual_passages or set(),
        group_intakes or {},
        loop_lengths,
        minimum_flows or {},
    )
    intake_segments = (intake_remainders or set()).difference(
        (group[0] for group in result.loops), group_intakes or {}
    )
    for row in result.balance_rows:
        if row["bestemming"] == "onverdeeld" and row["segment_id"] in intake_segments:
            row["bestemming"] = "restant_inlaat"
    return result


def _route_bounded_loop(
    group: list[int],
    internal_graph: dict[int, set[int]],
    open_graph: dict[int, set[int]],
    rules: dict[Passage, Rule],
    uncertain: set[int],
    incoming: dict[int, Flow],
    local: dict[int, Flow],
    target: int,
    net: Flow,
    result: DischargeResult,
) -> bool:
    """Toets of één fysieke kring haar nettoaanvoer bij de uitgang kan afvoeren."""
    members = set(group)
    exit_sources = [source for source in group if target in open_graph[source]]
    if len(exit_sources) != 1 or members & uncertain:
        return False

    ring = {segment: internal_graph[segment] & members for segment in group}
    if any(len(next_segments) != 1 for next_segments in ring.values()):
        return False

    outlet = exit_sources[0]
    start = next(iter(ring[outlet]))
    if (outlet, target) in rules or target in members:
        return False
    return_rule = rules.get((outlet, start))
    if return_rule is None:
        # Zonder vaste retourvraag toetsen we alleen de netto-uitstroom.
        required = Flow()
    else:
        if return_rule.kind != "debiet" or net.unknown or net.known <= 0:
            return False
        amount = return_rule.value
        if return_rule.maximum is not None:
            amount = min(amount, return_rule.maximum)
        required = Flow(amount, assumed=net.assumed)
    passage_flows = {(outlet, start): required}
    current = start
    while current != outlet:
        required += local.get(current, Flow()) + incoming[current]
        next_segment = next(iter(ring[current]))
        rule = rules.get((current, next_segment))
        if rule is not None:
            if rule.kind == "percentage" and rule.value < 100:
                return False
            capacity = rule.maximum if rule.maximum is not None else inf
            if rule.kind in {"debiet", "maximum"}:
                capacity = min(capacity, rule.value)
            if (
                required.known > capacity + 1e-12
                or required.unknown
                and capacity != inf
            ):
                return False
        if return_rule is not None:
            passage_flows[current, next_segment] = required
        current = next_segment
    if return_rule is not None:
        for (source, dest), flow in passage_flows.items():
            result.flows[source] = flow
            result.passages[source, dest] = flow
        result.flows[outlet] = passage_flows[outlet, start] + net
        result.passages[outlet, target] = net
    return True


def _downstream_destination(start, graph, outlets, terminal, protected, lengths):
    """Volg een open tak tot zijn volgende splitsing, regel, uitlaat of vrije einde."""
    node = start
    path = {}
    distance = 0.0
    while node not in path:
        path[node] = distance
        targets = graph[node]
        if node in terminal or node in protected or len(targets) > 1:
            return ("route", node), distance
        if not targets:
            return ("onbekend", node), distance
        (target,) = targets
        if (node, target) in outlets:
            return ("route", node), distance
        distance += lengths.get(node, inf)
        node = target
    anchor = min(n for n, d in path.items() if d >= path[node])
    return ("route", anchor), path[anchor]


def _route_multiple_exits(
    group,
    graph,
    local,
    incoming,
    outlets,
    boundaries,
    terminal,
    protected,
    lengths,
    result,
):
    """Verdeel elke lokale en inkomende bijdrage één keer over de doorgaande routes."""
    members = set(group)
    if not members.isdisjoint(protected):
        return False
    routes = defaultdict(dict)
    dead_ends = defaultdict(set)
    parents = {node: set() for node in group}
    for node in group:
        if not 0 < lengths.get(node, 0) < inf:
            return False
        for target in sorted(graph[node]):
            edge = node, target
            if edge in outlets:
                destination, distance = ("uitlaat", target), 0.0
            elif target in members:
                parents[target].add(node)
                continue
            else:
                destination, distance = _downstream_destination(
                    target, graph, outlets, terminal, protected, lengths
                )
            if destination[0] == "onbekend":
                dead_ends[destination[1]].add(target)
            else:
                if not isfinite(distance):
                    return False
                routes[destination][edge] = distance
    if not routes:
        return False

    count = len(routes)
    totals = {node: Flow() for node in group}
    available = {node: incoming[node] + local.get(node, Flow()) for node in group}
    used = set()
    for exits in routes.values():
        # Dezelfde benedenstroomse eindknoop maakt afstanden via verschillende
        # uitgaande segmenten vergelijkbaar. Elke route krijgt één aandeel.
        dist = {}
        for (node, _), tail in exits.items():
            dist[node] = min(dist.get(node, inf), lengths[node] + tail)
        queue = [(d, node) for node, d in dist.items()]
        heapify(queue)
        while queue:
            d, node = heappop(queue)
            if d != dist[node]:
                continue
            for parent in parents[node]:
                cost = d + lengths[parent]
                if cost < dist.get(parent, inf):
                    dist[parent] = cost
                    heappush(queue, (cost, parent))
        pending = {
            node: Flow(q.known / count, q.unknown, True)
            for node, q in available.items()
        }
        for node in sorted(group, key=lambda n: (-dist[n], n)):
            targets = []
            for target in sorted(graph[node]):
                edge = node, target
                if edge in exits:
                    tail = exits[edge]
                elif (
                    target in members
                    and edge not in outlets
                    and dist[target] < dist[node]
                ):
                    tail = dist[target]
                else:
                    continue
                if isclose(lengths[node] + tail, dist[node], rel_tol=0, abs_tol=1e-8):
                    targets.append(target)
            q = pending[node]
            totals[node] += q
            share = Flow(q.known / len(targets), q.unknown, True)
            for target in targets:
                edge = node, target
                used.add(edge)
                result.passages[edge] = result.passages.get(edge, Flow()) + share
                if edge in outlets:
                    result.account(boundaries.get(edge, "uitlaat"), node, share)
                elif target in members:
                    pending[target] += share
                else:
                    incoming[target] += share
                    key = group[0], target
                    result.loop_outflows[key] = (
                        result.loop_outflows.get(key, Flow()) + share
                    )
    result.flows.update(totals)
    result.resolved_multi_loops.add(group[0])
    result.unused_loop_passages.update(
        (node, dest)
        for node in group
        for dest in graph[node]
        if (node, dest) not in used
    )
    result.notices.append(
        RoutingNotice(
            group[0],
            tuple(sorted(node for _, node in routes)),
            "Kortste routes bij meerdere lusuitgangen.",
            sum(available.values(), Flow()).value,
            f"Elke doorgaande route of opgegeven uitlaat krijgt 1/{count} van de lusbijdrage.",
        )
    )
    for end, entries in sorted(dead_ends.items()):
        result.notices.append(
            RoutingNotice(
                end,
                tuple(sorted(entries)),
                "Lustak eindigt zonder bekende bestemming.",
                None,
                f"Lus {group[0]} voert via de doorgaande routes af; controleer het einde bij segment {end}.",
            )
        )
    return True


def _route(
    graph: dict[int, set[int]],
    local: dict[int, Flow],
    blocked: set[Passage],
    rules: dict[Passage, Rule],
    uncertain: set[int],
    outlets: set[Passage],
    terminal_outlets: set[int] | None,
    managed: set[int],
    explicit_groups: set[int],
    boundaries: dict[Passage, str],
    virtual_passages: set[Passage],
    group_intakes: dict[int, int],
    loop_lengths: dict[int, float] | None,
    minimum_flows: dict[Passage, tuple[str, float]],
) -> DischargeResult:
    outlets = outlets | boundaries.keys()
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
    protected = (
        regulated
        | managed
        | set(group_intakes)
        | {node for pair in virtual_passages for node in pair}
    )
    # Verwerk de aanvulling pas na de verdeling op de voedende tak, maar vóór
    # de ontvangende tak. Zo telt ook de aanvulling van een eerder punt mee.
    additions = defaultdict(list)
    for edge, (code, minimum) in minimum_flows.items():
        source, target = edge
        if target not in internal_graph.get(source, ()):
            raise ValueError(
                f"{code}: m³/s altijd vereist een open passage {source} → {target}."
            )
        additions[target].append((edge, code, minimum))
    for group in _groups(internal_graph):
        for target in group:
            for edge, code, minimum in additions.get(target, ()):
                if edge[0] in group:
                    raise ValueError(
                        f"{code}: m³/s altijd ligt in een lus bij {edge[0]} → {target}. De aanvoer is niet eenduidig."
                    )
                passage = result.passages.get(edge)
                if passage is None or passage.unknown:
                    raise ValueError(
                        f"{code}: de aanvoer bij {edge[0]} → {target} is onbekend. m³/s altijd kan niet worden berekend."
                    )
                extra = max(0.0, minimum - passage.known)
                result.topups[edge] = extra
                incoming[target] += Flow(extra)
        if len(group) > 1 or group[0] in internal_graph[group[0]]:
            members = set(group)
            if any(
                start in members and end in members and end in internal_graph[start]
                for start, end in virtual_passages
            ):
                raise ValueError(
                    f"De scenarioafspraken vormen een lus bij segmenten of groepen {', '.join(map(str, group))}."
                )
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
            if (
                len(exits) > 1
                and loop_lengths is not None
                and _route_multiple_exits(
                    group,
                    open_graph,
                    local,
                    incoming,
                    outlets,
                    boundaries,
                    terminal_outlets,
                    protected,
                    loop_lengths,
                    result,
                )
            ):
                continue
            regulated_loop = not members.isdisjoint(regulated)
            can_drain = len(exits) == 1
            if can_drain and regulated_loop and members & managed:
                can_drain = _route_bounded_loop(
                    group,
                    internal_graph,
                    open_graph,
                    rules,
                    uncertain,
                    incoming,
                    local,
                    exits[0][0],
                    net,
                    result,
                )
            if can_drain:
                target, outlet = exits[0]
                if outlet:
                    result.account("uitlaat", group[0], net)
                else:
                    incoming[target] += net
                    result.loop_outflows[group[0], target] = net
            elif not exits:
                result.account("onverdeeld", group[0], net)
            elif members.isdisjoint(regulated) and len(
                {target for target, _ in exits}
            ) == len(exits):
                # Een benedenstroomse waterloop kan vanaf meerdere lussegmenten bereikbaar zijn.
                share = Flow(
                    net.known / len(exits),
                    net.unknown,
                    assumed=net.known > 0 or net.unknown,
                )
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
                        "Interne regel of beschikbare afvoer maakt de doorvoer naar de enige uitgang onzeker."
                        if len(exits) == 1
                        else "Lus met meerdere open uitgangen.",
                        net.value,
                        "De regels of uitlaatfunctie geven geen eenduidige verdeling voor de hele lus.",
                    )
                )
            continue

        segment = group[0]
        flow = local.get(segment, Flow()) + incoming[segment]
        result.flows[segment] = flow
        physical_targets = open_graph[segment]
        group_target = group_intakes.get(segment)
        if group_target is not None and group_target in physical_targets:
            # Neem de groepsaanvoer uit het totaal vóór verdeling over de fysieke takken.
            rule = rules[segment, group_target]
            intake = _managed_allocation(
                flow.known, (group_target,), {group_target: rule}
            )
            amount = intake.assigned[group_target]
            potential = (
                _managed_allocation(inf, (group_target,), {group_target: rule})
                if flow.unknown
                else intake
            )
            group_flow = Flow(
                amount,
                flow.unknown and potential.assigned[group_target] > amount,
                flow.assumed,
            )
            incoming[group_target] += group_flow
            result.passages[segment, group_target] = group_flow
            flow = Flow(
                max(0.0, flow.known - amount),
                flow.unknown and potential.residual_can_grow,
                flow.assumed,
            )
            physical_targets = physical_targets - {group_target}
        targets = tuple(sorted(physical_targets))
        if not targets:
            if segment in terminal_outlets and group_target is None:
                category = "uitlaat"
            elif graph[segment] or segment in managed:
                category = "onverdeeld"
            else:
                category = "bestemming_onbekend"
            if segment not in explicit_groups or flow.known > 1e-12 or flow.unknown:
                result.account(category, segment, flow)
            continue

        branch_incoming: dict[int, Flow] = defaultdict(Flow)
        branch_rules = {
            target: rules[segment, target]
            for target in targets
            if (segment, target) in rules
        }
        if segment not in managed and len(targets) == 1 and len(graph[segment]) > 1:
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
            managed=segment in managed,
            explicit_group=segment in explicit_groups,
        )
        for target, branch_flow in branch_incoming.items():
            edge = segment, target
            result.passages[edge] = branch_flow
            if (segment, target) in outlets:
                result.account(
                    boundaries.get((segment, target), "uitlaat"), segment, branch_flow
                )
            else:
                incoming[target] += branch_flow
    return result
