"""Documenttests met korte tekstbestanden als stand-ins voor de geodata."""

import json
from hashlib import sha256
from pathlib import Path

import pytest

from test_publication_metadata import NAMES, prepare_metadata_fixture
from wswo_lagen.publication_editorial import TransferRevision
from wswo_lagen.publication_metadata import (
    validate_publication_metadata,
    write_publication_metadata,
)
from wswo_lagen.publication_package import (
    _write_checksums,
    check_publication_package,
    verify_inventory_checksums,
)
from wswo_lagen.publication_provenance import render_package_rights
from wswo_lagen.publication_readme import render_publication_readme
from wswo_lagen.publication_revision import render_transfer_revision

NOTES = "Eerste landelijke uitgave van de WSWO-basislagen."
DOCS = {
    "README.md",
    "RIGHTS.txt",
    "METADATA.jsonld",
    "PROVENANCE.json",
    "SHA256SUMS.txt",
}


def _original(path: Path, dataset: str):
    inputs = prepare_metadata_fixture(path, dataset)
    rights = inputs.rights.model_copy(
        update={"transfer_pending": True, "regulatory_review_pending": True}
    )
    inputs = inputs.model_copy(update={"rights": rights})
    (path / "README.md").write_bytes(render_publication_readme(inputs).encode())
    (path / "RIGHTS.txt").write_bytes(render_package_rights(inputs).encode())
    old = write_publication_metadata(path, inputs)
    _write_checksums(path, dataset)
    assert "editorial" not in json.loads((path / "PROVENANCE.json").read_bytes())
    assert validate_publication_metadata(path) == old
    rev = TransferRevision(
        previous_version_notes=inputs.version_notes,
        previous_manifest_sha256=sha256(
            (path / "SHA256SUMS.txt").read_bytes()
        ).hexdigest(),
        template="overdracht-v1",
        epsg=7415 if dataset == "dem" else 28992,
        dem_scale=0.01 if dataset == "dem" else None,
    )
    return old, rev


@pytest.mark.parametrize("dataset", NAMES)
def test_transfer_revision_is_compatible_with_regular_document_checks(
    tmp_path, dataset
):
    oldpath = tmp_path / "original"
    old, rev = _original(oldpath, dataset)
    before = {p.name: p.read_bytes() for p in oldpath.iterdir()}
    archive = tmp_path / "documents"
    archive.mkdir()
    for name in DOCS:
        (archive / name).write_bytes(before[name])
    # Alleen de bewaarde documenten zijn bereikbaar.
    docs = render_transfer_revision(archive, rev, NOTES)
    assert set(docs) == DOCS
    stage = tmp_path / "stage"
    stage.mkdir()
    for name, content in (before | docs).items():
        (stage / name).write_bytes(content)
    verify_inventory_checksums(stage, dataset)
    revised = validate_publication_metadata(stage)
    assert revised.quality == old.quality
    assert revised.software == old.software
    assert revised.source_files == old.source_files
    assert revised.rights == old.rights
    assert revised.production == old.production
    assert revised.editorial == rev and revised.version_notes == NOTES
    assert {p.name: p.read_bytes() for p in oldpath.iterdir()} == before
    assert validate_publication_metadata(oldpath) == old
    for name in ("README.md", "RIGHTS.txt"):
        assert b"niet vrijgegeven" in docs[name] and b"{{" not in docs[name]
        assert docs[name].count(b"Bijdrage aan methodiek en software") == 1
    assert "Vermeld dat dit een fictieve bron is." in docs["RIGHTS.txt"].decode()
    md = docs["README.md"].decode()
    assert render_publication_readme(revised) == md
    assert md.count(NOTES) == 1 and old.version_notes not in md
    assert "Niet beschikbaar%" not in md
    # Een kop direct na de laatste tabelrij wordt soms als extra kolom gelezen.
    assert "\n\n## Kwaliteit en volledigheid\n\n" in md
    assert "|\n##" not in md
    assert "14 december" not in md and "15 december 2026" in md
    if dataset in {"autos", "inwoners"}:
        assert "1 buurt " in md
    else:
        assert "75,00%" in md
    metadata = json.loads(docs["METADATA.jsonld"])
    assert metadata["dct:accessRights"]["@id"].endswith("/NON_PUBLIC")
    assert metadata["adms:versionNotes"]["@value"] == NOTES
    # Ook met bijgewerkte hashes moet een vrije handmatige tekstwijziging opvallen.
    (stage / "README.md").write_bytes(b"Vrijgegeven\n")
    write_publication_metadata(stage, revised_inputs(revised))
    _write_checksums(stage, dataset)
    with pytest.raises(ValueError, match="README.md wijkt af"):
        check_publication_package(stage)
    (stage / "RIGHTS.txt").write_bytes(b"Vrijgegeven\n")
    with pytest.raises(ValueError, match="RIGHTS.txt wijkt af"):
        validate_publication_metadata(stage)


def revised_inputs(proof):
    from wswo_lagen.publication_provenance import PublicationInputs

    return PublicationInputs.model_validate(
        proof.model_dump(include=set(PublicationInputs.model_fields))
    )


def test_confirmed_transfer_keeps_source_regulation_and_integrity_separate(tmp_path):
    from wswo_lagen.publication_editorial import DecisionUpdate

    old, rev = _original(tmp_path, "dem")
    update = DecisionUpdate(
        reference="Testbesluit",
        staging_manifest_sha256="b" * 64,
        regulatory_question="Toets de wettelijke reikwijdte.",
        technical_holds=("Inconsistent leesresultaat",),
    )
    revision = rev.model_copy(update={"decisions": update})
    rights = old.rights.model_copy(
        update={
            "transfer_pending": False,
            "sources": tuple(
                s.model_copy(update={"review_pending": True})
                for s in old.rights.sources
            ),
        }
    )
    proof = old.model_copy(update={"rights": rights, "editorial": revision})
    text = render_package_rights(proof)
    assert (
        "Overdracht aan LVO" not in text and "Toets de wettelijke reikwijdte." in text
    )
    assert "- Testbron" in text and "Beoogde licentie" in render_publication_readme(
        proof
    )
    assert proof.model_dump()["editorial"]["decisions"]["technical_holds"] == (
        "Inconsistent leesresultaat",
    )
    assert "decisions" not in rev.model_dump()
    with pytest.raises(ValueError, match="landelijke overdracht"):
        render_package_rights(old.model_copy(update={"editorial": revision}))


def test_update_links_prior_manifest_and_rechecks_profile(tmp_path, monkeypatch):
    from wswo_lagen.publication_editorial import DecisionUpdate
    from wswo_lagen.publication_config import load_publication_config
    from wswo_lagen import publication_revision as module

    old, rev = _original(tmp_path, "inwoners")
    for name, value in render_transfer_revision(tmp_path, rev, NOTES).items():
        (tmp_path / name).write_bytes(value)
    config = load_publication_config(
        Path(__file__).parents[1] / "docs/reference/voorbeelden/publicatie.toml"
    )
    update = DecisionUpdate(
        reference=config.publisher.decision.reference,
        staging_manifest_sha256=sha256(
            (tmp_path / "SHA256SUMS.txt").read_bytes()
        ).hexdigest(),
        regulatory_question=config.datasets["inwoners"].regulation.decision.open_issues[
            0
        ],
    )
    revised = rev.model_copy(update={"decisions": update})
    with pytest.raises(ValueError, match="stagingversie"):
        render_transfer_revision(tmp_path, revised, NOTES)
    # Het echte profiel accepteert de fictieve Testbron niet.
    with pytest.raises(ValueError, match="Testbron"):
        render_transfer_revision(tmp_path, revised, NOTES, config=config)
    current = old.rights.model_copy(update={"transfer_pending": False})
    monkeypatch.setattr(module, "resolve_publication_rights", lambda *args: current)
    docs = render_transfer_revision(tmp_path, revised, NOTES, config=config)
    for name, value in docs.items():
        (tmp_path / name).write_bytes(value)
    proof = validate_publication_metadata(tmp_path)
    assert proof.rights == current and proof.editorial.decisions == update
    verify_inventory_checksums(tmp_path, "inwoners")
    with pytest.raises(ValueError, match="manifest"):
        render_transfer_revision(tmp_path, revised, NOTES, config=config)


def test_revision_requires_the_old_proof_and_a_pending_transfer(tmp_path):
    old, rev = _original(tmp_path, "inwoners")
    with pytest.raises(ValueError, match="oorspronkelijke manifest"):
        render_transfer_revision(
            tmp_path,
            rev.model_copy(update={"previous_manifest_sha256": "a" * 64}),
            NOTES,
        )
    with pytest.raises(ValueError, match="versietoelichting"):
        render_transfer_revision(
            tmp_path, rev.model_copy(update={"previous_version_notes": "Anders"}), NOTES
        )
    with pytest.raises(ValueError, match="Coördinatenstelsel"):
        render_transfer_revision(tmp_path, rev.model_copy(update={"epsg": 7415}), NOTES)
    with pytest.raises(ValueError, match="intern pad"):
        render_transfer_revision(tmp_path, rev, "Zie D:/test/test.txt")
    with pytest.raises(ValueError, match="landelijke overdracht"):
        render_publication_readme(
            old.model_copy(
                update={
                    "editorial": rev,
                    "rights": old.rights.model_copy(update={"transfer_pending": False}),
                }
            )
        )
    (tmp_path / "METADATA.jsonld").write_bytes(b"{}")
    with pytest.raises(ValueError, match="inventaris"):
        render_transfer_revision(tmp_path, rev, NOTES)
    (tmp_path / "RIGHTS.txt").write_bytes(b"gewijzigd")
    with pytest.raises(ValueError, match="bewijsregel"):
        render_transfer_revision(tmp_path, rev, NOTES)


def test_rights_distinguish_dates_rights_notices_and_pending_decisions(tmp_path):
    old, rev = _original(tmp_path, "functioneel_landgebruik")
    source = old.rights.sources[0]

    def make(name, license, edition):
        return source.model_copy(
            update={
                "source": name,
                "license": source.license.model_copy(
                    update={
                        "identifier": license,
                        "uri": "https://voorbeeld.nl/" + license,
                    }
                )
                if license
                else None,
                "version": edition,
                "reference_date": None,
                "review_pending": True,
            }
        )

    liwo = make(
        "LIWO test",
        None,
        "WCS-momentopname 2026-12-17T20:33:13Z (lokale versie-identificatie via SHA-256)",
    )
    brp = make(
        "BRP",
        "PDM-1.0",
        "GeoPackage met gpkg_contents.last_change 2026-11-30T23:00:08.039Z",
    )
    config = make("landgebruik_met_code.csv", "MIT", "voorbeeld 1")
    rights = old.rights.model_copy(update={"sources": (liwo, brp, brp, config)})
    proof = old.model_copy(
        update={"editorial": rev, "rights": rights, "version_notes": "Tekst *a* <b>"}
    )
    with pytest.raises(ValueError, match="MIT-vermeldingen"):
        render_package_rights(proof)
    notice = (
        f"Copyright (c) 2026 {config.supplier}\nPermission is hereby granted (test)"
    )
    rev = rev.model_copy(
        update={"mit_notices": {config.source: notice}, "liwo_resolution_m": 25}
    )
    proof = proof.model_copy(update={"editorial": rev})
    text = render_package_rights(proof)
    assert (
        text.count("Rechtenstatus: Public Domain Mark") == 1 and "SHA-256" not in text
    )
    assert "Gedownload op: 17 december 2026" in text
    assert "Bestandsdatum: 30 november 2026" in text
    assert notice in text and "Rechthebbende: " + config.supplier in text
    assert "- LIWO test" in text and "Gebruiksvoorwaarden: nog vast te stellen" in text
    md = render_publication_readme(proof)
    assert "25 × 25 meter" in md and r"Tekst \*a\* &lt;b&gt;" in md
    with pytest.raises(ValueError, match="LIWO-resolutie"):
        render_publication_readme(proof.model_copy(update={"rights": old.rights}))


def test_shortage_only_with_a_corresponding_quality_finding(tmp_path):
    from wswo_lagen.quality import QualityFinding

    old, rev = _original(tmp_path, "autos")
    report = old.quality.model_copy(deep=True)
    method = report.measurement.methods["personenautos"]
    method.different_neighbourhoods = 2
    method.shortage = 3
    proof = old.model_copy(update={"editorial": rev, "quality": report})
    assert "waardoor 3" not in render_publication_readme(proof)
    report.findings.append(
        QualityFinding(
            severity="warning",
            code="zonder_woonvbo",
            message="2 CBS-buurten: geen woon-VBO’s",
        )
    )
    assert "waardoor 3" in render_publication_readme(proof)
    method.excess = 4
    assert "waardoor 3" not in render_publication_readme(proof)
    method.reference = 0
    assert "(100,00%)" not in render_publication_readme(proof)
