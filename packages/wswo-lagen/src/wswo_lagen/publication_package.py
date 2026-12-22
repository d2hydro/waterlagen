"""Stel een gecontroleerd en onveranderlijk WSWO-publicatiepakket samen."""

import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

import rasterio
from osgeo import gdal
from pydantic import TypeAdapter
from waterlagen._filesystem import sha256_file
from waterlagen._run_lock import run_is_locked
from waterlagen.datastore import DataStore
from waterlagen.logger import get_logger
from waterlagen.source_provenance import archive_directory

from wswo_lagen._publication_formats import read_pam_record
from wswo_lagen._publication_paths import (
    directory_was_promoted,
    plain_path,
    preflight_report_location,
    promote_new_directory,
    publication_write_path,
    require_separate,
    same_or_below,
)
from wswo_lagen.publication_config import Dataset, PublicationConfig
from wswo_lagen.publication_embedding import (
    embed_publication_file,
    validate_embedded_metadata,
)
from wswo_lagen.publication_inventory import (
    LAYER_DIRECTORIES,
    OSM_DATABASE,
    publication_inventory,
)
from wswo_lagen.publication_metadata import (
    validate_publication_metadata,
    write_publication_metadata,
)
from wswo_lagen.publication_provenance import (
    PublicationInputs,
    PublicationProvenance,
    prepare_publication_inputs,
    read_publication_json,
)
from wswo_lagen.publication_quality import (
    PUBLICATION_READ_OPTIONS,
    verify_package_quality,
    verify_raster_presentation,
)
from wswo_lagen.publication_readme import render_publication_readme
from wswo_lagen.publication_report import (
    PublicationFinding,
    PublicationReport,
    PublicationResult,
    build_publication_report,
    expose_publication_reports,
    finding_status,
    publication_reports_root,
    report_check,
    reserve_reports,
    write_publication_reports,
)
from wswo_lagen.publication_rights import PublicationVersion, write_rights_file
from wswo_lagen.publication_trial_profile import PublicationTrial
from wswo_lagen.quality import QualityReport

logger = get_logger(__name__)

_SUMS = "SHA256SUMS.txt"
_SPLIT_SUM = re.compile(r"([0-9a-f]{64})  ([a-zA-Z0-9_.]+)")


def _options(data: object) -> dict[str, bool]:
    editorial = data.get("editorial") if isinstance(data, dict) else None
    delivery = editorial.get("delivery") if isinstance(editorial, dict) else None
    return {
        "html": isinstance(editorial, dict)
        and editorial.get("template") == "overdracht-v2",
        "osm": isinstance(delivery, dict) and bool(delivery.get("osm_sha256")),
    }


def _write_checksums(directory: Path, dataset: Dataset) -> None:
    names = sorted(
        item.name
        for item in publication_inventory(
            dataset,
            html=(directory / "index.html").exists(),
            osm=(directory / OSM_DATABASE.name).exists(),
        )
        if item.name != _SUMS
    )
    lines = [f"{sha256_file(directory / name)}  {name}\n" for name in names]
    (directory / _SUMS).write_text("".join(lines), encoding="ascii", newline="\n")


def _check_inventory(
    directory: Path, dataset: Dataset, *, html: bool = False, osm: bool = False
) -> set[str]:
    inventory = {
        item.name for item in publication_inventory(dataset, html=html, osm=osm)
    }
    actual = {file.name for file in directory.iterdir()}
    if actual != inventory:
        missing, extra = sorted(inventory - actual), sorted(actual - inventory)
        if missing:
            raise FileNotFoundError(
                f"Verplichte pakketbestanden ontbreken: {', '.join(missing)}"
            )
        raise ValueError(
            f"Bestanden buiten de publicatie-inventaris: {', '.join(extra)}"
        )
    for name in inventory:
        file = plain_path(directory / name)
        if not file.is_file():
            raise ValueError(f"Geen regulier pakketbestand: {name}")
    return inventory


def verify_inventory_checksums(directory: Path, dataset: Dataset) -> None:
    """Controleer de exacte inventaris en SHA-256 behalve de controlelijst zelf."""
    _check_file_digests(
        directory,
        _check_inventory(
            directory,
            dataset,
            **_options(
                read_publication_json(plain_path(directory / "PROVENANCE.json"))
            ),
        ),
    )


def _check_file_digests(directory: Path, inventory: set[str]) -> None:
    recorded = {}
    lines = (directory / _SUMS).read_bytes().decode("ascii").split("\n")
    if lines.pop() != "":
        raise ValueError(f"Afsluitende LF ontbreekt in {_SUMS}.")
    for line in lines:
        match = _SPLIT_SUM.fullmatch(line)
        if match is None or match[2] in recorded:
            raise ValueError(f"Ongeldige of dubbele checksumregel in {_SUMS}.")
        recorded[match[2]] = match[1]
    if recorded.keys() != inventory - {_SUMS}:
        raise ValueError(
            f"De checksumlijst {_SUMS} dekt de pakketbestanden niet precies."
        )
    for name, digest in recorded.items():
        if sha256_file(directory / name) != digest:
            raise ValueError(f"SHA-256 wijkt af voor {name}.")


def check_publication_package(
    directory: Path,
    *,
    findings: list[PublicationFinding] | None = None,
    check_location: bool = False,
    trial: PublicationTrial | None = None,
) -> PublicationProvenance:
    """Controleer een pakket offline op inhoud, bestandsmetadata en kwaliteitsbewijs."""
    with report_check(
        findings,
        "pakketidentiteit",
        "PROVENANCE.json",
        "De laag en datasetversie zijn leesbaar.",
        "Kies een volledige pakketmap met de verwachte laagversie.",
    ):
        directory = plain_path(directory)
        proof = plain_path(directory / "PROVENANCE.json")
        if not proof.is_file():
            raise FileNotFoundError("Regulier pakketbestand PROVENANCE.json ontbreekt.")
        data = read_publication_json(proof)
        if not isinstance(data, dict) or not isinstance(data.get("rights"), dict):
            raise ValueError("Het pakket bevat geen leesbaar rechten- en bronbewijs.")
        production = data.get("production")
        if isinstance(production, dict) and "trial" in production and trial is None:
            raise ValueError("Een proefpakket is uitgesloten van reguliere uitgifte.")
        dataset: Dataset = TypeAdapter(Dataset).validate_python(
            data["rights"].get("dataset")
        )
        version: PublicationVersion = TypeAdapter(PublicationVersion).validate_python(
            data["rights"].get("version")
        )
        if check_location:
            _check_package_location(directory, dataset, version)
    with report_check(
        findings,
        "inventaris",
        ".",
        "De pakketinventaris is volledig.",
        "Gebruik de volledige, ongewijzigde uitgifte.",
    ):
        inventory = _check_inventory(directory, dataset, **_options(data))
    with report_check(
        findings,
        "checksums",
        _SUMS,
        "SHA-256 komt overeen voor alle pakketbestanden.",
        "Vervang gewijzigde of onvolledige bestanden uit de oorspronkelijke uitgifte.",
    ):
        _check_file_digests(directory, inventory)
    with report_check(
        findings,
        "publicatiemetadata",
        "METADATA.jsonld, PROVENANCE.json en RIGHTS.txt",
        "DCAT-AP-NL, rechten, bronverwijzingen en de openbare softwareketen zijn onderling consistent.",
        "Gebruik het oorspronkelijke metadata-, rechten- en herkomstbewijs van deze uitgifte.",
    ):
        provenance = validate_publication_metadata(directory)
        if provenance.production.trial != trial:
            raise ValueError("Het pakket hoort niet bij de gekozen proefselectie.")
    with report_check(
        findings,
        "toelichting",
        "README.md",
        "De toelichting past bij de versie en het bewijs.",
        "Gebruik de README van dezelfde uitgifte.",
    ):
        if (directory / "README.md").read_bytes() != render_publication_readme(
            provenance
        ).encode("utf-8"):
            raise ValueError(
                "README.md wijkt af van de versie, rechten of kwaliteitsverklaring."
            )
    with (
        rasterio.Env(**PUBLICATION_READ_OPTIONS),
        gdal.config_options(PUBLICATION_READ_OPTIONS),
    ):
        for item in publication_inventory(dataset):
            path = directory / item.name
            if item.embeds_metadata:
                with report_check(
                    findings,
                    "geobestand",
                    item.name,
                    "Publicatiemetadata en bijbehorende weergave zijn geldig.",
                    "Gebruik het geobestand en de bijlagen van dezelfde uitgifte.",
                ):
                    validate_embedded_metadata(path, provenance.rights)
                    if path.suffix == ".tif":
                        if read_pam_record(path) is not None:
                            proof_file = next(
                                f for f in provenance.files if f.name == item.name
                            )
                            if proof_file.sha256 != proof_file.production_sha256:
                                raise ValueError(f"Productiehash wijkt af: {item.name}")
                        verify_raster_presentation(path)
        with report_check(
            findings,
            "kwaliteit",
            "controle.gpkg",
            "Controlekaart, eindwaarden en kwaliteitscijfers stemmen overeen.",
            "Gebruik de geobestanden en controlekaart uit dezelfde gecontroleerde productie.",
        ):
            verify_package_quality(directory, provenance.quality)
    if (
        provenance.has_html
        and provenance.editorial
        and provenance.editorial.points is not None
    ):
        from wswo_lagen.publication_editorial import point_evidence

        if point_evidence(directory, provenance.quality) != provenance.editorial.points:
            raise ValueError("Puntschema of oorzaken wijken af van de leeswijzer.")
    _check_inventory(
        directory, dataset, html=provenance.has_html, osm=provenance.has_osm
    )
    return provenance


def _check_package_location(directory: Path, dataset: Dataset, version: str) -> None:
    # Een los verplaatst pakket mag een vrije mapnaam krijgen. Waar de
    # bekende laag- of versie-indeling aanwezig is, moet die wel kloppen.
    locations: tuple[Path, ...] = (directory,)
    if os.name == "nt":
        locations += (directory.resolve(strict=True),)
    for location in locations:
        layer = os.path.normcase(location.parent.name)
        if layer in LAYER_DIRECTORIES.values() and layer != LAYER_DIRECTORIES[dataset]:
            raise ValueError("De laagmap hoort bij een andere dataset.")
        if (
            re.fullmatch(r"[0-9]{4}\.[0-9]{2}\.[0-9]+", location.name)
            and location.name != version
        ):
            raise ValueError(
                "De mapversie wijkt af van de datasetversie in PROVENANCE.json."
            )


def _snapshot(run: Path, dataset: Dataset) -> dict[str, str]:
    for name in (".run.guard", ".run.lock"):
        guard = plain_path(run / name)
        if guard.exists() and not guard.is_file():
            raise ValueError(f"Ongeldig productieslot: {name}")
    if run_is_locked(run):
        raise ValueError("De productie draait nog of is vergrendeld.")
    names = {"run.json", "kwaliteit.json"}
    names.update(
        item.name
        for item in publication_inventory(dataset)
        if item.role != "manifest" and item.name not in {"README.md", "RIGHTS.txt"}
    )
    hashes = {}
    for name in sorted(names):
        file = plain_path(run / name)
        if not file.is_file():
            raise FileNotFoundError(f"Vereist productiebestand ontbreekt: {name}")
        hashes[name] = sha256_file(file)
    return hashes


def _write_package_files(
    run: Path, stage: Path, inputs: PublicationInputs, recorded: dict[str, str]
) -> None:
    dataset = inputs.rights.dataset
    expected = inputs.software.outputs | {
        "controle.gpkg": inputs.quality.control_sha256
    }
    for item in publication_inventory(dataset):
        if item.role == "manifest" or item.name in {"README.md", "RIGHTS.txt"}:
            continue
        if item.name.endswith(".tif.aux.xml"):
            # De TIFF-stap schrijft de aangevulde bijlage al.
            continue
        source, target = run / item.name, stage / item.name
        if item.role in {"data", "distribution"} and recorded[
            item.name
        ] != expected.get(item.name):
            raise ValueError(
                f"Afwijkende of ontbrekende oorspronkelijke productiehash: {item.name}"
            )
        if item.embeds_metadata:
            embed_publication_file(source, target, inputs.rights)
        else:
            copyfile(source, target)
            if sha256_file(target) != recorded[item.name]:
                raise ValueError(f"Bestand veranderde tijdens kopiëren: {item.name}")
    (stage / "README.md").write_text(
        render_publication_readme(inputs), encoding="utf-8", newline="\n"
    )
    write_rights_file(stage, inputs.rights)
    write_publication_metadata(stage, inputs)
    _write_checksums(stage, dataset)


def transfer_warning(reviews: tuple[str, ...]) -> PublicationFinding:
    """Vermeld uitsluitend open besluiten die voor deze laag gelden."""
    return PublicationFinding(
        code="overdracht",
        status="afwijkend",
        severity="waarschuwing",
        message="Niet vrijgegeven. Nog te beoordelen: " + ", ".join(reviews),
        recovery="Bevestig de open besluiten en maak het pakket opnieuw.",
    )


def regulatory_warning() -> PublicationFinding:
    """Houd een overdracht met open beoordeling herkenbaar bij verificatie."""
    return PublicationFinding(
        code="wetgeving-hvd",
        status="afwijkend",
        severity="waarschuwing",
        message="Wetgeving en HVD-status zijn nog niet beoordeeld. Niet vrijgegeven.",
        recovery="Laat de uitgever de beoordeling afronden en maak het pakket opnieuw.",
    )


def publication_quality_warnings(report: QualityReport) -> list[PublicationFinding]:
    """Geef dezelfde kwaliteitswaarschuwingen bij samenstellen en verificatie."""
    return [
        PublicationFinding(
            code=item.code,
            status="afwijkend",
            severity="waarschuwing",
            message=item.message,
            location="controle.gpkg",
            recovery="Bekijk de getroffen locaties en de kwaliteitsverklaring.",
        )
        for item in report.findings
        if item.severity == "warning"
    ]


def assemble_publication(
    run_directory: Path,
    store: DataStore,
    config: PublicationConfig | None,
    output_directory: Path,
    *,
    version: str,
    issued: date,
    version_notes: str,
    reports_root: Path | None = None,
    trial: PublicationTrial | None = None,
) -> PublicationResult:
    """Maak en controleer één nieuw pakket uit een afgeronde run.

    Parameters
    ----------
    run_directory : pathlib.Path
        Afgeronde productie met vastgelegde bron-, software- en kwaliteitsgegevens.
    store : DataStore
        Expliciete interne datastore voor bronarchief en releasebestanden.
    config : PublicationConfig
        Uitgifteconfiguratie met bevestigde besluiten. De proef gebruikt vaste proefvoorwaarden.
    output_directory : pathlib.Path
        Map waaronder de nieuwe laagversie verschijnt.
    version : str
        Datasetversie in de vorm YYYY.MM.revisie.
    issued : datetime.date
        Publicatiedatum.
    version_notes : str
        Verplichte uitgiftetoelichting.
    reports_root : pathlib.Path, optional
        Afzonderlijke rapportmap. Standaard de persoonlijke Waterlagen-map.
    trial : PublicationTrial, optional
        Gecontroleerde releasekeuze voor een lokaal regionaal proefpakket.

    Returns
    -------
    PublicationResult
        Oordeel, vindplaatsen van de twee rapporten en eventueel de vrijgegeven map.
    """
    started = datetime.now(timezone.utc)
    reports, run = preflight_report_location(
        reports_root or publication_reports_root(), run_directory
    )
    attempt = reserve_reports(reports)
    findings: list[PublicationFinding] = []
    if trial is not None:
        findings.append(
            PublicationFinding(
                code="proefpublicatie",
                status="geldig",
                message=f"Lokale releaseproef {trial.tag}.",
            )
        )
    target = output_directory
    checks_complete = False
    published: PublicationResult | None = None
    phase = "productie"
    production_recovery = (
        "Kies een afgeronde landelijke run en controleer het bron-, release- en kwaliteitsbewijs."
        if trial is None
        else "Controleer de regionale proefrun en het bron-, release- en kwaliteitsbewijs."
    )
    recovery = production_recovery

    def report(*, published: bool = False) -> PublicationReport:
        return build_publication_report(
            "samenstellen",
            started,
            target,
            findings,
            checks_complete=checks_complete,
            published=published,
        )

    try:
        if isinstance(run, (OSError, ValueError)):
            raise run
        recovery = "Kies aparte locaties voor uitvoer, rapporten en bronarchief buiten bestaande publicatiepakketten."
        target = output_directory.absolute()
        output = publication_write_path(output_directory)
        if same_or_below(output, reports):
            raise ValueError("Plaats de uitvoermap buiten de persoonlijke rapportmap.")
        if trial is None:
            publication_write_path(archive_directory(store))
        recovery = production_recovery
        run_metadata = plain_path(run / "run.json")
        if not run_metadata.is_file():
            raise FileNotFoundError("Regulier productiebestand run.json ontbreekt.")
        data = read_publication_json(run_metadata)
        if not isinstance(data, dict):
            raise ValueError("Productiegegevens ontbreken in run.json.")
        dataset: Dataset = TypeAdapter(Dataset).validate_python(data.get("dataset"))
        TypeAdapter(PublicationVersion).validate_python(version)
        target = plain_path(output / LAYER_DIRECTORIES[dataset] / version)
        require_separate(run, target, reports)
        if target.exists():
            phase = "promotie"
            recovery = "Kies een nieuwe revisie. Een bestaande versie blijft behouden."
            raise FileExistsError(f"Versie bestaat al: {target}")
        logger.info(
            "Productie, bronnen, releases en kwaliteit controleren voor %s", target
        )
        original = _snapshot(run, dataset)
        with (
            rasterio.Env(**PUBLICATION_READ_OPTIONS),
            gdal.config_options(PUBLICATION_READ_OPTIONS),
        ):
            inputs = prepare_publication_inputs(
                run,
                store,
                config,
                version=version,
                issued=issued,
                version_notes=version_notes,
                trial=trial,
            )
        findings.append(
            PublicationFinding(
                code=phase,
                status="geldig",
                message="De oorspronkelijke productie, bronnen, releases, rechten en kwaliteit zijn gecontroleerd.",
            )
        )
        reviews = inputs.rights.pending_reviews
        pending = inputs.rights.regulatory_review_pending or bool(reviews)
        if reviews:
            findings.append(transfer_warning(reviews))
        if inputs.rights.regulatory_review_pending:
            findings.append(regulatory_warning())
        findings.extend(publication_quality_warnings(inputs.quality))
        phase = "schrijven"
        recovery = "Controleer vrije ruimte, bestandsrechten en de uitvoermap en probeer opnieuw."
        logger.info(
            "Publicatiebestanden schrijven naar een tijdelijke map voor %s", target
        )
        publication_write_path(target.parent).mkdir(parents=True, exist_ok=True)
        plain_path(target.parent)
        with TemporaryDirectory(prefix=f".{version}-", dir=target.parent) as temp:
            stage = Path(temp)
            _write_package_files(run, stage, inputs, original)
            phase = "pakketcontrole"
            recovery = (
                "Controleer de genoemde uitvoer en maak zo nodig een nieuwe productie."
            )
            logger.info(
                "Inventaris, geobestanden en controlekaart controleren voor %s", target
            )
            check_publication_package(stage, trial=trial)
            if _snapshot(run, dataset) != original:
                raise ValueError(
                    "De oorspronkelijke productie is tijdens de samenstelling gewijzigd."
                )
            checks_complete = True
            findings.append(
                PublicationFinding(
                    code=phase,
                    status="geldig",
                    message="Inventaris, checksums, metadata, geobestanden en controlekaart zijn gecontroleerd.",
                )
            )
            phase = "rapporten"
            recovery = "Controleer de persoonlijke rapportmap en de schrijfrechten."
            logger.info("JSON- en HTML-controleverslag schrijven voor %s", target)
            result = write_publication_reports(
                attempt, report(published=trial is None and not pending), target
            )
            phase = "promotie"
            recovery = "Controleer de uitvoermap. Kies een nieuwe revisie als de versie al bestaat."
            logger.info("Gecontroleerde pakketmap bewaren op %s", target)
            original_stage = stage.stat()
            try:
                promote_new_directory(stage, target)
                published = result
            except (Exception, KeyboardInterrupt):
                # Controleer vóór het opruimen of juist deze poging is vrijgegeven.
                if not directory_was_promoted(stage, target, original_stage):
                    raise
                published = result
    except (Exception, KeyboardInterrupt) as error:
        if published is None:
            findings.append(
                PublicationFinding(
                    code=phase,
                    status=finding_status(error),
                    severity="blokkade",
                    message=str(error) or "De uitgifte is afgebroken.",
                    recovery=recovery,
                )
            )
    if published is not None:
        result = expose_publication_reports(published)
        if trial is not None:
            logger.info("Proefpublicatie opgeslagen: %s", target)
        elif result.report.published:
            logger.info("Publicatiepakket vrijgegeven: %s", target)
        else:
            logger.warning("Overdrachtspakket opgeslagen, niet vrijgegeven: %s", target)
        return result
    return expose_publication_reports(write_publication_reports(attempt, report()))
