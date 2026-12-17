"""Bereken bovenstrooms afvoergebied op een voltooide basisrun."""

import argparse
import os
import re
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from waterlagen_run_script import format_command

from afwateringseenheden.area_sets import calculate_area_set
from afwateringseenheden.classificatiebron import BASIS_BESTAND
from afwateringseenheden.model import MODEL_FILENAME, run_network_path
from afwateringseenheden.upstream import (
    area_routing,
    calculate_areas,
    logger,
    read_goals,
    resolve_goals,
)
from afwateringseenheden.upstream_network import CompletedRun
from afwateringseenheden.upstream_scenario import (
    ALL_WEIRS,
    AREA_FILE,
    CONTROL_FILE,
    GOALS_FILE,
    LOG_FILE,
    SCRIPT_FILE,
    read_scenario,
    reserve_scenario,
    scenario_classifications,
    scenario_metadata,
    scenario_output,
    select_weirs,
    write_control,
)
from waterlagen._geopandas import read_file
from waterlagen._run_lock import production_lock
from waterlagen._run_logging import log_context, production_logging, run_log

from .qgis_project import create_qgis_project
from .distribution_archive import snapshot_package
from .upstream_files import (
    WATER_DISTRIBUTION_FILE,
    analysis_arguments,
    save_scenario_files,
    scenario_script,
)

_RESERVED_FILES = (
    CONTROL_FILE,
    GOALS_FILE,
    BASIS_BESTAND,
    SCRIPT_FILE,
    WATER_DISTRIBUTION_FILE,
)
_REQUIRED_SUFFIX = ".gpkg"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--bestaande-run",
        required=True,
        type=Path,
        help="Zelfstandig afwateringseenhedenmodel of map van een basisrun",
    )
    parser.add_argument(
        "--waterdoelen",
        required=True,
        metavar="BESTAND|alle-stuwen",
        help="GeoPackage met punten, of alle gekoppelde stuwen",
    )
    parser.add_argument("--puntenlaag", help="Naam van de puntenlaag in het GeoPackage")
    parser.add_argument("--kies-scenario", help="Code of ID van het gekozen scenario")
    parser.add_argument("--setnaam", help="Naam voor de afwateringsgebiedenset")
    parser.add_argument(
        "--waterverdeling", type=Path, help="GeoPackage met de gekozen regels"
    )
    inlets = parser.add_mutually_exclusive_group()
    inlets.add_argument(
        "--inlaten",
        type=Path,
        metavar="BESTAND",
        help="Eigen GeoPackage met inlaten, doorlaten en uitlaten",
    )
    inlets.add_argument(
        "--zonder-inlaten",
        action="store_true",
        help="Sla de inlaten uit de basisrun over",
    )
    parser.add_argument(
        "--classificatielaag",
        help="Puntenlaag in --inlaten (standaard: kunstwerkclassificaties)",
    )
    parser.add_argument(
        "--classificatieveld",
        help="Veld met de afvoerklasse (standaard: classificatie)",
    )
    parser.add_argument(
        "--uitvoer",
        type=Path,
        metavar="BESTAND",
        help="Nieuw resultaat-GeoPackage (zelfstandig model: afwateringsgebieden/<setnaam>.gpkg)",
    )
    parser.add_argument(
        "--met-waterlopen",
        action="store_true",
        help="Bewaar ook de bijdragende waterlopen",
    )
    parser.add_argument(
        "--met-deelvlakken",
        action="store_true",
        help="Bewaar ook de bijdragende deelvlakken",
    )
    parser.add_argument(
        "--qgis-project",
        action="store_true",
        help="Maak ook een klikbaar QGIS-project met de aanwezige QGIS-installatie",
    )
    return parser


def _check_destination(output: Path, run: CompletedRun) -> dict | None:
    """Bescherm eerdere uitvoer en bestanden die bij een ander scenario horen."""
    if (
        output.suffix.lower() != _REQUIRED_SUFFIX
        or output.exists()
        or output.is_symlink()
    ):
        raise ValueError(f"Kies een nieuw uitvoer-GeoPackage: {output}")
    if output.name.lower() in {name.lower() for name in _RESERVED_FILES}:
        raise ValueError(f"Kies een andere naam voor de uitvoer: {output.name}")
    info = read_scenario(output.parent)
    if info is not None:
        if (
            info.get("bronrun") != run.identity
            or scenario_output(output.parent, info) != output
        ):
            raise ValueError(f"Kies een andere scenariomap: {output.parent}")
    elif any((output.parent / name).exists() for name in _RESERVED_FILES):
        raise ValueError(
            f"Kies een scenariomap zonder bestaande scenario-invoer: {output.parent}"
        )
    return info


def _lock_scenario(
    output: Path, run: CompletedRun, contexts: ExitStack, command: tuple[str, ...]
) -> dict | None:
    output.parent.mkdir(parents=True, exist_ok=True)
    contexts.enter_context(production_lock(output.parent))
    info = _check_destination(output, run)
    captured = os.environ.get("WATERLAGEN_CONSOLE_LOG")
    if captured and Path(captured).resolve() == output.with_name(LOG_FILE):
        contexts.enter_context(log_context("bovenstrooms"))
    else:
        contexts.enter_context(run_log(output.parent, filename=LOG_FILE))
        logger.info(
            "Commando: %s",
            format_command([*command, *sys.argv[1:]]),
        )
    return info


def _run_area_set(args: argparse.Namespace) -> Path:
    if (
        args.inlaten is not None
        or args.zonder_inlaten
        or args.classificatielaag
        or args.classificatieveld
    ):
        raise ValueError(
            "Gebruik --waterverdeling en --kies-scenario bij het zelfstandige model."
        )
    if args.qgis_project:
        raise ValueError("Open het GeoPackage van de set rechtstreeks in QGIS.")
    scenario = args.kies_scenario
    if scenario is None and args.waterverdeling is not None:
        raise ValueError("Gebruik --kies-scenario bij --waterverdeling.")
    scenario = scenario or "alles_open"
    source_name = (
        "alle_stuwen" if args.waterdoelen == ALL_WEIRS else Path(args.waterdoelen).stem
    )
    default_name = re.sub(r"[^a-z0-9_-]+", "_", f"{source_name}-{scenario}".lower())
    return calculate_area_set(
        args.bestaande_run,
        args.waterdoelen,
        scenario,
        args.setnaam or default_name.strip("_-")[:100],
        layer=args.puntenlaag,
        distribution=args.waterverdeling,
        output=args.uitvoer,
        include_waterways=args.met_waterlopen,
        include_parts=args.met_deelvlakken,
    )


def _run(
    args: argparse.Namespace,
    *,
    project: Path | None = None,
    command: tuple[str, ...] = ("bovenstrooms",),
) -> Path:
    basis = args.bestaande_run
    has_model = (
        basis.is_file()
        or basis.suffix.casefold() == ".gpkg"
        or basis.is_dir()
        and run_network_path(basis).name == MODEL_FILENAME
    )
    has_set = getattr(args, "setnaam", None) is not None
    legacy_options = (
        basis.is_dir()
        and getattr(args, "kies_scenario", None) is None
        and getattr(args, "waterverdeling", None) is None
        and (args.inlaten is not None or args.zonder_inlaten or args.qgis_project)
    )
    if has_set or has_model and not legacy_options:
        return _run_area_set(args)
    started = monotonic()
    selection_code = getattr(args, "kies_scenario", None)
    distribution = getattr(args, "waterverdeling", None)
    run = CompletedRun(args.bestaande_run, vector_only=selection_code is not None)
    output = args.uitvoer.resolve() if args.uitvoer is not None else None
    with ExitStack() as contexts:
        info = _check_destination(output, run) if output is not None else None
        existing = output is not None and info is not None
        if output is not None and existing:
            info = _lock_scenario(output, run, contexts, command)
        saved_scenario_input = (
            info is not None
            and output is not None
            and args.inlaten is not None
            and args.classificatielaag is None
            and args.classificatieveld is None
            and args.inlaten.parent.resolve() / args.inlaten.name
            == output.with_name(BASIS_BESTAND)
            and scenario_classifications(output.parent, info) is not None
        )
        if distribution is not None:
            folder = Path(contexts.enter_context(TemporaryDirectory()))
            snapshot = folder / WATER_DISTRIBUTION_FILE
            snapshot_package(distribution, snapshot)
            distribution = snapshot
        points, blocked, routing = area_routing(
            run,
            selection_code,
            distribution,
            args.inlaten,
            inherit=not args.zonder_inlaten,
            layer=args.classificatielaag,
            field=args.classificatieveld,
            saved_scenario_input=saved_scenario_input,
        )
        all_weirs = args.waterdoelen == ALL_WEIRS
        excluded = None
        if all_weirs:
            previous = None
            if info and info.get("alle_stuwen") and output is not None:
                saved_goals = output.with_name(GOALS_FILE)
                if saved_goals.is_file():
                    previous = read_file(saved_goals, layer="doelen")
            selection = select_weirs(
                run, blocked, previous_goals=previous, routing=routing
            )
            goals, excluded = selection.goals, selection.excluded
            logger.info(
                "%d HyDAMO-stuwen als waterdoel. %d overgeslagen.",
                goals.doel_id.nunique() if not goals.empty else 0,
                len(excluded),
            )
        else:
            goal_file = Path(args.waterdoelen)
            if not goal_file.is_file():
                raise ValueError(f"Het waterdoelenbestand bestaat niet: {goal_file}")
            goals = read_goals(goal_file, args.puntenlaag)
            if goals.empty:
                raise ValueError("Geen bruikbare waterdoelen voor deze analyse.")
        if run.path.is_file() and not all_weirs:
            if (
                not {"segment_id", "heel_segment"} <= set(goals)
                or not goals.heel_segment.eq(True).all()
            ):
                raise ValueError(
                    "Gebruik bij een los model doelen die aan volledige segmenten gekoppeld zijn."
                )
        if not goals.empty and not run.path.is_file():
            logger.info("Bereid de doelcellen voor.")
            goals = resolve_goals(run, goals)

        if output is None:
            directory = run.path.parent if run.path.is_file() else run.path
            preview = reserve_scenario(directory / "bovenstrooms")
            output = Path(preview["path"]) / AREA_FILE
            name = preview["name"]
        else:
            name = output.parent.name
        if not existing and _lock_scenario(output, run, contexts, command) is not None:
            raise ValueError(f"Kies een andere scenariomap: {output.parent}")
        metadata = scenario_metadata(
            run,
            output,
            name=info["scenario"] if info else name,
            edition=str(info["uitvoering"]) if info else "1",
            all_weirs=all_weirs,
        )
        metadata.update(
            met_waterlopen=args.met_waterlopen,
            met_deelvlakken=args.met_deelvlakken,
            qgis_project=args.qgis_project,
        )
        if selection_code is not None:
            metadata["gekozen_scenario"] = selection_code
        if goals.empty:
            if info is None:
                write_control(output.with_name(CONTROL_FILE), metadata, excluded)
            raise ValueError("Geen bruikbare waterdoelen voor deze analyse.")
        saved_inlets = (
            output.with_name(BASIS_BESTAND)
            if points is not None and not points.empty
            else None
        )
        replay = analysis_arguments(
            run.path,
            ALL_WEIRS if all_weirs else output.with_name(GOALS_FILE),
            saved_inlets,
            inherit=not args.zonder_inlaten and args.inlaten is None,
            include_waterways=args.met_waterlopen,
            include_parts=args.met_deelvlakken,
            qgis_project=args.qgis_project,
            command=command,
            selection=selection_code,
            distribution=output.with_name(WATER_DISTRIBUTION_FILE)
            if distribution is not None
            else None,
        )
        script_directory = project or Path.cwd()
        script = scenario_script(
            format_command([*replay, "--uitvoer", output]),
            script_directory,
            goals,
            excluded,
        )
        save_scenario_files(
            output.parent,
            script,
            goals,
            points,
            metadata,
            excluded,
            distribution=distribution,
        )
        result = calculate_areas(
            run,
            goals,
            points,
            blocked,
            output,
            include_waterways=args.met_waterlopen,
            include_parts=args.met_deelvlakken,
            started=started,
            scenario_result=True,
            routing=routing,
        )
        if args.qgis_project:
            logger.info("Maak QGIS-project.")
            try:
                qgis_file = create_qgis_project(result)
            except (OSError, RuntimeError) as error:
                logger.warning("QGIS-project niet gemaakt: %s", error)
            else:
                logger.info("QGIS-project: %s", qgis_file)
        return result


def cli(
    *, project: Path | None = None, command: tuple[str, ...] = ("bovenstrooms",)
) -> None:
    """Verwerk bovenstroomse opties los van de basisproductie."""
    parser = _parser()
    args = parser.parse_args()
    if args.inlaten is None and (
        args.classificatielaag is not None or args.classificatieveld is not None
    ):
        parser.error(
            "Gebruik --classificatielaag of --classificatieveld samen met --inlaten."
        )
    context = (args.kies_scenario or args.setnaam or "alles open").replace("_", " ")
    with production_logging(namespaces=("afwateringseenheden",)), log_context(context):
        try:
            path = _run(args, project=project, command=command)
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            logger.error("Analyse gestopt: %s", error)
            raise SystemExit(1) from error
        print(f"Potentieel bovenstrooms afvoergebied: {path}")


if __name__ == "__main__":
    cli()
