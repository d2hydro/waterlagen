from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest
from test_publication_metadata import prepare_metadata_fixture
from test_software_provenance import make_release_fixtures
from waterlagen import software_patch, software_provenance
from waterlagen.official_releases import wheel_reference
from waterlagen.software_patch import (
    FileEdit,
    PatchEvidence,
    WheelPatch,
    cache_public_patch,
    patch_url,
)
from waterlagen.software_provenance import (
    SoftwareStep,
    capture_software,
    verify_software_steps,
)
from wswo_lagen.publication_provenance import _verify_inputs

COMMIT = "a" * 40


@pytest.fixture
def example(tmp_path, monkeypatch):
    store, versions = make_release_fixtures(tmp_path, monkeypatch)
    step = SoftwareStep(name="inwoners", software=capture_software(store, "waterlagen"))
    release, wheel = wheel_reference(store, "waterlagen", versions["waterlagen"])
    inventory = software_provenance._wheel_inventory(wheel, "waterlagen")
    member = "waterlagen/__init__.py"
    with ZipFile(wheel) as archive:
        source = archive.read(member)
    insert = "# Verantwoorde wijziging\n"
    after = sha256(insert.encode() + source).hexdigest()
    edit = FileEdit(
        member=member,
        offset=0,
        remove="",
        insert=insert,
        before_sha256=inventory[member],
        after_sha256=after,
    )
    patch = WheelPatch(
        package="waterlagen",
        version=release.version,
        wheel_sha256=release.sha256,
        base_content_sha256=software_provenance._inventory_hash(inventory),
        result_content_sha256=software_provenance._inventory_hash(
            {**inventory, member: after}
        ),
        edits=(edit,),
    )
    return store, step, patch


def _record(monkeypatch, store, patch):
    payload = patch.canonical_bytes()
    digest = sha256(payload).hexdigest()

    def read(url, timeout):
        assert url == patch_url(COMMIT, digest) and timeout > 0
        return BytesIO(payload)

    monkeypatch.setattr(software_patch, "urlopen", read)
    assert cache_public_patch(store, commit=COMMIT, sha256=digest) == patch
    return PatchEvidence(
        patch=patch,
        sha256=digest,
        commit=COMMIT,
        url=patch_url(COMMIT, digest),
        impact="Testwijziging",
        quality_control_sha256="b" * 64,
        original_run_sha256="c" * 64,
    )


def test_reconstruct_published_patch_and_bind_quality(example, monkeypatch, tmp_path):
    store, step, patch = example
    package = step.software.packages["waterlagen"]
    assert "patch" not in package.model_dump()
    package.content_sha256 = patch.result_content_sha256
    with pytest.raises(ValueError, match="bestandsinhoud"):
        verify_software_steps(store, step)
    record = _record(monkeypatch, store, patch)
    package.patch = record
    assert _record(monkeypatch, store, patch) == record
    verify_software_steps(store, step)
    inputs = prepare_metadata_fixture(tmp_path / "pakket", "inwoners")
    inputs.software.software.packages["waterlagen"] = package
    with pytest.raises(ValueError, match="andere kwaliteitscontrole"):
        _verify_inputs(inputs)
    package.patch = record.model_copy(
        update={"quality_control_sha256": inputs.quality.control_sha256}
    )
    _verify_inputs(inputs)
    target = store.software_reference_dir / "patches" / COMMIT / f"{record.sha256}.json"
    target.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="lokale referentie"):
        verify_software_steps(store, step)
    with pytest.raises(ValueError, match="Bestaande patchreferentie"):
        _record(monkeypatch, store, patch)
    target.unlink()
    with pytest.raises(ValueError, match="wheelreferentie"):
        verify_software_steps(store, step)
    package.patch = record.model_copy(update={"url": "https://example.org/patch"})
    with pytest.raises(ValueError, match="openbare referentie"):
        verify_software_steps(store, step)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("member", "../module.py", "modulepad"),
        ("member", "waterlagen/onbekend.py", "basiswheel"),
        ("offset", 999999999, "Ongeldig begin"),
        ("insert", "gewijzigd", "Afwijkend resultaat"),
        ("base_content_sha256", "e" * 64, "Basisinhoud"),
        ("result_content_sha256", "f" * 64, "bestandsinhoud"),
        ("wheel_sha256", "f" * 64, "openbare referentie"),
        ("duplicate", True, "modulepad"),
    ],
)
def test_bad_public_patch(example, monkeypatch, field, value, message):
    store, step, patch = example
    edits = patch.edits
    if field == "duplicate":
        patch = patch.model_copy(update={"edits": edits + edits})
    elif field in type(edits[0]).model_fields:
        patch = patch.model_copy(
            update={"edits": (edits[0].model_copy(update={field: value}),)}
        )
    else:
        patch = patch.model_copy(update={field: value})
    package = step.software.packages["waterlagen"]
    package.content_sha256 = patch.result_content_sha256
    package.patch = _record(monkeypatch, store, patch)
    with pytest.raises(ValueError, match=message):
        verify_software_steps(store, step)


def test_bad_external_reference(example, monkeypatch):
    store, _, patch = example
    data = patch.canonical_bytes() + b"\n"
    monkeypatch.setattr(software_patch, "urlopen", lambda *a, **kw: BytesIO(data))
    with pytest.raises(ValueError, match="SHA-256"):
        cache_public_patch(store, commit=COMMIT, sha256="0" * 64)
    with pytest.raises(ValueError, match="canonieke"):
        cache_public_patch(store, commit=COMMIT, sha256=sha256(data).hexdigest())
    with pytest.raises(ValueError):
        cache_public_patch(store, commit="../ongeldig", sha256="0" * 64)


def test_supplement_verifies_unchanged_run_and_report(tmp_path, example, monkeypatch):
    import json

    store, step, patch = example
    package = step.software.packages["waterlagen"]
    package.release = None
    package.content_sha256 = patch.result_content_sha256
    record = _record(monkeypatch, store, patch)
    report = tmp_path / "kwaliteit.json"
    report.write_bytes(
        json.dumps({"control_sha256": record.quality_control_sha256}).encode()
    )
    metadata = {
        "software_provenance": {
            "dependencies": {"onderdeel": step.model_dump(mode="json")}
        },
        "quality_control": {
            "status": "complete",
            "report_sha256": sha256(report.read_bytes()).hexdigest(),
        },
    }
    source = tmp_path / "run.json"
    original = json.dumps(metadata).encode()
    source.write_bytes(original)

    def bind():
        return software_provenance.verified_patch_package(
            store, tmp_path, record, dependency=("onderdeel",)
        )

    with pytest.raises(ValueError, match="andere productie"):
        bind()
    record = record.model_copy(
        update={"original_run_sha256": sha256(original).hexdigest()}
    )
    result = bind()
    assert result.patch == record and result.release is not None
    assert package.release is None and source.read_bytes() == original
    report.write_bytes(b"{}")
    with pytest.raises(ValueError, match="kwaliteitscontrole"):
        bind()
