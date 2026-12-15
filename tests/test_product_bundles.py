"""Exercise independent product locks and exact archive reuse."""

import importlib
import json
import sys
import tomllib
from pathlib import Path
from zipfile import ZipFile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

builder = importlib.import_module("tools.build_product_bundles")
production_release = importlib.import_module("tools.production_release")
select_plan = importlib.import_module("tools.package_release").select_plan
ReleaseEvent = importlib.import_module("tools.release_event").ReleaseEvent
select_release = importlib.import_module("tools.release_metadata").select_release


def event(tag, count):
    packages, version = select_release(tag)
    return ReleaseEvent(
        "d2hydro/waterlagen",
        count,
        tag,
        str(count) * 40,
        packages,
        version,
        f"2027.1.{count}",
    )


def test_assemble_reads_runmaker_and_updater_outside_the_checkout(
    tmp_path, monkeypatch
):
    source = ReleaseEvent(
        "d2hydro/waterlagen",
        1,
        "waterlagen-v2027.1.1",
        "HEAD",
        ("waterlagen",),
        "2027.1.1",
        "2027.1.1",
    )
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "delivery"
    production_release.assemble(source, select_plan(source, None), output, {})

    assert (output / "code_bijwerken.py").read_bytes() == (
        builder.REPO_ROOT / "tools/code_bijwerken.py"
    ).read_bytes()


@pytest.fixture
def bundles(monkeypatch, tmp_path):
    locks = []

    def lock(project, *, check):
        locks.append(check)
        if not check:
            (project / "pixi.lock").write_bytes((project / "pixi.toml").read_bytes())

    monkeypatch.setattr(builder, "_lock", lock)
    monkeypatch.setattr(
        production_release, "runmaker_fingerprint", lambda commit: "original"
    )
    first = event("2027.1.1", 1)
    output = tmp_path / "baseline"
    production_release.assemble(first, select_plan(first, None), output, {})
    previous = {}
    for product in builder.PRODUCT_PACKAGES:
        path = output / f"{product}-productie.zip"
        previous[product] = path, builder.archive_metadata(path)
    return first, previous, locks


def test_product_archives_share_runmaker_but_have_independent_profiles(bundles):
    _, previous, locks = bundles
    assert locks == [False, False]
    with (
        ZipFile(previous["wswo"][0]) as wswo,
        ZipFile(previous["afwateringseenheden"][0]) as drainage,
    ):
        assert wswo.read("pixi.lock") != drainage.read("pixi.lock")
        assert wswo.read("pixi.toml") != drainage.read("pixi.toml")
        common = set(wswo.namelist()) & set(drainage.namelist())
        assert all(
            wswo.read(name) == drainage.read(name)
            for name in common
            if name.startswith("tools/")
        )
        wswo_manifest = tomllib.loads(wswo.read("pixi.toml").decode())
        drainage_manifest = tomllib.loads(drainage.read("pixi.toml").decode())
        assert "pcraster" not in wswo_manifest["dependencies"]
        assert "pcraster" in drainage_manifest["dependencies"]
        assert set(wswo_manifest["pypi-dependencies"]) == {"waterlagen", "wswo-lagen"}
        assert set(drainage_manifest["pypi-dependencies"]) == {
            "waterlagen",
            "afwateringseenheden",
        }
        assert "maak-publicatie" in wswo_manifest["tasks"]
        assert "maak-publicatie" not in drainage_manifest["tasks"]
        assert "waterverdeling" in drainage_manifest["tasks"]
        assert "waterverdeling" not in wswo_manifest["tasks"]
        for product, archive in (("wswo", wswo), ("afwateringseenheden", drainage)):
            assert (
                f"'install','--locked','--environment','{product}'"
                in archive.read("run-maken.bat").decode()
            )
            assert (
                f"--environment {product} run-maken"
                in archive.read("run-maken.sh").decode()
            )
            assert not any(
                name.startswith(("packages/", "scripts/", "dev-workdocs/"))
                for name in archive.namelist()
            )


@pytest.mark.parametrize("runmaker_changed", [False, True])
def test_product_only_release_keeps_other_versions_and_lock(
    tmp_path, monkeypatch, bundles, runmaker_changed
):
    first, previous, locks = bundles
    second = event("wswo-lagen-v2027.1.2", 2)
    if runmaker_changed:
        monkeypatch.setattr(
            production_release, "runmaker_fingerprint", lambda commit: "changed"
        )
    output = tmp_path / "next"
    plan = select_plan(second, None)
    production_release.assemble(second, plan, output, previous)
    before, original = previous["afwateringseenheden"]
    after = output / before.name
    new = builder.archive_metadata(after)
    assert new["versions"] == original["versions"]
    assert new["lock_sha256"] == original["lock_sha256"]
    assert new["package_releases"] == original["package_releases"]
    assert (
        previous["wswo"][0].read_bytes() != (output / "wswo-productie.zip").read_bytes()
    )
    if runmaker_changed:
        assert before.read_bytes() != after.read_bytes()
        assert new["release_tag"] == second.tag
        assert locks == [False, False, False, True]
    else:
        assert before.read_bytes() == after.read_bytes()
        assert new["release_tag"] == first.tag
        assert locks == [False, False, False]

    manifest = json.loads((output / builder.MANIFEST).read_bytes())
    assert (
        manifest["products"]["afwateringseenheden"]["release_tag"] == new["release_tag"]
    )
    assert (
        manifest["products"]["afwateringseenheden"]["versions"]["waterlagen"]
        == "2027.1.1"
    )
    assert manifest["products"]["wswo"]["versions"]["waterlagen"] == "2027.1.2"


def test_core_only_release_ships_both_archives_unchanged(tmp_path, bundles):
    _, previous, locks = bundles
    second = event("waterlagen-v2027.1.2", 2)
    output = tmp_path / "core"
    production_release.assemble(second, select_plan(second, None), output, previous)
    assert locks == [False, False]
    for path, _ in previous.values():
        assert (output / path.name).read_bytes() == path.read_bytes()


def test_product_release_can_seed_bootstrap_without_other_product(tmp_path, bundles):
    _, previous, _ = bundles
    second = event("wswo-lagen-v2027.1.2", 2)
    output = tmp_path / "bootstrap"
    plan = select_plan(second, None)
    production_release.assemble(second, plan, output, {})
    manifest = json.loads((output / builder.MANIFEST).read_bytes())
    assert set(manifest["products"]) == {"wswo"}
    assert (output / builder.TRIAL_ASSET).is_file()
    assert not (output / previous["afwateringseenheden"][0].name).exists()


def test_failed_lock_keeps_existing_product_zip(tmp_path, monkeypatch):
    (tmp_path / "wswo-productie.zip").write_bytes(b"previous")

    def fail(*args, **kwargs):
        raise OSError("lock failed")

    monkeypatch.setattr(builder, "_lock", fail)
    with pytest.raises(OSError, match="lock failed"):
        builder.build_product(
            "wswo",
            {
                "revision": "2027.1.1",
                "versions": {
                    "waterlagen": "2027.1.1",
                    "wswo-lagen": "2027.1.1",
                },
            },
            tmp_path,
        )
    assert (tmp_path / "wswo-productie.zip").read_bytes() == b"previous"
