"""Controleer de losse PowerShell-export en de uitvoering zonder kaartvenster."""

import hashlib
from pathlib import Path
from unittest.mock import Mock

import pytest

pytest.importorskip("afwateringseenheden")
from afwateringseenheden import analysis_plan

from tools.runscript_maken import run_execution
from tools.runscript_maken.drainage_runfile import encode_form, read_form
from tools.runscript_maken.waterlagen import _scope


def _basis(root):
    return {
        "run": {"name": "voorbeeld"},
        "production": {
            "mode": "authorities",
            "authorities": ["38"],
            "layers": ["afwateringseenheden"],
            "run_id": "voorbeeld",
            "output_root": str(root),
        },
        "when": "nieuw",
    }


def test_export_naast_script_met_eigen_configuratie(tmp_path):
    values = _basis(tmp_path)
    content = encode_form(values, snapshot=True)
    path = tmp_path / "Jan's zomer.ps1"
    run_execution.export_run(path, tmp_path, content)
    script = path.read_text(encoding="utf-8-sig")
    assert "$PSCommandPath" in script
    assert hashlib.sha256(content).hexdigest() in script
    assert "voorbeeld" not in script
    values["run"]["name"] = "gewijzigd"
    config = path.with_suffix(".toml")
    assert read_form(config)["run"]["name"] == "voorbeeld"
    path.unlink()
    with pytest.raises(ValueError, match="vrije naam"):
        run_execution.export_run(path, tmp_path, encode_form(values))
    assert config.read_bytes() == content
    with pytest.raises(ValueError, match="TOML is gewijzigd"):
        run_execution.execute(
            content + b" ", hashlib.sha256(content).hexdigest(), None, tmp_path
        )


def test_basis_herhalen_laat_oorspronkelijke_run_staan(tmp_path, monkeypatch):
    values = _basis(tmp_path)
    content = encode_form(values, snapshot=True)
    args = (
        content,
        hashlib.sha256(content).hexdigest(),
        run_execution._input_digest(values),
        tmp_path,
    )
    plan = Mock()
    monkeypatch.setattr(analysis_plan, "execute_plan", plan)
    run_execution.execute(*args)
    step = plan.call_args.args[0][0]
    assert step[0] == "afwateringseenheden"
    assert step[step.index("--run-id") + 1] == "voorbeeld"
    basis = (
        tmp_path
        / "afwateringseenheden"
        / _scope(("--waterbeheercode", "38"))
        / "voorbeeld"
    )
    basis.mkdir(parents=True)
    run_execution.execute(*args)
    step = plan.call_args.args[0][0]
    assert step[step.index("--run-id") + 1] != "voorbeeld"
    assert "--overwrite" not in step


def test_export_herplant_scenario_en_weigert_gewijzigde_invoer(tmp_path, monkeypatch):
    basis = tmp_path / "basis"
    basis.mkdir()
    (basis / "run.json").write_text(
        '{"dataset":"afwateringseenheden","status":"complete"}'
    )
    run = {
        "name": "analyse",
        "basis": str(basis),
        "points": [],
        "groups": [],
        "analyses": {"upstream": False},
        "discharge": {"root": "", "replay": []},
        "scenarios": [
            {
                "code": "zomer",
                "calc": True,
                "factor": 50,
                "load": {"type": "vast", "mmd": 2},
            }
        ],
    }
    values = {"run": run, "when": "analyse", "production": {}}
    content = encode_form(values, snapshot=True)
    plan = Mock()
    monkeypatch.setattr(analysis_plan, "execute_plan", plan)
    args = (
        content,
        hashlib.sha256(content).hexdigest(),
        run_execution._input_digest(values),
        tmp_path,
    )
    run_execution.execute(*args)
    first = plan.call_args.args[2][0]
    first.mkdir(parents=True)
    run_execution.execute(*args)
    steps, _, outputs = plan.call_args.args
    assert first != outputs[0]
    assert steps[0][steps[0].index("--mm-per-dag") + 1] == "1.0"
    source = tmp_path / "waterverdeling.gpkg"
    source.write_bytes(b"origineel")
    run["source"] = str(source)
    digest = run_execution._input_digest(values)
    content = encode_form(values, snapshot=True)
    source.write_bytes(b"gewijzigd")
    with pytest.raises(ValueError, match="waterverdeling"):
        run_execution.execute(
            content, hashlib.sha256(content).hexdigest(), digest, tmp_path
        )


def test_start_gebruikt_eigen_kopie(tmp_path, monkeypatch):
    launcher = Mock()
    monkeypatch.setattr(run_execution, "start_commands", launcher)
    content = encode_form(_basis(tmp_path))
    assert run_execution.start_run(tmp_path, content) is launcher.return_value
    command = launcher.call_args.args[0]
    path = Path(command.split("run_execution '")[1].split("'")[0])
    try:
        assert path.read_bytes() == content
        assert "finally" in command
    finally:
        path.unlink()
