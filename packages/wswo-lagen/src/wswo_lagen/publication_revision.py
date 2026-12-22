"""Documentcorrectie vanuit eerder gecontroleerd bewijs, zonder de datalaag te lezen."""

import json
from hashlib import sha256
from pathlib import Path

from pydantic import TypeAdapter

from wswo_lagen.publication_config import Text
from wswo_lagen.publication_editorial import TransferRevision
from wswo_lagen.publication_inventory import publication_inventory
from wswo_lagen.publication_metadata import render_publication_metadata
from wswo_lagen.publication_provenance import (
    PublicationProvenance,
    _assert_public_values,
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
    previous: Path, revision: TransferRevision, version_notes: str
) -> dict[str, bytes]:
    """Maak de vijf nieuwe documenten uit een apart bewaarde documentenset.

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
    if sha256(manifest).hexdigest() != revision.previous_manifest_sha256:
        raise ValueError(
            "Het oorspronkelijke manifest wijkt af van het vastgelegde bewijs."
        )
    hashes = {name: sha256(content).hexdigest() for name, content in original.items()}
    old = PublicationProvenance.model_validate(json.loads(original["PROVENANCE.json"]))
    if (
        old.editorial is not None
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
        for item in publication_inventory(old.rights.dataset)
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
    documents = {
        "README.md": render_publication_readme(revised).encode("utf-8"),
        "RIGHTS.txt": render_package_rights(revised).encode("utf-8"),
    }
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
    revised = revised.model_copy(update={"files": records})
    documents["PROVENANCE.json"] = _json(revised.model_dump(mode="json"))
    hashes["PROVENANCE.json"] = sha256(documents["PROVENANCE.json"]).hexdigest()
    documents["METADATA.jsonld"] = _json(
        render_publication_metadata(revised, hashes["PROVENANCE.json"])
    )
    hashes["METADATA.jsonld"] = sha256(documents["METADATA.jsonld"]).hexdigest()
    documents["SHA256SUMS.txt"] = _manifest(hashes)
    return documents
