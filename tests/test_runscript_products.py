"""Test Runmaker with each independently installed product."""

import os
import subprocess
import sys

import pytest

from test_runscript_maken import REPOSITORY


@pytest.mark.parametrize(
    ("environment", "product", "missing", "layers"),
    [
        (
            "wswo-wheel",
            "wswo_lagen",
            "afwateringseenheden",
            ["functioneel_landgebruik", "dem", "inwoners", "autos"],
        ),
        (
            "afwateringseenheden-wheel",
            "afwateringseenheden",
            "wswo_lagen",
            ["afwateringseenheden"],
        ),
    ],
)
def test_runmaker_in_product_only_environment(
    tmp_path, environment, product, missing, layers
):
    python = (
        REPOSITORY
        / ".pixi/envs"
        / environment
        / ("python.exe" if sys.platform == "win32" else "bin/python")
    )
    if not python.is_file():
        pytest.skip(f"Wheelomgeving {environment} is nog niet ingericht")
    profile = tmp_path / "profiel.datastore"
    profile.write_text(f"DATA_DIR={tmp_path.as_posix()}/data\n", encoding="utf-8")
    project = tmp_path / "productie"
    project.mkdir()
    (project / "pixi.toml").write_text(
        "[environments]\nwswo = []\nafwateringseenheden = []\n"
    )
    code = r"""import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
assert importlib.util.find_spec(sys.argv[2]) is not None
assert importlib.util.find_spec(sys.argv[3]) is None
from tools.runscript_maken import browser_app, waterlagen
from tools.runscript_maken.script import build_batch_script, read_batch_commands
from tools.runscript_maken.waterlagen_runfile import read_runfile
project = Path(sys.argv[4])
expected = sys.argv[5:]
assert list(waterlagen.available_layers()) == expected
application = browser_app.RunApplication(project, None)
application.boundaries = {}
assert [key for key, label in application.bootstrap()["layers"]] == expected
for layer in expected:
    options = waterlagen.RunSettings((layer,), ("--bounds", "1.0", "2.0", "3.0", "4.0"), "proef", workers=8, datastore_file=Path(__import__("os").environ["WATERLAGEN_DATASTORE"]), output_root=project / "resultaten", offline=True)
    commands = waterlagen._commands(options, project)
    batch = build_batch_script(commands, project)
    path = project / "run.bat"
    path.write_text(batch, encoding="utf-8")
    assert read_runfile(path, project) == options
    expected_command = read_batch_commands(batch)[0]
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0)
    waterlagen.subprocess.run = run
    assert waterlagen._start(options, project) == 0
    assert calls == [expected_command]
assert sys.argv[3] not in sys.modules
"""
    clean_env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("CONDA_", "PIXI_"))
        and key
        not in {
            "GDAL_DATA",
            "GDAL_DRIVER_PATH",
            "PROJ_DATA",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
        }
    }
    clean_env["PATH"] = os.pathsep.join(
        part
        for part in clean_env["PATH"].split(os.pathsep)
        if ".pixi" not in part.lower()
    )
    result = subprocess.run(
        [
            "pixi",
            "run",
            "--manifest-path",
            str(REPOSITORY / "pixi.toml"),
            "--environment",
            environment,
            "python",
            "-c",
            code,
            str(REPOSITORY),
            product,
            missing,
            str(project),
            *layers,
        ],
        cwd=tmp_path,
        env={**clean_env, "WATERLAGEN_DATASTORE": str(profile)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
