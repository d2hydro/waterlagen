"""Documentcorrectie vanuit eerder gecontroleerd bewijs, zonder de datalaag te lezen."""

import json
from hashlib import sha256
from pathlib import Path

from pydantic import TypeAdapter

from wswo_lagen.publication_config import PublicationConfig, Text
from wswo_lagen.publication_embedding import _expected
from wswo_lagen.publication_rights import (
    resolve_publication_rights,
    validate_resolved_source_rights,
)
from wswo_lagen.publication_editorial import TransferRevision, render_concept_html
from wswo_lagen.publication_inventory import HTML_PAGE, publication_inventory
from wswo_lagen.publication_metadata import render_publication_metadata
from wswo_lagen.publication_provenance import (
    PublicationProvenance,
    PublishedFileEvidence,
    _assert_public_values,
    osm_evidence,
    render_package_rights,
)
from wswo_lagen.publication_readme import render_publication_readme


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode(
        "utf-8"
    )


def _manifest(hashes: dict[str, str]) -> bytes:
    return "".join(
        f"{digest}  {name}\n" for name, digest in sorted(hashes.items())
    ).encode("ascii")


def render_transfer_revision(
    previous: Path,
    revision: TransferRevision,
    version_notes: str,
    *,
    config: PublicationConfig | None = None,
    osm_database: bytes | None = None,
) -> dict[str, bytes]:
    """Maak de versiespecifieke documenten uit een apart bewaarde documentenset.

    Gebruik de eerder vastgelegde SHA-256 van het originele manifest als anker.
    Lees geen geobestanden en schrijf niets. De aanroeper borgt de identiteit
    van de overige bestanden in afzonderlijke staging. Alle bestaande
    bevindingen blijven geldig. Dit is geen pakketcontrole of vrijgave.
    """
    original = {
        name: (previous / name).read_bytes()
        for name in ("README.md", "RIGHTS.txt", "PROVENANCE.json", "METADATA.jsonld")
    }
    manifest = (previous / "SHA256SUMS.txt").read_bytes()
    decision = revision.decisions
    anchor = (
        decision.staging_manifest_sha256
        if decision
        else revision.previous_manifest_sha256
    )
    correction = revision.corrected_manifest_sha256
    if correction:
        anchor = correction
    access = revision.public_access
    if access:
        anchor = access.previous_manifest_sha256
    product = revision.product_license
    if product:
        anchor = product.previous_manifest_sha256
    delivery = revision.delivery
    if delivery:
        anchor = delivery.previous_manifest_sha256
    if sha256(manifest).hexdigest() != anchor:
        raise ValueError(
            "Het oorspronkelijke manifest wijkt af van het vastgelegde bewijs."
        )
    hashes = {name: sha256(content).hexdigest() for name, content in original.items()}
    old = PublicationProvenance.model_validate(json.loads(original["PROVENANCE.json"]))
    if old.has_html:
        original[HTML_PAGE.name] = (previous / HTML_PAGE.name).read_bytes()
        hashes[HTML_PAGE.name] = sha256(original[HTML_PAGE.name]).hexdigest()
    if delivery:
        if (
            config is not None
            or not product
            or not access
            or not old.has_html
            or old.production.trial is not None
            or old.editorial != revision.model_copy(update={"delivery": None})
            or old.version_notes != version_notes
        ):
            raise ValueError(
                "Eindredactie mag eerdere besluiten of feiten niet wijzigen."
            )
    elif product:
        if (
            config is not None
            or not access
            or not old.has_html
            or old.production.trial is not None
            or old.rights.transfer_pending
            or product.license != old.rights.license
            or old.editorial != revision.model_copy(update={"product_license": None})
            or old.version_notes != version_notes
        ):
            raise ValueError(
                "Het productlicentiebesluit moet aansluiten op het openbare pakket en de bestaande licentie."
            )
    elif access:
        if (
            config is not None
            or not old.has_html
            or old.production.trial is not None
            or old.rights.transfer_pending
            or old.editorial != revision.model_copy(update={"public_access": None})
            or old.version_notes != version_notes
        ):
            raise ValueError(
                "Publieke toegang mag de productie, eerdere besluiten of blokkades niet wijzigen."
            )
    elif correction:
        if (
            config is not None
            or revision.template != "overdracht-v2"
            or old.editorial
            != revision.model_copy(
                update={
                    "template": "overdracht-v1",
                    "corrected_manifest_sha256": None,
                    "points": None,
                }
            )
            or old.version_notes != version_notes
        ):
            raise ValueError(
                "Een tekstcorrectie mag geen eerdere besluiten of feiten wijzigen."
            )
    elif decision:
        if (
            config is None
            or old.editorial is None
            or old.editorial.decisions is not None
            or old.editorial != revision.model_copy(update={"decisions": None})
            or old.version_notes != version_notes
        ):
            raise ValueError(
                "Het besluit moet aansluiten op de gecontroleerde stagingversie."
            )
    elif (
        config is not None
        or old.editorial is not None
        or old.version_notes != revision.previous_version_notes
    ):
        raise ValueError(
            "De oorspronkelijke versietoelichting of tekstversie wijkt af."
        )
    for record in old.files:
        if record.name in original:
            if record.sha256 != hashes[record.name] or record.size_bytes != len(
                original[record.name]
            ):
                raise ValueError(
                    f"Oorspronkelijke bewijsregel wijkt af voor {record.name}."
                )
        else:
            hashes[record.name] = record.sha256
    inventory = {
        item.name
        for item in publication_inventory(old.rights.dataset, html=old.has_html)
        if item.role != "manifest"
    }
    if (
        {record.name for record in old.files} != inventory
        or len(old.files) != len(inventory)
        or _manifest(hashes) != manifest
    ):
        raise ValueError(
            "Oorspronkelijke documenten of inventaris wijken af van het manifest."
        )
    notes = TypeAdapter(Text).validate_python(version_notes)
    _assert_public_values([notes, revision.model_dump(mode="json")])
    revised = old.model_copy(update={"editorial": revision, "version_notes": notes})
    if not access and not correction and decision and config is not None:
        previous_rights = old.rights
        dataset = previous_rights.dataset
        current = resolve_publication_rights(
            config,
            dataset,
            previous_rights.version,
            previous_rights.issued,
            old.source_files,
        )
        validate_resolved_source_rights(current, old.source_files)
        if (
            decision.reference != config.publisher.decision.reference
            or (decision.regulatory_question or "")
            != " ".join(config.datasets[dataset].regulation.decision.open_issues)
            or current.regulatory_review_pending
            != previous_rights.regulatory_review_pending
            or current.applicable_legislation != previous_rights.applicable_legislation
            or current.hvd_categories != previous_rights.hvd_categories
        ):
            raise ValueError(
                "Uitgeverbesluit of wettelijke beoordeling sluit niet aan."
            )
        for spec in publication_inventory(dataset):
            if spec.embeds_metadata and _expected(
                spec.name, previous_rights
            ) != _expected(spec.name, current):
                raise ValueError("Het besluit wijzigt ingebedde bestandsmetadata.")
        _assert_public_values(current.model_dump(mode="json"))
        revised = revised.model_copy(update={"rights": current})
    documents = {
        "README.md": render_publication_readme(revised).encode("utf-8"),
        "RIGHTS.txt": render_package_rights(revised).encode("utf-8"),
    }
    if revised.has_html:
        documents[HTML_PAGE.name] = render_concept_html(revised).encode()
    hashes.update({n: sha256(content).hexdigest() for n, content in documents.items()})
    records = tuple(
        record.model_copy(
            update={
                "sha256": hashes[record.name],
                "size_bytes": len(documents[record.name]),
            }
        )
        if record.name in documents
        else record
        for record in old.files
    )
    if revised.has_html and not old.has_html:
        records += (
            PublishedFileEvidence(
                name=HTML_PAGE.name,
                meaning=HTML_PAGE.title,
                sha256=hashes[HTML_PAGE.name],
                size_bytes=len(documents[HTML_PAGE.name]),
                production_sha256=None,
                source_inputs=(),
                derived_from_files=(),
                software_step=None,
                license=None,
            ),
        )
    if revised.has_osm != (osm_database is not None):
        raise ValueError("De OSM-databank ontbreekt of hoort niet bij deze levering.")
    if osm_database is not None:
        evidence = osm_evidence(
            revised, sha256(osm_database).hexdigest(), len(osm_database)
        )
        hashes[evidence.name] = evidence.sha256
        records += (evidence,)
    revised = revised.model_copy(update={"files": records})
    documents["PROVENANCE.json"] = _json(revised.model_dump(mode="json"))
    hashes["PROVENANCE.json"] = sha256(documents["PROVENANCE.json"]).hexdigest()
    documents["METADATA.jsonld"] = _json(
        render_publication_metadata(revised, hashes["PROVENANCE.json"])
    )
    hashes["METADATA.jsonld"] = sha256(documents["METADATA.jsonld"]).hexdigest()
    documents["SHA256SUMS.txt"] = _manifest(hashes)
    return documents
