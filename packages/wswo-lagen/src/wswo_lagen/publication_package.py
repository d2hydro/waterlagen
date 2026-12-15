"""Stel een gecontroleerd en onveranderlijk WSWO-publicatiepakket samen."""

import re
from datetime import date, datetime, timezone
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import Literal

import rasterio
from osgeo import gdal
from pydantic import TypeAdapter

from waterlagen._filesystem import sha256_file
from waterlagen._run_lock import run_is_locked
from waterlagen.datastore import DataStore
from waterlagen.logger import get_logger
from waterlagen.source_provenance import archive_directory
from wswo_lagen._publication_paths import (
    directory_was_promoted,
    plain_path,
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
from wswo_lagen.publication_inventory import LAYER_DIRECTORIES, publication_inventory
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
    verify_package_quality,
    verify_raster_presentation,
)
from wswo_lagen.publication_readme import render_publication_readme
from wswo_lagen.publication_report import (
    PublicationFinding,
    PublicationReport,
    PublicationResult,
    expose_publication_reports,
    reserve_reports,
    write_publication_reports,
)
from wswo_lagen.publication_rights import PublicationVersion, write_rights_file

logger = get_logger(__name__)

_SUMS = "SHA256SUMS.txt"
_SPLIT_SUM = re.compile(r"([0-9a-f]{64})  ([a-zA-Z0-9_.]+)")
_GDAL_READ_OPTIONS = {
    "GDAL_PAM_ENABLED": "NO",
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
}


def _write_checksums(directory: Path, dataset: Dataset) -> None:
    names = sorted(
        item.name for item in publication_inventory(dataset) if item.name != _SUMS
    )
    lines = [f"{sha256_file(directory / name)}  {name}\n" for name in names]
    (directory / _SUMS).write_text("".join(lines), encoding="ascii", newline="\n")


def _check_inventory(directory: Path, dataset: Dataset) -> set[str]:
    inventory = {item.name for item in publication_inventory(dataset)}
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
    inventory = _check_inventory(directory, dataset)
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


def check_publication_package(directory: Path) -> PublicationProvenance:
    """Controleer een pakket offline op inhoud, bestandsmetadata en kwaliteitsbewijs."""
    directory = plain_path(directory)
    proof = plain_path(directory / "PROVENANCE.json")
    if not proof.is_file():
        raise FileNotFoundError("Regulier pakketbestand PROVENANCE.json ontbreekt.")
    data = read_publication_json(proof)
    if not isinstance(data, dict) or not isinstance(data.get("rights"), dict):
        raise ValueError("Het pakket bevat geen leesbaar rechten- en bronbewijs.")
    dataset: Dataset = TypeAdapter(Dataset).validate_python(
        data["rights"].get("dataset")
    )
    verify_inventory_checksums(directory, dataset)
    provenance = validate_publication_metadata(directory)
    if (directory / "README.md").read_bytes() != render_publication_readme(
        provenance
    ).encode("utf-8"):
        raise ValueError(
            "README.md wijkt af van de versie, rechten of kwaliteitsverklaring."
        )
    with rasterio.Env(**_GDAL_READ_OPTIONS), gdal.config_options(_GDAL_READ_OPTIONS):
        for item in publication_inventory(dataset):
            path = directory / item.name
            if item.embeds_metadata:
                validate_embedded_metadata(path, provenance.rights)
            if path.suffix == ".tif":
                verify_raster_presentation(path)
        verify_package_quality(directory, provenance.quality)
    _check_inventory(directory, dataset)
    return provenance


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


def assemble_publication(
    run_directory: Path,
    store: DataStore,
    config: PublicationConfig,
    output_directory: Path,
    *,
    version: str,
    issued: date,
    version_notes: str,
    reports_root: Path | None = None,
) -> PublicationResult:
    """Maak en controleer één nieuw pakket uit een afgeronde landelijke run.

    Parameters
    ----------
    run_directory : pathlib.Path
        Afgeronde productie met vastgelegde bron-, software- en kwaliteitsgegevens.
    store : DataStore
        Expliciete interne datastore voor bronarchief en releasebestanden.
    config : PublicationConfig
        Uitgifteconfiguratie met bevestigde besluiten.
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

    Returns
    -------
    PublicationResult
        Oordeel, vindplaatsen van de twee rapporten en eventueel de vrijgegeven map.
    """
    started = datetime.now(timezone.utc)
    reports = publication_write_path(
        reports_root or (Path.home() / "Waterlagen/publicatiecontroles")
    )
    run = plain_path(run_directory)
    require_separate(reports, run)
    output = output_directory.absolute()
    location_error: OSError | ValueError | None = None
    try:
        output = publication_write_path(output_directory)
        publication_write_path(archive_directory(store))
    except (OSError, ValueError) as error:
        location_error = error
    if location_error is None and same_or_below(output, reports):
        raise ValueError("Plaats de uitvoermap buiten de persoonlijke rapportmap.")
    attempt = reserve_reports(reports)
    findings: list[PublicationFinding] = []
    target = output
    checks_complete = False
    published: PublicationResult | None = None
    phase = "productie"
    recovery = "Kies een afgeronde landelijke run en controleer het bron-, release- en kwaliteitsbewijs."

    def report(*, published: bool = False) -> PublicationReport:
        verdict: Literal["geldig", "waarschuwing", "geblokkeerd"] = "geldig"
        if any(finding.severity == "blokkade" for finding in findings):
            verdict = "geblokkeerd"
        elif any(finding.severity == "waarschuwing" for finding in findings):
            verdict = "waarschuwing"
        return PublicationReport(
            operation="samenstellen",
            started=started,
            target=str(target),
            verdict=verdict,
            checks_complete=checks_complete,
            published=published,
            findings=findings,
        )

    try:
        if location_error is not None:
            recovery = (
                "Plaats uitvoer en bronarchief buiten bestaande publicatiepakketten."
            )
            raise location_error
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
            rasterio.Env(**_GDAL_READ_OPTIONS),
            gdal.config_options(_GDAL_READ_OPTIONS),
        ):
            inputs = prepare_publication_inputs(
                run,
                store,
                config,
                version=version,
                issued=issued,
                version_notes=version_notes,
            )
        findings.append(
            PublicationFinding(
                code=phase,
                status="geldig",
                message="De oorspronkelijke productie, bronnen, releases, rechten en kwaliteit zijn gecontroleerd.",
            )
        )
        findings.extend(
            PublicationFinding(
                code=item.code,
                status="afwijkend",
                severity="waarschuwing",
                message=item.message,
                location="controle.gpkg",
                recovery="Bekijk de getroffen locaties en de kwaliteitsverklaring.",
            )
            for item in inputs.quality.findings
        )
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
            check_publication_package(stage)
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
            result = write_publication_reports(attempt, report(published=True), target)
            phase = "promotie"
            recovery = "Controleer de uitvoermap. Kies een nieuwe revisie als de versie al bestaat."
            logger.info("Gecontroleerde pakketmap vrijgeven op %s", target)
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
                    status="ontbrekend"
                    if isinstance(error, FileNotFoundError)
                    else "afwijkend",
                    severity="blokkade",
                    message=str(error) or "De uitgifte is afgebroken.",
                    recovery=recovery,
                )
            )
    if published is not None:
        result = expose_publication_reports(published)
        logger.info("Publicatiepakket vrijgegeven: %s", target)
        return result
    return expose_publication_reports(write_publication_reports(attempt, report()))
