"""Verifieer bestaande WSWO-publicaties openbaar of met expliciet bronbewijs."""

from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from pydantic import TypeAdapter

from waterlagen.datastore import DataStore
from waterlagen.logger import get_logger
from waterlagen.software_provenance import check_release_references
from waterlagen.source_provenance import (
    SourceFile,
    archive_directory,
    resolve_source_file,
)
from wswo_lagen._publication_paths import plain_path, preflight_report_location
from wswo_lagen.publication_package import (
    check_publication_package,
    publication_quality_warnings,
)
from wswo_lagen.publication_provenance import PublicationProvenance
from wswo_lagen.publication_report import (
    PublicationFinding,
    PublicationResult,
    build_publication_report,
    expose_publication_reports,
    finding_status,
    report_check,
    publication_reports_root,
    reserve_reports,
    write_publication_reports,
)

logger = get_logger(__name__)
_SOURCE_GROUPS = TypeAdapter(dict[str, dict[str, SourceFile]])
_PUBLIC_CHECKS = {
    "pakketidentiteit": "PROVENANCE.json",
    "inventaris": ".",
    "checksums": "SHA256SUMS.txt",
    "publicatiemetadata": "METADATA.jsonld, PROVENANCE.json en RIGHTS.txt",
    "toelichting": "README.md",
    "geobestand": ".",
    "kwaliteit": "controle.gpkg",
}


def _source_roles(source: SourceFile, role: str) -> Iterator[tuple[str, SourceFile]]:
    yield role, source
    for key, parent in source.parents.items():
        yield from _source_roles(parent, f"{role}/{key}")


def _check_sources(
    store: DataStore,
    provenance: PublicationProvenance,
    findings: list[PublicationFinding],
) -> None:
    groups = _SOURCE_GROUPS.validate_python(provenance.source_files)
    archive = archive_directory(store)
    cached: dict[str, Path | OSError | ValueError] = {}
    for group, files in groups.items():
        for role, record in files.items():
            for label, source in _source_roles(record, f"{group}/{role}"):
                reference = source.reference
                if reference is None:
                    continue
                digest = reference.sha256
                if digest not in cached:
                    try:
                        cached[digest] = resolve_source_file(store, reference)
                    except (OSError, ValueError) as error:
                        cached[digest] = error
                result = cached[digest]
                if isinstance(result, Path):
                    findings.append(
                        PublicationFinding(
                            code="bronbestand",
                            status="geldig",
                            message=f"{label}: SHA-256 klopt.",
                            location=str(result),
                        )
                    )
                else:
                    findings.append(
                        PublicationFinding(
                            code="bronbestand",
                            status=finding_status(result),
                            severity="blokkade",
                            message=f"{label}: {result}",
                            location=str(archive / digest[:2] / digest),
                            recovery="Zet het oorspronkelijke bestand met precies deze SHA-256 terug in het geselecteerde bronarchief.",
                        )
                    )


def _check_releases(
    store: DataStore,
    provenance: PublicationProvenance,
    findings: list[PublicationFinding],
) -> None:
    for label, location, error in check_release_references(store, provenance.software):
        if error is None:
            findings.append(
                PublicationFinding(
                    code="releasebestand",
                    status="geldig",
                    message=f"{label}: officiële releasereferentie klopt.",
                    location=str(location),
                )
            )
        else:
            findings.append(
                PublicationFinding(
                    code="releasebestand",
                    status=finding_status(error),
                    severity="blokkade",
                    message=f"{label}: {error}",
                    location=str(location),
                    recovery="Herstel de officiële wheel of productiezip en het bijbehorende releasemanifest in de gekozen datastore.",
                )
            )


def _describe_internal_limit(findings: list[PublicationFinding], recovery: str) -> None:
    for code, message in (
        ("bronbestand", "De oorspronkelijke bronbestanden zijn niet gecontroleerd."),
        ("releasebestand", "De officiële releasebestanden zijn niet gecontroleerd."),
    ):
        findings.append(
            PublicationFinding(
                code=code,
                status="niet controleerbaar",
                location="PROVENANCE.json",
                message=message,
                recovery=recovery,
            )
        )


def verify_publication(
    directory: Path,
    *,
    datastore_profile: Path | None = None,
    reports_root: Path | None = None,
) -> PublicationResult:
    """Controleer een bestaand pakket offline en schrijf beide controlerapporten.

    Parameters
    ----------
    directory : pathlib.Path
        Map met de pakketbestanden. Een oorspronkelijke runmap is niet vereist.
    datastore_profile : pathlib.Path, optional
        Expliciet gekozen profielbestand voor de aanvullende interne controle.
        Zonder dit argument wordt uitsluitend de openbare controle uitgevoerd.
    reports_root : pathlib.Path, optional
        Afzonderlijke rapportmap. Standaard de persoonlijke Waterlagen-map.

    Returns
    -------
    PublicationResult
        Oordeel, bevindingen en paden naar het JSON- en HTML-rapport.
    """
    started = datetime.now(timezone.utc)
    reports, selection = preflight_report_location(
        reports_root or publication_reports_root(), directory
    )
    attempt = reserve_reports(reports)
    findings: list[PublicationFinding] = []
    provenance = None
    logger.info("Openbare publicatiecontrole uitvoeren voor %s", directory)
    try:
        if not isinstance(selection, Path):
            raise selection
        provenance = check_publication_package(
            selection, findings=findings, check_location=True
        )
    except (Exception, KeyboardInterrupt) as error:
        if not findings or findings[-1].severity != "blokkade":
            findings.append(
                PublicationFinding(
                    code="pakketcontrole",
                    status=finding_status(error),
                    severity="blokkade",
                    message=str(error) or "De controle is afgebroken.",
                    location=str(directory),
                    recovery="Kies een leesbaar en volledig pakket buiten de rapportmap.",
                )
            )
    if provenance is None:
        completed = {item.code for item in findings}
        findings.extend(
            PublicationFinding(
                code=code,
                status="niet controleerbaar",
                message="Een eerdere blokkade verhindert deze controle.",
                location=location,
                recovery="Herstel de gemelde blokkade en verifieer het pakket opnieuw.",
            )
            for code, location in _PUBLIC_CHECKS.items()
            if code not in completed
        )
    else:
        findings.extend(publication_quality_warnings(provenance.quality))
    if provenance is None:
        _describe_internal_limit(findings, "Herstel eerst het openbare pakketbewijs.")
    elif datastore_profile is None:
        _describe_internal_limit(
            findings,
            "Herhaal de controle met het expliciet gekozen interne datastoreprofiel.",
        )
    else:
        logger.info("Intern bron- en releasebewijs controleren voor %s", directory)
        start = len(findings)
        try:
            with report_check(
                findings,
                "datastore",
                str(datastore_profile),
                "Het gekozen datastoreprofiel is geladen.",
                "Kies het bestaande profiel met het bronarchief en de officiële releasebestanden.",
            ):
                profile = plain_path(datastore_profile)
                if not profile.is_file():
                    raise FileNotFoundError(f"Datastorebestand ontbreekt: {profile}")
                store = DataStore(_env_file=profile)
        except (Exception, KeyboardInterrupt) as error:
            if len(findings) == start:
                findings.append(
                    PublicationFinding(
                        code="interne_controle",
                        status=finding_status(error),
                        severity="blokkade",
                        message=str(error) or "De interne controle is afgebroken.",
                        location=str(datastore_profile),
                        recovery="Controleer het gekozen profiel en de bijbehorende bewijsbestanden.",
                    )
                )
            _describe_internal_limit(
                findings, "Kies eerst een leesbaar intern datastoreprofiel."
            )
        else:
            try:
                _check_sources(store, provenance, findings)
                _check_releases(store, provenance, findings)
            except Exception as error:
                findings.append(
                    PublicationFinding(
                        code="interne_controle",
                        status=finding_status(error),
                        severity="blokkade",
                        message=str(error),
                        location=str(datastore_profile),
                        recovery="Controleer het gekozen profiel en de bijbehorende bewijsbestanden.",
                    )
                )
            except KeyboardInterrupt:
                findings.append(
                    PublicationFinding(
                        code="interne_controle",
                        status="niet controleerbaar",
                        severity="blokkade",
                        message="De interne controle is afgebroken.",
                        location=str(datastore_profile),
                        recovery="Start de interne controle opnieuw.",
                    )
                )
    findings.append(
        PublicationFinding(
            code="authenticiteit",
            status="niet controleerbaar",
            message="De controles bewijzen bestandsintegriteit en samenhang. Een checksum bewijst de authenticiteit van de uitgever niet.",
        )
    )
    complete = not any(item.severity == "blokkade" for item in findings)
    report = build_publication_report(
        "verificeren", started, directory, findings, checks_complete=complete
    )
    result = expose_publication_reports(write_publication_reports(attempt, report))
    logger.info(
        "Publicatiecontrole afgerond met oordeel %s voor %s", report.verdict, directory
    )
    return result
