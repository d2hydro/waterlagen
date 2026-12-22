"""Verifieer bestaande WSWO-publicaties openbaar of met expliciet bronbewijs."""

from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from pydantic import TypeAdapter
from waterlagen.datastore import DataStore
from waterlagen.logger import get_logger
from waterlagen.software_provenance import check_release_references
from waterlagen.source_provenance import (
    ARCHIVED_MEMBER,
    SourceFile,
    archive_directory,
    resolve_source_file,
)

from wswo_lagen._publication_paths import plain_path, preflight_report_location
from wswo_lagen.production_evidence import verify_production_evidence
from wswo_lagen.publication_package import (
    check_publication_package,
    publication_quality_warnings,
    regulatory_warning,
    transfer_warning,
)
from wswo_lagen.publication_provenance import (
    PublicationProvenance,
    canonical_json,
    read_publication_json,
)
from wswo_lagen.publication_report import (
    PublicationFinding,
    PublicationResult,
    build_publication_report,
    expose_publication_reports,
    finding_status,
    publication_reports_root,
    report_check,
    reserve_reports,
    write_publication_reports,
)
from wswo_lagen.publication_trial_profile import PublicationTrial
from wswo_lagen.quality import verify_quality_for_publication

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
                # De openbare controle koppelt deze markering uitsluitend aan de
                # bijbehorende extractie. Het uitgepakte bestand wordt zelf gehasht.
                member = source.details.get(ARCHIVED_MEMBER)
                if (
                    isinstance(result, FileNotFoundError)
                    and isinstance(member, str)
                    and isinstance(cached.get(member), Path)
                ):
                    findings.append(
                        PublicationFinding(
                            code="bronbestand",
                            status="ontbrekend",
                            severity="waarschuwing",
                            message=f"{label}: oorspronkelijke ZIP ontbreekt. Gebruikte GeoPackage met SHA-256 {member} gecontroleerd.",
                            location=str(archive / member[:2] / member),
                        )
                    )
                elif isinstance(result, Path):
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


def _package_snapshot(directory: Path) -> dict[str, tuple[int, int, int, int]]:
    """Signaleer wijzigingen na de hashcontrole tijdens lange rastercontroles."""
    files = {}
    for entry in plain_path(directory).iterdir():
        info = entry.lstat()
        files[entry.name] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    return files


def verify_publication(
    directory: Path,
    *,
    datastore_profile: Path | None = None,
    reports_root: Path | None = None,
    trial: PublicationTrial | None = None,
    trial_store: DataStore | None = None,
    trial_run: Path | None = None,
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
    trial : PublicationTrial, optional
        Gecontroleerde releasekeuze voor een lokaal regionaal proefpakket.
    trial_store, trial_run : optional
        Actieve datastore en oorspronkelijke runmap voor de interne proefcontrole.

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
        before = _package_snapshot(selection)
        provenance = check_publication_package(
            selection, findings=findings, check_location=True, trial=trial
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
        if trial is not None:
            findings.append(
                PublicationFinding(
                    code="proefpublicatie",
                    status="geldig",
                    message=f"Lokale releaseproef {trial.tag}.",
                )
            )
        if provenance.rights.pending_reviews:
            findings.append(transfer_warning(provenance.rights.pending_reviews))
        if provenance.editorial and provenance.editorial.decisions:
            for reason in provenance.editorial.decisions.technical_holds:
                findings.append(
                    PublicationFinding(
                        code="integriteit",
                        status="afwijkend",
                        severity="blokkade",
                        message=reason,
                        recovery="Behandel de eerdere integriteitsbevinding onafhankelijk voor vrijgave.",
                    )
                )
        if provenance.rights.regulatory_review_pending:
            findings.append(regulatory_warning())
        findings.extend(publication_quality_warnings(provenance.quality))
    if provenance is None:
        _describe_internal_limit(findings, "Herstel eerst het openbare pakketbewijs.")
    elif datastore_profile is None and trial_store is None:
        _describe_internal_limit(
            findings,
            "Herhaal de controle met het expliciet gekozen interne datastoreprofiel.",
        )
    else:
        logger.info("Intern bron- en releasebewijs controleren voor %s", directory)
        start = len(findings)
        store_location = str(datastore_profile or trial_run)
        try:
            with report_check(
                findings,
                "datastore",
                store_location,
                "Het gekozen datastoreprofiel is geladen.",
                "Kies het bestaande profiel met het bronarchief en de officiële releasebestanden.",
            ):
                if trial_store is not None:
                    if (
                        trial is None
                        or trial_run is None
                        or datastore_profile is not None
                    ):
                        raise ValueError(
                            "Gebruik de actieve datastore en runmap binnen de releaseproef."
                        )
                    store = trial_store
                else:
                    assert datastore_profile is not None
                    profile = plain_path(datastore_profile)
                    if not profile.is_file():
                        raise FileNotFoundError(
                            f"Datastorebestand ontbreekt: {profile}"
                        )
                    store = DataStore(_env_file=profile)
        except (Exception, KeyboardInterrupt) as error:
            if len(findings) == start:
                findings.append(
                    PublicationFinding(
                        code="interne_controle",
                        status=finding_status(error),
                        severity="blokkade",
                        message=str(error) or "De interne controle is afgebroken.",
                        location=store_location,
                        recovery="Controleer het gekozen profiel en de bijbehorende bewijsbestanden.",
                    )
                )
            _describe_internal_limit(
                findings, "Kies eerst een leesbaar intern datastoreprofiel."
            )
        else:
            try:
                if trial_store is not None and trial_run is not None:
                    with report_check(
                        findings,
                        "proefrun",
                        str(trial_run),
                        "Het pakket hoort bij de gecontroleerde proefproductie.",
                        "Controleer de geselecteerde proefrun en herstel het pakketbewijs.",
                    ):
                        if (
                            verify_quality_for_publication(trial_run)
                            != provenance.quality
                        ):
                            raise ValueError(
                                "Kwaliteitsbewijs wijkt af van de geselecteerde proefrun."
                            )
                        metadata = read_publication_json(
                            plain_path(trial_run) / "run.json"
                        )
                        if not isinstance(metadata, dict):
                            raise ValueError("run.json bevat geen productiegegevens.")
                        source_checks: list[PublicationFinding] = []
                        evidence = verify_production_evidence(
                            store,
                            metadata,
                            run_directory=trial_run,
                            trial=trial,
                            source_checks=source_checks,
                        )
                        if canonical_json(evidence["source_files"]) != canonical_json(
                            provenance.source_files
                        ) or canonical_json(evidence["software"]) != canonical_json(
                            provenance.software.model_dump(mode="json")
                        ):
                            raise ValueError(
                                "Bron- of softwarebewijs wijkt af van de geselecteerde proefrun."
                            )
                        findings.extend(source_checks)
                else:
                    _check_sources(store, provenance, findings)
                _check_releases(store, provenance, findings)
            except Exception as error:
                if not findings or findings[-1].severity != "blokkade":
                    findings.append(
                        PublicationFinding(
                            code="interne_controle",
                            status=finding_status(error),
                            severity="blokkade",
                            message=str(error),
                            location=store_location,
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
                        location=store_location,
                        recovery="Start de interne controle opnieuw.",
                    )
                )
    if provenance is not None and isinstance(selection, Path):
        try:
            after = _package_snapshot(selection)
            changed = sorted(
                name
                for name in before.keys() | after.keys()
                if before.get(name) != after.get(name)
            )
            if changed:
                raise ValueError(
                    "Pakket gewijzigd tijdens verificatie: " + ", ".join(changed)
                )
        except (OSError, ValueError) as error:
            findings.append(
                PublicationFinding(
                    code="checksums",
                    status=finding_status(error),
                    severity="blokkade",
                    message=str(error),
                    location=str(directory),
                    recovery="Controleer het ongewijzigde pakket opnieuw. Bewaar redactionele versies apart.",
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
