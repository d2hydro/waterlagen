"""Controleer de bron- en softwareherkomst van een afgeronde WSWO-productie."""

from collections.abc import Mapping
from pathlib import Path

from pydantic import TypeAdapter

from waterlagen.datastore import DataStore
from waterlagen.software_provenance import SoftwareStep, verify_software_steps
from waterlagen.source_provenance import SourceFile, prepare_public_source_files
from wswo_lagen._publication_paths import (
    plain_path,
    publication_write_path,
    same_or_below,
)
from wswo_lagen.production_chain import validate_production_links

_SOURCE_GROUPS = TypeAdapter(dict[str, dict[str, SourceFile]])


def verify_production_evidence(
    store: DataStore,
    metadata: Mapping[str, object],
    *,
    run_directory: Path | None = None,
) -> dict[str, object]:
    """Verifieer bewijs offline en bescherm de oorspronkelijke runmap als die bekend is."""
    if metadata.get("status") != "complete":
        raise ValueError("Kies een afgeronde productie.")
    if metadata.get("scope") != "nederland":
        raise ValueError(
            "Alleen een landelijke productie komt in aanmerking voor publicatie."
        )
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
    validate_production_links(
        software, groups, scope="nederland", internal_receipts=True
    )
    verified = verify_software_steps(store, software)
    run = plain_path(run_directory) if run_directory is not None else None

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
            store, groups, check_archive_path=check_archive_path
        ),
    }
