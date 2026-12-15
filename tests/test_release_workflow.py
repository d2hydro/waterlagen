"""Exercise independent package selection and atomic production publication."""

import hashlib
import json
import os
import sys
import io
import importlib
import tarfile
from pathlib import Path
from zipfile import ZipFile

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

finalizer = importlib.import_module("tools.finalize_release")
release_package = importlib.import_module("tools.release_package")
release_event = importlib.import_module("tools.release_event")
planner = importlib.import_module("tools.production_release")
updater = importlib.import_module("tools.code_bijwerken")
builder = importlib.import_module("tools.build_product_bundles")
metadata = importlib.import_module("tools.release_metadata")
package_release = importlib.import_module("tools.package_release")


@pytest.mark.parametrize(
    "package,stable_version",
    [
        ("waterlagen", "2026.12.2"),
        ("wswo-lagen", "2027.1.0"),
        ("afwateringseenheden", "2028.9.4"),
    ],
)
@pytest.mark.parametrize("suffix", ["", "rc1"])
def test_select_only_the_tagged_package(package, stable_version, suffix):
    version = f"{stable_version}{suffix}"
    assert metadata.select_release(f"{package}-v{version}") == ((package,), version)


@pytest.mark.parametrize(
    "tag",
    [
        "v2026.12.1",
        "wswo-lagen-v0.2.0",
        "waterlagen-v2027.01.2",
        "waterlagen-v2027.13.2",
        "waterlagen-v2027.1.02",
        "waterlagen-v2027.1.2rc01",
        "waterlagen-v2027.1.2a1",
        "waterlagen-v2027.1.2.post1",
        "waterlagen-v2027.1.2rc1.dev1",
        "../../bad",
        "afwateringseenheden-v0.1.0;echo hi",
    ],
)
def test_unknown_or_mismatched_release_tag_is_rejected(tag):
    with pytest.raises(ValueError):
        metadata.select_release(tag)


def example_event(tag="waterlagen-v2027.1.0", run_number=8):
    payload = {
        "action": "published",
        "repository": {"full_name": "d2hydro/waterlagen"},
        "release": {
            "id": run_number + 100,
            "tag_name": tag,
            "draft": False,
            "prerelease": True,
            "published_at": "2027-01-03T11:00:00Z",
        },
    }
    return payload, "d2hydro/waterlagen", "1" * 40, run_number


@pytest.mark.parametrize(
    "changes", [{"draft": True}, {"prerelease": False}, {"id": 0}, {"id": True}]
)
def test_publication_requires_a_public_prerelease_with_a_release_id(changes):
    arguments = example_event()
    arguments[0]["release"].update(changes)
    with pytest.raises(ValueError, match="public GitHub prerelease"):
        release_event.published_event(*arguments)


def test_checkout_and_live_tag_must_match_the_event_commit(tmp_path, monkeypatch):
    payload, repository, sha, run_number = example_event()
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(payload), encoding="utf-8")
    for name, value in {
        "GITHUB_EVENT_PATH": str(event_path),
        "GITHUB_REPOSITORY": repository,
        "GITHUB_SHA": sha,
        "GITHUB_RUN_NUMBER": str(run_number),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(release_event.subprocess, "check_output", lambda *a, **k: sha)
    event = release_event.read_event()
    assert event.commit == sha
    assert event.release_id == payload["release"]["id"]
    monkeypatch.setattr(
        release_event.subprocess, "check_output", lambda *a, **k: "2" * 40
    )
    with pytest.raises(ValueError, match="Checkout does not match"):
        release_event.read_event()

    def github(endpoint):
        if endpoint == event.endpoint:
            return json.dumps(payload["release"])
        assert endpoint.endswith(f"/commits/tags/{event.tag}")
        return json.dumps({"sha": "2" * 40})

    monkeypatch.setattr(release_event, "github", github)
    with pytest.raises(ValueError, match="tag moved"):
        release_event.live_release(event)


def test_frozen_asset_upload_targets_the_release_id_without_overwriting(
    tmp_path, monkeypatch
):
    event = release_event.published_event(*example_event())
    path = tmp_path / package_release.PAYLOAD
    path.write_bytes(b"frozen plan")
    asset = {
        "id": 20,
        "state": "uploaded",
        "digest": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(),
    }
    calls = []

    def github(*arguments):
        calls.append(arguments)
        return json.dumps(asset)

    monkeypatch.setattr(release_event, "github", github)
    release_event.upload_asset(event, path, None)
    assert len(calls) == 1
    assert calls[0][:2] == ("--method", "POST")
    assert (
        calls[0][-1]
        == f"https://uploads.github.com/{event.endpoint}/assets?name={path.name}"
    )
    release_event.upload_asset(event, path, asset)
    path.write_bytes(b"changed plan")
    with pytest.raises(ValueError, match="Refusing to replace"):
        release_event.upload_asset(event, path, asset)
    assert len(calls) == 1


def make_delivery(tmp_path, monkeypatch, revision="2026.12.2", versions=None):
    monkeypatch.setattr(
        builder,
        "_lock",
        lambda project, *, check: (project / "pixi.lock").write_bytes(b"lock"),
    )
    versions = versions or {
        "waterlagen": "2026.12.1",
        "wswo-lagen": "0.1.0",
        "afwateringseenheden": "0.1.0",
    }
    tag = "afwateringseenheden-v0.1.1"
    for product, package in builder.PRODUCT_PACKAGES.items():
        builder.build_product(
            product,
            {
                "revision": revision,
                "release_tag": tag,
                "commit": "a" * 40,
                "versions": {name: versions[name] for name in ("waterlagen", package)},
            },
            tmp_path,
        )
    (tmp_path / "code_bijwerken.py").write_bytes(
        (ROOT / "tools/code_bijwerken.py").read_bytes()
    )
    return builder.write_manifest(tmp_path, revision, tag, "a" * 40)


def test_updater_selects_product_zip_and_shared_revision(tmp_path, monkeypatch):
    manifest = make_delivery(tmp_path, monkeypatch)
    for product in ("wswo", "afwateringseenheden"):
        requested = []

        def get(url):
            requested.append(url)
            return (tmp_path / f"{product}-productie.zip").read_bytes()

        monkeypatch.setattr(updater, "_get", get)
        files = updater._bundle(
            "afwateringseenheden-v0.1.1", product=product, manifest=manifest
        )
        launcher = files["run-maken.sh"]
        assert launcher.endswith(b"\n") and b"\r" not in launcher
        metadata = json.loads(files[updater.METADATA])
        assert metadata["revision"] == "2026.12.2"
        assert metadata["versions"][builder.PRODUCT_PACKAGES[product]] == "0.1.0"
        assert requested == [
            f"https://github.com/d2hydro/waterlagen/releases/download/afwateringseenheden-v0.1.1/{product}-productie.zip"
        ]
        assert updater._metadata_files(
            files[updater.METADATA], "2026.12.2"
        ) == updater._hashes(files)
    damaged = (tmp_path / "wswo-productie.zip").read_bytes() + b"damage"
    monkeypatch.setattr(updater, "_get", lambda url: damaged)
    with pytest.raises(ValueError, match="bestandscontrole"):
        updater._bundle("afwateringseenheden-v0.1.1", product="wswo", manifest=manifest)


def test_latest_complete_revision_is_independent_of_package_tag(monkeypatch):
    releases = [
        {"tag_name": "waterlagen-v2027.1.0", "assets": []},
        {
            "tag_name": "wswo-lagen-v0.1.1",
            "assets": [{"name": name} for name in updater.PRODUCTION_ASSETS],
        },
        {
            "tag_name": "afwateringseenheden-v0.1.1",
            "assets": [{"name": name} for name in updater.PRODUCTION_ASSETS],
        },
    ]

    def get(url):
        if "api.github" in url:
            return json.dumps(releases).encode()
        tag = (
            "afwateringseenheden-v0.1.1"
            if "afwateringseenheden-v" in url
            else "wswo-lagen-v0.1.1"
        )
        return json.dumps(
            {
                "revision": "2026.12.3"
                if tag.startswith("afwatering")
                else "2026.12.2",
                "release_tag": tag,
                "assets": {
                    "wswo-productie.zip": "a",
                    "afwateringseenheden-productie.zip": "b",
                },
            }
        ).encode()

    monkeypatch.setattr(updater, "_get", get)
    tag, metadata = updater._product_release(None, "wswo")
    assert tag == "afwateringseenheden-v0.1.1"
    assert metadata["revision"] == "2026.12.3"


@pytest.mark.parametrize(
    ("product", "name"),
    [("wswo", "WSWO"), ("afwateringseenheden", "Afwateringseenheden")],
)
def test_no_stable_update_keeps_installed_version(
    tmp_path, monkeypatch, capsys, product, name
):
    manifest = builder.render_manifest(
        ROOT,
        product,
        {"waterlagen": "2026.12.2", builder.PRODUCT_PACKAGES[product]: "0.1.0"},
        {},
        "2026.12.2",
    ).encode()
    (tmp_path / "pixi.toml").write_bytes(manifest)
    (tmp_path / updater.METADATA).write_text(json.dumps({"product": product}))
    monkeypatch.setattr(updater, "_get", lambda url: b"[]")
    updater.update(tmp_path)
    assert (
        f"Er is nog geen officiële update voor {name} beschikbaar."
        in capsys.readouterr().out
    )
    assert (tmp_path / "pixi.toml").read_bytes() == manifest


@pytest.mark.parametrize("product", ["wswo", "afwateringseenheden"])
@pytest.mark.parametrize(("payload", "invalid_page"), [(b"{}", 1), (b"[null]", 2)])
def test_invalid_release_list_fails_cli(
    tmp_path, monkeypatch, capsys, product, payload, invalid_page
):
    manifest = builder.render_manifest(
        ROOT,
        product,
        {"waterlagen": "2026.12.2", builder.PRODUCT_PACKAGES[product]: "0.1.0"},
        {},
        "2026.12.2",
    ).encode()
    (tmp_path / "pixi.toml").write_bytes(manifest)
    (tmp_path / updater.METADATA).write_text(json.dumps({"product": product}))

    def get(url):
        if url.endswith(f"&page={invalid_page}"):
            return payload
        assert invalid_page == 2 and url.endswith("&page=1")
        return json.dumps(
            [{"tag_name": "waterlagen-v2027.1.0", "assets": []}] * 100
        ).encode()

    monkeypatch.setattr(updater, "_get", get)
    monkeypatch.setattr(
        sys, "argv", ["code_bijwerken.py", "--project-dir", str(tmp_path)]
    )

    assert updater.main() == 1
    output = capsys.readouterr()
    assert f"Ongeldige releaselijst van GitHub op pagina {invalid_page}" in output.err
    assert "geen officiële update" not in output.out
    assert (tmp_path / "pixi.toml").read_bytes() == manifest


def test_product_release_search_paginates_and_accepts_explicit_full_tag(monkeypatch):
    tag = "wswo-lagen-v0.1.0"
    release = {
        "tag_name": tag,
        "assets": [{"name": name} for name in updater.PRODUCTION_ASSETS],
    }
    calls = []
    manifest = {
        "revision": "2026.12.2",
        "release_tag": tag,
        "assets": {"wswo-productie.zip": "a", "afwateringseenheden-productie.zip": "b"},
    }

    def get(url):
        calls.append(url)
        if "&page=1" in url:
            return json.dumps(
                [{"tag_name": "waterlagen-v2027.1.0", "assets": []}] * 100
            ).encode()
        if "&page=2" in url:
            return json.dumps([release]).encode()
        if "/tags/" in url:
            return json.dumps(release).encode()
        return json.dumps(manifest).encode()

    monkeypatch.setattr(updater, "_get", get)
    assert updater._product_release(None, "wswo")[0] == tag
    assert any("page=2" in url for url in calls)
    calls.clear()
    assert updater._product_release(tag, "wswo")[0] == tag
    assert calls[0].endswith("/tags/" + tag)
    with pytest.raises(ValueError, match="volledige"):
        updater._product_release("v0.1.0", "wswo")
    monkeypatch.setattr(updater, "_get", lambda url: b'{"prerelease": true}')
    with pytest.raises(ValueError, match="bevat geen stabiele update"):
        updater._product_release(tag, "wswo")


def test_stable_download_links_match_the_two_actual_assets():
    page = (ROOT / "docs/produceren/installatie.md").read_text("utf-8")
    for product in ("wswo", "afwateringseenheden"):
        assert (
            f"https://github.com/d2hydro/waterlagen/releases/latest/download/{product}-productie.zip"
            in page
        )


@pytest.mark.parametrize("package", ["waterlagen", "wswo-lagen", "afwateringseenheden"])
def test_publication_requires_replaced_copyright_and_exact_both_licenses(
    tmp_path, package
):
    repository = tmp_path / "repository"
    source = repository / "packages" / package / "LICENSE"
    source.parent.mkdir(parents=True)
    (source.parent / "pyproject.toml").write_text(
        '[project]\nreadme = "README.md"\nauthors = [{name = "Test Fixture"}]\n'
    )
    (source.parent / "README.md").write_text("Fixture README\n")
    import shutil
    from tools.update_citations import update_citation

    shutil.copyfile(
        ROOT / "packages" / package / "CITATION.cff", source.parent / "CITATION.cff"
    )
    update_citation(source.parent, "0.1.0", 2026)
    readme = (source.parent / "README.md").read_bytes()
    citation = (source.parent / "CITATION.cff").read_bytes()
    source.write_bytes(b"MIT License\nCopyright (c) 2026 Ontwikkelaars Waterlagen\n")
    directory = tmp_path / "dist"
    directory.mkdir()
    normalized = package.replace("-", "_")
    wheel = directory / f"{normalized}-0.1.0-py3-none-any.whl"
    sdist = directory / f"{normalized}-0.1.0.tar.gz"
    metadata = (
        f"Name: {package}\nVersion: 0.1.0\nAuthor: Test Fixture\n\n".encode() + readme
    )

    def artifacts(license_bytes, stale_citation=None):
        with ZipFile(wheel, "w") as archive:
            archive.writestr(
                f"{normalized}/CITATION.cff",
                b"stale" if stale_citation == "wheel" else citation,
            )
            archive.writestr(f"{normalized}-0.1.0.dist-info/METADATA", metadata)
            archive.writestr(
                f"{normalized}-0.1.0.dist-info/licenses/LICENSE", license_bytes
            )
        with tarfile.open(sdist, "w:gz") as archive:
            for name, content in (
                ("PKG-INFO", metadata),
                ("LICENSE", license_bytes),
                ("README.md", readme),
                ("CITATION.cff", b"stale" if stale_citation == "sdist" else citation),
            ):
                entry = tarfile.TarInfo(f"{normalized}-0.1.0/{name}")
                entry.size = len(content)
                archive.addfile(entry, io.BytesIO(content))

    artifacts(source.read_bytes())
    release_package.verify_distributions(
        directory, package, "0.1.0", repository=repository
    )
    with pytest.raises(ValueError, match=rf"packages/{package}/LICENSE"):
        release_package.verify_distributions(
            directory, package, "0.1.0", publication=True, repository=repository
        )
    # Synthetic license content exercises the gate; it asserts no project rights.
    source.write_bytes(b"MIT License\nCopyright (c) 2026 Test Fixture\n")
    with pytest.raises(ValueError, match="canonical license"):
        release_package.verify_distributions(
            directory, package, "0.1.0", publication=True, repository=repository
        )
    artifacts(source.read_bytes())
    release_package.verify_distributions(
        directory, package, "0.1.0", publication=True, repository=repository
    )
    for kind in ("wheel", "sdist"):
        artifacts(source.read_bytes(), stale_citation=kind)
        with pytest.raises(ValueError, match="citation differs from the tag source"):
            release_package.verify_distributions(
                directory, package, "0.1.0", publication=True, repository=repository
            )
    artifacts(source.read_bytes())
    (directory / "another-package.whl").write_bytes(b"unselected")
    with pytest.raises(ValueError, match="only the selected"):
        release_package.verify_distributions(
            directory, package, "0.1.0", repository=repository
        )


@pytest.mark.parametrize("failure", [False, True])
def test_product_update_preserves_data_and_rolls_back_failure(
    tmp_path, monkeypatch, failure
):
    monkeypatch.setattr(
        builder,
        "SUPPORT_FILES",
        tuple(
            name for name in builder.SUPPORT_FILES if name in updater.PRODUCT_BASE_FILES
        ),
    )
    old_dir = tmp_path / "old"
    new_dir = tmp_path / "new"
    make_delivery(old_dir, monkeypatch, "2026.12.2")
    manifest = make_delivery(
        new_dir,
        monkeypatch,
        "2026.12.3",
        {
            "waterlagen": "2026.12.1",
            "wswo-lagen": "0.1.0",
            "afwateringseenheden": "0.1.1",
        },
    )
    root = tmp_path / "installation"
    with ZipFile(old_dir / "wswo-productie.zip") as archive:
        archive.extractall(root)
    private = root / "data/source_data/source.gpkg"
    private.parent.mkdir(parents=True)
    private.write_bytes(b"existing source")
    (root / ".datastore").write_text("DATA_DIR=./data\n")
    original = (root / updater.METADATA).read_bytes()
    monkeypatch.setattr(
        updater,
        "_product_release",
        lambda tag, product: (manifest["release_tag"], manifest),
    )
    monkeypatch.setattr(
        updater, "_get", lambda url: (new_dir / "wswo-productie.zip").read_bytes()
    )
    monkeypatch.setattr(updater, "_check_idle", lambda root: None)
    checks = []

    def check(root):
        checks.append(json.loads((root / updater.METADATA).read_bytes())["revision"])
        if failure and len(checks) == 1:
            raise RuntimeError("installation failed")

    monkeypatch.setattr(updater, "_checks", check)
    if failure:
        with pytest.raises(RuntimeError, match="hersteld"):
            updater.update(root, yes=True)
        assert (root / updater.METADATA).read_bytes() == original
        assert checks == ["2026.12.3", "2026.12.2"]
    else:
        updater.update(root, yes=True)
        metadata = json.loads((root / updater.METADATA).read_bytes())
        assert metadata["revision"] == "2026.12.3"
        assert metadata["versions"]["wswo-lagen"] == "0.1.0"
    assert private.read_bytes() == b"existing source"
    assert (root / ".datastore").read_text() == "DATA_DIR=./data\n"


@pytest.mark.parametrize("product", ["wswo", "afwateringseenheden"])
def test_updater_installs_and_checks_only_its_product_environment(
    tmp_path, monkeypatch, product
):
    (tmp_path / updater.METADATA).write_text(json.dumps({"product": product}))
    monkeypatch.setattr(updater.shutil, "which", lambda command: "pixi")
    calls = []
    monkeypatch.setattr(
        updater.subprocess, "run", lambda command, **kwargs: calls.append(command)
    )
    updater._checks(tmp_path)
    assert len(calls) == 2
    assert all(command[4:6] == ["--environment", product] for command in calls)


@pytest.mark.parametrize("version", ["2026.12.3", "2026.12.3rc1"])
def test_general_tag_selects_all_packages_at_the_tag_version(version):
    event = release_event.published_event(*example_event(version))
    plan = package_release.select_plan(event, None)
    assert tuple(plan.selected()) == metadata.PACKAGES
    assert {entry.version for entry in plan.selected().values()} == {version}
    assert {entry.commit for entry in plan.selected().values()} == {event.commit}
    assert plan.packages["wswo-lagen"].waterlagen == version
    assert plan.packages["afwateringseenheden"].waterlagen == version


@pytest.mark.parametrize("name", ["afwateringseenheden", "wswo-lagen"])
@pytest.mark.parametrize(
    ("version", "prior_version", "same", "automatic"),
    [
        ("2026.12.3", None, True, True),
        ("2026.12.3", "2026.12.2", True, False),
        ("2026.12.3", "2026.12.2", False, True),
        ("2026.12.3rc1", "2026.12.2", True, False),
        ("2026.12.3rc2", "2026.12.3rc1", True, False),
        ("2026.12.3", "2026.12.3rc1", True, True),
    ],
)
def test_product_release_selects_the_waterlagen_source(
    monkeypatch, name, version, prior_version, same, automatic
):
    event = release_event.published_event(*example_event(f"{name}-v{version}"))
    prior = (
        package_release.Package(
            prior_version, f"waterlagen-v{prior_version}", "2" * 40, False
        )
        if prior_version
        else None
    )
    checked = []

    def contents(commit, package):
        checked.append((commit, package))
        return {"source.py": b"same" if same else commit}

    monkeypatch.setattr(package_release, "package_contents", contents)
    plan = package_release.select_plan(event, prior)
    assert set(plan.selected()) == ({name, "waterlagen"} if automatic else {name})
    core = plan.packages["waterlagen"]
    assert core.publish is automatic
    assert core.version == (version if automatic else prior_version)
    assert core.tag == (event.tag if automatic else prior.tag)
    assert plan.packages[name].waterlagen == core.version
    if prior and prior_version != "2026.12.3rc1":
        assert checked == [(prior.commit, "waterlagen"), (event.commit, "waterlagen")]


def test_package_fingerprint_preserves_resources_and_distribution_metadata(monkeypatch):
    core = "packages/waterlagen/"
    objects = {
        (
            "old",
            "pyproject.toml",
        ): b'[project]\nversion = "2026.12.2"\nname = "waterlagen"\ndependencies = ["numpy"]',
        (
            "new",
            "pyproject.toml",
        ): b'[project]\nversion = "2026.12.3"\nname = "waterlagen"\ndependencies = ["numpy"]',
        (
            "old",
            "CITATION.cff",
        ): b"title: Waterlagen\nversion: 2026.12.2\npreferred-citation: {year: 2026}",
        (
            "new",
            "CITATION.cff",
        ): b"title: Waterlagen\nversion: 2026.12.3\npreferred-citation: {year: 2027}",
        (
            "old",
            "README.md",
        ): b"Description\n<!-- citation:start -->old<!-- citation:end -->",
        (
            "new",
            "README.md",
        ): b"Description\n<!-- citation:start -->new<!-- citation:end -->",
    }
    resource = {"old": b"same", "new": b"same"}

    def git(args, **kwargs):
        if args[1] == "ls-tree":
            commit = args[4]
            return b"\x00".join(
                [
                    f"100644 blob x\t{core}{name}".encode()
                    for name in ("pyproject.toml", "CITATION.cff", "README.md")
                ]
                + [
                    b"100644 blob "
                    + resource[commit]
                    + f"\t{core}src/resource.csv".encode()
                ]
            )
        commit, path = args[2].split(":", 1)
        return objects[commit, path.removeprefix(core)]

    monkeypatch.setattr(package_release.subprocess, "check_output", git)
    fingerprint = package_release.package_contents
    first = fingerprint("old", "waterlagen")
    assert first == fingerprint("new", "waterlagen")
    resource["new"] = b"changed"
    assert first != fingerprint("new", "waterlagen")
    resource["new"] = b"same"
    objects["new", "pyproject.toml"] += (
        b'\n[project.urls]\nSource = "https://example.test"'
    )
    assert first != fingerprint("new", "waterlagen")


def test_retry_reuses_frozen_package_bytes_and_prohibits_partial_completion(
    tmp_path, monkeypatch
):
    event = release_event.published_event(*example_event("2027.1.0"))
    saved = {}
    calls = []
    build_epochs = []
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)

    def upload(event, path, existing):
        if existing:
            assert existing["bytes"] == path.read_bytes()
        saved[path.name] = {"state": "uploaded", "bytes": path.read_bytes()}

    def download(repository, asset, path):
        path.write_bytes(asset["bytes"])

    def build(name, version, tag, directory, *, source_date_epoch=None, **options):
        if not build_epochs:
            calls.append("build")
        build_epochs.append(source_date_epoch)
        directory.mkdir()
        for filename in metadata.distribution_filenames(name, version):
            (directory / filename).write_bytes(filename.encode())

    def pypi(package, version, directory, *, after_upload=False):
        if package == "afwateringseenheden" and after_upload:
            raise ValueError("partial publication")
        return package == "waterlagen"

    monkeypatch.setattr(package_release, "release_assets", lambda event: saved)
    monkeypatch.setattr(package_release, "download_asset", download)
    monkeypatch.setattr(package_release, "upload_asset", upload)
    monkeypatch.setattr(
        package_release, "live_release", lambda event: {"prerelease": True}
    )
    monkeypatch.setattr(package_release, "build_distribution", build)

    def probe(*args):
        calls.append("probe")
        if calls.count("probe") == 1:
            raise ValueError("probe interrupted")

    monkeypatch.setattr(package_release, "probe_plan", probe)
    monkeypatch.setattr(
        package_release.subprocess, "check_output", lambda *args, **kwargs: "123"
    )
    monkeypatch.setattr(package_release, "verify_release", pypi)
    with pytest.raises(ValueError, match="probe interrupted"):
        package_release.stage(event, tmp_path / "interrupted")
    assert "SOURCE_DATE_EPOCH" not in os.environ
    assert set(saved) == {package_release.PLAN, package_release.PAYLOAD}
    first, second = tmp_path / "first", tmp_path / "second"
    assert package_release.stage(event, first) == package_release.stage(event, second)
    assert calls == ["build", "probe", "probe"]
    assert build_epochs == ["123", "123", "123"]
    assert (first / package_release.RECORD).read_bytes() == (
        second / package_release.RECORD
    ).read_bytes()
    assert {
        path.relative_to(first): path.read_bytes() for path in first.glob("*/*.whl")
    } == {
        path.relative_to(second): path.read_bytes() for path in second.glob("*/*.whl")
    }
    with pytest.raises(ValueError, match="partial publication"):
        package_release.complete(event, second)
    assert package_release.RECORD not in saved


def test_workflow_uses_trusted_publishers_and_requires_platform_probes():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/release.yml").read_text("utf-8")
    )
    jobs = workflow["jobs"]
    assert workflow["concurrency"]["group"] == "package-release"
    assert jobs["publish-waterlagen"]["environment"]["name"] == "pypi-waterlagen"
    for job in ("publish-products", "publish-waterlagen"):
        assert jobs[job]["permissions"]["id-token"] == "write"
        assert any(
            step.get("uses", "").startswith("pypa/gh-action-pypi-publish")
            for step in jobs[job]["steps"]
        )
    assert jobs["publish-products"]["needs"] == ["build", "publish-waterlagen"]
    assert jobs["production-test"]["strategy"]["matrix"]["os"] == [
        "ubuntu-latest",
        "windows-latest",
    ]
    assert jobs["finalize"]["needs"] == "production-test"
    assert not (ROOT / ".github/workflows/release-update-waterlagen-rc.yml").exists()


@pytest.mark.parametrize("failure", [False, True])
def test_promote_only_after_every_archive_download(monkeypatch, tmp_path, failure):
    event = release_event.published_event(*example_event("2027.1.0"))
    monkeypatch.setattr(planner, "runmaker_fingerprint", lambda commit: "current")
    monkeypatch.setattr(
        builder,
        "_lock",
        lambda project, *, check: (project / "pixi.lock").write_bytes(b"lock"),
    )
    directory = tmp_path / "delivery"
    planner.assemble(event, package_release.select_plan(event, None), directory, {})
    payload = tmp_path / planner.CANDIDATE
    builder.zip_files(
        payload, {path.name: path.read_bytes() for path in directory.iterdir()}
    )
    assets = {
        planner.CANDIDATE: {
            "path": payload,
            "state": "uploaded",
            "digest": "sha256:" + release_event.file_digest(payload),
        }
    }
    calls = []

    def upload(event, path, existing):
        assets[path.name] = {
            "path": path,
            "state": "uploaded",
            "digest": "sha256:" + release_event.file_digest(path),
        }
        calls.append(("upload", path.name))

    def download(repository, asset, target):
        if failure and target.name == "wswo-productie.zip":
            raise ValueError("download failed")
        target.write_bytes(asset["path"].read_bytes())
        calls.append(("download", target.name))

    monkeypatch.setattr(finalizer, "release_assets", lambda event: assets)
    monkeypatch.setattr(finalizer, "upload_asset", upload)
    monkeypatch.setattr(finalizer, "download_asset", download)
    monkeypatch.setattr(finalizer, "read_deliveries", lambda event: [])
    monkeypatch.setattr(finalizer, "live_release", lambda event: {"prerelease": True})
    monkeypatch.setattr(
        finalizer,
        "github",
        lambda *args, **kwargs: calls.append(("promote", kwargs["payload"])),
    )
    if failure:
        with pytest.raises(ValueError, match="download failed"):
            finalizer.finalize(event, directory)
        assert not any(action == "promote" for action, _ in calls)
    else:
        finalizer.finalize(event, directory)
        assert ("download", "afwateringseenheden-productie.zip") in calls
        assert ("download", "wswo-productie.zip") in calls
        assert calls[-1] == ("promote", {"prerelease": False, "make_latest": "true"})


def test_new_delivery_revision_does_not_update_reused_product(
    tmp_path, monkeypatch, capsys
):
    first = tmp_path / "first"
    manifest = make_delivery(first, monkeypatch)
    root = tmp_path / "installed"
    with ZipFile(first / "wswo-productie.zip") as archive:
        archive.extractall(root)
    manifest["revision"] = "2026.12.9"
    manifest["release_tag"] = "2026.12.3"
    monkeypatch.setattr(
        updater, "_product_release", lambda _tag, _product: ("2026.12.3", manifest)
    )
    monkeypatch.setattr(
        updater,
        "_bundle",
        lambda *args, **kwargs: pytest.fail("Unchanged zip was downloaded"),
    )
    updater.update(root, yes=True)
    assert "Deze versie is al geïnstalleerd." in capsys.readouterr().out


@pytest.mark.parametrize(
    ("tag", "version"),
    [
        ("wswo-lagen-v2026.12.4", "2026.12.2"),
        ("wswo-lagen-v2026.12.4rc1", "2026.12.3rc1"),
    ],
)
def test_candidate_catalog_resolves_standalone_tag_and_excludes_development_versions(
    monkeypatch, tag, version
):
    event = release_event.published_event(*example_event(tag))

    def files(version):
        return [
            {"filename": name, "yanked": False, "digests": {"sha256": "f" * 64}}
            for name in sorted(metadata.distribution_filenames("waterlagen", version))
        ]

    releases = {
        value: files(value) for value in ("2026.12.2", "2026.12.3rc1", "2026.12.4.dev1")
    }
    monkeypatch.setattr(package_release, "project_releases", lambda name: releases)
    monkeypatch.setattr(
        package_release,
        "published_metadata",
        lambda name, value: {
            "info": {"project_urls": None},
            "urls": releases[value],
        },
    )
    monkeypatch.setattr(
        package_release.subprocess,
        "check_output",
        lambda *args, **kwargs: f"waterlagen-v{version}\n",
    )
    calls = []

    def github(endpoint):
        calls.append(endpoint)
        return json.dumps({"sha": "2" * 40})

    monkeypatch.setattr(package_release, "github", github)
    result = package_release.published_waterlagen(event)
    assert result == package_release.Package(
        version, f"waterlagen-v{version}", "2" * 40, False, wheel_sha256="f" * 64
    )
    assert calls == [f"repos/d2hydro/waterlagen/commits/tags/waterlagen-v{version}"]
