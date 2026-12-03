"""Bereken bovenstrooms afvoergebied op een voltooide basisrun."""

import argparse
import os
import sys
from pathlib import Path
from time import monotonic

from waterlagen._geopandas import read_file
from waterlagen._run_lock import production_lock
from waterlagen._run_logging import log_context, production_logging, run_log
from waterlagen.afwateringseenheden.classificatiebron import BASIS_BESTAND
from waterlagen.afwateringseenheden.upstream import (
    calculate_areas,
    logger,
    read_analysis_classifications,
    resolve_goals,
)
from waterlagen.afwateringseenheden.upstream_network import CompletedRun
from waterlagen.afwateringseenheden.upstream_scenario import (
    ALL_WEIRS,
    AREA_FILE,
    CONTROL_FILE,
    GOALS_FILE,
    LOG_FILE,
    SCRIPT_FILE,
    read_scenario,
    reserve_scenario,
    scenario_metadata,
    scenario_output,
    select_weirs,
    write_control,
)

from .script import format_command
from .upstream_files import analysis_arguments, save_scenario_files, scenario_script

_RESERVED_FILES = (CONTROL_FILE, GOALS_FILE, BASIS_BESTAND, SCRIPT_FILE)
_REQUIRED_SUFFIX = ".gpkg"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--bestaande-run",
        required=True,
        type=Path,
        help="Map van een voltooide basisrun",
    )
    parser.add_argument(
        "--waterdoelen",
        required=True,
        metavar="BESTAND|alle-stuwen",
        help="GeoPackage met de laag doelen, of alle beschikbare HyDAMO-stuwen",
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
        help="Nieuw resultaat-GeoPackage (standaard: eerstvolgende scenariomap onder bovenstrooms)",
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


def _run(args: argparse.Namespace) -> Path:
    started = monotonic()
    run = CompletedRun(args.bestaande_run)
    if args.uitvoer is None:
        preview = reserve_scenario(run.path / "bovenstrooms")
        output = Path(preview["path"]) / AREA_FILE
        name = preview["name"]
    else:
        output = args.uitvoer.resolve()
        name = output.parent.name
    _check_destination(output, run)
    output.parent.mkdir(parents=True, exist_ok=True)
    log = output.with_name(LOG_FILE)
    with production_lock(output.parent):
        info = _check_destination(output, run)
        captured = os.environ.get("WATERLAGEN_CONSOLE_LOG")
        display_log = Path(captured).resolve() == log if captured else False
        with (
            log_context("bovenstrooms")
            if display_log
            else run_log(output.parent, filename=LOG_FILE)
        ):
            if not display_log:
                logger.info(
                    "Commando: %s",
                    format_command(["pixi", "run", "bovenstrooms", *sys.argv[1:]]),
                )
            points, blocked = read_analysis_classifications(
                run,
                args.inlaten,
                inherit=not args.zonder_inlaten,
                layer=args.classificatielaag,
                field=args.classificatieveld,
            )
            all_weirs = args.waterdoelen == ALL_WEIRS
            excluded = None
            if all_weirs:
                saved_goals = output.with_name(GOALS_FILE)
                previous = (
                    read_file(saved_goals, layer="doelen")
                    if info and info.get("alle_stuwen") and saved_goals.is_file()
                    else None
                )
                selection = select_weirs(run, blocked, previous_goals=previous)
                goals, excluded = selection.goals, selection.excluded
                logger.info(
                    "%d HyDAMO-stuwen als waterdoel. %d overgeslagen.",
                    goals.doel_id.nunique() if not goals.empty else 0,
                    len(excluded),
                )
            else:
                goals = read_file(Path(args.waterdoelen), layer="doelen")
            metadata = scenario_metadata(
                run,
                output,
                name=info["scenario"] if info else name,
                edition=str(info["uitvoering"]) if info else "1",
                all_weirs=all_weirs,
            )
            metadata.update(
                met_waterlopen=args.met_waterlopen, met_deelvlakken=args.met_deelvlakken
            )
            if goals.empty:
                if all_weirs and info is None:
                    write_control(output.with_name(CONTROL_FILE), metadata, excluded)
                raise ValueError("Geen bruikbare waterdoelen voor deze analyse.")
            logger.info("Bereid de doelcellen voor.")
            goals = resolve_goals(run, goals)
            saved_inlets = (
                output.with_name(BASIS_BESTAND)
                if args.inlaten is not None and points is not None and not points.empty
                else None
            )
            replay = analysis_arguments(
                run.path,
                ALL_WEIRS if all_weirs else output.with_name(GOALS_FILE),
                saved_inlets,
                inherit=not args.zonder_inlaten and args.inlaten is None,
                include_waterways=args.met_waterlopen,
                include_parts=args.met_deelvlakken,
            )
            project = Path(__file__).resolve().parents[2]
            script = scenario_script(
                format_command([*replay, "--uitvoer", output]), project, goals, excluded
            )
            save_scenario_files(
                output.parent, script, goals, points, metadata, excluded
            )
            return calculate_areas(
                run,
                goals,
                points,
                blocked,
                output,
                include_waterways=args.met_waterlopen,
                include_parts=args.met_deelvlakken,
                started=started,
            )


def cli() -> None:
    """Verwerk bovenstroomse opties los van de basisproductie."""
    parser = _parser()
    args = parser.parse_args()
    if args.inlaten is None and (
        args.classificatielaag is not None or args.classificatieveld is not None
    ):
        parser.error(
            "Gebruik --classificatielaag of --classificatieveld samen met --inlaten."
        )
    with production_logging():
        try:
            path = _run(args)
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            parser.exit(1, f"Analyse gestopt: {error}\n")
        print(f"Potentieel bovenstrooms afvoergebied: {path}")


if __name__ == "__main__":
    cli()
