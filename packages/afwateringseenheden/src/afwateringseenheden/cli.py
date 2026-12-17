"""Produceer afwateringseenheden voor een gedeeld invoergebied."""

import sys
from collections.abc import Sequence
from pathlib import Path

from waterlagen._cli import production_parser, run_cli
from waterlagen.areas import area_authority_codes
from waterlagen.rijkswateren.download import RIJKSWATEREN_URL

from afwateringseenheden import BrandlagenConfig, productie
from afwateringseenheden._resampling import DEM_RESAMPLING_METHODS
from afwateringseenheden.sources import validate_authority_options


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
    if arguments.get("ahn_version") in {"4", "5", "6"}:
        arguments["ahn_version"] = int(arguments["ahn_version"])
    code = ",".join(area_authority_codes(area)) or None
    validate_authority_options(
        code,
        arguments["overige_waterschappen"],
        arguments["eigen_hydamo"],
        arguments["met_rijkswateren"],
    )
    if (
        arguments["extra_afwateringsdoelen_laag"]
        and not arguments["extra_afwateringsdoelen"]
    ):
        raise ValueError(
            "--extra-afwateringsdoelen-laag vereist --extra-afwateringsdoelen."
        )
    return arguments


def cli(
    argv: Sequence[str] | None = None,
    *,
    brandlagen: BrandlagenConfig | None = None,
    runmaker: bool = False,
    runmaker_revision: str | None = None,
) -> None:
    """Run the area production with the shared CLI contract."""
    argv = sys.argv[1:] if argv is None else argv
    parser = production_parser(__doc__, workers=True)
    if any(arg.split("=", 1)[0] == "--brandlagen-config" for arg in argv):
        parser.error(
            "--brandlagen-config is vervallen. Stel brandlagen in bij Extra waterlopen "
            "en duikers in de Runmaker en gebruik de opgeslagen run of het geëxporteerde runscript."
        )
    parser.add_argument(
        "--ahn-version",
        choices=("latest", "4", "5", "6"),
        help="Hoogtebron (standaard voor een nieuwe run: nieuwste per kilometerblad)",
    )
    parser.add_argument(
        "--overige-waterschappen",
        action="store_true",
        help="Ook overige waterschappen als doelen; vereist een waterschapscode",
    )
    parser.add_argument(
        "--met-rijkswateren",
        action="store_true",
        help="Neem primaire Rijkswateren mee als afwateringsdoel; vereist een waterschapscode",
    )
    parser.add_argument(
        "--eigen-hydamo",
        type=Path,
        help="GeoPackage ter vervanging van hydroobject, gemaal, stuw en duikersifonhevel van alle gekozen waterschappen",
    )
    parser.add_argument(
        "--extra-afwateringsdoelen",
        type=Path,
        metavar="GEOPACKAGE",
        help="Punten die de dichtstbijzijnde primaire waterloop binnen 2 m splitsen",
    )
    parser.add_argument(
        "--extra-afwateringsdoelen-laag",
        metavar="LAAG",
        help="Puntenlaag in het GeoPackage; vereist als het bestand meerdere lagen bevat",
    )
    parser.add_argument(
        "--rijkswateren-url",
        default=RIJKSWATEREN_URL,
        help="Openbare Rijkswateren-share of directe GeoPackage-URL",
    )
    parser.add_argument(
        "--duiker-tolerance",
        type=float,
        default=0.5,
        help="Maximale koppelafstand per duikeruiteinde in meters (0.5)",
    )
    parser.add_argument(
        "--waterloop-snapafstand",
        type=float,
        metavar="M",
        help="Maximaal gat tussen vrije primaire waterloopeinden (standaard 2 m; 0 schakelt deze reparatie uit)",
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
        help="Verouderd. Geef het GeoPackage op bij de analyse.",
    )
    parser.add_argument("--classificatielaag", help="Verouderd voor de basisrun.")
    parser.add_argument(
        "--classificatieveld",
        help="Verouderd voor de basisrun.",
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
    if any(arg.split("=")[0] in analysis_flags for arg in argv):
        import argparse

        from waterlagen._run_logging import production_logging

        from afwateringseenheden.upstream import analyze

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
        args = analysis.parse_args(argv)
        with production_logging(namespaces=("afwateringseenheden",)):
            try:
                path = analyze(
                    args.bestaande_run,
                    args.bovenstrooms_gebied,
                    args.kunstwerkclassificaties,
                    args.analyse_uitvoer,
                    classification_layer=args.classificatielaag,
                    classification_field=args.classificatieveld,
                    inherit_classifications=not args.zonder_basisclassificaties,
                    areas_only=args.alleen_afvoergebieden,
                )
            except (OSError, ValueError, KeyError) as error:
                analysis.exit(1, f"Analyse gestopt: {error}\n")
            print(f"Potentieel bovenstrooms afvoergebied: {path}")
        return

    def production_config(arguments: dict) -> dict:
        if brandlagen is not None:
            arguments["brandlagen"] = brandlagen
        if runmaker:
            arguments["_runmaker"] = True
        if runmaker_revision is not None:
            arguments["_runmaker_revision"] = runmaker_revision
        return _config(arguments)

    run_cli(
        parser,
        productie.main,
        argv,
        transform=production_config,
        log_namespaces=("afwateringseenheden",),
        terminal_steps=True,
    )


if __name__ == "__main__":
    cli()
