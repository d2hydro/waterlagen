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
        code, arguments["overige_waterschappen"], arguments["eigen_hydamo"]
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
    no_base_flag = "--zonder-basisclassificaties"
    no_base_help = "Analyseer zonder de inlaten en doorlaten uit de basisrun"
    parser.add_argument(no_base_flag, action="store_true", help=no_base_help)
    options = {
        "--bestaande-run": "Map van een voltooide afwateringseenhedenrun",
        "--bovenstrooms-gebied": "GeoPackage met de laag doelen",
        "--kunstwerkclassificaties": "Optioneel GeoPackage met inlaten en doorlaten",
        "--analyse-uitvoer": "Nieuw resultaat-GeoPackage",
    }
    for flag, help_text in options.items():
        parser.add_argument(flag, type=Path, help=help_text)
    analysis_flags = {*options, no_base_flag}
    if any(arg.split("=")[0] in analysis_flags for arg in sys.argv[1:]):
        import argparse

        from waterlagen._run_logging import production_logging
        from waterlagen.afwateringseenheden.upstream import analyze

        analysis = argparse.ArgumentParser(
            description="Bovenstrooms afvoergebied op een bestaande run",
            allow_abbrev=False,
        )
        overrides = analysis.add_mutually_exclusive_group()
        overrides.add_argument(
            "--kunstwerkclassificaties",
            type=Path,
            help=options["--kunstwerkclassificaties"],
        )
        overrides.add_argument(no_base_flag, action="store_true", help=no_base_help)
        for flag, help_text in options.items():
            if flag == "--kunstwerkclassificaties":
                continue
            analysis.add_argument(
                flag,
                type=Path,
                help=help_text,
                required=flag in ("--bestaande-run", "--bovenstrooms-gebied"),
            )
        args = analysis.parse_args()
        inheritance = (
            {"inherit_classifications": False}
            if args.zonder_basisclassificaties
            else {}
        )
        with production_logging(debug=False):
            try:
                path = analyze(
                    args.bestaande_run,
                    args.bovenstrooms_gebied,
                    args.kunstwerkclassificaties,
                    args.analyse_uitvoer,
                    **inheritance,
                )
            except (OSError, ValueError, KeyError) as error:
                analysis.exit(1, f"Analyse gestopt: {error}\n")
            print(f"Potentieel bovenstrooms afvoergebied: {path}")
        return
    run_cli(parser, main, transform=_config)


if __name__ == "__main__":
    cli()
