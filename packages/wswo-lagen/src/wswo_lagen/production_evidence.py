"""Controleer de bron- en softwareherkomst van een afgeronde WSWO-productie."""

from collections.abc import Mapping

from pydantic import TypeAdapter

from waterlagen.datastore import DataStore
from waterlagen.software_provenance import SoftwareStep, verify_software_steps
from waterlagen.source_provenance import SourceFile, prepare_public_source_files
from wswo_lagen._publication_paths import publication_write_path
from wswo_lagen.production_chain import validate_production_links

_SOURCE_GROUPS = TypeAdapter(dict[str, dict[str, SourceFile]])


def verify_production_evidence(
    store: DataStore, metadata: Mapping[str, object]
) -> dict[str, object]:
    """Verifieer bewijs uit runmetadata offline, ook zonder de oorspronkelijke runmap."""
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
    return {
        "software": verified,
        "source_files": prepare_public_source_files(
            store, groups, check_archive_path=publication_write_path
        ),
    }
