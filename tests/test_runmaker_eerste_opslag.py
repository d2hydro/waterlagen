"""Toets herstel van de eerste opslag of uitvoering van een Runmaker-configuratie."""

from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import geopandas as gpd
import pytest
from afwateringseenheden import cli as drainage_cli
from shapely.geometry import Point
from test_run_execution import _basis
from test_runmaker_results import _files
from test_runmaker_results import analysis_run as analysis_run
from test_runmaker_results import standalone_model as standalone_model
from tools.runscript_maken import drainage_design as design
from tools.runscript_maken import drainage_runfile as runfile
from tools.runscript_maken import run_execution
from tools.runscript_maken.browser_app import RunApplication


def _snapshot_arguments(app, snapshot):
    content = snapshot.read_bytes()
    form = runfile.read_form(snapshot)
    return (
        content,
        sha256(content).hexdigest(),
        run_execution._input_digest(form),
        app.project,
    ), form


def _weiger_config(pad, content, *, overwrite):
    raise OSError("Schrijven van het concept tijdelijk mislukt")


def test_eerste_export_is_na_herstel_van_doelen_uitvoerbaar(request, tmp_path):
    app, form, _, folder = request.getfixturevalue("analysis_run")
    app.dialogs.save.return_value = tmp_path / "analyse.ps1"
    result = design.dispatch(app, "export-run", form)
    snapshot = Path(result["snapshot"])
    args, _ = _snapshot_arguments(app, snapshot)
    goals = Path(form["run"]["analyses"]["sets"][0]["path"])
    original = goals.read_bytes()
    assert not folder.exists()

    gpd.GeoDataFrame(geometry=[Point(2.1, 0)], crs=28992).to_file(goals, layer="doelen")
    try:
        with pytest.raises(ValueError, match="gekoppelde invoer wijkt af"):
            run_execution.execute(*args, snapshot_directory=snapshot.parent)
    finally:
        goals.write_bytes(original)

    run_execution.execute(*args, snapshot_directory=snapshot.parent)
    assert all(path.is_file() for path in _files(folder))


def test_eerste_basisexport_kan_na_herstel_van_extra_doelen_draaien(
    tmp_path, monkeypatch
):
    app = RunApplication(Path.cwd(), Mock())
    app.dialogs.save.return_value = tmp_path / "basis.ps1"
    goals = tmp_path / "extra-doelen.gpkg"
    frame = gpd.GeoDataFrame(geometry=[Point(10, 4)], crs=28992)
    frame.to_file(goals, layer="doelen")
    values = _basis(tmp_path / "uitvoer") | {"area_confirmed": True}
    values["run"]["network"] = {"extraGoals": {"path": str(goals), "layer": "doelen"}}
    values["production"]["extra_options"] = [
        {"layer": "afwateringseenheden", "flag": flag, "value": value}
        for flag, value in (
            ("extra-afwateringsdoelen", str(goals)),
            ("extra-afwateringsdoelen-laag", "doelen"),
        )
    ]
    result = design.dispatch(app, "export-run", values)
    snapshot = Path(result["snapshot"])
    args, form = _snapshot_arguments(app, snapshot)
    original = goals.read_bytes()
    cli = Mock()
    monkeypatch.setattr(drainage_cli, "cli", cli)
    assert not Path(form["metadata"]["run_directory"]).exists()

    frame.assign(geometry=[Point(11, 4)]).to_file(goals, layer="doelen")
    try:
        with pytest.raises(ValueError, match="gekoppelde invoer wijkt af"):
            run_execution.execute(*args, snapshot_directory=snapshot.parent)
    finally:
        goals.write_bytes(original)
    cli.assert_not_called()

    run_execution.execute(*args, snapshot_directory=snapshot.parent)
    cli.assert_called_once()


def test_eerste_opslag_kan_na_herstel_van_model(request):
    app, form, _, folder = request.getfixturevalue("analysis_run")
    model = Path(form["run"]["basis"])
    original = model.read_bytes()
    form["run"].update(
        basis_sha256=sha256(original).hexdigest(), basis_scope="testgebied"
    )
    model.write_bytes(original + b"gewijzigd")
    try:
        with pytest.raises(ValueError, match="inhoud.*gewijzigd"):
            design.dispatch(app, "save-run", form)
    finally:
        model.write_bytes(original)

    saved = design.dispatch(app, "save-run", form)
    assert Path(saved["run_file"]) == folder / "run.toml"


def test_eerste_browserstart_kan_na_herstelde_schrijffout(request, monkeypatch):
    app, form, launcher, folder = request.getfixturevalue("analysis_run")
    with monkeypatch.context() as patch:
        patch.setattr(
            design,
            "_write_distribution",
            Mock(side_effect=OSError("Onvoldoende schijfruimte.")),
        )
        with pytest.raises(OSError, match="Onvoldoende schijfruimte"):
            design.dispatch(app, "start-run", form)
    launcher.assert_not_called()

    design.dispatch(app, "start-run", form)
    assert (folder / "run.toml").is_file()
    launcher.assert_called_once()


def test_schrijffout_na_kopieren_eigen_waterverdeling(request, tmp_path, monkeypatch):
    app, form, _, folder = request.getfixturevalue("analysis_run")
    app.dialogs.save.return_value = tmp_path / "uitvoer.ps1"
    snapshot = Path(design.dispatch(app, "export-run", form)["snapshot"])
    args, _ = _snapshot_arguments(app, snapshot)
    with monkeypatch.context() as patch:
        patch.setattr(runfile, "write_form", _weiger_config)
        with pytest.raises(OSError, match="tijdelijk mislukt"):
            run_execution.execute(*args, snapshot_directory=snapshot.parent)
    run_execution.execute(*args, snapshot_directory=snapshot.parent)
    assert (folder / "stationaire_afvoer/winter.gpkg").is_file()


def test_eerste_basisexport_na_schrijffout(tmp_path, monkeypatch):
    app = RunApplication(Path.cwd(), Mock())
    form = _basis(tmp_path) | {"area_confirmed": True}
    app.dialogs.save.return_value = tmp_path / "basis.ps1"
    snapshot = Path(design.dispatch(app, "export-run", form)["snapshot"])
    args, _ = _snapshot_arguments(app, snapshot)
    with monkeypatch.context() as patch:
        patch.setattr(runfile, "write_form", _weiger_config)
        with pytest.raises(OSError, match="tijdelijk mislukt"):
            run_execution.execute(*args, snapshot_directory=snapshot.parent)
    productie = Mock()
    monkeypatch.setattr(drainage_cli, "cli", productie)
    run_execution.execute(*args, snapshot_directory=snapshot.parent)
    productie.assert_called_once()


def test_eerste_basisconcept_opnieuw_opslaan_na_schrijffout(tmp_path, monkeypatch):
    app = RunApplication(Path.cwd(), Mock())
    form = _basis(tmp_path) | {"area_confirmed": True}
    with monkeypatch.context() as patch:
        patch.setattr(runfile, "write_form", _weiger_config)
        with pytest.raises(OSError, match="tijdelijk mislukt"):
            design.dispatch(app, "save-run", form)
    config = Path(design.dispatch(app, "save-run", form)["run_file"])
    assert runfile.read_form(config)["run"]["name"] == form["run"]["name"]
