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


@pytest.mark.parametrize("dataset", NAMES)
def test_public_draft_keeps_checked_documents_and_restrictions(tmp_path, dataset):
    old, rev = _original(tmp_path, dataset)
    first = render_transfer_revision(tmp_path, rev, NOTES)
    for name, value in first.items():
        (tmp_path / name).write_bytes(value)
    prior = validate_publication_metadata(tmp_path)
    anchor = sha256(first["SHA256SUMS.txt"]).hexdigest()
    new = rev.model_copy(
        update={"template": "overdracht-v2", "corrected_manifest_sha256": anchor}
    )
    with pytest.raises(ValueError, match="tekstcorrectie"):
        render_transfer_revision(tmp_path, new, "Andere versie")
    with pytest.raises(ValueError, match="manifest"):
        render_transfer_revision(
            tmp_path,
            new.model_copy(update={"corrected_manifest_sha256": "a" * 64}),
            NOTES,
        )
    result = render_transfer_revision(tmp_path, new, NOTES)
    for name, value in result.items():
        (tmp_path / name).write_bytes(value)
    proof = validate_publication_metadata(tmp_path)
    verify_inventory_checksums(tmp_path, dataset)
    assert proof.rights == prior.rights == old.rights
    assert proof.quality == prior.quality == old.quality
    assert proof.editorial == new
    assert render_publication_readme(prior).encode() == first["README.md"]
    md = result["README.md"].decode()
    assert "interne overdracht" not in md and "vrijgegeven" not in md
    assert "Beoogde licentie" not in md and "CC BY" not in md
    html = result["index.html"].decode()
    assert "<table>" in html and "<h1>" in html and 'href="RIGHTS.txt"' in html
    assert "interne overdracht" not in html and "Beoogde licentie" not in html
    assert result["SHA256SUMS.txt"].count(b"  index.html\n") == 1
    (tmp_path / "index.html").write_bytes(b"Gewijzigd")
    _write_checksums(tmp_path, dataset)
    with pytest.raises(ValueError, match=r"index\.html"):
        validate_publication_metadata(tmp_path)
    (tmp_path / "index.html").unlink()
    with pytest.raises(FileNotFoundError, match=r"index\.html"):
        verify_inventory_checksums(tmp_path, dataset)
    meta = json.loads(result["METADATA.jsonld"])
    assert meta["dct:accessRights"]["@id"].endswith("/NON_PUBLIC")
    assert all("dct:license" not in d for d in meta["dcat:distribution"])
    assert "\n\n## Kwaliteit en volledigheid" in md
    if dataset in {"inwoners", "autos"}:
        from wswo_lagen.inwoners import build as people
        from wswo_lagen.autos import build as cars

        common = {
            people.VBO_ID_COLUMN,
            people.CBS_BUURTCODE_COLUMN,
            people.AANTAL_WOONVBO_COLUMN,
        }
        metrics = (
            {
                people.AANTAL_INWONERS_COLUMN,
                people.AANTAL_HUISHOUDENS_COLUMN,
                people.INWONERS_OBV_HUISHOUDENS_COLUMN,
                people.INWONERS_OBV_WOONVBO_COLUMN,
            }
            if dataset == "inwoners"
            else {cars.PERSONENAUTOS_COLUMN, cars.PERSONENAUTOS_TOTAAL_COLUMN}
        )
        assert {
            line.split("`")[1] for line in md.splitlines() if line.startswith("| `")
        } == common | metrics
        assert str(old.software.parameters["cbs_year"]) in md
    elif dataset == "functioneel_landgebruik":
        from wswo_lagen.functioneel_landgebruik.legenda import SOURCE_PALETTE

        for e in SOURCE_PALETTE:
            assert f"| {e.value} |" in md and f"{e.label} |" in md
        assert "Bij aangevulde cellen" in md
    else:
        assert "EPSG:7415" in md and "EPSG:28992" in md
        assert "75e percentiel" in md and "5 cm" in md and "maximaal 5 meter" in md


@pytest.mark.parametrize("pending", [True, False])
def test_license_is_independent_of_access_and_technical_hold(tmp_path, pending):
    from wswo_lagen.publication_editorial import DecisionUpdate
    from wswo_lagen.publication_metadata import render_publication_metadata

    old, rev = _original(tmp_path, "dem")
    decision = DecisionUpdate(
        reference="Besluit",
        staging_manifest_sha256="b" * 64,
        regulatory_question="Toets HVD",
        technical_holds=("Inconsistent leesresultaat",),
    )
    rights = old.rights.model_copy(
        update={
            "transfer_pending": False,
            "sources": tuple(
                s.model_copy(update={"review_pending": pending})
                for s in old.rights.sources
            ),
        }
    )
    proof = old.model_copy(
        update={
            "rights": rights,
            "editorial": rev.model_copy(
                update={"template": "overdracht-v2", "decisions": decision}
            ),
        }
    )
    md = render_publication_readme(proof)
    txt = render_package_rights(proof)
    meta = render_publication_metadata(proof, "a" * 64)
    assert "Inconsistent leesresultaat" not in md and "Toets HVD" not in md
    assert "Toets HVD" in txt and "niet vrijgegeven" in txt
    assert "Beoogde licentie" not in md and ("Licentie ·" in md) != pending
    assert ("De beoogde licentie" in txt) == pending
    assert meta["dct:accessRights"]["@id"].endswith("/NON_PUBLIC")
    for d in meta["dcat:distribution"]:
        if pending:
            assert (
                "dct:license" not in d
                and "Beoogde licentie" in d["dct:rights"]["rdfs:label"]["@value"]
            )
        else:
            assert d["dct:license"]["@id"] == rights.license.uri
            assert (
                "Licentie ·" in md
                and "De vastgestelde productlicentie bij openbare uitgifte" in txt
            )


def test_dem_legend_and_floor_level_follow_recorded_run(tmp_path):
    import re
    from wswo_lagen.dem import herkomst

    old, rev = _original(tmp_path, "dem")
    proof = old.model_copy(
        update={"editorial": rev.model_copy(update={"template": "overdracht-v2"})},
        deep=True,
    )
    params = proof.software.parameters
    params["ahn_versions"] = [6, 5, 4]
    quality = proof.quality.measurement
    counts = quality.inside_landgebied
    quality2 = quality.model_copy(
        update={"other_land": counts.model_copy(update={"nodata_percentage": 0.17})}
    )
    proof = proof.model_copy(
        update={"quality": proof.quality.model_copy(update={"measurement": quality2})}
    )
    md = render_publication_readme(proof)

    def codes(text):
        return [int(c) for c in re.findall(r"^\| (\d+) \|", text, re.M)]

    assert codes(md) == [0, 4, 5, 6, herkomst.INTERPOLATED, herkomst.BUILDING]
    assert "| 6 | Oorspronkelijke maaiveldhoogte AHN6 |" in md
    assert md.index("99,83%") < md.index("75,00%")
    params["ahn_versions"] = [5]
    params["config"].update(
        building_percentile=60,
        building_offset_m=-0.08,
        building_initial_buffer_m=2,
        building_buffer_step_m=0.5,
        building_max_search_distance_m=4,
        interpolation_max_distance_m=0,
    )
    md = render_publication_readme(proof)
    assert codes(md) == [0, 5, herkomst.BUILDING]
    assert (
        "60e percentiel" in md
        and "8 cm van afgetrokken" in md
        and "75e percentiel" not in md
    )
    assert (
        "begint bij 2 meter" in md
        and "met 0,5 meter" in md
        and "maximaal 4 meter" in md
    )
    del params["config"]["building_offset_m"]
    with pytest.raises(ValueError, match="config"):
        render_publication_readme(proof)


@pytest.mark.parametrize(
    "dataset,key,value",
    [
        ("inwoners", "cbs_year", 1999),
        ("autos", "cbs_year", None),
        ("functioneel_landgebruik", "resolution_m", 17),
        ("functioneel_landgebruik", "gap_fill_distance_m", -1),
        ("dem", "ahn_versions", [99]),
    ],
)
def test_concept_rejects_inconsistent_run_evidence(tmp_path, dataset, key, value):
    old, rev = _original(tmp_path, dataset)
    proof = old.model_copy(
        update={"editorial": rev.model_copy(update={"template": "overdracht-v2"})},
        deep=True,
    )
    proof.software.parameters[key] = value
    with pytest.raises(
        ValueError, match="CBS-jaar|Resolutie|zoekafstand|AHN-generatie"
    ):
        render_publication_readme(proof)


def test_point_schema_and_shortage_use_the_control_layer(tmp_path):
    import sqlite3
    import pyarrow as pa
    import pyarrow.parquet as pq
    from wswo_lagen.publication_editorial import point_evidence

    old, rev = _original(tmp_path / "pakket", "inwoners")
    fields = [
        "identificatie",
        "buurtcode",
        "pand_identificatie",
        "aantal_inwoners",
        "aantal_huishoudens",
        "aantal_woonvbo",
        "inwoners_obv_woonvbo",
        "inwoners_obv_huishoudens",
    ]
    pq.write_table(
        pa.table({name: [1] for name in fields}), tmp_path / "inwoners.parquet"
    )
    with sqlite3.connect(tmp_path / "inwoners.gpkg") as db:
        db.execute(f"create table inwoners ({','.join(fields)})")
    db.close()
    with sqlite3.connect(tmp_path / "controle.gpkg") as db:
        db.execute(
            "create table cbs_buurtcontrole (methode,reden,referentie,berekende_som,verschil,woonvbos,uitgevoerde_woonvbos)"
        )
        db.execute(
            "insert into cbs_buurtcontrole values ('inwoners_obv_woonvbo','zonder_woonvbo',21,0,-21,0,0)"
        )
        db.execute(
            "insert into cbs_buurtcontrole values ('inwoners_obv_huishoudens','zonder_woonvbo',21,0,-21,0,0)"
        )
        for method in old.quality.measurement.methods:
            db.execute(
                "insert into cbs_buurtcontrole values (?, 'onbekend_cbs',null,null,null,2,2)",
                (method,),
            )
        db.execute(
            "insert into cbs_buurtcontrole values ('inwoners_obv_woonvbo','gelijk',0,0,0,1,1)"
        )
        db.execute(
            "insert into cbs_buurtcontrole values ('inwoners_obv_huishoudens','zonder_huishoudennoemer',0,null,null,1,1)"
        )
    db.close()
    methods = {
        k: v.model_copy(
            update={
                "unknown_reference_neighbourhoods": 1,
                "shortage": 21.0,
                "excess": 0.0,
                "different_neighbourhoods": 1,
            }
        )
        for k, v in old.quality.measurement.methods.items()
    }
    report = old.quality.model_copy(
        update={
            "measurement": old.quality.measurement.model_copy(
                update={"neighbourhoods": 3, "methods": methods}
            )
        }
    )
    points = point_evidence(tmp_path, report)
    assert (
        points.has_pand
        and points.missing_households == points.missing_vbos == 1
        and points.shortage_without_vbos == 21
    )
    proof = old.model_copy(
        update={
            "quality": report,
            "editorial": rev.model_copy(
                update={"template": "overdracht-v2", "points": points}
            ),
        }
    )
    md = render_publication_readme(proof)
    assert "21 inwoners" in md and ".- In" not in md and "pand_identificatie" in md
    assert "1 buurt " in md and "1 buurten" not in md
    methods["inwoners_obv_woonvbo"].shortage = 17
    assert "Daardoor konden" not in render_publication_readme(proof)
    pq.write_table(pa.table({"identificatie": [1]}), tmp_path / "inwoners.parquet")
    with pytest.raises(ValueError, match="Veld ontbreekt"):
        point_evidence(tmp_path, report)


def test_no_gap_filling_and_no_inferred_survey_dates(tmp_path):
    from wswo_lagen.publication_editorial import render_concept_html

    for dataset in ("functioneel_landgebruik", "dem"):
        old, rev = _original(tmp_path / dataset, dataset)
        proof = old.model_copy(
            update={
                "version_notes": "<script>alert(1)</script>",
                "editorial": rev.model_copy(update={"template": "overdracht-v2"}),
            },
            deep=True,
        )
        if dataset == "dem":
            proof.software.parameters["config"]["building_offset_m"] = 0
            assert "Extern DTM" in render_publication_readme(proof)
            proof.software.parameters["ahn_versions"] = [4, 5]
        else:
            proof.software.parameters["gap_fill_distance_m"] = 0
        html = render_concept_html(proof)
        assert "<script>" not in html and "&lt;script&gt;" in html
        assert "Bij aangevulde cellen" not in html and "cm bij opgeteld" not in html
        assert "verschillende jaren" not in html and "Extern DTM" not in html


@pytest.mark.parametrize("dataset", NAMES)
def test_explicit_access_preserves_restrictions_and_previous_evidence(
    tmp_path, dataset
):
    from wswo_lagen.publication_editorial import DecisionUpdate, PublicAccess

    old, rev = _original(tmp_path, dataset)
    holds = ("Afwijkende metingen",) if dataset == "dem" else ()
    decision = DecisionUpdate(
        reference="Overdracht",
        staging_manifest_sha256="b" * 64,
        regulatory_question="Oordeel uitgever",
        technical_holds=holds,
    )
    first = rev.model_copy(update={"template": "overdracht-v2", "decisions": decision})
    pending = dataset in ("functioneel_landgebruik", "dem")
    rights = old.rights.model_copy(
        update={
            "transfer_pending": False,
            "sources": tuple(
                s.model_copy(update={"review_pending": pending})
                for s in old.rights.sources
            ),
        }
    )
    before = revised_inputs(old).model_copy(
        update={"rights": rights, "editorial": first}
    )
    from wswo_lagen.publication_editorial import render_concept_html

    md = render_publication_readme(before).encode()
    html = render_concept_html(before).encode()
    (tmp_path / "README.md").write_bytes(md)
    (tmp_path / "index.html").write_bytes(html)
    (tmp_path / "RIGHTS.txt").write_bytes(render_package_rights(before).encode())
    prior = write_publication_metadata(tmp_path, before)
    _write_checksums(tmp_path, dataset)
    source = sha256((tmp_path / "SHA256SUMS.txt").read_bytes()).hexdigest()
    request = PublicAccess(
        reference="Opdracht openbare toegang", previous_manifest_sha256=source
    )
    new = first.model_copy(update={"public_access": request})
    with pytest.raises(ValueError, match="Publieke toegang"):
        render_transfer_revision(
            tmp_path, new.model_copy(update={"decisions": None}), prior.version_notes
        )
    result = render_transfer_revision(tmp_path, new, prior.version_notes)
    assert result["README.md"] == md and result["index.html"] == html
    assert b"interne overdracht" not in result["RIGHTS.txt"]
    assert b"beoordeelt" in result["RIGHTS.txt"]
    for name, value in result.items():
        (tmp_path / name).write_bytes(value)
    verify_inventory_checksums(tmp_path, dataset)
    after = validate_publication_metadata(tmp_path)
    assert after.rights == prior.rights and after.quality == prior.quality
    assert (
        after.production == prior.production
        and after.applicability == prior.applicability
    )
    assert after.editorial.decisions.technical_holds == holds
    meta = json.loads(result["METADATA.jsonld"])
    assert meta["dct:accessRights"]["@id"].endswith("/PUBLIC")
    assert all(
        ("dct:license" not in item) == pending for item in meta["dcat:distribution"]
    )
    with pytest.raises(ValueError, match="manifest"):
        render_transfer_revision(tmp_path, new, prior.version_notes)

    from wswo_lagen.publication_editorial import ProductLicenseDecision

    product = ProductLicenseDecision(
        reference="Vaststelling productlicentie",
        previous_manifest_sha256=sha256(result["SHA256SUMS.txt"]).hexdigest(),
        license=rights.license,
    )
    final = new.model_copy(update={"product_license": product})
    with pytest.raises(ValueError, match="productlicentiebesluit"):
        render_transfer_revision(
            tmp_path, final.model_copy(update={"decisions": None}), prior.version_notes
        )
    wrong = product.model_copy(
        update={"license": rights.license.model_copy(update={"identifier": "CC0"})}
    )
    with pytest.raises(ValueError, match="productlicentiebesluit"):
        render_transfer_revision(
            tmp_path,
            new.model_copy(update={"product_license": wrong}),
            prior.version_notes,
        )
    documents = render_transfer_revision(tmp_path, final, prior.version_notes)
    for name in ("README.md", "index.html", "RIGHTS.txt", "METADATA.jsonld"):
        assert b"CC BY 4.0" in documents[name]
        assert b"beoogde licentie" not in documents[name].lower()
        assert rights.license.uri.encode() in documents[name]
    sources = b"De oorspronkelijke brongegevens"
    assert (
        documents["RIGHTS.txt"].split(sources)[1]
        == result["RIGHTS.txt"].split(sources)[1]
    )
    metadata = json.loads(documents["METADATA.jsonld"])
    for item in [metadata, *metadata["dcat:distribution"]]:
        assert item["dct:license"]["@id"] == rights.license.uri
    for name, value in documents.items():
        (tmp_path / name).write_bytes(value)
    verify_inventory_checksums(tmp_path, dataset)
    verified = validate_publication_metadata(tmp_path)
    assert verified.rights == after.rights
    assert verified.quality == after.quality
    assert verified.editorial.decisions == decision
    assert verified.editorial.public_access == request
    assert verified.editorial.product_license == product
    with pytest.raises(ValueError, match="manifest"):
        render_transfer_revision(tmp_path, final, prior.version_notes)

    from wswo_lagen.publication_editorial import Delivery
    from wswo_lagen.publication_config import License

    manifest = sha256(documents["SHA256SUMS.txt"]).hexdigest()
    delivery = Delivery(previous_manifest_sha256=manifest)
    release = final.model_copy(update={"delivery": delivery})
    corrected = render_transfer_revision(tmp_path, release, prior.version_notes)
    assert b"OPENSTAANDE BEOORDELINGEN" in documents["RIGHTS.txt"]
    assert b"OPENSTAANDE BEOORDELINGEN" not in corrected["RIGHTS.txt"]
    assert b"Bijdrage aan methodiek" in corrected["RIGHTS.txt"]
    for name, value in corrected.items():
        (tmp_path / name).write_bytes(value)
    verify_inventory_checksums(tmp_path, dataset)
    edited = validate_publication_metadata(tmp_path)
    from wswo_lagen.publication_editorial import render_internal_reviews

    internal = render_internal_reviews(edited)
    assert internal.startswith("OPENSTAANDE BEOORDELINGEN")
    assert internal.encode() in documents["RIGHTS.txt"]
    assert "Oordeel uitgever" in internal
    assert edited.rights == verified.rights
    assert edited.editorial.decisions == verified.editorial.decisions
    if dataset == "inwoners":
        assert b"in vergelijkbare buurten" not in corrected["README.md"]
        methods = edited.quality.measurement.methods
        for count, percentage, expected in (
            (
                18035265,
                0.4566857770378795,
                "+0,46% bij de huishoudensmethode is berekend ten opzichte van 18.035.265",
            ),
            (
                1100,
                -0.5,
                "-0,50% bij de huishoudensmethode is berekend ten opzichte van 1.100",
            ),
        ):
            key = "inwoners_obv_huishoudens"
            methods[key] = methods[key].model_copy(
                update={
                    "comparable_reference": count,
                    "difference_percentage": percentage,
                }
            )
            for text in (
                render_publication_readme(edited),
                render_concept_html(edited),
            ):
                assert expected + " inwoners in vergelijkbare buurten" in text
    if dataset == "functioneel_landgebruik":
        from wswo_lagen.publication_metadata import render_publication_metadata

        key = "landuse_inputs/drinking_water_gpkg"
        digest = sha256(b"interne selectie").hexdigest()
        reviews_hash = sha256(b"beoordelingen").hexdigest()
        source = rights.sources[0].model_copy(
            update={
                "source": "OpenStreetMap",
                "license": License(
                    identifier="ODbL-1.0",
                    uri="https://opendatacommons.org/licenses/odbl/1-0/",
                ),
                "conditions": ("Extra bronvoorwaarde",),
                "attribution": ("© OpenStreetMap contributors",),
            }
        )
        reviews = rights.sources[0].model_copy(
            update={
                "source": "drinkwater_beoordelingen.json",
                "sha256": reviews_hash,
            }
        )
        step = edited.software.model_copy(
            update={
                "outputs": {"file": digest},
                "inputs": {"input_1": reviews_hash},
            }
        )
        edited = edited.model_copy(
            update={
                "rights": rights.model_copy(
                    update={"sources": (*rights.sources, source, reviews)}
                ),
                "software": edited.software.model_copy(
                    update={
                        "inputs": {**edited.software.inputs, key: digest},
                        "dependencies": {key + "/ontvangst-1": step},
                    }
                ),
            }
        )
        (tmp_path / "drinkwaterlocaties.gpkg").write_bytes(b"interne selectie")
        with pytest.raises(ValueError, match="buiten de publicatie-inventaris"):
            verify_inventory_checksums(tmp_path, dataset)
        assert "Extra bronvoorwaarde" in render_package_rights(edited)
        tag = step.software.packages["waterlagen"].release.release_url.split("/")[-1]
        url = f"https://github.com/d2hydro/waterlagen/blob/{tag}/packages/waterlagen/src/waterlagen/osm_drinkwater/"
        meta = render_publication_metadata(edited, "e" * 64)
        for text in (
            render_package_rights(edited),
            render_publication_readme(edited),
            render_concept_html(edited),
            json.dumps(meta),
        ):
            assert "drinkwaterlocaties.gpkg" not in text
            assert url + "download.py" in text
            assert url + "drinkwater_beoordelingen.json" in text
        for text in (
            render_package_rights(edited),
            render_publication_readme(edited),
            render_concept_html(edited),
        ):
            assert "ODbL 1.0" in text and "OpenStreetMap" in text
        assert meta["dct:license"]["@id"] == rights.license.uri
        assert meta["dct:accessRights"]["@id"].endswith("/PUBLIC")
        assert all(
            d["dct:license"]["@id"] == rights.license.uri
            for d in meta["dcat:distribution"]
        )
        step.inputs["input_1"] = "f" * 64
        with pytest.raises(ValueError, match="Drinkwaterbeoordelingen"):
            render_package_rights(edited)
        step.outputs.clear()
        with pytest.raises(ValueError, match="eenduidige omzetting"):
            render_package_rights(edited)
