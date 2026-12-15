import errno
import hashlib
import json
import os
import shutil
import sys
from importlib import import_module
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
import requests
from rasterio.transform import from_origin
from shapely.geometry import box

from waterlagen import _download_evidence
from waterlagen._downloads import FileDownload
from waterlagen._filesystem import write_json
from waterlagen._production import ProductionRun
from waterlagen._sources import SourcePreparation
from waterlagen.ahn import productie
from waterlagen.bag import download_bag_light
from waterlagen.cbs import buurtgegevens
from waterlagen.datastore import DataStore
from waterlagen.source_provenance import (
    SourceOrigin,
    evidence_path,
    prepare_public_source_files,
    read_evidence,
    resolve_source_file,
    sha256_file,
)


def _write_tile(path, height):
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=32,
        height=32,
        count=1,
        dtype="float32",
        crs=28992,
        transform=from_origin(12000, 377016, 0.5, 0.5),
        nodata=-9999,
        tiled=True,
        blockxsize=16,
        blockysize=16,
    ) as raster:
        raster.write(np.full((32, 32), height, dtype=np.float32), 1)


def test_ahn_retry_records_only_the_successful_download(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path / "data")
    cached = store.ahn_tiles(4) / "M_01.tif"
    cached.parent.mkdir(parents=True)
    _write_tile(cached, 1)
    first = tmp_path / "first.tif"
    final = tmp_path / "final.tif"
    _write_tile(first, 2)
    _write_tile(final, 3)
    final_sha256 = sha256_file(final)
    original_responses = iter((first.read_bytes(), final.read_bytes()))
    url = "https://example.org/M_01.tif"
    area = box(12000, 377000, 12016, 377016)
    index = gpd.GeoDataFrame({"url": [url]}, geometry=[area], index=["M_01"], crs=28992)
    monkeypatch.setattr(productie, "get_tiles_features", lambda **kwargs: index)

    def get(requested, **kwargs):
        assert requested == url
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "image/tiff"
        response._content = next(original_responses)
        return response

    def reject_network(*args, **kwargs):
        pytest.fail("Deze proef gebruikt geen netwerk.")

    download = import_module("waterlagen.ahn.download")
    monkeypatch.setattr(download, "http_get", get)
    monkeypatch.setattr(download, "RETRY_DELAY_S", 0)
    monkeypatch.setattr("requests.sessions.Session.request", reject_network)
    write_json = _download_evidence.write_json
    attempted_receipts = []

    def fail_first_receipt(path, payload):
        attempted_receipts.append(path)
        if len(attempted_receipts) == 1:
            raise OSError("Eenmalige fout bij opslaan ontvangstbewijs")
        write_json(path, payload)

    monkeypatch.setattr(_download_evidence, "write_json", fail_first_receipt)
    register = store.source_data_dir / "source_metadata.json"
    policy = {"license": "CC0-1.0", "rights": "Intern archiveren toegestaan"}
    metadata = {"source:AHN4": policy, final_sha256: {"archive_allowed": True}}
    register.write_text(json.dumps(metadata), encoding="utf-8")

    preparation = SourcePreparation(refresh=True, store=store)
    selection = productie._prepare_version(store, area, preparation, 4)
    [sheet] = selection.sheets
    assert ".revisies" in sheet.path.parts
    assert len(attempted_receipts) == 2
    with rasterio.open(sheet.path) as raster:
        assert raster.read(1)[0, 0] * raster.scales[0] + raster.offsets[0] == 3
    metadata[sha256_file(sheet.path)] = {"archive_allowed": True}
    register.write_text(json.dumps(metadata), encoding="utf-8")
    run = ProductionRun(tmp_path, {"source_files": {}})
    sources = productie.AHNSelection(publications=[selection]).register(run, store)
    acquisition = sources["ahn4_M_01_tif"].parents["acquisition"]
    download_hashes = [item.reference.sha256 for item in acquisition.parents.values()]
    print(f"Eerste SHA-256={sha256_file(first)}, geslaagde SHA-256={final_sha256}")
    print(f"Vastgelegde downloadouders={download_hashes}")

    public = prepare_public_source_files(store, {"ahn_selection": sources})

    assert download_hashes == [final_sha256]
    assert public["ahn_selection"]["ahn4_M_01_tif"]["reference"][
        "sha256"
    ] == sha256_file(sheet.path)


def test_unchanged_geopackage_bytes_can_be_archived_after_download(
    tmp_path, monkeypatch
):
    store = DataStore(_env_file=(), data_dir=tmp_path / "data")
    supplied = tmp_path / "geleverd.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 50, 50)], crs=28992).to_file(
        supplied, layer="pand"
    )
    target = store.bag_dir / "bag-light.gpkg"
    register = store.source_data_dir / "source_metadata.json"
    temporary = target.parent / ".ontvangen.gpkg"

    def download(*, url, target_path, **kwargs):
        assert target_path == target
        shutil.copyfile(supplied, temporary)
        return FileDownload(url, temporary, temporary.stat().st_size, True)

    def reject_network(*args, **kwargs):
        pytest.fail("Deze proef gebruikt geen netwerk.")

    monkeypatch.setattr("waterlagen._downloads.stream_download_to_temp", download)
    monkeypatch.setattr("requests.sessions.Session.request", reject_network)
    origin = SourceOrigin(
        source="BAG Light", supplier="PDOK", reference_date="2025-01-01"
    )
    preparation = SourcePreparation(store=store)
    preparation.ensure(target, lambda: download_bag_light(store.bag_dir), origin=origin)
    assert supplied.read_bytes() == target.read_bytes()
    assert not temporary.exists()
    run = ProductionRun(tmp_path, {"source_files": {}})
    sources = run.record_source_files(
        store, "cbs_inputs", {"bag": target}, download_conversions=("bag",)
    )
    used = sources["bag"]
    assert used.reference is not None
    assert resolve_source_file(store, used.reference) == target
    received = used.parents["acquisition"].parents["input_1"]
    assert received.reference is not None
    assert received.reference.sha256 == used.reference.sha256 == sha256_file(supplied)
    print(
        f"Beschikbaar gebruikt bestand={used.reference.relative_path}; ontvangen geregistreerd als={received.reference.relative_path}"
    )
    register.write_text(
        json.dumps(
            {
                used.reference.sha256: {
                    "license": "CC0-1.0",
                    "rights": "Intern archiveren toegestaan",
                    "archive_allowed": True,
                }
            }
        ),
        encoding="utf-8",
    )

    public = prepare_public_source_files(store, {"cbs_inputs": sources})

    assert public["cbs_inputs"]["bag"]["reference"]["sha256"] == sha256_file(supplied)


def test_reprojected_geopackage_keeps_original_download_bytes(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path / "data")
    supplied = tmp_path / "geleverd.gpkg"
    gpd.GeoDataFrame(geometry=[box(4.5, 52.0, 4.5001, 52.0001)], crs=4326).to_file(
        supplied, layer="pand"
    )
    target = store.bag_dir / "bag-light.gpkg"

    def download(*, url, target_path, **kwargs):
        temporary = target_path.with_name(".ontvangen.gpkg")
        shutil.copyfile(supplied, temporary)
        return FileDownload(url, temporary, temporary.stat().st_size, True)

    monkeypatch.setattr("waterlagen._downloads.stream_download_to_temp", download)
    origin = SourceOrigin(
        source="BAG Light",
        supplier="PDOK",
        reference_date="2025-01-01",
        license="CC0-1.0",
        rights="Interne archivering toegestaan",
        archive_allowed=True,
    )
    preparation = SourcePreparation(store=store)
    preparation.ensure(target, lambda: download_bag_light(store.bag_dir), origin=origin)
    run = ProductionRun(tmp_path, {"source_files": {}})
    sources = run.record_source_files(
        store, "cbs_inputs", {"bag": target}, download_conversions=("bag",)
    )
    converted = sources["bag"]
    original = converted.parents["acquisition"].parents["input_1"]
    assert gpd.read_file(target).crs.to_epsg() == 28992
    assert (
        original.reference.sha256 == sha256_file(supplied) != converted.reference.sha256
    )
    assert (
        resolve_source_file(store, original.reference).read_bytes()
        == supplied.read_bytes()
    )
    assert resolve_source_file(store, converted.reference) == target
    assert prepare_public_source_files(store, {"cbs_inputs": sources})["cbs_inputs"][
        "bag"
    ]


def test_new_ahn_download_can_recover_after_receipt_write_failure(
    tmp_path, monkeypatch
):
    store = DataStore(
        _env_file=(), data_dir=tmp_path / "d", source_archive_dir=tmp_path / "a"
    )
    store.source_data_dir.mkdir(parents=True)
    (store.source_data_dir / "source_metadata.json").write_text(
        json.dumps(
            {
                "source:AHN4": {
                    "license": "CC0-1.0",
                    "rights": "Intern archiveren toegestaan",
                    "archive_allowed": True,
                }
            }
        ),
        encoding="utf-8",
    )
    received = tmp_path / "source.tif"
    with rasterio.open(
        received,
        "w",
        driver="GTiff",
        width=32,
        height=32,
        count=1,
        dtype="float32",
        crs=28992,
        transform=from_origin(12000, 377016, 0.5, 0.5),
        nodata=-9999,
        tiled=True,
        blockxsize=16,
        blockysize=16,
    ) as raster:
        raster.write(np.full((32, 32), 3, dtype=np.float32), 1)
    url = "https://example.org/M_01.tif"
    area = box(12000, 377000, 12016, 377016)
    index = gpd.GeoDataFrame({"url": [url]}, geometry=[area], index=["M_01"], crs=28992)
    monkeypatch.setattr(productie, "get_tiles_features", lambda **kwargs: index)
    requests_seen = []

    def get(requested, **kwargs):
        assert requested == url
        requests_seen.append(requested)
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "image/tiff"
        response._content = received.read_bytes()
        return response

    def reject_network(*args, **kwargs):
        pytest.fail("De proef gebruikt geen netwerk.")

    def fail_receipt(path, payload):
        raise OSError("Ontvangstbewijs tijdelijk onschrijfbaar")

    download = import_module("waterlagen.ahn.download")
    monkeypatch.setattr(download, "http_get", get)
    monkeypatch.setattr(download, "RETRY_DELAY_S", 0)
    monkeypatch.setattr(requests.sessions.Session, "request", reject_network)
    with monkeypatch.context() as unavailable_disk:
        unavailable_disk.setattr(_download_evidence, "write_json", fail_receipt)
        with pytest.raises(RuntimeError, match="tijdelijk onschrijfbaar"):
            productie._prepare_version(store, area, SourcePreparation(store=store), 4)
    failed_attempts = len(requests_seen)
    assert not list(store.ahn_tiles(4).rglob("M_01.tif"))

    selection = productie._prepare_version(
        store, area, SourcePreparation(store=store), 4
    )
    run = ProductionRun(tmp_path, {"source_files": {}})
    evidence = productie.AHNSelection(publications=[selection]).register(run, store)
    [sheet] = selection.sheets
    assert len(requests_seen) == failed_attempts + 1
    proven_tile = evidence["ahn4_M_01_tif"]
    assert proven_tile.reference.sha256 == sha256_file(sheet.path)
    print(
        f"HTTP-pogingen voor herstel={failed_attempts}, na herstel={len(requests_seen)}. "
        f"Bronstatus na herstel={proven_tile.problem}."
    )

    public = prepare_public_source_files(store, {"ahn": evidence})

    assert public["ahn"]["ahn4_M_01_tif"]["reference"]["sha256"] == sha256_file(
        sheet.path
    )


def test_bag_download_can_recover_after_receipt_write_failure(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path / "d")
    supplied = tmp_path / "geleverd.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 50, 50)], crs=28992).to_file(
        supplied, layer="pand"
    )
    target = store.bag_dir / "bag-light.gpkg"
    register = store.source_data_dir / "source_metadata.json"
    register.parent.mkdir(parents=True, exist_ok=True)
    register.write_text(
        json.dumps(
            {
                "source:BAG Light": {
                    "license": "CC0-1.0",
                    "rights": "Intern archiveren toegestaan",
                    "archive_allowed": True,
                }
            }
        ),
        encoding="utf-8",
    )
    calls = []

    def download(*, url, target_path, **kwargs):
        assert target_path == target
        calls.append(url)
        temporary = target.parent / ".ontvangen.gpkg"
        shutil.copyfile(supplied, temporary)
        return FileDownload(url, temporary, temporary.stat().st_size, True)

    def reject_network(*args, **kwargs):
        pytest.fail("De proef gebruikt geen netwerk.")

    def fail_receipt(path, payload):
        raise OSError("Ontvangstbewijs tijdelijk onschrijfbaar")

    def get_bag():
        return download_bag_light(store.bag_dir)

    monkeypatch.setattr("waterlagen._downloads.stream_download_to_temp", download)
    monkeypatch.setattr(requests.sessions.Session, "request", reject_network)
    origin = SourceOrigin(
        source="BAG Light", supplier="PDOK", reference_date="2025-01-01"
    )
    with monkeypatch.context() as unavailable_disk:
        unavailable_disk.setattr(_download_evidence, "write_json", fail_receipt)
        with pytest.raises(OSError, match="tijdelijk onschrijfbaar"):
            SourcePreparation(store=store).ensure(target, get_bag, origin=origin)
    assert len(calls) == 1
    assert not target.exists()

    SourcePreparation(store=store).ensure(target, get_bag, origin=origin)
    assert len(calls) == 2
    run = ProductionRun(tmp_path, {"source_files": {}})
    evidence = run.record_source_files(
        store, "cbs_inputs", {"bag": target}, download_conversions=("bag",)
    )
    assert evidence["bag"].reference.sha256 == sha256_file(supplied)
    print(f"Downloadpogingen={len(calls)}; bronstatus={evidence['bag'].problem}.")

    public = prepare_public_source_files(store, {"cbs_inputs": evidence})

    assert public["cbs_inputs"]["bag"]["reference"]["sha256"] == sha256_file(supplied)


@pytest.mark.parametrize("receipt_format", ["current", "legacy", "r6"])
def test_bag_refresh_preserves_proven_cache_when_placement_fails(
    tmp_path, monkeypatch, receipt_format
):
    store = DataStore(_env_file=(), data_dir=tmp_path / "d")
    target = store.bag_dir / "bag-light.gpkg"
    supplied = tmp_path / "geleverd.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 50, 50)], crs=28992).to_file(supplied)
    calls = []

    def download(*, url, target_path, **kwargs):
        calls.append(url)
        temporary = target_path.with_name(".ontvangen.gpkg")
        shutil.copyfile(supplied, temporary)
        return FileDownload(url, temporary, temporary.stat().st_size, True)

    def get_bag():
        return download_bag_light(store.bag_dir, overwrite=True)

    def ensure(version, *, refresh=False):
        origin = SourceOrigin(
            source="BAG Light",
            supplier="PDOK",
            version=version,
            license="CC0-1.0",
            rights="Interne archivering toegestaan",
            archive_allowed=True,
        )
        SourcePreparation(store=store, refresh=refresh).ensure(
            target, get_bag, origin=origin
        )

    monkeypatch.setattr("waterlagen._downloads.stream_download_to_temp", download)
    ensure("eerste")
    original_digest = sha256_file(target)
    original_evidence = read_evidence(target)
    assert original_evidence is not None and original_evidence.software is not None
    receipt = evidence_path(target)
    if receipt_format == "legacy":
        receipt.replace(target.with_name(target.name + ".source.json"))
    elif receipt_format == "r6":
        previous = target.with_name(target.name + ".source") / f"{original_digest}.json"
        previous.parent.mkdir()
        receipt.replace(previous)

    # Een refresh met dezelfde bytes houdt de ontvangst en software van die bytes vast.
    ensure("identiek", refresh=True)
    assert read_evidence(target) == original_evidence

    gpd.GeoDataFrame(geometry=[box(0, 0, 100, 100)], crs=28992).to_file(supplied)
    new_digest = sha256_file(supplied)
    assert new_digest != original_digest
    replace = Path.replace

    def fail_placement(path, destination):
        if destination == target:
            assert evidence_path(target).is_file()
            current = read_evidence(target)
            assert current == original_evidence
            prepared = read_evidence(target, verified_sha256=new_digest)
            assert prepared is not None and prepared.reference is not None
            assert prepared.reference.sha256 == new_digest
            assert prepared.origin.version == "afgebroken"
            raise OSError("Plaatsing tijdelijk geblokkeerd")
        return replace(path, destination)

    with monkeypatch.context() as unavailable_disk:
        unavailable_disk.setattr(Path, "replace", fail_placement)
        with pytest.raises(OSError, match="Plaatsing tijdelijk geblokkeerd"):
            ensure("afgebroken", refresh=True)

    ensure("herstart")
    assert len(calls) == 3
    assert sha256_file(target) == original_digest
    assert read_evidence(target) == original_evidence
    run = ProductionRun(tmp_path, {"source_files": {}})
    sources = run.record_source_files(
        store, "bag", {"file": target}, download_conversions=("file",)
    )
    public = prepare_public_source_files(store, {"bag": sources})
    assert public["bag"]["file"]["reference"]["sha256"] == original_digest

    ensure("nieuwe-poging", refresh=True)
    assert sha256_file(target) == new_digest
    assert read_evidence(target).origin.version == "nieuwe-poging"


def test_ahn_refresh_keeps_the_previous_index_if_revision_cannot_be_placed(
    tmp_path, monkeypatch
):
    store = DataStore(_env_file=(), data_dir=tmp_path / "d")
    supplied = tmp_path / "source.tif"
    _write_tile(supplied, 1)
    area = box(12000, 377000, 12016, 377016)
    url = "https://example.org/M_01.tif"
    index = gpd.GeoDataFrame({"url": [url]}, geometry=[area], index=["M_01"], crs=28992)
    calls = []

    def get(requested, **kwargs):
        assert requested == url
        calls.append(requested)
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "image/tiff"
        response._content = supplied.read_bytes()
        return response

    download = import_module("waterlagen.ahn.download")
    monkeypatch.setattr(productie, "get_tiles_features", lambda **kwargs: index)
    monkeypatch.setattr(download, "http_get", get)

    initial = productie._prepare_version(store, area, SourcePreparation(store=store), 4)
    [original] = initial.sheets
    original_evidence = read_evidence(original.path)
    assert original_evidence is not None
    [catalogue] = store.ahn_cache().glob("*.gti.gpkg")
    catalogue_digest = sha256_file(catalogue)
    _write_tile(supplied, 2)

    def fail_revision(path, destination):
        assert ".revisies" in destination.parts
        assert evidence_path(destination).is_file()
        digest = sha256_file(path)
        prepared = read_evidence(destination, verified_sha256=digest)
        assert prepared is not None and prepared.reference is not None
        assert prepared.reference.sha256 == digest
        assert prepared.origin.version == "AHN4"
        assert prepared.parents["input_1"].reference.sha256 == sha256_file(supplied)
        assert not destination.exists()
        raise OSError("Revisie tijdelijk geblokkeerd")

    with monkeypatch.context() as unavailable_disk:
        unavailable_disk.setattr(download, "replace_file", fail_revision)
        with pytest.raises(OSError, match="Revisie tijdelijk geblokkeerd"):
            productie._prepare_version(
                store, area, SourcePreparation(store=store, refresh=True), 4
            )
    assert sha256_file(catalogue) == catalogue_digest

    reopened = productie._prepare_version(
        store, area, SourcePreparation(store=store), 4
    )
    [reused] = reopened.sheets
    assert reused.path == original.path
    assert read_evidence(reused.path) == original_evidence
    assert len(calls) == 2


def test_install_download_with_no_tracking_replaces_the_file_without_receipt(tmp_path):
    target = tmp_path / "source.bin"
    temporary = tmp_path / "download.bin"
    target.write_bytes(b"old")
    temporary.write_bytes(b"new")

    _download_evidence.install_download(
        temporary, target, url="https://example.org/data"
    )

    assert set(tmp_path.iterdir()) == {target}
    assert target.read_bytes() == b"new"
    assert read_evidence(target) is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-padlimiet")
def test_download_receipt_fits_previously_supported_datastore_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replace = os.replace

    def replace_with_windows_path_limit(
        source: str | Path, destination: str | Path, **kwargs: int
    ) -> None:
        # Reproduceer de gewone Win32-padlimiet ook als lange paden lokaal aanstaan.
        for path in (source, destination):
            absolute = str(Path(path).absolute())
            if not absolute.startswith("\\\\?\\") and len(absolute) >= 260:
                raise FileNotFoundError(errno.ENOENT, "Windows MAX_PATH", absolute)
        replace(source, destination, **kwargs)

    monkeypatch.setattr(os, "replace", replace_with_windows_path_limit)
    name = "bron.bin"
    folder = tmp_path / ("a" * (207 - len(str(tmp_path)) - len(name) - 2))
    folder.mkdir()
    target = folder / name
    assert len(str(target)) == 207
    previous_receipt = target.with_name(name + ".source.json")
    write_json(previous_receipt, {"legacy_path_probe": True})
    assert previous_receipt.is_file()
    assert len(str(previous_receipt)) < 260

    payload = b"validated download bytes"
    staged = folder / "download.tmp"
    staged.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()

    store = DataStore(_env_file=(), data_dir=tmp_path, source_data_dir=tmp_path)
    with _download_evidence.collect_download(
        store, SourceOrigin(source="Lokale proefbron")
    ):
        _download_evidence.install_download(
            staged, target, url="https://example.org/bron.bin"
        )

    assert target.read_bytes() == payload
    receipt = read_evidence(target)
    assert receipt is not None
    assert receipt.reference is not None and receipt.reference.sha256 == digest


def test_identical_cbs_refresh_does_not_leave_temporary_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    responses = {
        buurtgegevens.CBS_STATLINE_CODES_URL: {"value": [{"Identifier": "BU00000001"}]},
        buurtgegevens.CBS_STATLINE_OBSERVATIONS_URL: {"value": []},
    }

    def get(url: str, **kwargs: object) -> requests.Response:
        response = requests.Response()
        response.status_code = 200
        response.url = url
        response._content = json.dumps(responses[url]).encode()
        return response

    monkeypatch.setattr(buurtgegevens, "http_get", get)
    store = DataStore(_env_file=(), data_dir=tmp_path)
    target = store.cbs_dir / buurtgegevens.CBS_BUURTGEGEVENS_2025_FILENAME

    for _ in range(3):
        with _download_evidence.collect_download(
            store, SourceOrigin(source="CBS StatLine")
        ):
            buurtgegevens.download_buurtgegevens_2025(
                target_path=target, overwrite=True
            )

    assert read_evidence(target) is not None
    temporary = sorted(
        path.name for path in target.parent.glob(f".{target.name}.*.json")
    )
    assert temporary == []


@pytest.mark.parametrize("legacy", [False, True])
def test_refresh_does_not_overwrite_unreadable_receipt(tmp_path, monkeypatch, legacy):
    store = DataStore(_env_file=(), data_dir=tmp_path, source_data_dir=tmp_path)
    target = tmp_path / "bron.bin"
    staged = tmp_path / "download.tmp"
    url = "https://example.org/bron.bin"
    origin = SourceOrigin(source="Proefbron")
    staged.write_bytes(b"old")
    with _download_evidence.collect_download(store, origin):
        _download_evidence.install_download(staged, target, url=url)
    receipt = evidence_path(target)
    if legacy:
        receipt = receipt.replace(target.with_name(target.name + ".source.json"))
    original_proof = read_evidence(target)
    assert original_proof is not None
    staged.write_bytes(b"new")
    read_text = Path.read_text

    def unreadable(path, *args, **kwargs):
        if path == receipt:
            raise PermissionError("Ontvangstbewijs tijdelijk onleesbaar")
        return read_text(path, *args, **kwargs)

    with monkeypatch.context() as unavailable_disk:
        unavailable_disk.setattr(Path, "read_text", unreadable)
        with pytest.raises(
            PermissionError, match="Ontvangstbewijs tijdelijk onleesbaar"
        ):
            with _download_evidence.collect_download(store, origin):
                _download_evidence.install_download(staged, target, url=url)

    assert target.read_bytes() == b"old"
    assert read_evidence(target) == original_proof
    assert read_evidence(target, verified_sha256=sha256_file(staged)) is None


def test_receipt_discards_abandoned_candidate_after_next_refresh(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path, source_data_dir=tmp_path)
    target = tmp_path / "bron.bin"
    staged = tmp_path / "download.tmp"
    url = "https://example.org/bron.bin"

    def download(content, version):
        staged.write_bytes(content)
        origin = SourceOrigin(source="Proefbron", version=version)
        with _download_evidence.collect_download(store, origin):
            _download_evidence.install_download(staged, target, url=url)

    download(b"installed", "geplaatst")
    replace = Path.replace

    def fail_placement(path, destination):
        if destination == target:
            raise OSError("Plaatsing tijdelijk geblokkeerd")
        return replace(path, destination)

    monkeypatch.setattr(Path, "replace", fail_placement)
    with pytest.raises(OSError, match="Plaatsing tijdelijk geblokkeerd"):
        download(b"first candidate", "eerste poging")
    first_digest = sha256_file(staged)
    assert (
        read_evidence(target, verified_sha256=first_digest).origin.version
        == "eerste poging"
    )

    with pytest.raises(OSError, match="Plaatsing tijdelijk geblokkeerd"):
        download(b"second candidate", "tweede poging")
    second_digest = sha256_file(staged)
    assert read_evidence(target).origin.version == "geplaatst"
    assert read_evidence(target, verified_sha256=first_digest) is None
    assert (
        read_evidence(target, verified_sha256=second_digest).origin.version
        == "tweede poging"
    )


def test_ahn_revision_receipt_survives_moving_long_datastore(tmp_path, monkeypatch):
    padding = max(1, 135 - len(str(tmp_path)) - 1)
    store = DataStore(_env_file=(), data_dir=tmp_path / ("a" * padding))
    cached = store.ahn_tiles(4) / "M_01.tif"
    cached.parent.mkdir(parents=True)
    _write_tile(cached, 1)
    supplied = tmp_path / "source.tif"
    _write_tile(supplied, 2)
    url = "https://example.org/M_01.tif"
    area = box(12000, 377000, 12016, 377016)
    index = gpd.GeoDataFrame({"url": [url]}, geometry=[area], index=["M_01"], crs=28992)

    def get(requested, **kwargs):
        assert requested == url
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "image/tiff"
        response._content = supplied.read_bytes()
        return response

    monkeypatch.setattr(productie, "get_tiles_features", lambda **kwargs: index)
    monkeypatch.setattr(import_module("waterlagen.ahn.download"), "http_get", get)
    metadata = {
        "source:AHN4": {
            "license": "CC0-1.0",
            "rights": "Intern archiveren toegestaan",
            "archive_allowed": True,
        }
    }
    (store.source_data_dir / "source_metadata.json").write_text(
        json.dumps(metadata), encoding="utf-8"
    )
    selection = productie._prepare_version(
        store, area, SourcePreparation(store=store, refresh=True), 4
    )
    [sheet] = selection.sheets
    assert len(str(sheet.path)) >= 190 and ".revisies" in sheet.path.parts
    run = ProductionRun(tmp_path, {"source_files": {}})
    sources = productie.AHNSelection(publications=[selection]).register(run, store)
    digest = sha256_file(sheet.path)

    relocated = store.data_dir.rename(tmp_path / ("b" * padding))
    moved = DataStore(_env_file=(), data_dir=relocated)
    tile = relocated / sheet.path.relative_to(store.data_dir)
    receipt = read_evidence(tile)
    assert receipt is not None and receipt.reference is not None
    assert receipt.reference.sha256 == digest
    assert resolve_source_file(moved, receipt.reference) == tile
    original = receipt.parents["input_1"].reference
    assert original is not None and original.sha256 == sha256_file(supplied)
    assert resolve_source_file(moved, original).read_bytes() == supplied.read_bytes()
    public = prepare_public_source_files(moved, {"ahn": sources})
    assert public["ahn"]["ahn4_M_01_tif"]["reference"]["sha256"] == digest
