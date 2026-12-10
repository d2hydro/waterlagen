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
updater = importlib.import_module("tools.code_bijwerken")
builder = importlib.import_module("tools.build_product_bundles")
ProductVersions = builder.ProductVersions
build_bundles = builder.build_bundles


@pytest.mark.parametrize(
    "package,stable_version",
    [
        ("waterlagen", "2026.12.2"),
        ("wswo-lagen", "0.1.0"),
        ("afwateringseenheden", "0.1.0"),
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
        "../../bad",
        "afwateringseenheden-v0.1.0;echo hi",
    ],
)
def test_unknown_or_mismatched_release_tag_is_rejected(tag):
    with pytest.raises(ValueError):
        release_package.select_package(tag)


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
    monkeypatch.setattr(updater, "_get", lambda url: json.dumps([]).encode())
    with pytest.raises(ValueError, match="Geen complete"):
        updater._product_release(None, "wswo")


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


def test_stable_download_links_match_the_two_actual_assets():
    page = (ROOT / "docs/produceren/installatie.md").read_text("utf-8")
    for product in ("wswo", "afwateringseenheden"):
        assert (
            f"https://github.com/d2hydro/waterlagen/releases/latest/download/{product}-productie.zip"
            in page
        )


@pytest.mark.parametrize(
    "failure", [None, "upload", "digest", "old_revision", "missing_zip"]
)
def test_only_complete_verified_newer_delivery_can_change_latest(
    tmp_path, monkeypatch, failure
):
    manifest = make_delivery(tmp_path, monkeypatch)
    if failure == "missing_zip":
        (tmp_path / "wswo-productie.zip").unlink()
    calls = []

    def github(*arguments, payload=None):
        calls.append((arguments, payload))
        if "tags/" in arguments[-1]:
            return json.dumps({"id": 12, "draft": True, "prerelease": False})
        if "--slurp" in arguments:
            previous = (
                []
                if failure != "old_revision"
                else [
                    {
                        "draft": False,
                        "prerelease": False,
                        "tag_name": "wswo-lagen-v0.1.1",
                        "assets": [
                            {"name": name} for name in updater.PRODUCTION_ASSETS
                        ],
                    }
                ]
            )
            return json.dumps([previous])
        if arguments[:2] == ("release", "download"):
            return json.dumps({"revision": "2027.1.0"})
        if arguments[:2] == ("release", "upload"):
            if failure == "upload":
                raise RuntimeError("network failure")
            return ""
        if arguments[-1].endswith("/assets"):
            return json.dumps(
                [
                    {
                        "name": name,
                        "digest": "sha256:"
                        + (
                            "wrong"
                            if failure == "digest"
                            else hashlib.sha256(
                                (tmp_path / name).read_bytes()
                            ).hexdigest()
                        ),
                        "state": "uploaded",
                    }
                    for name in updater.PRODUCTION_ASSETS
                ]
            )
        return ""

    monkeypatch.setattr(finalizer, "github", github)
    if failure in {None, "old_revision"}:
        finalizer.finalize(manifest["release_tag"], tmp_path, "d2hydro/waterlagen")
        assert calls[-1][1] == {
            "draft": False,
            "make_latest": "false" if failure == "old_revision" else "true",
        }
        assert calls[-1][0][0:3] == ("api", "--method", "PATCH")
    else:
        with pytest.raises((ValueError, RuntimeError)):
            finalizer.finalize(manifest["release_tag"], tmp_path, "d2hydro/waterlagen")
        assert not any("PATCH" in arguments for arguments, payload in calls)


def test_workflow_publishes_only_after_both_platforms_and_both_archives():
    workflow = (ROOT / ".github/workflows/release.yml").read_text("utf-8")
    assert "release:\n    types: [published]" not in workflow
    assert "'production-release'" in workflow
    assert "--publication" in workflow
    assert "needs: production-test" in workflow
    assert "os: [ubuntu-latest, windows-latest]" in workflow
    assert "--draft --verify-tag" in workflow
    assert "path: dist/package/" in workflow
    assert "python -m tools.finalize_release" in workflow


def test_prereleases_skip_production_and_publish_after_pypi():
    workflow = yaml.load(
        (ROOT / ".github/workflows/release.yml").read_text("utf-8"),
        Loader=yaml.BaseLoader,
    )
    jobs = workflow["jobs"]
    group = workflow["concurrency"]["group"]
    assert "contains(inputs.release_tag || github.ref_name, 'rc')" in group
    assert "contains(inputs.release_tag || github.ref_name, '.dev')" in group
    assert "format('prerelease-{0}', inputs.release_tag || github.ref_name)" in group

    stable_only = "needs.build.outputs.prerelease == 'false'"
    assert jobs["draft"]["steps"][0]["if"] == stable_only
    assert jobs["publish"]["needs"] == ["build", "draft"]
    assert jobs["production-build"]["if"] == stable_only
    assert jobs["production-build"]["needs"] == ["build", "publish"]
    assert jobs["production-test"]["needs"] == "production-build"
    assert jobs["finalize"]["needs"] == "production-test"
    prerelease = jobs["github-prerelease"]
    assert prerelease["needs"] == ["build", "publish"]
    assert prerelease["if"] == "needs.build.outputs.prerelease == 'true'"
    assert "--prerelease --latest=false" in prerelease["steps"][0]["run"]


def test_pypi_publish_uses_the_validated_package_environment_and_artifact():
    workflow = yaml.load(
        (ROOT / ".github/workflows/release.yml").read_text("utf-8"),
        Loader=yaml.BaseLoader,
    )
    build = workflow["jobs"]["build"]
    publish = workflow["jobs"]["publish"]

    assert build["outputs"]["package"] == "${{ steps.select.outputs.package }}"
    assert publish["environment"] == {
        "name": "pypi-${{ needs.build.outputs.package }}",
        "url": "https://pypi.org/p/${{ needs.build.outputs.package }}",
    }
    assert publish["permissions"] == {"contents": "read", "id-token": "write"}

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
    }
    assert download["with"] == {"name": "selected-distributions", "path": "dist/"}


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
    with pytest.raises(ValueError, match="#131"):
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
