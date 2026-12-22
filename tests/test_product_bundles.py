"""Exercise independent product locks and exact archive reuse."""

import importlib
import json
import os
import subprocess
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

MISSING_PIN = (
    "Error: × failed to solve the pypi requirements of environment 'default' "
    "for platform 'win-64'\n"
    "  ├─▶ failed to resolve pypi dependencies\n"
    "  ╰─▶ Because there is no version of wswo-lagen==2026.12.3 and you require "
    "wswo-lagen==2026.12.3, we can conclude that your requirements are unsatisfiable.\n"
)


@pytest.fixture
def pixi_lock(monkeypatch):
    calls = []
    pauses = []

    def simulate(*errors):
        results = iter(errors)

        def run(command, *, cwd, check, **kwargs):
            manifest = (cwd / "pixi.toml").read_text(encoding="utf-8")
            if not calls:
                assert kwargs.get("env") is None
            calls.append((command, manifest))
            error = next(results)
            if error is not None:
                raise subprocess.CalledProcessError(1, command, stderr=error)
            (cwd / "pixi.lock").write_bytes(b"synthetic lock")
            return subprocess.CompletedProcess(command, 0, stderr="")

        monkeypatch.setattr(builder.subprocess, "run", run)
        monkeypatch.setattr(builder, "sleep", pauses.append)
        return calls, pauses

    return simulate


@pytest.mark.parametrize(
    ("trial", "errors", "expected_pauses"),
    [
        (False, (None,), []),
        (False, (MISSING_PIN, None), [5]),
        (True, (MISSING_PIN, None), [5]),
    ],
    ids=["immediate", "product-retry", "trial-retry"],
)
def test_product_lock_retries_missing_release(
    tmp_path, pixi_lock, capsys, trial, errors, expected_pauses
):
    calls, pauses = pixi_lock(*errors)
    versions = {"waterlagen": "2026.12.3", "wswo-lagen": "2026.12.3"}
    path = builder.build_product(
        "wswo", {"revision": "2026.12.3", "versions": versions}, tmp_path, trial=trial
    )

    assert pauses == expected_pauses
    assert len(calls) == len(errors)
    assert all(call == calls[0] for call in calls)
    command, manifest = calls[0]
    assert command[:2] == ["pixi", "lock"]
    assert "--check" not in command
    assert tomllib.loads(manifest)["pypi-dependencies"] == {
        name: f"=={version}" for name, version in versions.items()
    }
    with ZipFile(path) as archive:
        assert archive.read("pixi.lock") == b"synthetic lock"
    assert builder.archive_metadata(path)["versions"] == versions
    stderr = capsys.readouterr().err
    if expected_pauses:
        assert MISSING_PIN in stderr
        assert "attempt 2/4" in stderr
    else:
        assert stderr == ""


@pytest.mark.parametrize(
    ("check", "error", "expected_pauses"),
    [
        (False, MISSING_PIN, [5, 10, 20]),
        (True, MISSING_PIN, []),
        (False, "Error: invalid manifest", []),
        (False, MISSING_PIN.replace("2026.12.3", "2026.12.2"), []),
    ],
    ids=["exhausted", "check-only", "invalid-manifest", "different-pin"],
)
def test_product_lock_propagates_failure(
    tmp_path, pixi_lock, capsys, check, error, expected_pauses
):
    manifest = '[pypi-dependencies]\nwswo-lagen = "==2026.12.3"\n'
    (tmp_path / "pixi.toml").write_text(manifest, encoding="utf-8")
    calls, pauses = pixi_lock(*([error] * (len(expected_pauses) + 1)))

    with pytest.raises(subprocess.CalledProcessError) as failure:
        builder._lock(tmp_path, check=check)

    assert failure.value.stderr == error
    assert pauses == expected_pauses
    assert len(calls) == len(expected_pauses) + 1
    assert all(("--check" in command) == check for command, _ in calls)
    stderr = capsys.readouterr().err
    assert stderr.count(error) == len(calls)
    for attempt, delay in enumerate(expected_pauses, start=2):
        assert f"in {delay}s (attempt {attempt}/4)" in stderr


def test_product_lock_retries_bypass_cached_missing_release(tmp_path, monkeypatch):
    cache_variable = "PIXI_CACHE_PYPI_WHEELS_DIR"
    shared_cache = tmp_path / "shared-cache"
    shared_cache.mkdir()
    cached_index = shared_cache / "simple-index"
    cached_index.write_text("missing release", encoding="utf-8")
    monkeypatch.setenv(cache_variable, str(shared_cache))
    monkeypatch.setenv("PIXI_CACHE_DIR", str(tmp_path / "other-caches"))
    caches = []
    pauses = []

    def run(command, *, cwd, env=None, **kwargs):
        effective_env = os.environ if env is None else env
        if not caches:
            assert env is None
        assert effective_env["PIXI_CACHE_DIR"] == os.environ["PIXI_CACHE_DIR"]
        cache = Path(effective_env[cache_variable])
        caches.append(cache)
        index = cache / "simple-index"
        if index.exists() or len(caches) < 4:
            index.write_text("missing release", encoding="utf-8")
            raise subprocess.CalledProcessError(1, command, stderr=MISSING_PIN)
        (cwd / "pixi.lock").write_bytes(b"synthetic lock")
        return subprocess.CompletedProcess(command, 0, stderr="")

    monkeypatch.setattr(builder.subprocess, "run", run)
    monkeypatch.setattr(builder, "sleep", pauses.append)
    versions = {"waterlagen": "2026.12.3", "wswo-lagen": "2026.12.3"}
    path = builder.build_product(
        "wswo", {"revision": "2026.12.3", "versions": versions}, tmp_path, trial=True
    )

    assert pauses == [5, 10, 20]
    assert caches[0] == shared_cache
    assert len(set(caches)) == 4
    project = caches[1].parent
    assert project.parent == tmp_path.resolve()
    assert all(cache.parent == project and not cache.exists() for cache in caches[1:])
    assert cached_index.read_text(encoding="utf-8") == "missing release"
    assert os.environ[cache_variable] == str(shared_cache)
    with ZipFile(path) as archive:
        assert archive.read("pixi.lock") == b"synthetic lock"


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
        assert {
            "tools/runscript_maken/drainage_basis_stop.py",
            "tools/runscript_maken/drainage_model_identity.py",
            "tools/runscript_maken/drainage_project.py",
            "tools/runscript_maken/drainage_remove_run.py",
            "tools/runscript_maken/drainage_restart.py",
            "tools/runscript_maken/drainage_result_stamp.py",
            "tools/runscript_maken/drainage_results.py",
        } <= common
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


def test_offline_wswo_manifest_includes_template_and_html_dependencies():
    root = Path(__file__).resolve().parents[1]
    declared = tomllib.loads((root / "pixi.toml").read_text(encoding="utf-8"))
    versions = {"waterlagen": "2026.12.3", "wswo-lagen": "2026.12.3"}
    manifest = tomllib.loads(
        builder.render_manifest(root, "wswo", versions, {}, "2026.12.3")
    )
    for name in ("jinja2", "markdown-it-py"):
        assert (
            manifest["dependencies"][name]
            == declared["feature"]["wswo-wheel"]["dependencies"][name]
        )
    assert "pip" not in manifest["dependencies"]
