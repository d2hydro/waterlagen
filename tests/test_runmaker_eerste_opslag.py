"""Toets herstel van de eerste opslag of uitvoering van een Runmaker-configuratie."""

import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import Mock
from uuid import uuid4

import geopandas as gpd
import pytest
from afwateringseenheden import cli as drainage_cli
from shapely.geometry import Point
from test_run_execution import _basis
from test_runmaker_results import _files
from test_runmaker_results import analysis_run as analysis_run
from test_runmaker_results import standalone_model as standalone_model
from tools.runscript_maken import drainage_design as design
from tools.runscript_maken import drainage_input
from tools.runscript_maken import drainage_runfile as runfile
from tools.runscript_maken import run_execution
from tools.runscript_maken.browser_app import RunApplication
from waterlagen._run_lock import production_lock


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


def test_vreemde_lege_map_blijft_bij_publicatie_intact(tmp_path, monkeypatch):
    app = RunApplication(Path.cwd(), Mock())
    form = _basis(tmp_path) | {"area_confirmed": True}
    folder = tmp_path / "afwateringseenheden/waterschap_38/voorbeeld"
    rename = runfile._rename_new_directory

    def create_foreign_directory(source, destination):
        assert destination == folder
        destination.mkdir()
        rename(source, destination)

    monkeypatch.setattr(runfile, "_rename_new_directory", create_foreign_directory)
    with pytest.raises(ValueError, match="runnaam bestaat al"):
        design.dispatch(app, "save-run", form)
    assert folder.is_dir()
    assert list(folder.iterdir()) == []
    assert list(folder.parent.iterdir()) == [folder]


def test_twee_eerste_schrijvers_publiceren_een_concept(tmp_path, monkeypatch):
    folder = tmp_path / "afwateringseenheden/waterschap_38/voorbeeld"
    rendezvous = Barrier(2)
    rename = runfile._rename_new_directory

    def wait_for_both_concepts(source, destination):
        assert (source / "run.toml").is_file()
        assert list(runfile.iter_runs(folder.parent.parent, "*/*/run.toml")) == []
        rendezvous.wait(timeout=15)
        rename(source, destination)

    def save():
        app = RunApplication(Path.cwd(), Mock())
        form = _basis(tmp_path) | {"area_confirmed": True}
        try:
            return design.dispatch(app, "save-run", form)
        except ValueError as error:
            assert "runnaam bestaat al" in str(error)
            return None

    monkeypatch.setattr(runfile, "_rename_new_directory", wait_for_both_concepts)
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: save(), range(2)))
    (saved,) = [item for item in results if item is not None]
    assert Path(saved["run_file"]) == folder / "run.toml"
    assert (
        runfile.read_form(folder / "run.toml")["metadata"]["run_owner"]
        == saved["run_owner"]
    )
    assert list(folder.parent.iterdir()) == [folder]


@pytest.mark.parametrize("after_publication", [False, True])
def test_eerste_export_herstelt_van_onderbreking(
    request, tmp_path, monkeypatch, after_publication
):
    app, form, _, folder = request.getfixturevalue("analysis_run")
    app.dialogs.save.return_value = tmp_path / "analyse.ps1"
    snapshot = Path(design.dispatch(app, "export-run", form)["snapshot"])
    args, snapshot_form = _snapshot_arguments(app, snapshot)
    rename = runfile._rename_new_directory

    def interrupt(source, destination):
        assert destination == folder
        assert (source / "run.toml").is_file()
        assert (source / "waterverdeling.gpkg").is_file()
        if after_publication:
            rename(source, destination)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(runfile, "_rename_new_directory", interrupt)
        with pytest.raises(KeyboardInterrupt):
            run_execution.execute(*args, snapshot_directory=snapshot.parent)
    assert folder.exists() == after_publication
    assert list(folder.parent.glob(f"{runfile._RUN_STAGING_PREFIX}*")) == []
    if after_publication:
        stored = runfile.read_form(folder / "run.toml")
        assert stored["metadata"]["run_owner"] == snapshot_form["metadata"]["run_owner"]
        assert (folder / "waterverdeling.gpkg").is_file()
    run_execution.execute(*args, snapshot_directory=snapshot.parent)
    assert all(path.is_file() for path in _files(folder))


def test_eerste_export_hercontroleert_de_gepubliceerde_revisie(tmp_path, monkeypatch):
    app = RunApplication(Path.cwd(), Mock())
    app.dialogs.save.return_value = tmp_path / "basis.ps1"
    form = _basis(tmp_path / "uitvoer") | {"area_confirmed": True}
    snapshot = Path(design.dispatch(app, "export-run", form)["snapshot"])
    args, snapshot_form = _snapshot_arguments(app, snapshot)
    folder = Path(snapshot_form["metadata"]["run_directory"])

    @contextmanager
    def edit_after_lock(path):
        assert path == folder
        with production_lock(path):
            with (path / "run.toml").open("a", encoding="utf-8") as file:
                file.write("\n# gewijzigd na publicatie\n")
            yield

    monkeypatch.setattr("waterlagen._run_lock.production_lock", edit_after_lock)
    production = Mock()
    monkeypatch.setattr(drainage_cli, "cli", production)
    with pytest.raises(ValueError, match="opgeslagen run is gewijzigd"):
        run_execution.execute(*args, snapshot_directory=snapshot.parent)
    assert (
        (folder / "run.toml")
        .read_text(encoding="utf-8")
        .endswith("\n# gewijzigd na publicatie\n")
    )
    production.assert_not_called()


def _drawn_basis(output):
    form = _basis(output) | {
        "area_confirmed": True,
        "drawing": [[5.0, 52.0], [5.1, 52.0], [5.1, 52.1]],
    }
    form["production"]["mode"] = "draw"
    return form


def test_getekende_basisexport_gebruikt_bij_herhaling_de_eigen_tekening(
    tmp_path, monkeypatch
):
    app = RunApplication(Path.cwd(), Mock())
    app.dialogs.save.return_value = tmp_path / "getekend.ps1"
    form = _drawn_basis(tmp_path / "uitvoer")
    snapshot = Path(design.dispatch(app, "export-run", form)["snapshot"])
    args, snapshot_form = _snapshot_arguments(app, snapshot)
    folder = Path(snapshot_form["metadata"]["run_directory"])
    expected = folder / Path(snapshot_form["production"]["area_file"]).name
    production = Mock()
    monkeypatch.setattr(drainage_cli, "cli", production)
    run_execution.execute(*args, snapshot_directory=snapshot.parent)

    config = folder / "run.toml"
    original = config.read_bytes()
    stored = runfile.read_form(config)
    assert expected.is_file()
    assert (
        stored["production"]["area_file"]
        == stored["run"]["area"]["file"]
        == str(expected)
    )
    assert stored["metadata"]["basis_production"]["area_file"] == str(expected)
    assert stored["metadata"]["basis_result"] == str(folder)

    (folder / "run.json").write_text("{}", encoding="utf-8")
    run_execution.execute(*args, snapshot_directory=snapshot.parent)
    assert config.read_bytes() == original
    assert production.call_count == 2
    for call in production.call_args_list:
        options = call.args[0]
        assert options[options.index("--area-file") + 1] == str(expected)
    assert "--resume" in production.call_args.args[0]


def test_eerste_browserstart_verwijst_naar_de_gepubliceerde_tekening(
    tmp_path, monkeypatch
):
    app = RunApplication(Path.cwd(), Mock())
    start = Mock()
    monkeypatch.setattr(run_execution, "start_run", start)
    saved = design.dispatch(app, "start-run", _drawn_basis(tmp_path))
    folder = Path(saved["run_directory"])
    drawing = Path(saved["area"]["file"])
    config = folder / "run.toml"
    stored = runfile.read_form(config)
    started = runfile.read_form_bytes(start.call_args.args[1])
    assert drawing.parent == folder and drawing.is_file()
    assert Path(saved["run_file"]) == config
    assert stored["metadata"]["basis_result"] == str(folder)
    assert stored["metadata"]["basis_production"]["area_file"] == str(drawing)
    assert started["metadata"]["run_directory"] == str(folder)
    assert (
        started["production"]["area_file"]
        == started["run"]["area"]["file"]
        == str(drawing)
    )


@pytest.fixture
def short_output_root():
    with TemporaryDirectory(prefix="rm-") as directory:
        yield Path(directory).resolve()


@pytest.mark.skipif(os.name != "nt", reason="Toetst de padlimiet van Windows.")
def test_eerste_opslag_met_eigen_waterverdeling_op_genest_pad(
    request: pytest.FixtureRequest, short_output_root: Path
) -> None:
    app, form, _, folder = request.getfixturevalue("analysis_run")
    relative_folder = folder.relative_to(form["production"]["output_root"])
    padding = 175 - len(str(short_output_root / relative_folder / "run.toml")) - 1
    assert padding > 0
    output_root = short_output_root / ("r" * padding)
    form["production"]["output_root"] = str(output_root)
    config = output_root / relative_folder / "run.toml"
    assert len(str(config)) == 175

    saved = design.dispatch(app, "save-run", form)

    assert Path(saved["run_file"]) == config
    distribution = config.with_name("waterverdeling.gpkg")
    assert Path(saved["waterverdeling"]) == distribution
    binding = runfile.read_form(config)["metadata"]["waterverdeling"]
    assert drainage_input.checksum(distribution) == binding["sha256"]


@pytest.mark.skipif(os.name != "nt", reason="Toetst de padlimiet van Windows.")
@pytest.mark.parametrize("length", [210, 225])
def test_tekening_op_lange_locatie(short_output_root, length):
    root = short_output_root
    app = RunApplication(Path.cwd(), Mock())
    form = _basis(root) | {
        "area_confirmed": True,
        "drawing": [[5.0, 52.0], [5.1, 52.0], [5.1, 52.1]],
    }
    form["production"]["mode"] = "draw"
    with design._stage_drawing(form) as staged:
        relative = design._run_path(staged).relative_to(root)
    padding = length - len(str(root / relative)) - 1
    assert padding > 8
    destination = root / (uuid4().hex[:8] + "r" * (padding - 8))
    form["production"]["output_root"] = str(destination)
    expected = destination / relative
    assert len(str(expected)) == length
    saved = design.dispatch(app, "save-run", form)
    assert Path(saved["run_file"]) == expected
    assert Path(saved["area"]["file"]).is_file()
