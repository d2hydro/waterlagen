import json
import os
import shutil
from pathlib import Path

import pytest

from waterlagen._download_evidence import (
    collect_download,
    install_download,
    record_download_input,
)
from waterlagen._production import ProductionRun, _file_identity, production_run
from waterlagen._sources import prepare_cached
from waterlagen.datastore import DataStore
from waterlagen.source_provenance import (
    FileReference,
    SourceOrigin,
    archive_directory,
    archive_local_source,
    capture_source_file,
    complete_origin,
    prepare_public_source_files,
    resolve_source_file,
)


def test_example_register_only_supplements_documented_sources(tmp_path):
    register = (
        Path(__file__).resolve().parents[1]
        / "docs/reference/voorbeelden/source_metadata.json"
    )
    store = DataStore(_env_file=(), data_dir=tmp_path, source_metadata_file=register)
    for key, fields in json.loads(register.read_text(encoding="utf-8")).items():
        assert key.startswith("source:")
        SourceOrigin.model_validate(fields)
    origin = SourceOrigin(source="AHN6")
    resolved = complete_origin(store, "a" * 64, origin)
    assert resolved.archive_allowed is True
    assert resolved.license == "CC-BY-4.0"
    assert resolved.version is None
    denied = SourceOrigin(source="AHN6", archive_allowed=False)
    assert complete_origin(store, "b" * 64, denied).archive_allowed is False
    for name in (
        "GKW HYDAMO",
        "LIWO overstromingsgevoelige gebieden",
        "Wijk- en Buurtkaart",
    ):
        internal = complete_origin(store, "c" * 64, SourceOrigin(source=name))
        assert internal.archive_allowed is True and internal.license is None
        denied = SourceOrigin(source=name, archive_allowed=False)
        assert complete_origin(store, "d" * 64, denied).archive_allowed is False
    unknown = SourceOrigin(source="Onbekende bron")
    assert complete_origin(store, "c" * 64, unknown).archive_allowed is None


def test_logical_locations_survive_move_and_replacement(tmp_path):
    share = tmp_path / "share"
    share.mkdir()
    tile = share / "AHN6_2026_M_0_0.tif"
    tile.write_bytes(b"first tile")
    store = DataStore(
        _env_file=(),
        data_dir=tmp_path / "data",
        ahn6_data_dir=share,
        source_archive_dir=tmp_path / "arc",
    )
    origin = SourceOrigin(source="AHN6", archive_allowed=True)
    record = capture_source_file(store, tile, origin=origin)
    assert record.reference is not None
    logical = record.reference
    assert logical.datastore_key == "ahn6_data_dir"
    assert logical.relative_path == tile.name

    # Gelijke bytes op verschillende plaatsen krijgen dezelfde archiefkopie.
    copy = share / "kopie.tif"
    shutil.copyfile(tile, copy)
    capture_source_file(store, copy, origin=origin)
    assert [
        path.name
        for path in archive_directory(store).rglob("*")
        if path.is_file() and not path.name.endswith(".guard")
    ] == [logical.sha256]

    new_share = share.rename(tmp_path / "verhuisd")
    new_archive = archive_directory(store).rename(tmp_path / "ander-archief")
    moved = store.model_copy(
        update={"ahn6_data_dir": new_share, "source_archive_dir": new_archive}
    )
    assert resolve_source_file(moved, logical) == new_share / tile.name
    (new_share / tile.name).write_bytes(b"other tile")
    archived = resolve_source_file(moved, logical)
    assert archived.is_relative_to(new_archive)
    assert archived.read_bytes() == b"first tile"
    archived.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="afwijkende SHA-256"):
        resolve_source_file(moved, logical)


def test_late_supplement_resolves_local_file_without_public_paths(tmp_path):
    own = tmp_path / "persoonlijk"
    own.mkdir()
    source = own / "lokale.gpkg"
    source.write_bytes(b"districts")
    register = tmp_path / "register.json"
    store = DataStore(
        _env_file=(),
        data_dir=tmp_path / "data",
        source_metadata_file=register,
    )
    record = capture_source_file(store, source)
    assert record.reference is not None and record.origin.source is None
    with pytest.raises(ValueError, match="onvolledig"):
        prepare_public_source_files(store, {"local": {"area": record}})
    digest = record.reference.sha256
    register.write_text(
        json.dumps(
            {
                digest: {
                    "source": "Gebiedsgrenzen",
                    "supplier": "Voorbeeldleverancier",
                    "reference_date": "2025-01-01",
                    "original_filename": str(source),
                    "download_url": "https://gebruiker:wachtwoord@example.org/levering?token=prive",
                    "license": "Voorbeeldlicentie",
                    "rights": "Interne archivering toegestaan",
                    "archive_allowed": True,
                }
            }
        ),
        encoding="utf-8",
    )
    archive_local_source(store, source, sha256=digest)
    source.unlink()
    public = prepare_public_source_files(store, {"local": {"area": record}})
    text = json.dumps(public)
    for private in (
        str(tmp_path),
        "persoonlijk",
        "gebruiker",
        "wachtwoord",
        "token",
        "prive",
    ):
        assert private not in text
    evidence = public["local"]["area"]
    assert evidence["origin"]["download_url"] == "https://example.org/levering"
    assert evidence["origin"]["original_filename"] == "lokale.gpkg"
    assert (
        resolve_source_file(
            store, FileReference.model_validate(evidence["reference"])
        ).read_bytes()
        == b"districts"
    )


@pytest.mark.parametrize("change", ["bytes", "missing_attachment", "new_attachment"])
def test_run_checks_actual_bytes_and_optional_attachments(tmp_path, change):
    source = tmp_path / "terrain.tif"
    source.write_bytes(b"first")
    attachment = tmp_path / "terrain.tif.msk"
    if change != "new_attachment":
        attachment.write_bytes(b"mask")
    store = DataStore(_env_file=(), data_dir=tmp_path)
    parameters = dict(run_id="r", parameters={}, track_source_files=True)
    with production_run(
        store.processed_data_dir, "dem", "nederland", **parameters
    ) as run:
        run.record_source_files(
            store, "terrain", {"terrain": source, "mask": attachment}
        )
    if change == "bytes":
        stat = source.stat()
        source.write_bytes(b"other")
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    elif change == "missing_attachment":
        attachment.unlink()
    else:
        attachment.write_bytes(b"new")
    with pytest.raises(ValueError, match="ontbreekt of is gewijzigd"):
        with production_run(
            store.processed_data_dir, "dem", "nederland", resume=True, **parameters
        ):
            pytest.fail("De run heeft invoer geaccepteerd die is gewijzigd.")


def test_cache_checks_input_and_both_output_hashes(tmp_path):
    source, target, companion = [tmp_path / name for name in ("in", "out", "pair")]
    source.write_bytes(b"first")
    calls = []

    def build():
        calls.append(True)
        target.write_bytes(source.read_bytes())
        companion.write_bytes(source.read_bytes().upper())

    def prepare():
        prepare_cached(target, {"input": source}, build, companions=(companion,))

    prepare()
    prepare()
    assert len(calls) == 1
    before = source.stat()
    source.write_bytes(b"other")
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    prepare()
    assert companion.read_bytes() == b"OTHER"
    companion.write_bytes(b"wrong")
    prepare()
    assert companion.read_bytes() == b"OTHER"
    assert len(calls) == 3


def test_legacy_cache_rejects_changed_input_with_same_stat(tmp_path):
    source = tmp_path / "source.bin"
    target = tmp_path / "prepared.bin"
    manifest = target.with_name(target.name + ".inputs.json")
    source.write_bytes(b"first")
    target.write_bytes(b"first")
    manifest.write_text(
        json.dumps({"source": _file_identity(source)}), encoding="utf-8"
    )
    old_stat = source.stat()
    source.write_bytes(b"other")
    os.utime(source, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))

    def rebuild():
        target.write_bytes(source.read_bytes())

    prepare_cached(target, {"source": source}, rebuild)

    assert target.read_bytes() == source.read_bytes(), (
        "cache reused after same-stat input content change"
    )


@pytest.mark.parametrize(
    "receipt",
    [
        "missing",
        "malformed",
        "wrong_hash",
        "no_conversion",
        "no_original",
        "valid",
        "local",
    ],
)
def test_known_download_conversion_requires_receipt_with_original(tmp_path, receipt):
    store = DataStore(
        _env_file=(), data_dir=tmp_path, source_archive_dir=tmp_path / "arc"
    )
    run = ProductionRun(tmp_path, {"source_files": {}})
    converted = tmp_path / "converted.bin"
    original = tmp_path / "original.zip"
    converted.write_bytes(b"selected inputs")
    original.write_bytes(b"original delivery")
    origin = SourceOrigin(
        source="Levering",
        supplier="Leverancier",
        version="2025",
        original_filename=converted.name,
        license="Voorbeeldlicentie",
        rights="Interne archivering toegestaan",
        archive_allowed=True,
    )
    if receipt == "malformed":
        converted.with_name(converted.name + ".source.json").write_bytes(b"\xff")
    elif receipt not in ("missing", "local"):
        url = "https://example.org/original.zip"
        staged = tmp_path / "staged.bin"
        converted.rename(staged)
        with collect_download(store, origin):
            if receipt in ("valid", "wrong_hash"):
                record_download_input(original, url=url)
            install_download(
                staged,
                converted,
                url=url,
                conversion=None if receipt == "no_conversion" else "Extractie",
            )
        if receipt == "wrong_hash":
            converted.write_bytes(b"changed input")

    sources = run.record_source_files(
        store,
        "test",
        {"converted": converted},
        origins={"converted": origin},
        local_sources={"converted"} if receipt == "local" else (),
        download_conversions={"converted"},
    )

    if receipt in ("valid", "local"):
        assert sources["converted"].problem is None
        prepared = prepare_public_source_files(store, {"test": sources})
        expected = {"acquisition"} if receipt == "valid" else set()
        assert set(prepared["test"]["converted"]["parents"]) == expected
    else:
        assert sources["converted"].operation == "conversion"
        assert sources["converted"].problem == "unknown_conversion"
        with pytest.raises(ValueError, match="bewijs van eerdere verwerking"):
            prepare_public_source_files(store, {"test": sources})


def test_original_download_required_is_recorded_if_receipt_is_missing(tmp_path):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    run = ProductionRun(tmp_path, {"source_files": {}})
    path = tmp_path / "bron.zip"
    path.write_bytes(b"originele download")
    sources = run.record_source_files(
        store, "example", {"archive": path}, direct_downloads={"archive"}
    )
    source = sources["archive"]
    assert source.operation == "use"
    assert source.problem == "missing_download"
    assert source.details["acquisition_mode"] == "download"
    with pytest.raises(ValueError, match="example/archive: ontvangstbewijs"):
        prepare_public_source_files(store, {"example": sources})


def test_explicit_restriction_overrides_internal_decision(tmp_path):
    register = tmp_path / "register.json"
    store = DataStore(_env_file=(), data_dir=tmp_path, source_metadata_file=register)
    digest = "c" * 64
    for generic in (False, True):
        register.write_text(
            json.dumps(
                {
                    "source:WCS": {"archive_allowed": generic},
                    digest: {"archive_allowed": not generic},
                }
            )
        )
        assert (
            complete_origin(store, digest, SourceOrigin(source="WCS")).archive_allowed
            is False
        )


def test_extra_read_only_archive_checks_hash_and_avoids_duplicate(tmp_path):
    from waterlagen.source_provenance import SourceFile
    from hashlib import sha256

    profile = tmp_path / "profiel"
    profile.write_text("SOURCE_ARCHIVE_EXTRA_DIR=./vervolg\n", encoding="utf-8")
    store = DataStore(_env_file=profile)
    assert store.source_archive_extra_dir == tmp_path / "vervolg"
    digest = sha256(b"historisch").hexdigest()
    reference = FileReference(
        datastore_key="source_archive", relative_path=digest, sha256=digest
    )
    source = SourceFile(
        operation="use",
        reference=reference,
        origin=SourceOrigin(
            source="kaart",
            supplier="bron",
            original_filename="kaart.tif",
            license="CC0",
            rights="CC0",
            archive_allowed=True,
            version="1",
        ),
    )
    group = {"groep": {"kaart": source}}
    extra = store.source_archive_extra_dir / digest[:2] / digest
    extra.parent.mkdir(parents=True)
    extra.write_bytes(b"historisch")
    assert resolve_source_file(store, reference) == extra
    prepare_public_source_files(store, group)
    assert not archive_directory(store).exists()
    extra.write_bytes(b"defect")
    with pytest.raises(ValueError, match="afwijkende SHA-256"):
        prepare_public_source_files(store, group)
    assert extra.read_bytes() == b"defect"
    assert not archive_directory(store).exists()
