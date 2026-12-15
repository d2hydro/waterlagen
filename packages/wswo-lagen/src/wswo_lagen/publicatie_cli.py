"""Voer de twee WSWO-publicatieopdrachten uit vanuit de terminal."""

import argparse
import json
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from wswo_lagen.publicatie import maak_publicatie, verifieer_publicatie
from wswo_lagen.publication_report import PublicationResult

MAAK = "maak-publicatie"
VERIFIEER = "verifieer-publicatie"
OPDRACHTEN = (MAAK, VERIFIEER)
JSON_RAPPORT = "JSON-rapport: "
RESULT_TOKEN_ENV = "WSWO_RUNMAKER_RESULT_TOKEN"
RESULT_PREFIX = "WSWO-RUNMAKER-RESULT "


class _EenKeer(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None) -> None:
        if hasattr(namespace, self.dest):
            raise argparse.ArgumentError(self, "optie staat dubbel")
        setattr(namespace, self.dest, values)


class _RunfileParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise ValueError(f"Ongeldige publicatieopdracht: {message}")


def publicatieparser(
    opdracht: str, *, runfile: bool = False
) -> argparse.ArgumentParser:
    """Bied dezelfde argumenten aan de terminal en aan het geopende runscript."""
    parser_type = _RunfileParser if runfile else argparse.ArgumentParser
    parser = parser_type(
        prog=opdracht,
        allow_abbrev=False,
        argument_default=argparse.SUPPRESS,
        add_help=not runfile,
    )
    if opdracht == MAAK:
        parser.description = (
            "Maak een lokaal WSWO-publicatiepakket uit een afgeronde landelijke run."
        )
        parser.add_argument(
            "--run",
            type=Path,
            action=_EenKeer,
            required=True,
            help="Afgeronde landelijke runmap",
        )
        parser.add_argument(
            "--datastore",
            type=Path,
            action=_EenKeer,
            required=True,
            help="Intern datastoreprofiel",
        )
        parser.add_argument(
            "--config",
            type=Path,
            action=_EenKeer,
            required=True,
            help="Publicatieconfiguratie (TOML)",
        )
        parser.add_argument(
            "--versie",
            action=_EenKeer,
            required=True,
            help="Datasetversie (YYYY.MM.revisie)",
        )
        parser.add_argument(
            "--datum",
            action=_EenKeer,
            help="Publicatiedatum (YYYY-MM-DD), standaard vandaag",
        )
        parser.add_argument(
            "--toelichting", action=_EenKeer, required=True, help="Versietoelichting"
        )
        parser.add_argument(
            "--uitvoer",
            type=Path,
            action=_EenKeer,
            required=True,
            help="Uitvoermap boven de laag- en versiemap",
        )
    elif opdracht == VERIFIEER:
        parser.description = "Verifieer een bestaand WSWO-publicatiepakket offline."
        parser.add_argument("pakket", type=Path, help="Bestaande versiemap")
        parser.add_argument(
            "--datastore",
            type=Path,
            action=_EenKeer,
            help="Profiel voor aanvullende interne controles",
        )
    else:
        raise ValueError(f"Onbekende publicatieopdracht: {opdracht}")
    return parser


def _show_result(result: PublicationResult) -> int:
    print(f"Oordeel: {result.report.verdict}", flush=True)
    for finding in result.report.findings:
        location = f" ({finding.location})" if finding.location else ""
        print(
            f"{finding.severity.capitalize()} · {finding.status}{location}: {finding.message}"
        )
        if finding.recovery:
            print(f"  Herstel: {finding.recovery}")
    if result.package is not None:
        print(f"Pakket: {result.package}")
    print(f"HTML-rapport: {result.html_report}")
    print(JSON_RAPPORT + str(result.json_report), flush=True)
    if token := os.getenv(RESULT_TOKEN_ENV):
        payload = {
            "report": result.report.model_dump(mode="json"),
            "json_report": str(result.json_report),
            "html_report": str(result.html_report),
            "package": str(result.package) if result.package is not None else None,
        }
        print(RESULT_PREFIX + token + " " + json.dumps(payload), flush=True)
    return int(result.report.verdict == "geblokkeerd")


def _run(opdracht: str, arguments: Sequence[str] | None = None) -> int:
    values = vars(publicatieparser(opdracht).parse_args(arguments))
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        result = (
            maak_publicatie(**values)
            if opdracht == MAAK
            else verifieer_publicatie(**values)
        )
    except (ValueError, OSError) as error:
        print(f"Publicatieopdracht gestopt: {error}", file=sys.stderr)
        return 1
    return _show_result(result)


def maak_cli() -> int:
    """Start maak-publicatie vanuit een geïnstalleerde distributie."""
    return _run(MAAK)


def verifieer_cli() -> int:
    """Start verifieer-publicatie vanuit een geïnstalleerde distributie."""
    return _run(VERIFIEER)


def main(arguments: Sequence[str] | None = None) -> int:
    """Start dezelfde opdrachten vanuit Pixi."""
    words = list(sys.argv[1:] if arguments is None else arguments)
    if not words or words[0] not in OPDRACHTEN:
        print("Kies maak-publicatie of verifieer-publicatie.", file=sys.stderr)
        return 2
    return _run(words[0], words[1:])


if __name__ == "__main__":
    raise SystemExit(main())
