"""Bereken afwateringsdeelgebieden op een zelfstandig afwateringsmodel."""

import argparse
from pathlib import Path

from waterlagen._run_logging import log_context, production_logging
from waterlagen.logger import get_logger

from .subareas import calculate_subareas
from .upstream_scenario import ALL_WEIRS


def main() -> None:
    """Start de analyse zonder scenario of rasterbestanden."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--bestaande-run",
        required=True,
        type=Path,
        help="Zelfstandig model of map van een basisrun",
    )
    parser.add_argument(
        "--waterdoelen",
        default=ALL_WEIRS,
        metavar="BESTAND|alle-stuwen",
        help="Eigen GeoPackage met punten of alle-stuwen (standaard)",
    )
    parser.add_argument("--puntenlaag", help="Naam van de puntenlaag in het GeoPackage")
    parser.add_argument(
        "--uitvoer",
        type=Path,
        help="Nieuw resultaat-GeoPackage met controle.gpkg ernaast",
    )
    args = parser.parse_args()
    with (
        production_logging(namespaces=("afwateringseenheden",)),
        log_context("deelgebieden"),
    ):
        try:
            calculate_subareas(
                args.bestaande_run,
                args.waterdoelen,
                layer=args.puntenlaag,
                output=args.uitvoer,
            )
        except (OSError, ValueError, RuntimeError) as error:
            get_logger(__name__).error("Analyse gestopt: %s", error)
            raise SystemExit(1) from error


if __name__ == "__main__":
    main()
