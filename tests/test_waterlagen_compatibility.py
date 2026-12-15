import importlib
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import release_product_probe

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

compatibility = importlib.import_module("tools.check_waterlagen_compatibility")


def test_probe_manifest_uses_local_wheels_and_only_requested_product(tmp_path):
    manifest = compatibility._probe_manifest(
        "afwateringseenheden",
        tmp_path / "afwateringseenheden-2026.12.3-py3-none-any.whl",
        tmp_path / "waterlagen-2026.12.2-py3-none-any.whl",
    )
    assert (
        'afwateringseenheden = { path = "afwateringseenheden-2026.12.3-py3-none-any.whl" }'
        in manifest
    )
    assert 'waterlagen = { path = "waterlagen-2026.12.2-py3-none-any.whl" }' in manifest
    assert 'pcraster = "*"' in manifest
    assert "wswo-lagen" not in manifest
    assert "dependency-overrides" not in manifest


def test_wswo_probe_does_not_pin_dev_pyyaml(tmp_path):
    manifest = compatibility._probe_manifest(
        "wswo-lagen",
        tmp_path / "wswo_lagen-2026.12.3-py3-none-any.whl",
        tmp_path / "waterlagen-2026.12.2-py3-none-any.whl",
    )
    assert "pyyaml" not in manifest


def test_release_probe_uses_system_temp_in_a_shallow_project(tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    project = scratch / "release-probe"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    temporary_directory = tempfile.TemporaryDirectory

    @contextmanager
    def aliased_temporary_directory(*, prefix):
        assert prefix == "p-"
        with temporary_directory(prefix=prefix) as temporary:
            yield str(project / ".." / Path(temporary).name)

    monkeypatch.setattr(tempfile, "TemporaryDirectory", aliased_temporary_directory)
    monkeypatch.setattr(sys, "argv", ["release_product_probe.py", "wswo"])
    monkeypatch.setattr(
        release_product_probe.importlib,
        "import_module",
        lambda name: SimpleNamespace(__file__=str(Path(sys.prefix) / f"{name}.py")),
    )
    workdirs = []

    def check_production(work):
        assert Path.cwd() == work
        assert work.parent == scratch.resolve()
        workdirs.append(work)

    monkeypatch.setattr(
        release_product_probe.runpy,
        "run_path",
        lambda script: {"check_production": check_production},
    )

    release_product_probe.main()

    assert len(workdirs) == 1
    assert not workdirs[0].exists()
