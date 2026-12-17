"""Start een stationaire afvoerkaart vanuit Runmaker of de Pixi-terminal."""

import argparse
import json
import os
import sys
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import dataclass, replace
from math import fsum
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic

import geopandas as gpd
import pandas as pd
import pyogrio
from shapely import from_wkt
from shapely.geometry import Point
from waterlagen import __version__
from waterlagen._production import validate_run_options
from waterlagen._run_logging import log_context, production_logging, run_log
from waterlagen.logger import get_logger
from waterlagen_run_script import build_batch_script, format_command

from afwateringseenheden.classificatiebron import (
    BASIS_BESTAND,
    CLASS_LAYER,
)
from afwateringseenheden.discharge_rules import (
    POINTS_LAYER,
    RULES_TABLE,
    SEASONS,
    PreparedRules,
    SourceRules,
    prepare_rules,
    read_rule_source,
)
from afwateringseenheden.discharge_supply import (
    LocalSupply,
    local_supply,
    validate_discharge_raster,
)
from afwateringseenheden.distribution_archive import (
    basis_manifest,
    manifest_hash,
    snapshot_package,
    raster_file_pairs,
    snapshot_raster,
    verify_raster_georeference,
)
from afwateringseenheden.distribution_archive import (
    checksum as _checksum,
)
from afwateringseenheden.loop_routing import (
    CONTROL_LAYER as LOOP_CONTROL_LAYER,
)
from afwateringseenheden.loop_routing import (
    prefer_main_routes,
    read_culvert_codes,
)
from afwateringseenheden.management_input import (
    ManagementInput,
    default_scenario_load,
    managed_input,
)
from afwateringseenheden.model import MODEL_FILENAME, run_network_path
from afwateringseenheden.omwegen import assess_omwegen, read_omwegen
from afwateringseenheden.scenario_routing import (
    DEFAULT_SCENARIOS,
    ScenarioRouting,
    prepare_scenario,
    write_scenario_decisions,
)
from afwateringseenheden.source_version import (
    SourceVersion,
    capture_source_version,
)
from afwateringseenheden.specific_discharge import (
    DischargeResult,
    Flow,
    Passage,
    downstream,
    route_discharge,
)
from afwateringseenheden.upstream import read_analysis_classifications
from afwateringseenheden.upstream_classes import (
    basisclassificaties,
)
from afwateringseenheden.upstream_network import CompletedRun
from afwateringseenheden.upstream_scenario import (
    CONTROL_FILE,
    LOG_FILE,
    SCRIPT_FILE,
    reserve_scenario,
    write_control,
)
from afwateringseenheden.water_distribution import (
    ManagedRouting,
    Scenario,
    WaterDistribution,
)

from .qgis_project import create_discharge_project

logger = get_logger("afwateringseenheden.afvoerkaart")
AREA_FILE = "afvoerkaart.gpkg"
STATIONARY_DISCHARGE_DIR = "stationaire_afvoer"
SCENARIO_FILE = "scenario.json"
RULE_SOURCE_FILE = "verdeelpunten.gpkg"
DISTRIBUTION_FILE = "waterverdeling.gpkg"
DISTRIBUTION_VERSION = 1
SOFTWARE_FILE = "rekenbron.zip"
_RUN_LOG_LOCK = Lock()


@dataclass(frozen=True)
class DischargeOptions:
    basisrun: Path
    constant: float | None = None
    raster: Path | None = None
    season: str | None = None
    rule_source: Path | None = None
    classifications: Path | None = None
    root: Path | None = None
    name: str | None = None
    qgis_project: bool = False
    apply_bypasses: bool = True
    expected_run: str | None = None
    raster_percentage: float = 100.0
    distribution: Path | None = None
    selected: str | None = None
    expected_manifest: dict[str, str] | None = None
    expected_software: dict[str, str] | None = None
    distribution_origin: Path | None = None
    prefer_loop_main_route: bool = True
    prefer_shortest_loop_route: bool = True
    loop_culvert_codes: dict[str, str] | None = None
    managed_raster_percentage: float | None = None
    output: Path | None = None
    prepared_model_sha256: str | None = None
    supply_cache: Path | None = None


@dataclass(frozen=True)
class CapturedDistribution:
    temporary: TemporaryDirectory
    package: Path
    input: WaterDistribution | ManagementInput
    scenario: Scenario
    manifest: dict[str, str]
    software: SourceVersion
    raster_origin: Path | None


@dataclass
class DischargeAnalysis:
    options: DischargeOptions
    run: CompletedRun
    local: LocalSupply
    result: DischargeResult
    rules: PreparedRules
    rule_source: SourceRules | None
    classifications: gpd.GeoDataFrame
    source_path: Path | None
    blocked: set[Passage]
    original_blocked: set[Passage]
    bypasses: gpd.GeoDataFrame
    warnings: list[str]
    elapsed: float
    capture: CapturedDistribution | None
    managed: ManagedRouting | None
    graph: dict[int, set[int]]
    loop_route_checks: list[dict]
    loop_culvert_codes: dict[str, str]
    scenario_routing: ScenarioRouting | None


def _verify_manifest(
    expected: dict[str, str], actual: dict[str, str], label: str
) -> None:
    for name in sorted(expected.keys() | actual.keys()):
        if expected.get(name) != actual.get(name):
            raise ValueError(f"Gewijzigd of ontbrekend {label}: {name}.")


def _capture_distribution(
    options: DischargeOptions,
    basis: Path,
) -> tuple[CapturedDistribution, DischargeOptions]:
    if options.distribution is None or options.selected is None:
        raise ValueError("Gebruik --waterverdeling samen met --kies-scenario.")
    replay = options.expected_manifest is not None
    if (
        options.season is not None
        or options.rule_source is not None
        or options.classifications is not None
    ):
        raise ValueError(
            "Gebruik het beheerscenario voor de regels. Laat losse regelopties weg."
        )
    manifest = _discharge_manifest(options, basis)
    if options.expected_manifest is not None:
        _verify_manifest(
            options.expected_manifest, manifest, "basisbestand van de bewaarde basisrun"
        )
    software = capture_source_version(Path(__file__).resolve())
    if options.expected_software is not None:
        _verify_manifest(
            options.expected_software,
            software.metadata["bestanden"],
            "bestand van de bewaarde rekenversie",
        )
    temporary = TemporaryDirectory(prefix="waterlagen-waterverdeling-")
    try:
        folder = Path(temporary.name)
        package = options.distribution
        if options.prepared_model_sha256 is None:
            package = folder / DISTRIBUTION_FILE
            snapshot_package(options.distribution, package)
        data = managed_input(package, selection=options.selected)
        origin = options.distribution_origin or options.distribution
        if options.selected in DEFAULT_SCENARIOS:
            scenario = _unmanaged_scenario(options)
        elif isinstance(data, ManagementInput):
            if not replay and options.raster_percentage != 100:
                raise ValueError(
                    "Gebruik afvoerfactor_pct in scenario om de belasting te schalen."
                )
            scenario = data.select(
                options.selected,
                origin,
                constant=options.constant,
                raster=options.raster,
                replay=replay,
            )
            if options.managed_raster_percentage is not None:
                if options.raster is None:
                    raise ValueError("Gebruik een rasterpercentage met --afvoerraster.")
                scenario = replace(
                    scenario, raster_percentage=options.managed_raster_percentage
                )
        else:
            if not replay and (
                options.constant is not None
                or options.raster is not None
                or options.raster_percentage != 100
                or options.managed_raster_percentage is not None
            ):
                raise ValueError(
                    "Het historische beheerscenario bevat zijn eigen belasting. Laat de losse belasting weg."
                )
            scenario = data.select(options.selected, origin)
        raster = options.raster if replay else scenario.raster
        if replay and (scenario.raster is None) != (raster is None):
            raise ValueError(
                "De bewaarde rasterbelasting en het scenario komen niet overeen."
            )
        raster_origin = raster
        if raster is not None:
            validate_discharge_raster(raster)
            if options.prepared_model_sha256 is None:
                raster = snapshot_raster(raster, folder / "afvoerraster.tif")
        return (
            CapturedDistribution(
                temporary, package, data, scenario, manifest, software, raster_origin
            ),
            replace(
                options,
                constant=scenario.constant,
                raster=raster,
                raster_percentage=scenario.raster_percentage,
                apply_bypasses=False,
            ),
        )
    except BaseException:
        temporary.cleanup()
        raise


def _discharge_manifest(options: DischargeOptions, basis: Path) -> dict[str, str]:
    if options.prepared_model_sha256 is not None:
        # De Runmaker leest en hasht het tijdelijke model vóór deze rekenstap.
        return {basis.name: options.prepared_model_sha256}
    # Older scenario archives recorded the checksums of the full run folder.
    if options.expected_manifest and "run.json" in options.expected_manifest:
        basis = options.basisrun
    return basis_manifest(basis, include_classifications=False)


def _unmanaged_scenario(options: DischargeOptions) -> Scenario:
    code = options.selected or "alles_open"
    constant, factor = default_scenario_load(code)
    if options.raster is None:
        return Scenario(
            code,
            code,
            code,
            options.constant if options.constant is not None else constant,
            None,
            100.0,
        )
    if options.managed_raster_percentage is not None:
        factor = options.managed_raster_percentage
    elif options.raster_percentage != 100:
        factor = options.raster_percentage
    return Scenario(code, code, code, None, options.raster, factor)


def analyse_discharge(options: DischargeOptions) -> DischargeAnalysis:
    """Bereken de stationaire afvoer per segment.

    Parameters
    ----------
    options : DischargeOptions
        Model, belasting, eventuele scenarioregels en instellingen voor lusroutering.

    Returns
    -------
    DischargeAnalysis
        Debieten, controles en meldingen voor het gekozen scenario.
    """
    started = monotonic()
    if options.constant is not None and options.raster is not None:
        raise ValueError("Kies precies één constante afvoer of afvoerraster.")
    basis = options.basisrun
    if basis.is_dir():
        network = run_network_path(basis)
        if network.name == MODEL_FILENAME:
            basis = network
    capture = None
    if options.distribution is not None:
        capture, options = _capture_distribution(options, basis)
    run = CompletedRun(basis, vector_only=True)
    if options.expected_run is not None and run.identity != options.expected_run:
        raise ValueError(
            "De gekozen basisrun komt niet overeen met het bewaarde scenario."
        )
    if options.season is not None and options.season not in SEASONS:
        raise ValueError("Ongeldig seizoen. Kies zomer, droge-zomer of winter.")
    source_path = options.classifications
    explicit_scenario = options.distribution is not None or options.selected is not None
    legacy_input = (
        source_path is not None
        or options.season is not None
        or options.rule_source is not None
    )
    if (explicit_scenario or run.model is not None) and legacy_input:
        raise ValueError(
            "Gebruik de gekozen scenarioregels zonder losse seizoens- of inlaatopties."
        )
    vispassages = run.model.vispassages if run.model is not None else None
    scenario = None
    if capture is not None:
        scenario = capture.scenario
    elif explicit_scenario or run.model is not None:
        scenario = _unmanaged_scenario(options)
        options = replace(
            options,
            constant=scenario.constant,
            raster_percentage=scenario.raster_percentage,
        )

    # Gebruik de echte kunstwerkkoppeling voor seizoensregels. De volledige
    # effectieve set bepaalt waar water door het netwerk kan blijven stromen.
    if options.prepared_model_sha256:
        print("Lokale afvoer bepalen", flush=True)
    local = local_supply(
        run,
        options.constant,
        options.raster,
        raster_percentage=options.raster_percentage,
        cache=options.supply_cache,
    )
    if options.prepared_model_sha256:
        print("Afvoer met de verdeelregels door het netwerk rekenen", flush=True)
    original_blocked: set[Passage] = set()
    bypasses = gpd.GeoDataFrame(geometry=[], crs=run.network.crs)
    classes = gpd.GeoDataFrame({"punt_id": []}, geometry=[], crs=run.network.crs)
    rule_source = None
    managed = None
    scenario_routing = None
    water_from_unknown_sources: set[int] = set()
    if scenario is None:
        if source_path is not None:
            legacy_classes, original_blocked = read_analysis_classifications(
                run, source_path, saved_scenario_input=True
            )
        else:
            legacy_classes, original_blocked = basisclassificaties(run)
            source_path = (
                run.path / BASIS_BESTAND if legacy_classes is not None else None
            )
        if legacy_classes is not None:
            classes = legacy_classes
        effective_classes = classes
        blocked = set(original_blocked)
        graph = downstream(run.network)
        if options.apply_bypasses and source_path is not None:
            saved = read_omwegen(source_path)
            effective_classes, blocked, bypasses = assess_omwegen(
                run, classes, blocked, saved
            )
        closed_bypasses = {
            tuple(edge)
            for row in bypasses.itertuples()
            if row.status == "dicht"
            for edge in json.loads(row.ingangen)
        }
        if options.rule_source is not None:
            rule_source = read_rule_source(options.rule_source)
        rules = prepare_rules(
            run,
            classes,
            rule_source,
            options.season,
            graph,
            blocked,
            local_flows=local.flows,
            closed_bypasses=closed_bypasses,
        )
        blocked = (blocked - rules.open_intakes) | rules.closed_distributors
    else:
        effective_classes = classes
        scenario_routing = prepare_scenario(
            run.network,
            vispassages,
            scenario,
            capture.input if capture is not None else None,
            run.tolerance,
            local_flows=local.flows,
        )
        graph = scenario_routing.graph
        blocked = scenario_routing.blocked
        rules = PreparedRules(
            rules=scenario_routing.rules, uncertain=scenario_routing.uncertain
        )
        managed = scenario_routing.managed
        water_from_unknown_sources = scenario_routing.uncertain_supply
        if managed is not None:
            rules.intake_remainders.update(managed.intake_remainders)
            rules.intake_without_split.update(managed.intake_without_split)
            rules.external_supply.update(managed.external_supply)
    loop_route_checks: list[dict] = []
    if options.prefer_loop_main_route:
        loop_closures, loop_route_checks = prefer_main_routes(
            run.network,
            graph,
            blocked,
            rules.rules,
            rules.uncertain,
            rules.outlets,
            set(managed.boundaries) if managed is not None else set(),
            managed.virtual_passages if managed is not None else set(),
            tolerance=run.tolerance,
            managed_controls=managed.controlled if managed is not None else None,
            prefer_shortest=options.prefer_shortest_loop_route,
        )
        blocked = blocked | loop_closures
    loop_codes = options.loop_culvert_codes
    if loop_codes is None:
        loop_codes = read_culvert_codes(
            run,
            {
                row["kunstwerk_id"]
                for row in loop_route_checks
                if row["bewijs"] == "bevestigd" and row["kunstwerk_id"]
            },
        )
    for row in loop_route_checks:
        row["kunstwerkcode"] = loop_codes.get(row["kunstwerk_id"])
    supply = _with_external_supply(
        local.flows,
        rules.external_supply,
        managed.external_at_start if managed is not None else None,
    )
    if water_from_unknown_sources:
        supply = supply | {
            segment: supply.get(segment, Flow()) + Flow(unknown=True)
            for segment in water_from_unknown_sources
        }
    minimum_flows = {}
    if managed is not None:
        assert capture is not None
        for link in managed.links:
            if link.get("bronrol") == "aanvullen" and link.get("aansluiting") == "bron":
                edge = link["segment_id"], link["naar_segment"]
                minimum_flows[edge] = (
                    f"Scenario {capture.scenario.code}, kunstwerk {link['code']}",
                    link["q_aangeboden_m3s"],
                )
    result = route_discharge(
        graph,
        supply,
        blocked,
        rules.rules,
        rules.uncertain,
        rules.outlets,
        rules.terminal_outlets,
        rules.intake_remainders,
        managed=managed.controlled if managed is not None else None,
        explicit_groups=set(managed.groups.values()) if managed is not None else None,
        boundaries=managed.boundaries if managed is not None else None,
        virtual_passages=managed.virtual_passages if managed is not None else None,
        group_intakes=managed.group_intakes if managed is not None else None,
        minimum_flows=minimum_flows,
        loop_lengths=run.network.segments.geometry.length.to_dict()
        if options.prefer_loop_main_route and options.prefer_shortest_loop_route
        else None,
    )
    if managed is not None:
        managed.external_supply.update(result.topups)
        rules.external_supply.update(result.topups)
    blocked = blocked | result.unused_loop_passages
    for check in loop_route_checks:
        if (
            check["lusgroep"] in result.resolved_multi_loops
            and check["koppelstatus"] == "te beoordelen"
        ):
            check.update(
                koppelstatus="aangenomen",
                reden="De lusbijdrage volgt de kortste routes naar de afzonderlijke doorgaande takken of uitlaten.",
            )
    warnings = list(rules.warnings)
    if scenario_routing is not None and managed is None:
        warnings.extend(
            f"{row['code']}: {row['reden']}"
            for row in scenario_routing.decisions
            if row["koppelstatus"] == "te beoordelen"
        )
    if managed is not None:
        assert capture is not None
        groups_by_segment = {}
        for group, segment in managed.groups.items():
            row = managed.group_points.loc[group]
            groups_by_segment[segment] = next(
                (
                    str(value)
                    for value in (row.naam, row.code)
                    if pd.notna(value) and value
                ),
                group,
            )
        for link in managed.links:
            _record_point_discharge(link, result, blocked)
            if "reden" in link:
                warnings.append(
                    f"Verdeelpunt {link.get('code') or link['verdeelpuntid']}: {link['reden']}"
                )
        for row in result.balance_rows:
            segment = row["segment_id"]
            residue = Flow(row["q_bekend_m3s"], row["q_onzeker"])
            if residue.known <= 1e-12 and not residue.unknown:
                continue
            if (
                row["bestemming"] == "restant_inlaat"
                and segment in rules.intake_without_split
            ):
                warnings.append(
                    f"Segment {segment}: {_flow_for_warning(residue)} blijft bij de inlaat "
                    "omdat bovenstrooms geen splitsing is gevonden."
                )
            if row["bestemming"] != "onverdeeld":
                continue
            if segment in groups_by_segment:
                supplied = result.flows[segment]
                delivered = sum(
                    (
                        result.passages.get((segment, target), Flow())
                        for target in graph[segment]
                    ),
                    Flow(),
                )
                warnings.append(
                    f"Groep {groups_by_segment[segment]}, scenario {capture.scenario.code}: "
                    f"aanvoer {_flow_for_warning(supplied)}, verdeeld {_flow_for_warning(delivered)}, "
                    f"onverdeeld {_flow_for_warning(residue)}. Afvoer blijft onverdeeld."
                )
            elif segment in managed.group_intakes:
                intake = managed.group_intakes[segment]
                reason = "Er is geen open fysieke vervolgtak."
                if any(
                    target != intake and (segment, target) not in blocked
                    for target in graph[segment]
                ):
                    reason = "De regels op de open vervolgtakken laten dit restant niet door."
                warnings.append(
                    f"Segment {segment}: {_flow_for_warning(residue)} blijft onverdeeld na de groepsinname. {reason}"
                )
            elif segment in managed.controlled:
                warnings.append(
                    f"segment {segment}: afvoer blijft onverdeeld na toepassing van de scenarioafspraken."
                )
    if capture is not None and options.prepared_model_sha256 is None:
        _verify_manifest(
            capture.manifest,
            basis_manifest(run.path, include_classifications=False),
            "basisbestand tijdens de berekening",
        )

    warnings.extend(notice.message() for notice in result.notices)
    if not bypasses.empty:
        warnings.extend(
            f"Omweg {row.inlaat}: {row.reden}"
            for row in bypasses.itertuples()
            if row.status == "te beoordelen"
        )
    missing_ha = fsum(local.missing_area.values()) / 10_000
    if missing_ha:
        warnings.append(
            f"Op {missing_ha:.6g} ha ontbreekt een specifieke afvoerwaarde. Afhankelijke debieten kunnen onbekend blijven."
        )
    return DischargeAnalysis(
        options,
        run,
        local,
        result,
        rules,
        rule_source,
        effective_classes,
        source_path,
        blocked,
        original_blocked,
        bypasses,
        warnings,
        monotonic() - started,
        capture,
        managed,
        graph,
        loop_route_checks,
        loop_codes,
        scenario_routing,
    )


def _record_point_discharge(
    link: dict,
    result: DischargeResult,
    blocked: set[Passage],
) -> None:
    """Leg het totaal en de externe bijdrage per kunstwerk vast."""
    connection = link.get("aansluiting")
    external = link.get("q_aanvoer_extern_m3s")
    if connection == "lozing" and external is not None:
        total = Flow(external)
    elif connection == "begin" and external is not None:
        link["q_bovenstrooms_m3s"] = 0.0
        total = Flow(external)
    elif connection in {"passage", "bron"} and link.get("naar_segment") is not None:
        edge = link["segment_id"], link["naar_segment"]
        passage = (
            Flow() if edge in blocked else result.passages.get(edge, Flow(unknown=True))
        )
        link["q_bovenstrooms_m3s"] = passage.value
        if connection == "bron":
            if link.get("bronrol") == "aanvullen":
                external = result.topups[edge]
                link["q_aanvoer_extern_m3s"] = external
                requested = link["q_aangeboden_m3s"]
                if passage.known > requested + 1e-12:
                    link["reden"] = (
                        f"Van bovenstrooms komt al {passage.known:g} m³/s, meer dan de opgegeven "
                        f"{requested:g} m³/s. Er is niets opgeplust."
                    )
            if external is None:
                return
            total = passage + Flow(external)
        else:
            total = passage
            link["q_kunstwerk_m3s"] = passage.value
            if passage.value is not None and link.get("vraag_m3s") is not None:
                link["q_tekort_inlaat_m3s"] = max(
                    0.0, link["vraag_m3s"] - passage.value
                )
    else:
        return
    link["q_totaal_m3s"] = total.map_value
    link["q_totaal_onzeker"] = total.unknown


def _flow_for_warning(flow: Flow) -> str:
    known = f"{flow.known:.6g} m³/s"
    return f"onbekend (ten minste {known})" if flow.unknown else known


def _with_external_supply(
    local: dict[int, Flow],
    supply: dict[Passage, float],
    at_start: dict[int, float] | None = None,
) -> dict[int, Flow]:
    """Voeg water van buiten het netwerk toe benedenstrooms van het kunstwerk."""
    flows = dict(local)
    for (_, target), value in supply.items():
        flows[target] = flows.get(target, Flow()) + Flow(value)
    for target, value in (at_start or {}).items():
        flows[target] = flows.get(target, Flow()) + Flow(value)
    return flows


def _bounds_frame(
    records: list[dict], columns: list[str], crs: object
) -> gpd.GeoDataFrame:
    fields = columns + ["geometry"]
    if not records:
        return gpd.GeoDataFrame({field: [] for field in columns}, geometry=[], crs=crs)
    frame = pd.DataFrame(records)
    return gpd.GeoDataFrame(frame.reindex(columns=fields), geometry="geometry", crs=crs)


def _upstream_area(
    segment: int,
    parents: dict[int, set[int]],
    area: dict[int, float],
) -> float:
    visited = {segment}
    pending = [segment]
    while pending:
        for parent in parents.get(pending.pop(), ()):
            if parent not in visited:
                visited.add(parent)
                pending.append(parent)
    return fsum(area.get(identifier, 0.0) for identifier in visited)


def _node_geometry(analysis: DischargeAnalysis, segment: int) -> Point:
    if segment in analysis.run.network.segments.index:
        return Point(analysis.run.network.segments.at[segment, "geometry"].coords[-1])
    assert analysis.managed is not None
    group = next(
        identifier
        for identifier, node in analysis.managed.groups.items()
        if node == segment
    )
    return analysis.managed.group_points.at[group, "geometry"]


def _write_layers(
    target: Path, control: Path, analysis: DischargeAnalysis, metadata: dict
) -> None:
    network = analysis.run.network
    result = analysis.result
    local = analysis.local
    lines = (
        network.segments[["segment_id", "bron_id", "geometry"]]
        .reset_index(drop=True)
        .copy()
    )
    flows = [result.flows[segment] for segment in lines.segment_id]
    local_flows = [local.flows.get(segment, Flow()) for segment in lines.segment_id]
    lines["q_lokaal_m3s"] = pd.Series(
        [flow.value for flow in local_flows], dtype="float64"
    )
    lines["q_lokaal_bekend_m3s"] = [flow.known for flow in local_flows]
    lines["q_m3s"] = pd.Series([flow.map_value for flow in flows], dtype="float64")
    lines["status"] = [
        ("ondergrens" if flow.known > 0 else "onzeker")
        if flow.unknown
        else ("aangenomen" if flow.assumed else "berekend")
        for flow in flows
    ]
    lines["oppervlak_ha"] = lines.segment_id.map(local.area).fillna(0) / 10_000
    area_ha = dict(zip(lines.segment_id, lines.oppervlak_ha, strict=True))
    if analysis.managed is None:
        lines["oppervlak_bovenstrooms_ha"] = [
            fsum(
                area_ha[parent]
                for parent in network.select([segment], analysis.blocked)
            )
            for segment in lines.segment_id
        ]
    else:
        parents: dict[int, set[int]] = defaultdict(set)
        for source, targets in analysis.graph.items():
            for destination in targets:
                edge = source, destination
                if (
                    edge not in analysis.blocked
                    and edge not in analysis.managed.boundaries
                ):
                    parents[destination].add(source)
        lines["oppervlak_bovenstrooms_ha"] = [
            _upstream_area(segment, parents, area_ha) for segment in lines.segment_id
        ]
    lines["zonder_bronterm_ha"] = (
        lines.segment_id.map(local.missing_area).fillna(0) / 10_000
    )
    pyogrio.write_dataframe(lines, target, layer="debieten", driver="GPKG")
    write_control(control, metadata, omwegen=analysis.bypasses)
    write_scenario_decisions(control, analysis.scenario_routing)

    loops = [
        {
            "lusgroep": group[0],
            "segment_id": segment,
            "bron_id": network.segments.at[segment, "bron_id"],
            "aantal_segmenten": len(group),
            "geometry": network.segments.at[segment, "geometry"],
        }
        for group in result.loops
        for segment in group
    ]
    unallocated = []
    outgoing = analysis.graph
    loop_ids = {i for group in result.loops for i in group}
    codes: dict[int, set[str]] = {}
    for point in analysis.classifications.itertuples():
        code = getattr(point, "kunstwerkcode", None)
        if pd.notna(code):
            for source, _ in json.loads(point.passages or "[]"):
                codes.setdefault(source, set()).add(str(code))
    intake_reviews = defaultdict(list)
    review_points = []
    review_branches = []
    review_notices = []
    if analysis.managed is not None:
        for link in analysis.managed.links:
            if "kandidaat_passages" not in link and "verdeelarmen" not in link:
                continue
            segment = link["segment_id"]
            code = link["code"] or link["verdeelpuntid"]
            reason = link.get("reden") or link["verdelingsaanname"]
            notice = f"Verdeelpunt {code}. {reason}"
            intake_reviews[segment].append(link)
            codes.setdefault(segment, set()).add(code)
            review_points.append(
                {
                    "punt_id": link["verdeelpuntid"],
                    "kunstwerkcode": code,
                    "classificatie": "Inlaat",
                    "van_segment": segment,
                    "naar_segment": link["naar_segment"],
                    "koppelstatus": link["koppelstatus"],
                    "reden": reason,
                    "melding": notice,
                    "splitsingssegmenten": link["splitsingssegmenten"],
                    "kandidaattakken": link["kandidaattakken"],
                    "vraag_m3s": link["vraag_m3s"],
                    "q_kunstwerk_m3s": link["q_kunstwerk_m3s"],
                    "q_lokaal_aanloop_m3s": link.get("q_lokaal_aanloop_m3s"),
                    "q_tekort_inlaat_m3s": link.get("q_tekort_inlaat_m3s"),
                    "verdelingsaanname": link.get("verdelingsaanname"),
                    "geometry": link["geometry"],
                }
            )
            review_notices.append(
                {
                    "segment_id": segment,
                    "koppelstatus": link["koppelstatus"],
                    "splitsingssegmenten": link["splitsingssegmenten"],
                    "kandidaattakken": link["kandidaattakken"],
                    "reden": reason,
                    "melding": notice,
                    "geometry": link["geometry"],
                }
            )
            for start, end in link.get("kandidaat_passages", ()):
                review_branches.append(
                    {
                        "punt_id": link["verdeelpuntid"],
                        "kunstwerkcode": code,
                        "van_segment": start,
                        "naar_segment": end,
                        "herkomst": "kandidaattak",
                        "label": f"{code} · {start} → {end}",
                        "koppelstatus": "te beoordelen",
                        "geometry": network.segments.at[end, "geometry"],
                    }
                )

            arms = link.get("verdeelarmen", ())
            applied = set(link.get("toegepaste_passages", ()))
            arm_flows = [
                result.passages.get(arm.edge) if arm.edge in applied else None
                for arm in arms
            ]
            delivered = [
                flow + arm.local if flow is not None else None
                for flow, arm in zip(arm_flows, arms, strict=True)
            ]
            # Alleen bij een sluitende traceerbare aanvoer kan per arm worden
            # vastgesteld hoeveel werkelijk door de fysieke inlaat is gegaan.
            traces_match = (
                link["q_kunstwerk_m3s"] is not None
                and all(part is not None and not part.unknown for part in delivered)
                and abs(
                    fsum(part.known for part in delivered if part is not None)
                    - link["q_kunstwerk_m3s"]
                )
                < 1e-10
            )
            for arm, flow, part in zip(arms, arm_flows, delivered, strict=True):
                start, end = arm.edge
                review_branches.append(
                    {
                        "punt_id": link["verdeelpuntid"],
                        "kunstwerkcode": code,
                        "van_segment": start,
                        "naar_segment": end,
                        "herkomst": "gelijke inlaatvraag"
                        if arm.edge in applied
                        else "niet toegepaste aanvoerarm",
                        "label": f"{code} · {arm.fraction:.0%} van inlaatvraag",
                        "koppelstatus": link["koppelstatus"],
                        "aandeel_pct": 100 * arm.fraction,
                        "q_doel_arm_m3s": link["vraag_m3s"] * arm.fraction,
                        "q_lokaal_aanloop_m3s": arm.local.value,
                        "q_deelvraag_m3s": arm.request.value,
                        "q_berekend_m3s": flow.value if flow is not None else None,
                        "q_bij_inlaat_m3s": part.value if part is not None else None,
                        "q_ingelaten_m3s": part.value
                        if traces_match and part is not None
                        else None,
                        "geometry": network.segments.at[end, "geometry"],
                    }
                )
    intake_segments = {source for source, _ in analysis.rules.intake_passages.values()}
    for row in result.balance_rows:
        if (
            row["bestemming"] not in {"onverdeeld", "restant_inlaat"}
            or row["q_bekend_m3s"] <= 0
        ):
            continue
        i = row["segment_id"]
        if i in loop_ids:
            reason = "Lus zonder open uitgang"
        elif row["bestemming"] == "restant_inlaat":
            reason = (
                "Inlaat dicht of begrensd; geen bruikbare splitsing bovenstrooms"
                if i in analysis.rules.intake_without_split
                else "Lokale afvoer tussen splitsing en inlaat"
            )
        elif i in intake_segments:
            reason = "Inlaat dicht of begrensd; geen bruikbare splitsing bovenstrooms"
        elif any((i, j) not in analysis.blocked for j in outgoing[i]):
            reason = "Restant na toepassing van de debietregels"
        else:
            reason = "Alle uitgaande passages gesloten"
        segment_reviews = intake_reviews.get(i, [])
        if segment_reviews and i not in analysis.rules.intake_without_split:
            reason = " ".join(
                dict.fromkeys(
                    review.get("reden")
                    or "De vaste inlaatvraag begrenst de aangevoerde hoeveelheid."
                    for review in segment_reviews
                )
            )
        unallocated.append(
            {
                "segment_id": i,
                "kunstwerkcode": ", ".join(sorted(codes.get(i, set()))) or None,
                "q_onverdeeld_m3s": row["q_bekend_m3s"],
                "koppelstatus": (
                    "te beoordelen"
                    if any(
                        review["koppelstatus"] == "te beoordelen"
                        for review in segment_reviews
                    )
                    else "gelijke verdeling aangenomen"
                    if segment_reviews
                    else None
                ),
                "splitsingssegmenten": ", ".join(
                    dict.fromkeys(
                        review["splitsingssegmenten"] for review in segment_reviews
                    )
                )
                or None,
                "kandidaattakken": ", ".join(
                    dict.fromkeys(
                        review["kandidaattakken"] for review in segment_reviews
                    )
                )
                or None,
                "reden": reason,
                "geometry": _node_geometry(analysis, i),
            }
        )
    for point in analysis.rules.points:
        intake = analysis.rules.intake_passages.get(point["punt_id"])
        if intake is None:
            continue
        passage_flow = result.passages.get(intake)
        if intake in analysis.rules.external_supply:
            # Een bron van buiten het netwerk toont de eigen aanvoer.
            point["q_kunstwerk_m3s"] = analysis.rules.external_supply[intake]
        elif intake in analysis.blocked:
            point["q_kunstwerk_m3s"] = 0.0
        else:
            point["q_kunstwerk_m3s"] = passage_flow.value if passage_flow else None
    point_columns = [
        "q_kunstwerk_m3s",
        "q_lokaal_aanloop_m3s",
        "q_tekort_inlaat_m3s",
        "verdelingsaanname",
        "vraag_m3s",
        "splitsingssegmenten",
        "kandidaattakken",
        "punt_id",
        "kunstwerkcode",
        "kunstwerktype",
        "waterbeheercode",
        "hydamo_id",
        "bron_id",
        "bronbestand",
        "bronlaag",
        "bronklasse",
        "bronfunctie",
        "bronopmerking",
        "classificatie",
        "seizoen",
        "bronwaarde",
        "bronwaarde_eenheid",
        "soort_waarde",
        "winterinname_m3s",
        "inname_herkomst",
        "van_segment",
        "naar_segment",
        "afstand_m",
        "puntlocatie",
        "koppelstatus",
        "reden",
        "melding",
        "bronlocatie_wkt",
    ]
    branch_columns = [
        "punt_id",
        "kunstwerkcode",
        "van_segment",
        "naar_segment",
        "soort_waarde",
        "bronwaarde",
        "eenheid",
        "aandeel_pct",
        "herkomst",
        "label",
        "q_berekend_m3s",
        "q_doel_arm_m3s",
        "q_lokaal_aanloop_m3s",
        "q_deelvraag_m3s",
        "q_bij_inlaat_m3s",
        "q_ingelaten_m3s",
        "koppelstatus",
    ]
    branches = review_branches.copy()
    for row in analysis.rules.branches:
        branch_flow = result.passages.get((row["van_segment"], row["naar_segment"]))
        if branch_flow is not None:
            branches.append(row | {"q_berekend_m3s": branch_flow.value})
    notices = [
        {
            "segment_id": notice.segment,
            "reden": notice.reason,
            "melding": notice.message(),
            "q_in_m3s": notice.input_m3s,
            "verdeling": notice.distribution,
            "geometry": _node_geometry(analysis, notice.segment),
        }
        for notice in result.notices
    ]
    notices.extend(review_notices)
    loop_group = {segment: group[0] for group in result.loops for segment in group}
    for segment in lines.loc[lines.status.eq("ondergrens"), "segment_id"]:
        incoming = sorted(network.parents.get(segment, ()))
        if len(incoming) < 2:
            continue
        uncertain_parents = []
        for parent in incoming:
            edge = (parent, segment)
            if edge in analysis.blocked or edge in analysis.rules.outlets:
                continue
            passage = result.passages.get(edge)
            if passage is None and parent in loop_group:
                passage = result.loop_outflows.get((loop_group[parent], segment))
            if passage is not None and passage.unknown:
                uncertain_parents.append(str(parent))
        if uncertain_parents:
            amount = result.flows[segment].known
            notices.append(
                {
                    "segment_id": segment,
                    "reden": "Gedeeltelijk bekende aanvoer bij samenkomst",
                    "melding": (
                        f"Segment {segment} voert minstens {amount:.6g} m³/s af. "
                        f"Onzekere aanvoer via {', '.join(uncertain_parents)}."
                    ),
                    "q_in_m3s": amount,
                    "verdeling": "Ondergrens inclusief lokale afvoer",
                    "geometry": Point(
                        network.segments.at[segment, "geometry"].coords[0]
                    ),
                }
            )
    inlet_checks = [
        point | {"geometry": from_wkt(point["bronlocatie_wkt"])}
        for point in analysis.rules.points
        if point["classificatie"] == "Inlaat"
        and point["koppelstatus"] in {"te beoordelen", "afgeleid"}
    ]
    for name, records, fields, geometry in (
        ("inlaten_ter_controle", inlet_checks + review_points, point_columns, "Point"),
        (
            "onverdeelde_afvoer",
            unallocated,
            [
                "segment_id",
                "kunstwerkcode",
                "q_onverdeeld_m3s",
                "koppelstatus",
                "splitsingssegmenten",
                "kandidaattakken",
                "reden",
            ],
            "Point",
        ),
        (
            "lussen",
            loops,
            ["lusgroep", "segment_id", "bron_id", "aantal_segmenten"],
            "LineString",
        ),
        (POINTS_LAYER, analysis.rules.points + review_points, point_columns, "Point"),
        ("verdeeltakken", branches, branch_columns, "LineString"),
        (
            "meldingen",
            notices,
            [
                "segment_id",
                "reden",
                "melding",
                "q_in_m3s",
                "verdeling",
                "koppelstatus",
                "splitsingssegmenten",
                "kandidaattakken",
            ],
            "Point",
        ),
    ):
        frame = _bounds_frame(records, fields, network.crs)
        for numeric in ("bron_id", "kunstwerkcode", "punt_id"):
            if numeric in frame:
                frame[numeric] = frame[numeric].astype("string")
        for numeric in (
            "van_segment",
            "naar_segment",
            "segment_id",
            "lusgroep",
            "aantal_segmenten",
        ):
            if numeric in frame:
                frame[numeric] = frame[numeric].astype("Int64")
        for numeric in (
            "afstand_m",
            "winterinname_m3s",
            "aandeel_pct",
            "q_in_m3s",
            "q_kunstwerk_m3s",
            "vraag_m3s",
            "q_berekend_m3s",
            "q_onverdeeld_m3s",
            "q_doel_arm_m3s",
            "q_lokaal_aanloop_m3s",
            "q_tekort_inlaat_m3s",
            "q_deelvraag_m3s",
            "q_bij_inlaat_m3s",
            "q_ingelaten_m3s",
        ):
            if numeric in frame:
                frame[numeric] = frame[numeric].astype("float64")
        pyogrio.write_dataframe(
            frame, control, layer=name, driver="GPKG", geometry_type=geometry
        )

    closed = pd.DataFrame(
        [
            {
                "van_segment": source,
                "naar_segment": destination,
                "in_basis": (source, destination) in analysis.original_blocked,
            }
            for source, destination in sorted(analysis.blocked)
        ],
        columns=["van_segment", "naar_segment", "in_basis"],
    )
    pyogrio.write_dataframe(
        closed, control, layer="geblokkeerde_passages", driver="GPKG"
    )
    boundaries = set(analysis.rules.outlets)
    if analysis.managed is not None:
        boundaries.update(analysis.managed.boundaries)
    active = pd.DataFrame(
        sorted(
            (source, destination)
            for source, destinations in analysis.graph.items()
            for destination in destinations
            if (source, destination) not in analysis.blocked
            and (source, destination) not in boundaries
        ),
        columns=["van_segment", "naar_segment"],
        dtype="int64",
    )
    pyogrio.write_dataframe(active, control, layer="actieve_passages", driver="GPKG")
    if not analysis.classifications.empty:
        pyogrio.write_dataframe(
            analysis.classifications, control, layer=CLASS_LAYER, driver="GPKG"
        )
    if analysis.managed is not None:
        _write_managed_controls(control, analysis)
    checks = [
        row
        | {
            "q_hoofdtak_m3s": result.flows[row["hoofdtak_segment_id"]].value,
            "q_retourtak_m3s": result.flows[row["retour_segment_id"]].value,
            "q_lokaal_retour_m3s": local.flows.get(
                row["retour_segment_id"], Flow()
            ).value,
        }
        for row in analysis.loop_route_checks
    ]
    loop_fields = [
        "lusgroep",
        "splitsing_segment_id",
        "hoofdtak_segment_id",
        "retour_segment_id",
        "duiker_segment_id",
        "hoofdtak_bron_id",
        "retour_bron_id",
        "hoofdtak_broncode",
        "retour_broncode",
        "hoofdtak_categorie",
        "retour_categorie",
        "kunstwerk_id",
        "kunstwerkcode",
        "hoofdtak_kunstwerk_ids",
        "retour_kunstwerk_ids",
        "bewijs",
        "bron",
        "hoofdrichting",
        "retourrichting",
        "koppelstatus",
        "reden",
        "q_hoofdtak_m3s",
        "q_retourtak_m3s",
        "q_lokaal_retour_m3s",
    ]
    if checks:
        check_frame = _bounds_frame(checks, loop_fields, network.crs)
        for field in loop_fields:
            if field == "lusgroep" or field.endswith("segment_id"):
                check_frame[field] = check_frame[field].astype("Int64")
            elif field.startswith("q_"):
                check_frame[field] = check_frame[field].astype("float64")
        pyogrio.write_dataframe(
            check_frame, control, layer=LOOP_CONTROL_LAYER, driver="GPKG"
        )
    _write_balance(control, analysis)


def _write_managed_controls(control: Path, analysis: DischargeAnalysis) -> None:
    managed = analysis.managed
    assert managed is not None
    crs = analysis.run.network.crs
    rows = []
    for relation in managed.relations:
        delivery = Flow()
        if relation.edge is not None:
            delivery = analysis.result.passages.get(relation.edge, Flow(unknown=True))
        rule = relation.rule
        request = rule.value if rule is not None and rule.kind == "debiet" else None
        reason = ""
        if rule is None:
            method, reason = "geen overdracht", "Geen regel voor dit scenario."
        elif relation.state == "dicht":
            method, reason = "gesloten", "De scenarioregel sluit de relatie."
        else:
            method = rule.kind
        rows.append(
            {
                "verdeelrelatieid": relation.identifier,
                "code": relation.code,
                "verdeelregelid": relation.rule_id,
                "toestand": relation.state,
                "soortverdeelregel": relation.input_kind,
                "rekenwijze": method,
                "reden": reason or None,
                "verdeelgroepid": relation.group or None,
                "vanverdeelpuntid": relation.source_point or None,
                "naarverdeelpuntid": relation.target_point or None,
                "van_segment": relation.edge[0] if relation.edge else None,
                "naar_segment": relation.edge[1] if relation.edge else None,
                "grensbestemming": relation.boundary or None,
                "vraag_m3s": request,
                "maximum_m3s": (rule.value if rule.kind == "maximum" else rule.maximum)
                if rule is not None
                else None,
                "percentage": rule.value
                if rule is not None and rule.kind == "percentage"
                else None,
                "prioriteit": rule.priority
                if rule is not None and rule.kind in {"debiet", "maximum"}
                else None,
                "q_m3s": delivery.value,
                "q_bekend_m3s": delivery.known,
                "q_onzeker": delivery.unknown,
                "tekort_m3s": max(0.0, request - delivery.known)
                if request is not None
                and relation.edge is not None
                and not delivery.unknown
                else None,
                "geometry": relation.geometry,
            }
        )
    relation_columns = [
        "verdeelrelatieid",
        "code",
        "verdeelregelid",
        "toestand",
        "soortverdeelregel",
        "rekenwijze",
        "reden",
        "verdeelgroepid",
        "vanverdeelpuntid",
        "naarverdeelpuntid",
        "van_segment",
        "naar_segment",
        "grensbestemming",
        "vraag_m3s",
        "maximum_m3s",
        "percentage",
        "prioriteit",
        "q_m3s",
        "q_bekend_m3s",
        "q_onzeker",
        "tekort_m3s",
    ]
    groups = []
    for identifier, node in managed.groups.items():
        incoming = analysis.result.flows[node]
        group_rows = [
            row
            for row in rows
            if row["verdeelgroepid"] == identifier
            and row["naarverdeelpuntid"] is not None
        ]
        sent = fsum(row["q_bekend_m3s"] for row in group_rows)
        left = fsum(
            row["q_bekend_m3s"]
            for row in analysis.result.balance_rows
            if row["segment_id"] == node and row["bestemming"] == "onverdeeld"
        )
        groups.append(
            {
                "verdeelgroepid": identifier,
                "code": managed.group_points.at[identifier, "code"],
                "q_in_m3s": incoming.value,
                "q_in_bekend_m3s": incoming.known,
                "q_uit_bekend_m3s": sent,
                "q_onverdeeld_m3s": left,
                "q_onzeker": incoming.unknown,
                "balansverschil_m3s": incoming.known - sent - left,
                "geometry": managed.group_points.at[identifier, "geometry"],
            }
        )
    group_columns = [
        "verdeelgroepid",
        "code",
        "q_in_m3s",
        "q_in_bekend_m3s",
        "q_uit_bekend_m3s",
        "q_onverdeeld_m3s",
        "q_onzeker",
        "balansverschil_m3s",
    ]
    link_columns = [
        "verdeelpuntid",
        "code",
        "bronrol",
        "aansluiting",
        "segment_id",
        "naar_segment",
        "bron_id",
        "uit_bron_id",
        "grensbestemming",
        "q_aangeboden_m3s",
        "q_bovenstrooms_m3s",
        "q_aanvoer_extern_m3s",
        "bronaanname",
        "koppelstatus",
        "splitsingssegmenten",
        "kandidaattakken",
        "vraag_m3s",
        "q_kunstwerk_m3s",
        "q_totaal_m3s",
        "q_totaal_onzeker",
        "q_lokaal_aanloop_m3s",
        "q_tekort_inlaat_m3s",
        "verdelingsaanname",
        "afstand_m",
        "reden",
    ]
    for name, records, fields, geometry in (
        ("verdeelrelaties", rows, relation_columns, "LineString"),
        ("verdeelgroepen", groups, group_columns, "Point"),
        ("koppelingen_waterverdeling", managed.links, link_columns, "Point"),
    ):
        frame = _bounds_frame(records, fields, crs)
        for field in set(frame).intersection(
            {"van_segment", "naar_segment", "segment_id", "prioriteit"}
        ):
            frame[field] = frame[field].astype("Int64")
        for field in set(frame).intersection(
            {
                "vraag_m3s",
                "maximum_m3s",
                "percentage",
                "tekort_m3s",
                "afstand_m",
                "balansverschil_m3s",
            }
        ):
            frame[field] = frame[field].astype("float64")
        for field in fields:
            if field.startswith("q_"):
                dtype = (
                    "boolean"
                    if field in {"q_onzeker", "q_totaal_onzeker"}
                    else "float64"
                )
                frame[field] = frame[field].astype(dtype)
        pyogrio.write_dataframe(
            frame, control, layer=name, driver="GPKG", geometry_type=geometry
        )


def _write_balance(control: Path, analysis: DischargeAnalysis) -> None:
    entries = pd.DataFrame(
        analysis.result.balance_rows,
        columns=[
            "bestemming",
            "segment_id",
            "q_bekend_m3s",
            "q_onzeker",
        ],
    )
    local = fsum(flow.known for flow in analysis.local.flows.values())
    external = fsum(analysis.rules.external_supply.values())
    if analysis.managed is not None:
        external = fsum((external, *analysis.managed.external_at_start.values()))
    unknown_area = fsum(analysis.local.missing_area.values())
    totals = {"q_lokaal_bekend_m3s": local, "q_aanvoer_extern_m3s": external}
    for category in (
        "uitlaat",
        "bestemming_onbekend",
        "onverdeeld",
        "restant_inlaat",
        "verdeling_onzeker",
        "lusverdeling_onzeker",
        *(("afgifte_rws", "afgifte_grens") if analysis.managed is not None else ()),
    ):
        selection = entries.loc[entries.bestemming.eq(category)]
        totals[f"q_{category}_m3s"] = fsum(selection.q_bekend_m3s)
        totals[f"{category}_onzeker"] = bool(selection.q_onzeker.any())
    totals["balansverschil_m3s"] = local + external - fsum(entries.q_bekend_m3s)
    totals["hectare_zonder_bronterm"] = unknown_area / 10_000
    pyogrio.write_dataframe(entries, control, layer="balansposten", driver="GPKG")
    pyogrio.write_dataframe(
        pd.DataFrame([totals]), control, layer="waterbalans", driver="GPKG"
    )


def read_discharge_scenario(directory: Path) -> DischargeOptions:
    """Open de bewaarde scenario-invoer voor een nieuwe uitvoering."""
    path = directory / SCENARIO_FILE
    if not path.is_file():
        raise ValueError("Kies een opgeslagen afvoerkaartscenario met scenario.json.")
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
        files = settings["bestanden"]
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError(f"Ongeldig uitvoeringsmanifest: {path}.") from error
    if not isinstance(files, dict) or settings.get("status", "compleet") != "compleet":
        raise ValueError(f"Dit afvoerkaartscenario is niet compleet: {path}.")
    if "status" in settings and not all(
        (directory / name).is_file()
        for name in (AREA_FILE, "controle.gpkg", SCRIPT_FILE, LOG_FILE)
    ):
        raise ValueError(
            f"Resultaat of log ontbreekt in het afvoerkaartscenario: {directory}."
        )
    inputs: dict[str, Path] = {}
    for kind, file in files.items():
        if (
            not isinstance(file, dict)
            or not isinstance(file.get("naam"), str)
            or not isinstance(file.get("sha256"), str)
        ):
            raise ValueError(f"Ongeldige bestandsverwijzing in {path}: {kind}.")
        name = file["naam"]
        if Path(name).name != name or name in {"", ".", ".."}:
            raise ValueError(f"Ongeldige scenariobestandsnaam: {name}")
        source = directory / name
        if not source.is_file() or _checksum(source) != file["sha256"]:
            raise ValueError(f"Scenario-invoer ontbreekt of is gewijzigd: {source}")
        inputs[kind] = source
    management = settings.get("beheerscenario")
    manifest = settings.get("basismanifest")
    software_manifest = None
    if management is not None:
        software = settings.get("rekenbron")
        if software is not None:
            if (
                not isinstance(software, dict)
                or not isinstance(software.get("bestanden"), dict)
                or manifest_hash(software["bestanden"])
                != software.get("broncode_sha256")
            ):
                raise ValueError(f"Ongeldig rekenbronmanifest: {path}.")
            software_manifest = software["bestanden"]
        if settings.get("rekenversie_waterverdeling") != DISTRIBUTION_VERSION:
            raise ValueError(
                "De rekenversie van het bewaarde beheerscenario is niet beschikbaar."
            )
        if (
            "waterverdeling" not in inputs
            or not isinstance(manifest, dict)
            or manifest_hash(manifest) != settings.get("basismanifest_sha256")
        ):
            raise ValueError(
                "Onvolledige invoer of ongeldig basismanifest voor het beheerscenario."
            )
    return DischargeOptions(
        basisrun=Path(settings["basisrun"]),
        constant=settings["mm_per_dag"],
        raster=inputs.get("raster"),
        season=settings["seizoen"],
        rule_source=inputs.get("verdeelpunten"),
        classifications=inputs.get("inlaten") if management is None else None,
        root=directory.parent,
        name=settings["scenario"],
        qgis_project=settings["qgis_project"],
        apply_bypasses=settings["omwegen"],
        prefer_loop_main_route=settings.get("doorgaande_lusroute", False),
        prefer_shortest_loop_route=settings.get("kortste_lusroute", False),
        loop_culvert_codes=settings.get("lus_kunstwerkcodes"),
        expected_run=settings["bronrun"],
        raster_percentage=settings.get("rasterpercentage", 100.0),
        managed_raster_percentage=settings.get("rasterpercentage")
        if (management is not None or settings.get("gekozen_scenario"))
        and "raster" in inputs
        else None,
        distribution=inputs.get("waterverdeling"),
        selected=management["scenarioid"]
        if management is not None
        else settings.get("gekozen_scenario"),
        expected_manifest=manifest if management is not None else None,
        expected_software=software_manifest,
        distribution_origin=Path(settings["waterverdeling_bron"])
        if management is not None
        else None,
    )


def write_discharge_scenario(
    analysis: DischargeAnalysis, project: Path, *, confirmed: bool
) -> Path:
    """Bewaar een bevestigd scenario en verwijder onvolledige uitvoer bij een fout."""
    if analysis.warnings and not confirmed:
        raise ValueError(
            "Bevestig de meldingen en aannames voordat de afvoerkaart wordt opgeslagen."
        )
    options = analysis.options
    basis_directory = (
        analysis.run.path.parent if analysis.run.path.is_file() else analysis.run.path
    )
    root = options.root or basis_directory / "afvoerkaart"
    preview = reserve_scenario(root.resolve(), options.name)
    directory = Path(preview["path"])
    try:
        # Schrijf in een tijdelijke map op hetzelfde volume. De scenario-invoer
        # wordt als laatste gepubliceerd, zodat heropenen pas na succes kan.
        with TemporaryDirectory(prefix=".afvoerkaart-", dir=directory) as work:
            staging = Path(work)
            files: dict[str, dict[str, str]] = {}
            if analysis.source_path is not None:
                saved = staging / BASIS_BESTAND
                copy2(analysis.source_path, saved)
                files["inlaten"] = {"naam": saved.name, "sha256": _checksum(saved)}
            if options.raster is not None:
                saved = staging / "afvoerraster.tif"
                for suffix, (original, copied) in raster_file_pairs(
                    options.raster, saved
                ).items():
                    copy2(original, copied)
                    files[f"raster{suffix}"] = {
                        "naam": copied.name,
                        "sha256": _checksum(copied),
                    }
                verify_raster_georeference(options.raster, saved)
            management_settings = {}
            if analysis.capture is not None:
                saved = staging / DISTRIBUTION_FILE
                copy2(analysis.capture.package, saved)
                files["waterverdeling"] = {
                    "naam": saved.name,
                    "sha256": _checksum(saved),
                }
                origin = options.distribution_origin or options.distribution
                if origin is None:
                    raise ValueError("Het oorspronkelijke beheerbestand ontbreekt.")
                software = analysis.capture.software
                if (
                    software.metadata["dirty"] is not False
                    or software.metadata["launcher_git"]["dirty"] is not False
                ):
                    archive = staging / SOFTWARE_FILE
                    software.archive(archive)
                    files["rekenbron"] = {
                        "naam": archive.name,
                        "sha256": _checksum(archive),
                    }
                management_settings = {
                    "rekenbron": software.metadata,
                    "beheerscenario": analysis.capture.scenario.metadata(),
                    "waterverdeling_bron": str(origin.resolve()),
                    "rekenversie_waterverdeling": DISTRIBUTION_VERSION,
                    "softwareversie": __version__,
                    "basismanifest": analysis.capture.manifest,
                    "basismanifest_sha256": manifest_hash(analysis.capture.manifest),
                    "basis_crs": analysis.run.network.crs.to_string(),
                    "basis_resolutie_m": analysis.run.resolution,
                }
            if analysis.rule_source is not None:
                saved = staging / RULE_SOURCE_FILE
                pyogrio.write_dataframe(
                    analysis.rule_source.points,
                    saved,
                    layer=POINTS_LAYER,
                    driver="GPKG",
                )
                if not analysis.rule_source.branches.empty:
                    pyogrio.write_dataframe(
                        analysis.rule_source.branches,
                        saved,
                        layer=RULES_TABLE,
                        driver="GPKG",
                    )
                files["verdeelpunten"] = {
                    "naam": saved.name,
                    "sha256": _checksum(saved),
                }
            environment: tuple[str, ...] = ()
            if os.environ.get("PIXI_ENVIRONMENT_NAME") == "afwateringseenheden":
                environment = ("--environment", "afwateringseenheden")
            command: list[str | Path] = [
                "pixi",
                "run",
                "--locked",
                *environment,
                "afvoerkaart",
                "--opnieuw",
                directory,
            ]
            if confirmed:
                command.append("--accepteer-waarschuwingen")
            with (
                _RUN_LOG_LOCK,
                production_logging(namespaces=("afwateringseenheden",)),
                run_log(directory, filename=LOG_FILE),
            ):
                logger.info(
                    "Bereken stationaire afvoerkaart voor %s.", analysis.run.path
                )
                logger.info(
                    "%s gerichte passages gesloten, waarvan %s aanvullend ten opzichte van de basis.",
                    len(analysis.blocked),
                    len(analysis.blocked - analysis.original_blocked),
                )
                for warning in analysis.warnings:
                    logger.warning("%s", warning)
                logger.info(
                    "Meldingen bevestigd: %s.", "ja" if confirmed else "niet vereist"
                )
                _write_layers(
                    staging / AREA_FILE,
                    staging / CONTROL_FILE,
                    analysis,
                    {
                        "scenario": preview["name"],
                        "uitvoering": preview["edition"],
                        "basisrun": str(options.basisrun.resolve()),
                        "bronrun": analysis.run.identity,
                        "uitvoerbestand": AREA_FILE,
                        "seizoen": options.season,
                        "mm_per_dag": options.constant,
                        "rasterpercentage": options.raster_percentage,
                        "meldingen_bevestigd": confirmed,
                        "aantal_meldingen": len(analysis.warnings),
                        "omwegen": options.apply_bypasses,
                        "doorgaande_lusroute": options.prefer_loop_main_route,
                    },
                )
                if analysis.capture is not None:
                    _verify_manifest(
                        analysis.capture.manifest,
                        _discharge_manifest(options, analysis.run.path),
                        "basisbestand tijdens het schrijven van de kaart",
                    )
                    _verify_manifest(
                        analysis.capture.software.metadata["bestanden"],
                        capture_source_version(Path(__file__).resolve()).metadata[
                            "bestanden"
                        ],
                        "rekenbron tijdens het schrijven van de kaart",
                    )
                logger.info(
                    "Netwerk berekend in %.2f s. %s lusgroepen.",
                    analysis.elapsed,
                    len(analysis.result.loops),
                )
            (staging / SCRIPT_FILE).write_text(
                build_batch_script([format_command(command)], project), encoding="utf-8"
            )
            settings = {
                "status": "compleet",
                "scenario": preview["name"],
                "uitvoering": preview["edition"],
                "basisrun": str(options.basisrun.resolve()),
                "bronrun": analysis.run.identity,
                "mm_per_dag": options.constant,
                "rasterpercentage": options.raster_percentage,
                "seizoen": options.season,
                "gekozen_scenario": options.selected,
                "qgis_project": options.qgis_project,
                "omwegen": options.apply_bypasses,
                "doorgaande_lusroute": options.prefer_loop_main_route,
                "kortste_lusroute": options.prefer_shortest_loop_route,
                "lus_kunstwerkcodes": analysis.loop_culvert_codes,
                "meldingen_bevestigd": confirmed,
                "aantal_meldingen": len(analysis.warnings),
                "bestanden": files,
                **management_settings,
            }
            if options.raster is not None:
                settings["rasterzijbestanden_vastgelegd"] = True
            (staging / SCENARIO_FILE).write_text(
                json.dumps(settings, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            for file in sorted(
                staging.iterdir(), key=lambda item: item.name == SCENARIO_FILE
            ):
                file.replace(directory / file.name)
    except BaseException as error:
        if not (directory / SCENARIO_FILE).is_file():
            # De gereserveerde editie blijft als mislukte poging herkenbaar.
            for file in directory.iterdir():
                if file.is_file() and file.name != LOG_FILE:
                    file.unlink()
            with (directory / LOG_FILE).open("a", encoding="utf-8") as log:
                log.write(f"Uitvoering mislukt: {error}\n")
        raise
    if options.qgis_project:
        with (
            _RUN_LOG_LOCK,
            production_logging(namespaces=("afwateringseenheden",)),
            run_log(directory, filename=LOG_FILE),
        ):
            try:
                create_discharge_project(directory / AREA_FILE)
            except KeyboardInterrupt:
                logger.warning(
                    "QGIS-project afgebroken. De afvoerkaart blijft beschikbaar."
                )
                raise
            except Exception as error:
                logger.warning("QGIS-project niet gemaakt: %s", error)
    return directory


def write_stationary_discharge(analysis: DischargeAnalysis, *, confirmed: bool) -> Path:
    """Publiceer de debieten, controles en scenario-informatie in één GeoPackage.

    Parameters
    ----------
    analysis : DischargeAnalysis
        Berekend scenario met invoer en controles.
    confirmed : bool
        Bevestiging van waarschuwingen voor publicatie.

    Returns
    -------
    pathlib.Path
        Pad naar het GeoPackage van het scenario.
    """
    if analysis.warnings and not confirmed:
        raise ValueError(
            "Bevestig de meldingen en aannames voordat de afvoerkaart wordt opgeslagen."
        )
    run, options, capture = analysis.run, analysis.options, analysis.capture
    scenario = capture.scenario.code if capture is not None else options.selected
    scenario = scenario or "alles_open"
    validate_run_options(scenario, resume=False, overwrite=False)
    base = run.units_path.parent
    output = options.output or base / STATIONARY_DISCHARGE_DIR / f"{scenario}.gpkg"
    _validate_stationary_output(output)

    from .discharge_project_data import stationary_raster_identity

    distribution = options.distribution_origin or options.distribution
    raster = capture.raster_origin if capture is not None else options.raster
    metadata = {
        "scenario": scenario,
        "status": "compleet",
        "bronrun": run.identity,
        "basisrun": str(run.path),
        "softwareversie": __version__,
        "waterverdeling": str(distribution.resolve()) if distribution else None,
        "waterverdeling_sha256": _checksum(capture.package) if capture else None,
        "afvoerraster": str(raster.resolve()) if raster else None,
        "afvoerraster_sha256": stationary_raster_identity(options.raster)
        if options.raster
        else None,
        "mm_per_dag": options.constant,
        "rasterpercentage": options.raster_percentage if raster else None,
        "doorgaande_lusroute": options.prefer_loop_main_route,
        "kortste_lusroute": options.prefer_shortest_loop_route,
        "meldingen_bevestigd": confirmed,
        "aantal_meldingen": len(analysis.warnings),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        staging = Path(temp) / output.name
        _write_layers(staging, staging, analysis, metadata)
        if capture is not None:
            _verify_manifest(
                capture.manifest,
                _discharge_manifest(options, run.path),
                "basisbestand tijdens het schrijven van de kaart",
            )
        # Publiceer pas na het schrijven van de laatste controlelaag.
        if os.name == "nt":
            staging.rename(output)
        else:
            output.hardlink_to(staging)
    logger.info("Stationaire afvoer voor %s opgeslagen in %s.", scenario, output)
    return output


def _validate_stationary_output(output: Path) -> None:
    if output.suffix.casefold() != ".gpkg":
        raise ValueError(f"Kies een uitvoerbestand met de extensie .gpkg: {output}")
    if output.exists() or output.is_symlink():
        raise ValueError(f"Uitvoer bestaat al: {output}.")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--bestaande-run", type=Path, help="Zelfstandig modelbestand of basisrunmap."
    )
    source.add_argument(
        "--opnieuw",
        type=Path,
        help="Lees de invoer uit een bewaard afvoerkaartscenario.",
    )
    supply = parser.add_mutually_exclusive_group()
    supply.add_argument("--mm-per-dag", type=float)
    supply.add_argument("--afvoerraster", type=Path)
    parser.add_argument(
        "--rasterpercentage",
        type=float,
        help="Percentage van de rasterafvoer (standaard de beheerwaarde of scenariofactor).",
    )
    parser.add_argument("--seizoen", choices=SEASONS)
    parser.add_argument(
        "--waterverdeling", type=Path, help="GeoPackage met beheerscenario's."
    )
    parser.add_argument(
        "--kies-scenario",
        help="Code of blijvend ID van het beheerscenario (standaard: --scenario).",
    )
    parser.add_argument(
        "--zonder-kortste-lusroute",
        action="store_true",
        help="Gebruik bij onbesliste lussen geen kortste route.",
    )
    parser.add_argument("--verdeelpunten", type=Path)
    parser.add_argument("--inlaten", type=Path)
    parser.add_argument("--scenario", help="Naam voor de historische scenariomap.")
    parser.add_argument(
        "--uitvoer", type=Path, help="Schrijf debieten en controles in dit GeoPackage."
    )
    parser.add_argument(
        "--scenariomap", type=Path, help="Hoofdmap voor afvoerkaartscenario's."
    )
    parser.add_argument(
        "--qgis-project", action="store_true", help="Schrijf ook afvoerkaart.qgz."
    )
    parser.add_argument(
        "--accepteer-waarschuwingen",
        action="store_true",
        help="Leg expliciete voorafgaande bevestiging van meldingen vast.",
    )
    return parser


def main(
    *,
    prepared_model_sha256: str | None = None,
    supply_cache: Path | None = None,
    distribution_origin: Path | None = None,
) -> None:
    """Start de opdracht en vraag zo nodig in de terminal om bevestiging."""
    parser = _parser()
    args = parser.parse_args()
    if args.waterverdeling is not None and args.kies_scenario is None:
        args.kies_scenario = args.scenario
    with ExitStack() as contexts:
        if prepared_model_sha256 is not None:
            contexts.enter_context(
                production_logging(namespaces=("afwateringseenheden",))
            )
            scenario = (args.kies_scenario or args.scenario or "alles open").replace(
                "_", " "
            )
            contexts.enter_context(log_context(scenario))
        try:
            if args.opnieuw is not None:
                if (
                    any(
                        value is not None
                        for value in (
                            args.mm_per_dag,
                            args.afvoerraster,
                            args.rasterpercentage,
                            args.seizoen,
                            args.verdeelpunten,
                            args.waterverdeling,
                            args.kies_scenario,
                            args.inlaten,
                            args.scenario,
                            args.scenariomap,
                            args.uitvoer,
                        )
                    )
                    or args.qgis_project
                    or args.zonder_kortste_lusroute
                ):
                    parser.error("--opnieuw gebruikt de opgeslagen scenario-invoer.")
                options = read_discharge_scenario(args.opnieuw.resolve())
            else:
                if args.uitvoer is not None and (
                    args.scenario or args.scenariomap or args.qgis_project
                ):
                    parser.error(
                        "combineer --uitvoer niet met --scenario, --scenariomap of --qgis-project"
                    )
                if args.uitvoer is not None:
                    _validate_stationary_output(args.uitvoer)
                    if args.waterverdeling is None and args.kies_scenario is None:
                        args.kies_scenario = "alles_open"
                if args.rasterpercentage is not None and args.afvoerraster is None:
                    parser.error("gebruik --rasterpercentage met --afvoerraster")
                if args.waterverdeling is not None or args.kies_scenario is not None:
                    if args.kies_scenario is None:
                        parser.error(
                            "gebruik --waterverdeling met --scenario of --kies-scenario"
                        )
                    if any(
                        value is not None
                        for value in (
                            args.seizoen,
                            args.verdeelpunten,
                            args.inlaten,
                        )
                    ):
                        parser.error(
                            "gebruik de beheerlagen voor de regels bij --waterverdeling"
                        )
                elif args.mm_per_dag is None and args.afvoerraster is None:
                    parser.error(
                        "kies --mm-per-dag, --afvoerraster of --waterverdeling"
                    )
                options = DischargeOptions(
                    args.bestaande_run,
                    args.mm_per_dag,
                    args.afvoerraster,
                    args.seizoen,
                    args.verdeelpunten,
                    args.inlaten,
                    args.scenariomap,
                    args.scenario,
                    args.qgis_project,
                    raster_percentage=100.0
                    if args.rasterpercentage is None or args.kies_scenario is not None
                    else args.rasterpercentage,
                    managed_raster_percentage=args.rasterpercentage
                    if args.kies_scenario is not None
                    else None,
                    prefer_shortest_loop_route=not args.zonder_kortste_lusroute,
                    distribution=args.waterverdeling,
                    distribution_origin=distribution_origin,
                    selected=args.kies_scenario,
                    output=args.uitvoer,
                    prepared_model_sha256=prepared_model_sha256,
                    supply_cache=supply_cache,
                )
            print(
                f"Stationaire afvoerkaart berekenen voor {options.basisrun}.",
                flush=True,
            )
            analysis = analyse_discharge(options)
            if (
                options.qgis_project
                and analysis.run.model is not None
                and (
                    options.basisrun.is_file()
                    or not (options.basisrun / "run.json").is_file()
                    or not (
                        options.basisrun / "berekening" / "tegels" / "tiles.gpkg"
                    ).is_file()
                )
            ):
                parser.error(
                    "--qgis-project vereist een volledige basisrun. Open het uitvoer-GeoPackage rechtstreeks in QGIS."
                )
            confirmed = bool(args.accepteer_waarschuwingen)
            for warning in analysis.warnings:
                print(f"Waarschuwing: {warning}", file=sys.stderr)
            if analysis.warnings and not confirmed:
                if not sys.stdin.isatty():
                    parser.exit(
                        2,
                        "Waarschuwingen vereisen bevestiging in een interactieve terminal of via --accepteer-waarschuwingen.\n",
                    )
                # De Runmaker geeft alleen volledige regels door aan de terminal.
                print(
                    "Doorgaan en de afvoerkaart opslaan? Typ j en druk op Enter [j/N].",
                    flush=True,
                )
                reply = input()
                confirmed = reply.strip().casefold() in {"j", "ja"}
                if not confirmed:
                    parser.exit(1, "Afvoerkaart geannuleerd.\n")
            if options.output is not None or (
                analysis.run.model is not None
                and args.opnieuw is None
                and options.root is None
                and options.name is None
                and not options.qgis_project
            ):
                if options.prepared_model_sha256:
                    print("Debieten en aandachtspunten opslaan", flush=True)
                result = write_stationary_discharge(analysis, confirmed=confirmed)
            else:
                directory = write_discharge_scenario(
                    analysis,
                    Path(os.environ.get("PIXI_PROJECT_ROOT", Path.cwd())),
                    confirmed=confirmed,
                )
                result = directory / AREA_FILE
                if (
                    options.qgis_project
                    and not (directory / "afvoerkaart.qgz").is_file()
                ):
                    parser.exit(
                        1, f"QGIS-project ontbreekt. Zie {directory / LOG_FILE}.\n"
                    )
            print(f"Stationaire afvoerkaart: {result}")
        except (ValueError, OSError, RuntimeError) as error:
            parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
