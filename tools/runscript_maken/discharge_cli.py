"""Start een stationaire afvoerkaart vanuit Runmaker of de Pixi-terminal."""

import argparse
import json
import sys
from dataclasses import dataclass
from hashlib import file_digest
from math import fsum
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory
from time import monotonic

import geopandas as gpd
import pandas as pd
import pyogrio
from shapely import from_wkt
from shapely.geometry import Point

from waterlagen._run_logging import production_logging, run_log
from waterlagen.afwateringseenheden.classificatiebron import BASIS_BESTAND, CLASS_LAYER
from waterlagen.afwateringseenheden.discharge_rules import (
    POINTS_LAYER,
    RULES_TABLE,
    SEASONS,
    PreparedRules,
    SourceRules,
    prepare_rules,
    read_rule_source,
    rijkswateren_buiten_netwerk,
)
from waterlagen.afwateringseenheden.discharge_supply import LocalSupply, local_supply
from waterlagen.afwateringseenheden.omwegen import assess_omwegen, read_omwegen
from waterlagen.afwateringseenheden.specific_discharge import (
    DischargeResult,
    Flow,
    Passage,
    downstream,
    route_discharge,
)
from waterlagen.afwateringseenheden.upstream_classes import (
    basisclassificaties,
    lees_opgeslagen_classificaties,
)
from waterlagen.afwateringseenheden.upstream_network import CompletedRun
from waterlagen.afwateringseenheden.upstream_scenario import (
    CONTROL_FILE,
    LOG_FILE,
    SCRIPT_FILE,
    reserve_scenario,
    write_control,
)
from waterlagen.logger import get_logger

from .qgis_project import create_discharge_project
from .script import build_batch_script, format_command, save_script

logger = get_logger("waterlagen.afwateringseenheden.afvoerkaart")
AREA_FILE = "afvoerkaart.gpkg"
SCENARIO_FILE = "scenario.json"
RULE_SOURCE_FILE = "verdeelpunten.gpkg"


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


def analyse_discharge(options: DischargeOptions) -> DischargeAnalysis:
    """Bereken de kaart en breng de te beoordelen meldingen bijeen."""
    started = monotonic()
    run = CompletedRun(options.basisrun)
    if options.expected_run is not None and run.identity != options.expected_run:
        raise ValueError(
            "De gekozen basisrun komt niet overeen met het bewaarde scenario."
        )
    if options.season is not None and options.season not in SEASONS:
        raise ValueError("Ongeldig seizoen. Kies zomer, droge-zomer of winter.")
    if options.classifications is None:
        classes, original_blocked = basisclassificaties(run)
        source_path = run.path / BASIS_BESTAND if classes is not None else None
    else:
        source_path = options.classifications
        classes, original_blocked = lees_opgeslagen_classificaties(run, source_path)
    if classes is None:
        classes = gpd.GeoDataFrame({"punt_id": []}, geometry=[], crs=run.network.crs)
    blocked = original_blocked
    bypasses = gpd.GeoDataFrame(geometry=[], crs=run.network.crs)
    effective_classes = classes
    if options.apply_bypasses and source_path is not None:
        saved = read_omwegen(source_path)
        effective_classes, blocked, bypasses = assess_omwegen(
            run, classes, blocked, saved
        )
    graph = downstream(run.network)
    rule_source = (
        read_rule_source(options.rule_source)
        if options.rule_source is not None
        else None
    )

    # Gebruik de echte kunstwerkkoppeling voor seizoensregels. De volledige
    # effectieve set bepaalt waar water door het netwerk kan blijven stromen.
    local = local_supply(
        run,
        options.constant,
        options.raster,
        raster_percentage=options.raster_percentage,
    )
    closed_bypasses = {
        tuple(edge) for row in bypasses.itertuples() if row.status == "dicht"
        for edge in json.loads(row.ingangen)
    }
    rules = prepare_rules(
        run, classes, rule_source, options.season, graph, blocked,
        local_flows=local.flows, closed_bypasses=closed_bypasses,
        rijkswateren=rijkswateren_buiten_netwerk(run),
    )
    blocked = blocked - rules.open_intakes
    result = route_discharge(
        graph,
        _with_external_supply(local.flows, rules.external_supply),
        blocked,
        rules.rules,
        rules.uncertain,
        rules.outlets,
        rules.terminal_outlets,
        rules.intake_remainders,
    )
    warnings = list(rules.warnings)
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
    )


def _with_external_supply(
    local: dict[int, Flow], supply: dict[Passage, float]
) -> dict[int, Flow]:
    """Voeg water van buiten het netwerk toe benedenstrooms van het kunstwerk."""
    flows = dict(local)
    for (_, target), value in supply.items():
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


def _write_layers(target: Path, analysis: DischargeAnalysis, metadata: dict) -> None:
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
        ("ondergrens" if flow.known > 0 else "onzeker") if flow.unknown
        else ("aangenomen" if flow.assumed else "berekend")
        for flow in flows
    ]
    lines["oppervlak_ha"] = lines.segment_id.map(local.area).fillna(0) / 10_000
    area_ha = dict(zip(lines.segment_id, lines.oppervlak_ha, strict=True))
    lines["oppervlak_bovenstrooms_ha"] = [
        fsum(area_ha[parent] for parent in network.select([segment], analysis.blocked))
        for segment in lines.segment_id
    ]
    lines["zonder_bronterm_ha"] = (
        lines.segment_id.map(local.missing_area).fillna(0) / 10_000
    )
    pyogrio.write_dataframe(lines, target / AREA_FILE, layer="debieten", driver="GPKG")
    control = target / CONTROL_FILE
    write_control(control, metadata, omwegen=analysis.bypasses)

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
    outgoing = downstream(network)
    loop_ids = {i for group in result.loops for i in group}
    codes: dict[int, set[str]] = {}
    for point in analysis.classifications.itertuples():
        code = getattr(point, "kunstwerkcode", None)
        if pd.notna(code):
            for source, _ in json.loads(point.passages or "[]"):
                codes.setdefault(source, set()).add(str(code))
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
            reason = "Lokale afvoer tussen splitsing en inlaat"
        elif i in intake_segments:
            reason = "Inlaat dicht of begrensd; geen bruikbare splitsing bovenstrooms"
        elif any((i, j) not in analysis.blocked for j in outgoing[i]):
            reason = "Restant na toepassing van de debietregels"
        else:
            reason = "Alle uitgaande passages gesloten"
        unallocated.append({
            "segment_id": i,
            "kunstwerkcode": ", ".join(sorted(codes.get(i, set()))) or None,
            "q_onverdeeld_m3s": row["q_bekend_m3s"],
            "reden": reason,
            "geometry": Point(network.segments.at[i, "geometry"].coords[-1]),
        })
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
    ]
    branches = []
    for row in analysis.rules.branches:
        flow = result.passages.get((row["van_segment"], row["naar_segment"]))
        if flow is not None:
            branches.append(row | {"q_berekend_m3s": flow.value})
    notices = [
        {
            "segment_id": notice.segment,
            "reden": notice.reason,
            "melding": notice.message(),
            "q_in_m3s": notice.input_m3s,
            "verdeling": notice.distribution,
            "geometry": Point(
                network.segments.at[notice.segment, "geometry"].coords[-1]
            ),
        }
        for notice in result.notices
    ]
    loop_group = {segment: group[0] for group in result.loops for segment in group}
    for segment in lines.loc[lines.status.eq("ondergrens"), "segment_id"]:
        parents = sorted(network.parents.get(segment, ()))
        if len(parents) < 2:
            continue
        uncertain_parents = []
        for parent in parents:
            edge = (parent, segment)
            if edge in analysis.blocked or edge in analysis.rules.outlets:
                continue
            passage = result.passages.get(edge)
            if parent in loop_group:
                passage = result.loop_outflows.get((loop_group[parent], segment))
            if passage is not None and passage.unknown:
                uncertain_parents.append(str(parent))
        if uncertain_parents:
            amount = result.flows[segment].known
            notices.append({
                "segment_id": segment,
                "reden": "Gedeeltelijk bekende aanvoer bij samenkomst",
                "melding": (
                    f"Segment {segment} voert minstens {amount:.6g} m³/s af. "
                    f"Onzekere aanvoer via {', '.join(uncertain_parents)}."
                ),
                "q_in_m3s": amount,
                "verdeling": "Ondergrens inclusief lokale afvoer",
                "geometry": Point(network.segments.at[segment, "geometry"].coords[0]),
            })
    inlet_checks = [
        point | {"geometry": from_wkt(point["bronlocatie_wkt"])}
        for point in analysis.rules.points
        if point["classificatie"] == "Inlaat"
        and point["koppelstatus"] in {"te beoordelen", "afgeleid"}
    ]
    for name, records, fields, geometry in (
        ("inlaten_ter_controle", inlet_checks, point_columns, "Point"),
        ("onverdeelde_afvoer", unallocated,
         ["segment_id", "kunstwerkcode", "q_onverdeeld_m3s", "reden"], "Point"),
        (
            "lussen",
            loops,
            ["lusgroep", "segment_id", "bron_id", "aantal_segmenten"],
            "LineString",
        ),
        (POINTS_LAYER, analysis.rules.points, point_columns, "Point"),
        ("verdeeltakken", branches, branch_columns, "LineString"),
        (
            "meldingen",
            notices,
            ["segment_id", "reden", "melding", "q_in_m3s", "verdeling"],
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
            "q_berekend_m3s",
            "q_onverdeeld_m3s",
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
    if not analysis.classifications.empty:
        pyogrio.write_dataframe(
            analysis.classifications, control, layer=CLASS_LAYER, driver="GPKG"
        )
    _write_balance(control, analysis)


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
    unknown_area = fsum(analysis.local.missing_area.values())
    totals = {"q_lokaal_bekend_m3s": local, "q_aanvoer_extern_m3s": external}
    for category in (
        "uitlaat",
        "bestemming_onbekend",
        "onverdeeld",
        "restant_inlaat",
        "verdeling_onzeker",
        "lusverdeling_onzeker",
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


def _checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def read_discharge_scenario(directory: Path) -> DischargeOptions:
    """Open de bewaarde scenario-invoer voor een nieuwe uitvoering."""
    path = directory / SCENARIO_FILE
    if not path.is_file():
        raise ValueError("Kies een opgeslagen afvoerkaartscenario met scenario.json.")
    settings = json.loads(path.read_text(encoding="utf-8"))
    files = settings["bestanden"]
    inputs: dict[str, Path] = {}
    for kind, file in files.items():
        name = file["naam"]
        if Path(name).name != name or name in {"", ".", ".."}:
            raise ValueError(f"Ongeldige scenariobestandsnaam: {name}")
        source = directory / name
        if not source.is_file() or _checksum(source) != file["sha256"]:
            raise ValueError(f"Scenario-invoer ontbreekt of is gewijzigd: {source}")
        inputs[kind] = source
    return DischargeOptions(
        basisrun=Path(settings["basisrun"]),
        constant=settings["mm_per_dag"],
        raster=inputs.get("raster"),
        season=settings["seizoen"],
        rule_source=inputs.get("verdeelpunten"),
        classifications=inputs.get("inlaten"),
        root=directory.parent,
        name=settings["scenario"],
        qgis_project=settings["qgis_project"],
        apply_bypasses=settings["omwegen"],
        expected_run=settings["bronrun"],
        raster_percentage=settings.get("rasterpercentage", 100.0),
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
    root = options.root or analysis.run.path / "afvoerkaart"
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
                copy2(options.raster, saved)
                for suffix in (".msk", ".aux.xml"):
                    sidecar = Path(f"{options.raster}{suffix}")
                    if sidecar.is_file():
                        copied = Path(f"{saved}{suffix}")
                        copy2(sidecar, copied)
                        files[f"raster{suffix}"] = {
                            "naam": copied.name,
                            "sha256": _checksum(copied),
                        }
                files["raster"] = {"naam": saved.name, "sha256": _checksum(saved)}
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
            command: list[str | Path] = [
                "pixi",
                "run",
                "--locked",
                "afvoerkaart",
                "--opnieuw",
                directory,
            ]
            if confirmed:
                command.append("--accepteer-waarschuwingen")
            with production_logging(), run_log(directory, filename=LOG_FILE):
                logger.info(
                    "Bereken stationaire afvoerkaart voor %s.", analysis.run.path
                )
                logger.info("Commando: %s", format_command(command))
                logger.info(
                    "%s gerichte passages gesloten, waarvan %s aanvullend via omwegenbeoordeling.",
                    len(analysis.blocked),
                    len(analysis.blocked - analysis.original_blocked),
                )
                for warning in analysis.warnings:
                    logger.warning("%s", warning)
                logger.info(
                    "Meldingen bevestigd: %s.", "ja" if confirmed else "niet vereist"
                )
                _write_layers(
                    staging,
                    analysis,
                    {
                        "scenario": preview["name"],
                        "uitvoering": preview["edition"],
                        "basisrun": str(analysis.run.path),
                        "bronrun": analysis.run.identity,
                        "uitvoerbestand": AREA_FILE,
                        "seizoen": options.season,
                        "mm_per_dag": options.constant,
                        "rasterpercentage": options.raster_percentage,
                        "meldingen_bevestigd": confirmed,
                        "aantal_meldingen": len(analysis.warnings),
                        "omwegen": options.apply_bypasses,
                    },
                )
                if options.qgis_project:
                    try:
                        create_discharge_project(staging / AREA_FILE)
                    except (OSError, RuntimeError) as error:
                        logger.warning("QGIS-project niet gemaakt: %s", error)
                logger.info(
                    "Netwerk berekend in %.2f s. %s lusgroepen.",
                    analysis.elapsed,
                    len(analysis.result.loops),
                )
            save_script(
                build_batch_script([format_command(command)], project),
                staging / SCRIPT_FILE,
                directory,
            )
            settings = {
                "scenario": preview["name"],
                "uitvoering": preview["edition"],
                "basisrun": str(analysis.run.path),
                "bronrun": analysis.run.identity,
                "mm_per_dag": options.constant,
                "rasterpercentage": options.raster_percentage,
                "seizoen": options.season,
                "qgis_project": options.qgis_project,
                "omwegen": options.apply_bypasses,
                "meldingen_bevestigd": confirmed,
                "aantal_meldingen": len(analysis.warnings),
                "bestanden": files,
            }
            (staging / SCENARIO_FILE).write_text(
                json.dumps(settings, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            for file in sorted(
                staging.iterdir(), key=lambda item: item.name == SCENARIO_FILE
            ):
                file.replace(directory / file.name)
    except BaseException:
        # Een schrijffout mag eerdere uitvoeringen niet raken. Bewaar een
        # eventuele analyse.log in deze editie voor diagnose.
        for file in directory.iterdir():
            if file.is_file() and file.name != LOG_FILE:
                file.unlink()
        if not any(directory.iterdir()):
            directory.rmdir()
        raise
    return directory


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--bestaande-run", type=Path)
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
        help="Percentage van de rasterafvoer (standaard 100).",
    )
    parser.add_argument("--seizoen", choices=SEASONS)
    parser.add_argument("--verdeelpunten", type=Path)
    parser.add_argument("--inlaten", type=Path)
    parser.add_argument("--scenario", help="Naam voor de nieuwe scenariomap.")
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


def main() -> None:
    """Start de opdracht en vraag zo nodig in de terminal om bevestiging."""
    parser = _parser()
    args = parser.parse_args()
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
                        args.inlaten,
                        args.scenario,
                        args.scenariomap,
                    )
                )
                or args.qgis_project
            ):
                parser.error("--opnieuw gebruikt de opgeslagen scenario-invoer.")
            options = read_discharge_scenario(args.opnieuw.resolve())
        else:
            if args.mm_per_dag is None and args.afvoerraster is None:
                parser.error("kies --mm-per-dag of --afvoerraster")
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
                if args.rasterpercentage is None
                else args.rasterpercentage,
            )
        print(f"Stationaire afvoerkaart berekenen voor {options.basisrun}.", flush=True)
        analysis = analyse_discharge(options)
        confirmed = bool(args.accepteer_waarschuwingen)
        for warning in analysis.warnings:
            print(f"Waarschuwing: {warning}", file=sys.stderr)
        if analysis.warnings and not confirmed:
            if not sys.stdin.isatty():
                parser.exit(
                    2,
                    "Waarschuwingen vereisen bevestiging in een interactieve terminal of via --accepteer-waarschuwingen.\n",
                )
            reply = input("Waarschuwingen gelezen en doorgaan met opslaan? [j/N] ")
            confirmed = reply.strip().casefold() in {"j", "ja"}
            if not confirmed:
                parser.exit(1, "Afvoerkaart geannuleerd.\n")
        directory = write_discharge_scenario(
            analysis, Path(__file__).resolve().parents[2], confirmed=confirmed
        )
        print(f"Stationaire afvoerkaart: {directory / AREA_FILE}")
        if options.qgis_project and not (directory / "afvoerkaart.qgz").is_file():
            parser.exit(1, f"QGIS-project ontbreekt. Zie {directory / LOG_FILE}.\n")
    except (ValueError, OSError, RuntimeError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
