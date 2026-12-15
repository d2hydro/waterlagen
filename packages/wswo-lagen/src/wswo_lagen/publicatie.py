"""Maak en verifieer lokale WSWO-publicatiepakketten."""

import re
from datetime import date, datetime, timezone
from pathlib import Path

from pydantic import TypeAdapter

from waterlagen.datastore import DataStore
from wswo_lagen._publication_paths import plain_path, preflight_report_location
from wswo_lagen.publication_config import Dataset, load_publication_config
from wswo_lagen.publication_inventory import (
    LAYER_DIRECTORIES,
    PUBLICATION_VERSION_PATTERN,
)
from wswo_lagen.publication_package import assemble_publication
from wswo_lagen.publication_provenance import read_publication_json
from wswo_lagen.publication_report import (
    PublicationFinding,
    PublicationResult,
    build_publication_report,
    expose_publication_reports,
    finding_status,
    publication_reports_root,
    reserve_reports,
    write_publication_reports,
)
from wswo_lagen.publication_verification import verify_publication


def publicatiedatum(datum: str | None = None) -> date:
    """Lees een ISO-kalenderdatum of gebruik de lokale dag van uitvoering."""
    if datum is None:
        return date.today()
    try:
        parsed = date.fromisoformat(datum)
        if parsed.isoformat() == datum:
            return parsed
    except ValueError:
        pass
    raise ValueError("Gebruik een geldige publicatiedatum (YYYY-MM-DD).")


def publicatieversie(versie: str) -> str:
    """Controleer de vorm YYYY.MM.revisie van de datasetversie."""
    if not re.fullmatch(PUBLICATION_VERSION_PATTERN, versie):
        raise ValueError(
            "Gebruik voor de datasetversie YYYY.MM.revisie, bijvoorbeeld 2026.12.0."
        )
    return versie


def publicatielaag(run: Path) -> Dataset:
    """Herken een WSWO-laag uit het manifest van een afgeronde landelijke run."""
    manifest = plain_path(run / "run.json")
    if not manifest.is_file():
        raise FileNotFoundError(f"run.json ontbreekt in {run}.")
    data = read_publication_json(manifest)
    if (
        not isinstance(data, dict)
        or data.get("status") != "complete"
        or data.get("scope") != "nederland"
    ):
        raise ValueError("Kies een afgeronde landelijke productierun.")
    try:
        return TypeAdapter(Dataset).validate_python(data.get("dataset"))
    except ValueError:
        raise ValueError("De run bevat geen herkenbare WSWO-basislaag.") from None


def stel_publicatieversie_voor(uitvoer: Path, laag: Dataset, datum: date) -> str:
    """Stel de volgende revisie voor binnen de laag en publicatiemaand."""
    prefix = f"{datum.year:04d}.{datum.month:02d}."
    parent = uitvoer / LAYER_DIRECTORIES[laag]
    revisions = (
        (
            int(item.name.removeprefix(prefix))
            for item in parent.iterdir()
            if item.name.startswith(prefix)
            and re.fullmatch(PUBLICATION_VERSION_PATTERN, item.name)
        )
        if parent.is_dir()
        else ()
    )
    return prefix + str(max(revisions, default=-1) + 1)


def maak_publicatie(
    *,
    run: Path,
    datastore: Path,
    config: Path,
    versie: str,
    toelichting: str,
    uitvoer: Path,
    datum: str | None = None,
) -> PublicationResult:
    """Maak een gecontroleerd pakket uit een afgeronde landelijke run.

    Parameters
    ----------
    run, datastore, config, uitvoer : pathlib.Path
        Runmap, expliciet profielbestand, publicatieconfiguratie en uitvoerroot.
    versie, toelichting : str
        Datasetversie in de vorm ``YYYY.MM.revisie`` en versietoelichting.
    datum : str, optional
        Publicatiedatum als ``YYYY-MM-DD``. Standaard vandaag.

    Returns
    -------
    PublicationResult
        Oordeel, rapportpaden en bij vrijgave de definitieve pakketmap.
    """
    started = datetime.now(timezone.utc)
    try:
        recovery = "Controleer de versie, publicatiedatum en toelichting."
        issued = publicatiedatum(datum)
        publicatieversie(versie)
        if not toelichting.strip():
            raise ValueError("Vul een versietoelichting in.")
        recovery = "Kies het leesbare interne datastoreprofiel met het bronarchief en releasebestanden."
        profile = plain_path(datastore)
        if not profile.is_file():
            raise FileNotFoundError(f"Datastorebestand ontbreekt: {profile}")
        profile.read_text(encoding="utf-8-sig")
        store = DataStore(_env_file=profile)
        recovery = "Kies een leesbaar en geldig publicatieconfiguratiebestand (TOML)."
        settings = load_publication_config(plain_path(config))
    except (ValueError, OSError) as error:
        reports, _ = preflight_report_location(publication_reports_root(), run)
        attempt = reserve_reports(reports)
        finding = PublicationFinding(
            code="invoer",
            status=finding_status(error),
            severity="blokkade",
            message=str(error),
            recovery=recovery,
        )
        report = build_publication_report(
            "samenstellen", started, uitvoer, [finding], checks_complete=False
        )
        return expose_publication_reports(write_publication_reports(attempt, report))
    return assemble_publication(
        run,
        store,
        settings,
        uitvoer,
        version=versie,
        issued=issued,
        version_notes=toelichting,
    )


def verifieer_publicatie(
    pakket: Path, *, datastore: Path | None = None
) -> PublicationResult:
    """Verifieer een pakket openbaar of met een expliciet intern profiel.

    Parameters
    ----------
    pakket : pathlib.Path
        Versiemap met de definitieve publicatiebestanden.
    datastore : pathlib.Path, optional
        Profiel voor aanvullende controles van bronnen en releases.

    Returns
    -------
    PublicationResult
        Oordeel en de paden van de openbare of interne controlerapporten.
    """
    return verify_publication(pakket, datastore_profile=datastore)
