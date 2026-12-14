"""Controleer hergebruik van basisruns en afzonderlijke afvoerkaarten."""

import importlib
import json
from pathlib import Path
from shutil import copy2
from types import SimpleNamespace

import pytest

pytest.importorskip("afwateringseenheden")
from afwateringseenheden.distribution_archive import (
    basis_manifest,
    checksum,
    manifest_hash,
)
from afwateringseenheden.management_input import managed_input
from test_runscript_maken import generator

reuse = importlib.import_module(f"{generator.__package__}.drainage_reuse")
drainage_input = importlib.import_module(f"{generator.__package__}.drainage_input")
drainage_design = importlib.import_module(f"{generator.__package__}.drainage_design")
read_commands = importlib.import_module(f"{generator.__package__}.script").read_commands


@pytest.fixture
def basis(tmp_path):
    basis = tmp_path / "basis"
    tiles = basis / "berekening" / "tegels"
    tiles.mkdir(parents=True)
    for path in (
        basis / "watersysteem.gpkg",
        basis / "afwateringseenheden.gpkg",
        tiles / "tiles.gpkg",
    ):
        path.touch()
    (basis / "run.json").write_text(
        json.dumps(
            {
                "dataset": "afwateringseenheden",
                "status": "complete",
                "scope": "waterschap_38",
                "run_id": "basis",
                "created": "2026-01-01",
            }
        )
    )
    return basis


def test_stap_een_vergelijking_en_voltooide_basis(basis):
    previous = {
        "mode": "authorities",
        "authorities": ["38", "27"],
        "layers": ["afwateringseenheden"],
        "run_id": "basis",
        "workers": 4,
        "bounds": [0, 0, 1, 1],
    }
    renamed = previous | {
        "run_id": "andere-naam",
        "workers": "4",
        "authorities": ["27", "38"],
        "bounds": [1, 1, 2, 2],
        "run_mode": "new",
    }
    assert reuse.same_basis_settings(renamed, previous)
    assert not reuse.same_basis_settings(renamed | {"authorities": ["38"]}, previous)
    assert not reuse.same_basis_settings(renamed | {"refresh_sources": True}, previous)
    assert reuse.is_completed_basis(basis)
    (basis / "afwateringseenheden.gpkg").unlink()
    assert not reuse.is_completed_basis(basis)


def _saved_scenario(basis: Path, source: Path) -> Path:
    folder = basis / "afvoerkaart" / "winter-2"
    folder.mkdir(parents=True)
    for name in ("afvoerkaart.gpkg", "controle.gpkg", "run.bat", "analyse.log"):
        (folder / name).touch()
    archived = folder / "waterverdeling.gpkg"
    copy2(source, archived)
    scenario = managed_input(source).select("winter", source, constant=2)
    manifest = basis_manifest(basis)
    (folder / "scenario.json").write_text(
        json.dumps(
            {
                "status": "compleet",
                "scenario": "winter-2",
                "basisrun": str(basis),
                "bronrun": "waterschap_38|basis|2026-01-01",
                "mm_per_dag": 2.0,
                "seizoen": None,
                "qgis_project": False,
                "omwegen": False,
                "doorgaande_lusroute": True,
                "kortste_lusroute": True,
                "beheerscenario": scenario.metadata(),
                "waterverdeling_bron": str(source),
                "rekenversie_waterverdeling": 1,
                "basismanifest": manifest,
                "basismanifest_sha256": manifest_hash(manifest),
                "bestanden": {
                    "waterverdeling": {
                        "naam": archived.name,
                        "sha256": checksum(archived),
                    }
                },
            }
        )
    )
    return folder / "afvoerkaart.gpkg"


def test_toegevoegd_scenario_behoudt_ongewijzigde_kaart(basis, tmp_path):
    source = tmp_path / "waterverdeling.gpkg"
    drainage_input.save_input(
        source,
        {
            "scenarios": [{"code": "winter", "factor": 100}],
            "groups": [],
            "points": [
                {
                    "code": "IN1",
                    "klass": "inlaat",
                    "functie": "inlaten",
                    "eenheid": "m3/s",
                    "xy": [5.5, 51.5],
                    "aansl": "passage",
                    "van": "",
                    "naar": "",
                    "vals": {"winter": {"v": 1.0}},
                }
            ],
        },
    )
    saved = _saved_scenario(basis, source)
    revised = drainage_input.read_input(source) | {"source": str(source)}
    revised["scenarios"].append({"code": "zomer", "factor": 25})
    revised["points"][0]["vals"]["zomer"] = {"v": 3.0}
    plus = tmp_path / "plus.gpkg"
    drainage_input.save_input(plus, revised)

    winter = {"code": "winter", "load": {"type": "vast", "mmd": 2}, "factor": 100}
    maps = reuse.ScenarioReuse(basis, saved.parent.parent, plus)
    assert maps.find(winter, {}) == saved
    assert maps.find(winter | {"code": "zomer"}, {}) is None
    assert maps.find(winter, {"shortestLoopRoute": False}) is None
    assert maps.find(winter | {"load": {"type": "vast", "mmd": 3}}, {}) is None

    values = {
        "run": {
            "basis": str(basis),
            "name": "extra-scenario",
            "source": str(plus),
            "points": [],
            "groups": [],
            "analyses": {"upstream": False},
            "discharge": {"root": "", "replay": []},
            "scenarios": [
                winter | {"calc": True},
                winter | {"calc": True, "code": "zomer", "factor": 25},
            ],
        },
        "production": {},
        "when": "analyse",
    }
    app = SimpleNamespace(project=tmp_path)
    outputs = drainage_design.AnalysisOutputs()
    commands = drainage_design._commands(app, values, outputs=outputs)
    assert len(commands) == 2
    assert "zomer" in read_commands(commands[0])[0]
    assert str(saved) in read_commands(commands[-1])[0]
    assert saved.parent not in outputs.guarded

    exported = drainage_design._commands(app, values, reuse_scenarios=False)
    assert len(exported) == 3
    assert str(saved) not in read_commands(exported[-1])[0]

    revised["points"][0]["vals"]["winter"]["v"] = 2.0
    changed = tmp_path / "changed.gpkg"
    drainage_input.save_input(changed, revised)
    assert (
        reuse.ScenarioReuse(basis, saved.parent.parent, changed).find(winter, {})
        is None
    )

    (basis / "watersysteem.gpkg").write_bytes(b"changed")
    assert (
        reuse.ScenarioReuse(basis, saved.parent.parent, plus).find(winter, {}) is None
    )
