"""Produceer afwateringseenheden voor een gedeeld invoergebied."""

from pathlib import Path
import sys

if __name__ == "__main__":
    from _datastore_select import select_datastore

    select_datastore()

from waterlagen._cli import production_parser, run_cli
from waterlagen.areas import area_authority_codes
from waterlagen.afwateringseenheden import read_brandlagen_config
from waterlagen.afwateringseenheden._resampling import DEM_RESAMPLING_METHODS
from waterlagen.afwateringseenheden.productie import main
from waterlagen.afwateringseenheden.sources import validate_authority_options
from waterlagen.rijkswateren.download import RIJKSWATEREN_URL


def _config(arguments: dict) -> dict:
    for name in (
        "bestaande_run",
        "bovenstrooms_gebied",
        "kunstwerkclassificaties",
        "analyse_uitvoer",
        "zonder_basisclassificaties",
    ):
        arguments.pop(name, None)
    area = arguments["area"]
    code = ",".join(area_authority_codes(area)) or None
    validate_authority_options(
        code,
        arguments["overige_waterschappen"],
        arguments["eigen_hydamo"],
        arguments["met_rijkswateren"],
    )
    classification_options = (
        "inlaten_doorlaten",
        "classificatielaag",
        "classificatieveld",
    )
    provided = [arguments.get(name) is not None for name in classification_options]
    if any(provided) and not all(provided):
        raise ValueError(
            "--inlaten-doorlaten, --classificatielaag en --classificatieveld horen bij elkaar"
        )
    path = arguments.pop("brandlagen_config")
    if path is not None:
        try:
            arguments["brandlagen"] = read_brandlagen_config(path)
        except (OSError, TypeError) as error:
            raise ValueError(
                f"Kan brandlagen-configuratie {path} niet lezen: {error}"
            ) from error
    return arguments


def cli() -> None:
    """Run the area production with the shared CLI contract."""
    parser = production_parser(__doc__, workers=True)
    parser.add_argument(
        "--overige-waterschappen",
        action="store_true",
        help="Ook overige waterschappen als doelen; vereist een waterschapscode",
    )
    parser.add_argument(
        "--met-rijkswateren",
        action="store_true",
        help="Neem Rijkswateren mee als afwateringsdoel bij een waterschapselectie",
    )
    parser.add_argument(
        "--eigen-hydamo",
        type=Path,
        help="GeoPackage ter vervanging van hydroobject, gemaal, stuw en duikersifonhevel van alle gekozen waterschappen",
    )
    parser.add_argument(
        "--rijkswateren-url",
        default=RIJKSWATEREN_URL,
        help="Openbare Rijkswateren-share of directe GeoPackage-URL",
    )
    parser.add_argument(
        "--brandlagen-config",
        type=Path,
        help="TOML met optionele brandlagen, laagdefaults en globale defaults",
    )
    parser.add_argument(
        "--duiker-tolerance",
        type=float,
        default=0.5,
        help="Maximale koppelafstand per duikeruiteinde in meters (0.5)",
    )
    parser.add_argument(
        "--max-aansluitlengte",
        type=float,
        default=None,
        help="Maximale lengte van directe aansluitstukken zonder afwateringsdoel",
    )
    parser.add_argument(
        "--max-complex-routelengte",
        type=float,
        default=100.0,
        help="Maximale volledige parallelle route met eigen kunstwerk zonder doel (100 m; 0 uit)",
    )
    parser.add_argument(
        "--dem-resampling",
        choices=DEM_RESAMPLING_METHODS,
        default="min",
        help="DEM-resampling naar het rekenraster (standaard: min)",
    )
    parser.add_argument(
        "--inlaten-doorlaten",
        type=Path,
        help="Optioneel GeoPackage met classificatiepunten voor de basisproductie",
    )
    parser.add_argument("--classificatielaag", help="Puntenlaag in --inlaten-doorlaten")
    parser.add_argument(
        "--classificatieveld",
        help="Attribuut met Inlaat, Doorlaat of Uitlaat in de puntenlaag",
    )
    goal_flags = ("--waterdoelen", "--bovenstrooms-gebied")
    goal_help = "GeoPackage met de laag doelen voor de bovenstroomse analyse"
    parser.add_argument(
        *goal_flags,
        dest="bovenstrooms_gebied",
        type=Path,
        metavar="BESTAND",
        help=goal_help,
    )
    inlet_flags = ("--inlaten", "--kunstwerkclassificaties")
    inlet_help = "GeoPackage met inlaten, doorlaten en uitlaten voor deze analyse"
    no_base_flags = ("--zonder-inlaten", "--zonder-basisclassificaties")
    no_base_help = "Gebruik de opgeslagen inlaten van de basisrun niet"
    parser.add_argument(
        *inlet_flags,
        dest="kunstwerkclassificaties",
        type=Path,
        metavar="BESTAND",
        help=inlet_help,
    )
    parser.add_argument(
        *no_base_flags,
        dest="zonder_basisclassificaties",
        action="store_true",
        help=no_base_help,
    )
    run_flag = "--bestaande-run"
    run_help = "Map van een voltooide afwateringseenhedenrun"
    parser.add_argument(run_flag, type=Path, help=run_help)
    output_flags = ("--uitvoer", "--analyse-uitvoer")
    output_help = "Nieuw GeoPackage voor het berekende afvoergebied"
    parser.add_argument(
        *output_flags,
        dest="analyse_uitvoer",
        type=Path,
        metavar="BESTAND",
        help=output_help,
    )
    area_only_flag = "--alleen-afvoergebieden"
    area_only_help = "Bewaar per doel het afvoergebied en de doelcellen"
    analysis_flags = {
        run_flag,
        *goal_flags,
        *output_flags,
        *inlet_flags,
        *no_base_flags,
        area_only_flag,
    }
    if any(arg.split("=")[0] in analysis_flags for arg in sys.argv[1:]):
        import argparse

        from waterlagen._run_logging import production_logging
        from waterlagen.afwateringseenheden.upstream import analyze

        analysis = argparse.ArgumentParser(
            description="Bovenstrooms afvoergebied op een bestaande run",
            allow_abbrev=False,
        )
        analysis.add_argument(
            *goal_flags,
            dest="bovenstrooms_gebied",
            type=Path,
            metavar="BESTAND",
            help=goal_help,
            required=True,
        )
        overrides = analysis.add_mutually_exclusive_group()
        overrides.add_argument(
            *inlet_flags,
            dest="kunstwerkclassificaties",
            type=Path,
            metavar="BESTAND",
            help=inlet_help,
        )
        overrides.add_argument(
            *no_base_flags,
            dest="zonder_basisclassificaties",
            action="store_true",
            help=no_base_help,
        )
        analysis.add_argument(
            "--classificatielaag",
            help="Puntenlaag in --inlaten (standaard: kunstwerkclassificaties)",
        )
        analysis.add_argument(
            "--classificatieveld",
            help="Veld met de afvoerklasse (standaard: classificatie)",
        )
        analysis.add_argument(run_flag, type=Path, help=run_help, required=True)
        analysis.add_argument(
            *output_flags,
            dest="analyse_uitvoer",
            type=Path,
            metavar="BESTAND",
            help=output_help,
        )
        analysis.add_argument(area_only_flag, action="store_true", help=area_only_help)
        args = analysis.parse_args()
        extra = (
            {"inherit_classifications": False}
            if args.zonder_basisclassificaties
            else {}
        )
        if args.alleen_afvoergebieden:
            extra["areas_only"] = True
        with production_logging(debug=False):
            try:
                path = analyze(
                    args.bestaande_run,
                    args.bovenstrooms_gebied,
                    args.kunstwerkclassificaties,
                    args.analyse_uitvoer,
                    classification_layer=args.classificatielaag,
                    classification_field=args.classificatieveld,
                    **extra,
                )
            except (OSError, ValueError, KeyError) as error:
                analysis.exit(1, f"Analyse gestopt: {error}\n")
            print(f"Potentieel bovenstrooms afvoergebied: {path}")
        return
    run_cli(parser, main, transform=_config)


if __name__ == "__main__":
    cli()
