"""Controleer bronbewijs voor een lokale proef zonder archiefkopieën te maken."""

import json
from collections.abc import Mapping
from pathlib import Path

from pydantic import TypeAdapter
from waterlagen._download_conversion import (
    AHN_TIFF_CONVERSION,
    CBS_STATLINE_CONVERSION,
    GEOPACKAGE_CRS_CONVERSION,
    GEOPACKAGE_ZIP_CONVERSION,
    GEOPACKAGE_ZIP_CRS_CONVERSION,
    OSM_DRINKING_WATER_CONVERSION,
)
from waterlagen._filesystem import sha256_file
from waterlagen.datastore import DataStore
from waterlagen.osm_drinkwater import download as osm
from waterlagen.source_provenance import SourceFile, resolve_source_file

from wswo_lagen.production_chain import SourceGroups
from wswo_lagen.publication_report import PublicationFinding

_PATHS = TypeAdapter(dict[str, dict[str, Path]])
_TEMPORARY_CONVERSIONS = {
    AHN_TIFF_CONVERSION,
    CBS_STATLINE_CONVERSION,
    GEOPACKAGE_CRS_CONVERSION,
    GEOPACKAGE_ZIP_CONVERSION,
    GEOPACKAGE_ZIP_CRS_CONVERSION,
    OSM_DRINKING_WATER_CONVERSION,
}


def check_trial_sources(
    store: DataStore,
    groups: SourceGroups,
    metadata: Mapping[str, object],
    run_directory: Path,
    *,
    validated_conversions: Mapping[tuple[str, ...], str],
) -> list[PublicationFinding]:
    """Herhash duurzame bestanden en vermeld tijdelijke downloads met alleen ontvangstbewijs.

    Gebruik de paden van omzettingen uit de gecontroleerde bronketen en softwarebewijzen.
    """
    paths = _PATHS.validate_python(metadata.get("source_file_paths", {}))
    if "landuse_upstream" in groups:
        scope, run_id = run_directory.parent.name, run_directory.name
        upstream = store.processed_data_dir / "functioneel_landgebruik" / scope / run_id
        upstream_metadata = json.loads((upstream / "run.json").read_bytes())
        paths["landuse_upstream"] = {
            f"{group}/{name}": path
            for group, files in _PATHS.validate_python(
                upstream_metadata.get("source_file_paths", {})
            ).items()
            for name, path in files.items()
        }

    findings: list[PublicationFinding] = []
    checked_paths: dict[Path, str] = {}
    checked_references: dict[tuple[str, str, str], Path] = {}
    checked_digests: dict[str, Path] = {}

    def check_path(path: Path, expected: str) -> None:
        actual = checked_paths.get(path)
        if actual is None:
            actual = sha256_file(path)
        if actual != expected:
            raise ValueError(f"Bronbestand heeft afwijkende SHA-256: {path}")
        checked_paths[path] = actual
        checked_digests[actual] = path

    # Gebruik vastgelegde, duurzame vindplaatsen voordat ontvangstbewijzen worden gelezen.
    for group, records in groups.items():
        for role, record in records.items():
            path = paths.get(group, {}).get(role)
            if record.reference is not None and path is not None and path.is_file():
                reference = record.reference
                check_path(path, reference.sha256)
                checked_references[
                    reference.datastore_key, reference.relative_path, reference.sha256
                ] = path

    def check_source(
        source: SourceFile,
        source_path: tuple[str, ...],
        *,
        conversion: str | None = None,
    ) -> None:
        label = "/".join(source_path)
        reference = source.reference
        if reference is not None:
            key = reference.datastore_key, reference.relative_path, reference.sha256
            path = checked_references.get(key)
            if path is None:
                try:
                    path = resolve_source_file(
                        store, reference, reject_changed_source=True
                    )
                except FileNotFoundError:
                    path = checked_digests.get(reference.sha256)
                    if (
                        path is None
                        and conversion == OSM_DRINKING_WATER_CONVERSION
                        and source.operation == "use"
                    ):
                        check_path(osm.REVIEWS_PATH, reference.sha256)
                        path = osm.REVIEWS_PATH
                    if path is None:
                        if not (
                            conversion in _TEMPORARY_CONVERSIONS
                            and source.operation == "download"
                            and source.origin.archive_allowed is not True
                            and source.problem != "archive_failed"
                            and not source.parents
                        ):
                            raise FileNotFoundError(
                                f"{label}: bronbestand ontbreekt: {reference.sha256}"
                            ) from None
                        findings.append(
                            PublicationFinding(
                                code="bronbestand",
                                status="niet controleerbaar",
                                message=f"{label}: ontvangstbewijs geldig. Oorspronkelijke bytes niet opnieuw gehasht.",
                            )
                        )
                if path is not None:
                    checked_references[key] = path
                    checked_digests[reference.sha256] = path
            if path is not None:
                findings.append(
                    PublicationFinding(
                        code="bronbestand",
                        status="geldig",
                        message=f"{label}: SHA-256 klopt.",
                        location=str(path),
                    )
                )
        acquisition_conversion = validated_conversions.get(source_path)
        for name, parent in source.parents.items():
            check_source(
                parent, (*source_path, name), conversion=acquisition_conversion
            )

    for group, records in groups.items():
        for role, record in records.items():
            check_source(record, (group, role))
    return findings
