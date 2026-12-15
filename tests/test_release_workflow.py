"""Exercise independent package selection and atomic production publication."""

import hashlib
import json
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
ProductVersions = builder.ProductVersions
build_bundles = builder.build_bundles


@pytest.mark.parametrize(
    "package,stable_version",
    [
        ("waterlagen", "2026.12.2"),
        ("wswo-lagen", "2027.1.0"),
        ("afwateringseenheden", "2028.9.4"),
    ],
)
@pytest.mark.parametrize("suffix", ["", "rc1", ".dev1"])
def test_select_only_the_tagged_package(package, stable_version, suffix):
    version = f"{stable_version}{suffix}"
    assert release_package.select_package(f"{package}-v{version}") == (package, version)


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
        release_package.select_package(tag)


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
    path = tmp_path / planner.PLAN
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


def test_first_three_uploads_bootstrap_and_retry_with_frozen_plan_and_lock(
    tmp_path, monkeypatch, capsys
):
    compatibility = importlib.import_module("tools.check_waterlagen_compatibility")
    assets = {}
    published = {"waterlagen": {"2026.12.1"}}
    checked = []
    incompatibilities = set()

    def fetch_assets(event):
        return {
            name: {"bytes": value, "state": "uploaded"}
            for name, value in assets.get(event.release_id, {}).items()
        }

    def upload(event, path, existing):
        assert existing is None
        assets.setdefault(event.release_id, {})[path.name] = path.read_bytes()

    def download(repository, asset, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(asset["bytes"])

    def supports_waterlagen(package, version, waterlagen_version):
        check = (package, version, waterlagen_version)
        checked.append(check)
        return check not in incompatibilities

    monkeypatch.setattr(planner, "live_release", lambda event: {"prerelease": True})
    monkeypatch.setattr(planner, "release_assets", fetch_assets)
    monkeypatch.setattr(planner, "upload_asset", upload)
    monkeypatch.setattr(planner, "download_asset", download)
    monkeypatch.setattr(
        compatibility,
        "published_versions",
        lambda package: published.get(package, set()),
    )
    monkeypatch.setattr(compatibility, "supports_waterlagen", supports_waterlagen)

    events = [
        release_event.published_event(*example_event(tag, run_number))
        for run_number, tag in [
            (1, "waterlagen-v2027.1.0"),
            (2, "wswo-lagen-v2027.1.1"),
            (3, "afwateringseenheden-v2027.1.3"),
        ]
    ]
    for event in events[:2]:
        published.setdefault(event.package, set()).add(event.version)
        assert not planner.freeze_plan(event, tmp_path / str(event.release_id))
    assert not assets
    assert not checked

    third = events[2]
    published[third.package] = {third.version}
    directory = tmp_path / "third"
    assert planner.freeze_plan(third, directory)
    previous = planner.read_plan(directory / planner.PLAN, third)
    assert previous["versions"] == {event.package: event.version for event in events}
    checks = [
        ("wswo-lagen", "2027.1.1", "2027.1.0"),
        ("afwateringseenheden", "2027.1.3", "2027.1.0"),
    ]
    assert checked == checks
    assets[third.release_id][planner.LOCK] = b"frozen lock"
    published["waterlagen"].add("2027.1.7")
    incompatibilities.add(checks[0])
    retry = tmp_path / "retry"
    assert planner.freeze_plan(third, retry)
    assert (retry / planner.PLAN).read_bytes() == (
        directory / planner.PLAN
    ).read_bytes()
    assert (retry / planner.LOCK).read_bytes() == b"frozen lock"
    assert checked == checks
    incompatibilities.clear()

    monkeypatch.setattr(
        finalizer, "previous_deliveries", lambda event: (previous, "2026.12.1")
    )
    for event in events[:2]:
        earlier = tmp_path / str(event.release_id)
        assert planner.freeze_plan(event, earlier)
        plan = planner.read_plan(earlier / planner.PLAN, event)
        assert plan["versions"][event.package] == event.version
        assert not finalizer.make_latest(event, plan)

    later = release_event.published_event(*example_event("wswo-lagen-v2027.1.2", 4))
    published["wswo-lagen"].add(later.version)
    incompatibilities.add(("afwateringseenheden", "2027.1.4", "2027.1.7"))
    published["afwateringseenheden"].add("2027.1.4")
    checked.clear()
    assert not planner.freeze_plan(later, tmp_path / "later")
    assert later.release_id not in assets
    assert not (tmp_path / "later" / planner.PLAN).exists()
    assert checked == [
        ("wswo-lagen", "2027.1.2", "2027.1.7"),
        ("afwateringseenheden", "2027.1.4", "2027.1.7"),
    ]
    assert (
        "compatibility with Waterlagen 2027.1.7: afwateringseenheden 2027.1.4"
        in capsys.readouterr().out
    )

    published["afwateringseenheden"].add("2027.1.5")
    assert planner.freeze_plan(later, tmp_path / "later")
    plan = planner.read_plan(tmp_path / "later" / planner.PLAN, later)
    assert plan["versions"] == {
        "waterlagen": "2027.1.7",
        "wswo-lagen": later.version,
        "afwateringseenheden": "2027.1.5",
    }


def test_complete_predecessor_ignores_public_prereleases_and_uses_highest_revision(
    tmp_path, monkeypatch
):
    event = release_event.published_event(*example_event())
    manifests = {}

    def release(tag, revision, release_id, prerelease=False):
        manifests[release_id] = {
            "release_tag": tag,
            "revision": revision,
            "versions": {
                "waterlagen": "2027.1.0",
                "wswo-lagen": "2027.1.0",
                "afwateringseenheden": "2027.1.0",
            },
        }
        return {
            "tag_name": tag,
            "id": release_id,
            "draft": False,
            "prerelease": prerelease,
            "assets": [
                {"name": name, "state": "uploaded", "id": release_id}
                for name in updater.PRODUCTION_ASSETS
            ],
        }

    pages = [
        [
            release("wswo-lagen-v2027.1.10", "2027.1.3", 1),
            release("waterlagen-v2027.1.11", "2027.1.13", 2, prerelease=True),
        ],
        [release("afwateringseenheden-v2027.1.0", "2027.1.11", 3)],
    ]
    monkeypatch.setattr(planner, "github", lambda *args: json.dumps(pages))

    def download(repository, asset, path):
        assert asset["id"] != 2
        path.write_text(json.dumps(manifests[asset["id"]]), encoding="utf-8")

    monkeypatch.setattr(planner, "download_asset", download)
    manifest, legacy = planner.previous_deliveries(event)
    assert manifest == manifests[3]
    assert legacy is None


def make_delivery(tmp_path, monkeypatch, revision="2026.12.2", versions=None):
    monkeypatch.setattr(
        "tools.build_product_bundles.subprocess.run",
        lambda command, cwd, check: (cwd / "pixi.lock").write_bytes(b"shared lock"),
    )
    build_bundles(
        versions or ProductVersions("2026.12.1", "0.1.0", "0.1.0"),
        tmp_path,
        revision=revision,
        release_tag="afwateringseenheden-v0.1.1",
    )
    return json.loads((tmp_path / "production-manifest.json").read_bytes())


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
        assert metadata["versions"]["wswo-lagen"] == "0.1.0"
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
        ROOT, ProductVersions("2026.12.2", "0.1.0", "0.1.0"), {}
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
        ROOT, ProductVersions("2026.12.2", "0.1.0", "0.1.0"), {}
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
        updater._product_release("0.1.0", "wswo")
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


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "upload",
        "digest",
        "download",
        "old_revision",
        "missing_zip",
        "wrong_updater",
        "downgrade",
    ],
)
def test_only_complete_verified_newer_delivery_can_change_latest(
    tmp_path, monkeypatch, failure
):
    event = release_event.published_event(*example_event())
    manifest = make_delivery(
        tmp_path,
        monkeypatch,
        event.revision,
        ProductVersions(event.version, "2027.1.0", "2027.1.1"),
    )
    manifest.update(release_tag=event.tag, commit=event.commit)
    (tmp_path / planner.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    plan = {
        key: manifest[key] for key in ("revision", "release_tag", "commit", "versions")
    }
    plan["release_id"] = event.release_id
    (tmp_path / planner.PLAN).write_text(json.dumps(plan), encoding="utf-8")
    if failure == "missing_zip":
        (tmp_path / "wswo-productie.zip").unlink()
    if failure == "wrong_updater":
        (tmp_path / "code_bijwerken.py").write_bytes(b"different updater")
    calls = []
    assets = {}

    def add_asset(path, corrupt=False):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        assets[path.name] = {
            "name": path.name,
            "digest": "sha256:" + ("wrong" if corrupt else digest),
            "state": "uploaded",
        }

    def upload(event, path, existing, *, replace):
        assert replace and path.name not in {planner.PLAN, planner.LOCK}
        calls.append(("upload", path.name))
        if failure == "upload":
            raise RuntimeError("network failure")
        add_asset(path, corrupt=failure == "digest")

    def download(repository, asset, path):
        assert asset["name"] == path.name
        calls.append(("download", path.name))
        if failure == "download":
            raise ValueError("archive download failed")

    def previous(event):
        if failure == "old_revision":
            return {"revision": "2027.1.11", "versions": plan["versions"]}, None
        if failure == "downgrade":
            return {
                "revision": "2027.1.4",
                "versions": {**plan["versions"], "wswo-lagen": "2027.1.5"},
            }, None
        return None, "2026.12.1"

    add_asset(tmp_path / planner.PLAN)
    add_asset(tmp_path / planner.LOCK)
    monkeypatch.setattr(
        finalizer, "github", lambda *args, payload: calls.append((args, payload))
    )
    monkeypatch.setattr(finalizer, "previous_deliveries", previous)
    monkeypatch.setattr(finalizer, "live_release", lambda event: {"prerelease": True})
    monkeypatch.setattr(finalizer, "release_assets", lambda event: assets.copy())
    monkeypatch.setattr(finalizer, "upload_asset", upload)
    monkeypatch.setattr(finalizer, "download_asset", download)
    if failure in {None, "old_revision"}:
        finalizer.finalize(event, tmp_path)
        assert {
            name for action, name in calls[:-1] if action == "download"
        } == finalizer.PRODUCT_ZIPS
        assert calls[-1][0] == ("--method", "PATCH", event.endpoint, "--input", "-")
        assert calls[-1][1] == {
            "prerelease": False,
            "make_latest": "false" if failure == "old_revision" else "true",
        }
        calls.clear()
        monkeypatch.setattr(
            finalizer, "live_release", lambda event: {"prerelease": False}
        )
        finalizer.finalize(event, tmp_path)
        assert {action for action, _ in calls} == {"download"}
    else:
        match = r"code_bijwerken\.py" if failure == "wrong_updater" else None
        with pytest.raises((ValueError, RuntimeError), match=match):
            finalizer.finalize(event, tmp_path)
        assert not any("PATCH" in arguments for arguments, payload in calls)


@pytest.mark.parametrize(
    "state",
    ["complete", "missing_zip", "wrong_manifest", "wrong_hash", "wrong_updater", "rc"],
)
def test_rerun_recognizes_only_the_complete_stable_release(
    tmp_path, monkeypatch, capsys, state
):
    tag = "waterlagen-v2027.1.0rc1" if state == "rc" else "waterlagen-v2027.1.0"
    event = release_event.published_event(*example_event(tag))
    manifest = make_delivery(
        tmp_path,
        monkeypatch,
        event.revision,
        ProductVersions(event.version, "2027.1.0", "2027.1.1"),
    )
    manifest.update(release_tag=event.tag, commit=event.commit)
    plan = {
        key: manifest[key] for key in ("revision", "release_tag", "commit", "versions")
    }
    plan["release_id"] = event.release_id
    (tmp_path / planner.PLAN).write_text(json.dumps(plan), encoding="utf-8")
    if state == "wrong_manifest":
        manifest["commit"] = "2" * 40
    (tmp_path / planner.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    if state == "wrong_updater":
        (tmp_path / "code_bijwerken.py").write_bytes(b"different updater")

    assets = {
        path.name: {
            "state": "uploaded",
            "digest": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        for path in tmp_path.iterdir()
        if path.is_file()
    }
    if state == "missing_zip":
        del assets["wswo-productie.zip"]
    if state == "wrong_hash":
        assets["wswo-productie.zip"]["digest"] = "sha256:" + "0" * 64

    def download(repository, asset, path):
        path.write_bytes((tmp_path / path.name).read_bytes())

    monkeypatch.setattr(release_event, "read_event", lambda: event)
    monkeypatch.setattr(
        release_event, "live_release", lambda event: {"prerelease": False}
    )
    monkeypatch.setattr(finalizer, "release_assets", lambda event: assets)
    monkeypatch.setattr(finalizer, "download_asset", download)
    monkeypatch.setattr(
        finalizer,
        "github",
        lambda *args: pytest.fail("A rerun must not mutate a stable release"),
    )
    if state != "complete":
        match = r"code_bijwerken\.py" if state == "wrong_updater" else None
        with pytest.raises(ValueError, match=match):
            release_event.main()
        assert not capsys.readouterr().out
    else:
        release_event.main()
        assert "complete=true" in capsys.readouterr().out


def test_workflow_publishes_only_after_both_platforms_and_both_archives():
    workflow = (ROOT / ".github/workflows/release.yml").read_text("utf-8")
    assert "release:\n    types: [published]" in workflow
    assert "--publication" in workflow
    assert "needs: production-test" in workflow
    assert "os: [ubuntu-latest, windows-latest]" in workflow
    assert "gh release create" not in workflow
    assert "path: dist/package/" in workflow
    assert "python -m tools.finalize_release" in workflow


@pytest.mark.parametrize(
    "filename, bundled, matches",
    [
        ("tools/source.py", b"first\r\nsecond\r\n", True),
        ("tools/source.py", b"first\r\nchanged\r\n", False),
        ("tools/plugin.dll", b"first\r\nsecond\r\n", False),
    ],
)
def test_release_archives_compare_windows_text_against_linux_checkout(
    tmp_path, filename, bundled, matches
):
    from check_release_archives import _check_checkout_sources

    source = tmp_path / filename
    source.parent.mkdir()
    source.write_bytes(b"first\nsecond\n")
    if matches:
        _check_checkout_sources({filename: bundled}, tmp_path)
    else:
        with pytest.raises(AssertionError, match=filename):
            _check_checkout_sources({filename: bundled}, tmp_path)


def test_all_releases_share_one_queue_and_only_stable_tags_build_production():
    workflow = yaml.load(
        (ROOT / ".github/workflows/release.yml").read_text("utf-8"),
        Loader=yaml.BaseLoader,
    )
    jobs = workflow["jobs"]
    assert workflow["concurrency"] == {"group": "package-release", "queue": "max"}
    assert workflow["on"] == {"release": {"types": ["published"]}}

    stable_only = "needs.build.outputs.prerelease == 'false'"
    assert jobs["publish"]["needs"] == "build"
    assert jobs["publish"]["if"] == "needs.build.outputs.complete == 'false'"
    assert jobs["verify-pypi"]["needs"] == "publish"
    assert "if" not in jobs["verify-pypi"]
    assert "permissions" not in jobs["verify-pypi"]
    assert jobs["production-build"]["if"] == stable_only
    assert jobs["production-build"]["needs"] == ["build", "verify-pypi"]
    plan = next(
        step for step in jobs["production-build"]["steps"] if step.get("id") == "plan"
    )
    assert 'echo "ready=false" >> "$GITHUB_OUTPUT"' in plan["run"]
    assert jobs["production-test"]["needs"] == "production-build"
    assert (
        jobs["production-test"]["if"]
        == "needs.production-build.outputs.ready == 'true'"
    )
    assert jobs["finalize"]["needs"] == "production-test"
    checkouts = [
        step
        for name, job in jobs.items()
        if name != "update-wswo-proefprofiel"
        for step in job.get("steps", [])
        if step.get("uses", "").startswith("actions/checkout@")
    ]
    assert len(checkouts) == 5
    assert all(step["with"]["ref"] == "${{ github.sha }}" for step in checkouts)


def test_stable_product_releases_can_propose_a_verified_trial_update():
    workflow = yaml.load(
        (ROOT / ".github/workflows/release.yml").read_text("utf-8"),
        Loader=yaml.BaseLoader,
    )
    job = workflow["jobs"]["update-wswo-proefprofiel"]
    assert job["needs"] == ["build", "verify-pypi"]
    assert job["runs-on"] == "windows-latest"
    assert job["permissions"] == {"contents": "write", "pull-requests": "write"}
    for clause in (
        "needs.build.result == 'success'",
        "needs.build.outputs.prerelease == 'false'",
        "needs.build.outputs.package == 'wswo-lagen' || needs.build.outputs.package == 'afwateringseenheden'",
        "needs.verify-pypi.result == 'success'",
        "needs.verify-pypi.result == 'skipped' && needs.build.outputs.complete == 'true'",
    ):
        assert clause in job["if"]
    checkout = job["steps"][0]
    assert checkout["with"]["ref"] == "main"
    assert checkout["with"]["persist-credentials"] == "false"
    check, pr = job["steps"][-2:]
    assert check["run"] == "python -m tools.update_proefproductie_pins"
    assert "GH_TOKEN" not in check.get("env", {})
    assert pr["if"] == "steps.pins.outputs.branch != ''"
    assert "git add -- production/pixi.toml production/pixi.lock" in pr["run"]
    assert 'gh pr create --head "$UPDATE_BRANCH" --base main' in pr["run"]


def test_pypi_publish_uses_the_validated_package_environment_and_artifact():
    workflow = yaml.load(
        (ROOT / ".github/workflows/release.yml").read_text("utf-8"),
        Loader=yaml.BaseLoader,
    )
    build = workflow["jobs"]["build"]
    publish = workflow["jobs"]["publish"]
    verify = workflow["jobs"]["verify-pypi"]

    assert build["outputs"]["package"] == "${{ steps.select.outputs.package }}"
    assert publish["environment"] == {
        "name": "pypi-${{ needs.build.outputs.package }}",
        "url": "https://pypi.org/p/${{ needs.build.outputs.package }}",
    }
    assert publish["permissions"] == {"contents": "read", "id-token": "write"}
    assert len(publish["steps"]) == 2

    upload = next(
        step
        for step in build["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
    )
    download = next(
        step
        for step in publish["steps"]
        if step.get("uses", "").startswith("actions/download-artifact@")
    )
    assert upload["with"] == {
        "name": "selected-distributions",
        "path": "dist/package/",
        "overwrite": "true",
    }
    assert download["with"] == {"name": "selected-distributions", "path": "dist/"}

    steps = build["steps"]
    pixi = next(
        step
        for step in steps
        if step.get("uses", "").startswith("prefix-dev/setup-pixi@")
    )
    compatibility = next(
        step
        for step in steps
        if "tools.check_waterlagen_compatibility" in step.get("run", "")
    )
    assert pixi["if"] == (
        "steps.select.outputs.complete == 'false' && steps.select.outputs.package != 'waterlagen'"
    )
    assert compatibility["if"] == "steps.select.outputs.complete == 'false'"
    assert steps.index(pixi) < steps.index(compatibility) < steps.index(upload)
    package_build = next(
        step for step in steps if "tools.release_package" in step.get("run", "")
    )
    preflight = next(
        step for step in steps if "tools.verify_pypi_release" in step.get("run", "")
    )
    assert steps.index(package_build) < steps.index(preflight) < steps.index(upload)
    assert 'git show -s --format=%ct "$GITHUB_SHA"' in package_build["run"]
    assert "SOURCE_DATE_EPOCH" in package_build["run"]
    assert preflight["if"] == upload["if"] == "steps.select.outputs.complete == 'false'"
    assert "--after-upload" not in preflight["run"]
    assert verify["steps"][2]["with"] == download["with"]
    assert "tools.verify_pypi_release" in verify["steps"][-1]["run"]
    assert "--after-upload" in verify["steps"][-1]["run"]


def test_production_artifact_can_replace_a_previous_workflow_attempt():
    workflow = yaml.load(
        (ROOT / ".github/workflows/release.yml").read_text("utf-8"),
        Loader=yaml.BaseLoader,
    )
    jobs = workflow["jobs"]
    upload = next(
        step
        for step in jobs["production-build"]["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
    )
    assert upload["with"]["name"] == "production-assets"
    assert upload["with"]["overwrite"] == "true"
    for job in ("production-test", "finalize"):
        download = next(
            step
            for step in jobs[job]["steps"]
            if step.get("uses", "").startswith("actions/download-artifact@")
        )
        assert download["with"]["name"] == upload["with"]["name"]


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
    old_dir = tmp_path / "old"
    new_dir = tmp_path / "new"
    make_delivery(old_dir, monkeypatch, "2026.12.2")
    manifest = make_delivery(
        new_dir,
        monkeypatch,
        "2026.12.3",
        ProductVersions("2026.12.1", "0.1.0", "0.1.1"),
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
