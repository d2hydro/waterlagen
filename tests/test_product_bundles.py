"""Verify the shared bundle inputs and isolated product launchers."""

import importlib
from pathlib import Path
from zipfile import ZipFile

import pytest
import tomllib


@pytest.fixture
def builder(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    return importlib.import_module("tools.build_product_bundles")


def test_product_archives_share_runmaker_manifest_and_lock(
    tmp_path, monkeypatch, builder
):
    locks = []

    def lock(command, *, cwd, check):
        assert check
        locks.append(command)
        (cwd / "pixi.lock").write_bytes(b"shared production lock")

    monkeypatch.setattr(builder.subprocess, "run", lock)
    versions = builder.ProductVersions("2026.12.0", "0.1.0", "0.2.0")
    paths = builder.build_bundles(versions, tmp_path)
    assert [path.name for path in paths] == [
        "afwateringseenheden-productie.zip",
        "wswo-productie.zip",
    ]
    assert len(locks) == 1
    with ZipFile(paths[0]) as drainage, ZipFile(paths[1]) as wswo:
        assert drainage.read("pixi.lock") == wswo.read("pixi.lock")
        assert drainage.read("pixi.toml") == wswo.read("pixi.toml")
        for name in drainage.namelist():
            if name.startswith("tools/"):
                assert drainage.read(name) == wswo.read(name)
                assert drainage.read(name) == (builder.REPO_ROOT / name).read_bytes()
        for archive, product in ((drainage, "afwateringseenheden"), (wswo, "wswo")):
            launcher = archive.read("run-maken.bat").decode()
            assert f".pixi\\envs\\{product}" in launcher
            assert f"'install','--locked','--environment','{product}'" in launcher
            assert f"'run','--locked','--environment','{product}','python'" in launcher
            assert (
                f"--environment {product} run-maken"
                in archive.read("run-maken.sh").decode()
            )
            assert not any(
                name.startswith(("src/", "packages/", "scripts/", "dev-workdocs/"))
                for name in archive.namelist()
            )
        manifest = tomllib.loads(wswo.read("pixi.toml").decode())
        assert manifest["feature"]["wswo"]["pypi-dependencies"] == {
            "wswo-lagen": "==0.1.0"
        }
        assert manifest["feature"]["afwateringseenheden"]["pypi-dependencies"] == {
            "afwateringseenheden": "==0.2.0"
        }
        assert "pcraster" not in manifest["dependencies"]
        drainage_tasks = manifest["feature"]["afwateringseenheden"]["tasks"]
        assert {
            task: drainage_tasks[task]
            for task in (
                "afvoerkaart",
                "waterverdeling",
                "afvoeranalyses",
                "afvoerkaart-leveren",
                "import-wateraanvoersysteem",
            )
        } == {
            "afvoerkaart": "python -m afwateringseenheden.discharge_cli",
            "waterverdeling": "python -m afwateringseenheden.distribution_cli",
            "afvoeranalyses": "python -m afwateringseenheden.analysis_plan",
            "afvoerkaart-leveren": "python -m afwateringseenheden.discharge_delivery",
            "import-wateraanvoersysteem": "python -m afwateringseenheden.import_water_supply",
        }
        assert "tools/runscript_maken/discharge_workspace.py" in drainage.namelist()
        assert "tools/runscript_maken/web/discharge.js" in drainage.namelist()
        wswo_tasks = manifest["feature"]["wswo"]["tasks"]
        publication_tasks = {
            "maak-publicatie": "python -m wswo_lagen.publicatie_cli maak-publicatie",
            "verifieer-publicatie": "python -m wswo_lagen.publicatie_cli verifieer-publicatie",
        }
        assert set(wswo_tasks) == {
            "functioneel_landgebruik",
            "dem",
            "inwoners",
            "autos",
            *publication_tasks,
        }
        assert {
            task: wswo_tasks[task] for task in publication_tasks
        } == publication_tasks
        assert not set(publication_tasks).intersection(drainage_tasks)


def test_failed_lock_preserves_both_existing_archives(tmp_path, monkeypatch, builder):
    for product in ("wswo", "afwateringseenheden"):
        (tmp_path / f"{product}-productie.zip").write_bytes(product.encode())

    def fail(*args, **kwargs):
        raise OSError("lock failed")

    monkeypatch.setattr(builder.subprocess, "run", fail)
    with pytest.raises(OSError, match="lock failed"):
        builder.build_bundles(builder.ProductVersions("1", "2", "3"), tmp_path)
    for product in ("wswo", "afwateringseenheden"):
        assert (tmp_path / f"{product}-productie.zip").read_bytes() == product.encode()


def test_second_archive_failure_restores_the_first(tmp_path, monkeypatch, builder):
    def lock(command, *, cwd, check):
        (cwd / "pixi.lock").write_bytes(b"shared production lock")

    monkeypatch.setattr(builder.subprocess, "run", lock)
    for product in ("wswo", "afwateringseenheden"):
        (tmp_path / f"{product}-productie.zip").write_bytes(product.encode())
    original = Path.replace

    def replace(source, target):
        if target == tmp_path / "wswo-productie.zip":
            raise OSError("second archive failed")
        return original(source, target)

    monkeypatch.setattr(Path, "replace", replace)
    with pytest.raises(OSError, match="second archive failed"):
        builder.build_bundles(builder.ProductVersions("1", "2", "3"), tmp_path)
    for product in ("wswo", "afwateringseenheden"):
        assert (tmp_path / f"{product}-productie.zip").read_bytes() == product.encode()
