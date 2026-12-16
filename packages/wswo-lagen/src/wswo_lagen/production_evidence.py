"""Controleer de bron- en softwareherkomst van een afgeronde WSWO-productie."""

from collections.abc import Mapping
from pathlib import Path

from pydantic import TypeAdapter
from waterlagen.datastore import DataStore
from waterlagen.software_provenance import (
    SoftwareStep,
    validate_software_record,
    verify_software_steps,
)
from waterlagen.source_provenance import (
    SourceFile,
    prepare_public_source_files,
    prepare_trial_source_files,
)

from wswo_lagen._publication_paths import (
    plain_path,
    publication_write_path,
    same_or_below,
)
from wswo_lagen.production_chain import validate_production_links
from wswo_lagen.publication_report import PublicationFinding
from wswo_lagen.publication_trial_profile import PublicationTrial
from wswo_lagen.publication_trial_sources import check_trial_sources

_SOURCE_GROUPS = TypeAdapter(dict[str, dict[str, SourceFile]])


def verify_production_evidence(
    store: DataStore,
    metadata: Mapping[str, object],
    *,
    run_directory: Path | None = None,
    trial: PublicationTrial | None = None,
    source_checks: list[PublicationFinding] | None = None,
) -> dict[str, object]:
    """Verifieer bewijs offline en bescherm de oorspronkelijke runmap als die bekend is."""
    if metadata.get("status") != "complete":
        raise ValueError("Kies een afgeronde productie.")
    scope = metadata.get("scope")
    if trial is None and scope != "nederland":
        raise ValueError(
            "Alleen een landelijke productie komt in aanmerking voor publicatie."
        )
    if not isinstance(scope, str):
        raise ValueError("Het productiegebied ontbreekt.")
    recorded = metadata.get("software_provenance")
    software = SoftwareStep.model_validate(recorded) if recorded is not None else None
    dataset = metadata.get("dataset")
    if software is not None and (
        dataset not in ("functioneel_landgebruik", "dem", "inwoners", "autos")
        or software.name != dataset
    ):
        raise ValueError("Het softwarebewijs hoort bij een andere productie.")
    if software is None:
        raise ValueError(
            "Softwarebewijs van de productie ontbreekt. Maak een nieuwe run."
        )
    if trial is not None:
        trial.check_production(scope, metadata.get("run_id"), software)
    groups = _SOURCE_GROUPS.validate_python(metadata.get("source_files", {}))
    inputs = {
        f"{group}/{name}": item.reference.sha256
        for group, files in groups.items()
        for name, item in files.items()
        if item.reference is not None
    }
    if inputs != software.inputs:
        raise ValueError(
            "Bronbestanden wijken af van het vastgelegde softwarebewijs. Kies een nieuwe run."
        )
    validated_conversions: dict[tuple[str, ...], str] | None = (
        {} if trial is not None else None
    )
    validate_production_links(
        software,
        groups,
        scope=scope,
        internal_receipts=True,
        validated_conversions=validated_conversions,
    )
    if trial is None:
        validate_software_record(software, stable_only=True)
    verified = verify_software_steps(store, software)
    run = plain_path(run_directory) if run_directory is not None else None
    if trial is not None:
        if run is None:
            raise ValueError("Kies de oorspronkelijke proefrun voor de broncontrole.")
        assert validated_conversions is not None
        findings = check_trial_sources(
            store, groups, metadata, run, validated_conversions=validated_conversions
        )
        if source_checks is not None:
            source_checks.extend(findings)
        return {
            "software": verified,
            "source_files": prepare_trial_source_files(store, groups),
        }

    def check_archive_path(path: Path) -> Path:
        destination = publication_write_path(path)
        if run is not None and same_or_below(destination, run):
            raise ValueError(
                f"Archiefherstel zou in de oorspronkelijke run schrijven: {destination}. "
                "Gebruik een bronarchief buiten de run."
            )
        return destination

    return {
        "software": verified,
        "source_files": prepare_public_source_files(
            store,
            groups,
            check_archive_path=check_archive_path,
        ),
    }
