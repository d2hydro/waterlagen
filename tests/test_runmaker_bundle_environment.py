"""Keep the standalone Pixi CLI reachable through isolated product probes."""

import os
import shutil
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest

import check_runmaker_bundles as probe
from check_runmaker_bundles import _probe_environment


@pytest.mark.parametrize("standalone_directory", [".pixi/bin", "tools/pixi/bin"])
def test_clean_probe_keeps_pixi_for_nested_commands(
    tmp_path, monkeypatch, standalone_directory
):
    standalone = tmp_path / standalone_directory
    standalone.mkdir(parents=True)
    executable = standalone / ("pixi.exe" if sys.platform == "win32" else "pixi")
    executable.write_bytes(b"probe executable")
    executable.chmod(0o755)
    current = tmp_path / "checkout/.pixi/envs/default"
    other = tmp_path / "checkout/.pixi/envs/afwateringseenheden"
    conda = tmp_path / "conda/environment"
    safe = tmp_path / "system/bin"
    for directory in (current, other, conda, safe):
        directory.mkdir(parents=True)
    inherited = os.pathsep.join(
        map(
            str,
            (
                current,
                standalone,
                current / "Library/bin",
                other / "bin",
                conda / "bin",
                safe,
            ),
        )
    )
    monkeypatch.setenv("PATH", inherited)
    monkeypatch.setenv("CONDA_PREFIX", str(current))
    monkeypatch.setenv("CONDA_PREFIX_1", str(conda))
    monkeypatch.setenv("PIXI_PROJECT_ROOT", str(tmp_path / "checkout"))
    monkeypatch.setenv("PIXI_ENVIRONMENT_NAME", "default")
    monkeypatch.setenv("GDAL_DATA", str(current / "share/gdal"))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "checkout/src"))
    monkeypatch.setenv("PYTHONHOME", str(current))
    monkeypatch.setenv("PIXI_CACHE_DIR", str(tmp_path / "cache"))

    clean = _probe_environment(executable.resolve())

    assert clean["PATH"].split(os.pathsep) == [str(standalone), str(safe)]
    assert Path(shutil.which("pixi", path=clean["PATH"])) == executable
    assert clean["PYTHONNOUSERSITE"] == "1"
    assert clean["PIXI_CACHE_DIR"] == str(tmp_path / "cache")
    for variable in (
        "CONDA_PREFIX",
        "CONDA_PREFIX_1",
        "PIXI_PROJECT_ROOT",
        "PIXI_ENVIRONMENT_NAME",
        "GDAL_DATA",
        "PYTHONPATH",
        "PYTHONHOME",
    ):
        assert variable not in clean
    assert os.environ["PATH"] == inherited


def test_bundle_probe_uses_absolute_pixi_and_keeps_it_for_child_scripts(
    tmp_path, monkeypatch
):
    from tools import build_product_bundles as builder

    standalone = tmp_path / ".pixi/bin"
    standalone.mkdir(parents=True)
    executable = standalone / ("pixi.exe" if sys.platform == "win32" else "pixi")
    executable.write_bytes(b"probe executable")
    executable.chmod(0o755)
    inherited_environment = tmp_path / "checkout/.pixi/envs/default/bin"
    monkeypatch.setenv(
        "PATH", os.pathsep.join(map(str, (inherited_environment, standalone)))
    )
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    for package in ("waterlagen", "wswo_lagen", "afwateringseenheden"):
        (wheels / f"{package}-1.0-py3-none-any.whl").write_bytes(b"local wheel")
    archives = []
    for product in ("afwateringseenheden", "wswo"):
        archive = tmp_path / f"{product}-productie.zip"
        with ZipFile(archive, "w") as source:
            source.writestr("pixi.lock", b"shared lock")
            source.write(
                probe.REPOSITORY / "tools/runscript_maken.py",
                "tools/runscript_maken.py",
            )
        archives.append(archive)
    monkeypatch.setattr(builder, "build_bundles", lambda *args, **kwargs: archives)
    calls = []
    monkeypatch.setattr(
        probe.subprocess,
        "run",
        lambda command, **kwargs: calls.append((command, kwargs)),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "probe",
            "--wheel-dir",
            str(wheels),
            "--output-dir",
            str(tmp_path / "outside"),
        ],
    )

    probe.main()

    assert len(calls) == 4
    for index, (command, kwargs) in enumerate(calls):
        assert Path(command[0]) == executable.resolve()
        assert command[1] == ("install" if index % 2 == 0 else "run")
        assert "--skip-native" not in command
        assert kwargs["check"] is True
        clean_path = kwargs["env"]["PATH"]
        assert str(inherited_environment) not in clean_path.split(os.pathsep)
        assert Path(shutil.which("pixi", path=clean_path)) == executable
