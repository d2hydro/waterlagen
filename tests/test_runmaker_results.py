"""Toets eigendom, selectief hergebruik en herstel van Runmaker-resultaten."""

import hashlib
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import geopandas as gpd
import pytest
from pyproj import Transformer
from shapely.geometry import Point
from test_afwateringseenheden_watersysteem import standalone_model as standalone_model
from tools.runscript_maken import drainage_design, drainage_results, run_execution
from tools.runscript_maken.browser_app import RunApplication
from tools.runscript_maken.drainage_runfile import read_form


@pytest.fixture
def analysis_run(tmp_path, request, monkeypatch):
    model = request.getfixturevalue("standalone_model")
    results = tmp_path / "uitvoer"
    goal_file = tmp_path / "doelen.gpkg"
    gpd.GeoDataFrame(geometry=[Point(2, 0)], crs=28992).to_file(
        goal_file, layer="doelen"
    )
    xy = Transformer.from_crs(28992, 4326, always_xy=True).transform(0, 0)
    state = {
        "name": "proef",
        "basis": str(model),
        "wvSaved": False,
        "points": [
            {
                "code": "S1",
                "klass": "doorlaat",
                "functie": "verdelen",
                "eenheid": "%",
                "xy": list(xy),
                "van": "a",
                "naar": "c",
                "aansl": "passage",
                "vals": {"winter": {"v": 50.0}},
            }
        ],
        "groups": [],
        "scenarios": [
            {"code": "winter", "calc": True, "load": {"type": "vast", "mmd": 2}},
            {"code": "zomer", "calc": True, "load": {"type": "vast", "mmd": 1}},
        ],
        "analyses": {
            "sets": [
                {
                    "id": "set-winter",
                    "name": "eigen",
                    "scenario": "winter",
                    "source": "puntenbestand",
                    "path": str(goal_file),
                    "layer": "doelen",
                }
            ]
        },
        "discharge": {"accept": True},
    }
    form = {
        "run": state,
        "production": {"output_root": str(results)},
        "when": "analyse",
    }
    app = RunApplication(Path.cwd(), Mock())
    launcher = Mock()
    monkeypatch.setattr(run_execution, "start_run", launcher)
    folder = results / "afwateringseenheden/testgebied/proef"
    return app, form, launcher, folder


def _prepare(app, form, launcher):
    response = drainage_design.dispatch(app, "start-run", form)
    form["run"].update(
        {
            key: response[key]
            for key in (
                "run_file",
                "basis_sha256",
                "basis_scope",
                "saved_at",
            )
        }
    )
    content = launcher.call_args.args[1]
    return content, hashlib.sha256(content).hexdigest(), None, Path.cwd()


def _files(folder):
    return tuple(
        folder / name
        for name in (
            "afwateringsgebieden/eigen.gpkg",
            "stationaire_afvoer/winter.gpkg",
            "stationaire_afvoer/zomer.gpkg",
        )
    )


def _versions(paths):
    return [(path.stat().st_mtime_ns, path.read_bytes()) for path in paths]


def test_gestarte_analyse_weigert_inmiddels_gewijzigde_waterverdeling(
    analysis_run, tmp_path
):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    paths = _files(folder)
    previous = _versions(paths)
    queued = _prepare(app, form, launcher)

    changed = tmp_path / "gewijzigde_waterverdeling.gpkg"
    form["run"]["points"][0]["vals"]["winter"]["v"] = 60.0
    drainage_design._write_distribution(changed, form["run"])
    changed.replace(folder / "waterverdeling.gpkg")

    try:
        run_execution.execute(*queued)
    except ValueError as error:
        assert "gewijzigd" in str(error) or "wijkt af" in str(error)
    else:
        assert _versions(paths) == previous, (
            "De gestarte analyse verving een resultaat met gewijzigde waterverdeling. "
            f"De kaartselectie meldt '{drainage_results.read_selection(folder)['status']}'."
        )
        pytest.fail(
            "De gestarte analyse heeft de gewijzigde waterverdeling geaccepteerd."
        )
    assert _versions(paths) == previous


def test_gewijzigde_opslag_toont_eerder_resultaat_als_gewijzigd(analysis_run):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    initial = _versions(_files(folder))
    calculated = drainage_results.read_selection(folder)
    assert calculated["status"] == "voltooid"

    form["run"]["scenarios"][1]["load"]["mmd"] = 3
    saved = drainage_design.dispatch(app, "save-run", form)
    reopened = drainage_design.dispatch(app, "open-run", {"path": saved["run_file"]})

    assert reopened["run"]["scenarios"][1]["load"]["mmd"] == 3
    assert saved["config_sha256"] != calculated["revisie"]
    assert _versions(_files(folder)) == initial
    assert reopened["analysis_progress"]["status"] == "gewijzigd"


def test_alleen_gewijzigde_doelen_belasting_en_doorgangen(analysis_run):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    paths = _files(folder)
    first = _versions(paths)
    area = gpd.read_file(paths[0], layer="afvoergebied").geometry.area.sum()
    run_execution.execute(*_prepare(app, form, launcher))
    assert _versions(paths) == first

    form["run"]["scenarios"][1]["load"]["mmd"] = 3
    run_execution.execute(*_prepare(app, form, launcher))
    summer = _versions(paths)
    assert summer[:2] == first[:2] and summer[2] != first[2]

    form["run"]["points"][0]["vals"]["winter"]["v"] = 60.0
    run_execution.execute(*_prepare(app, form, launcher))
    positive = _versions(paths)
    assert (
        positive[0] == summer[0]
        and positive[1] != summer[1]
        and positive[2] == summer[2]
    )

    form["run"]["points"][0]["vals"]["winter"]["v"] = 0.0
    run_execution.execute(*_prepare(app, form, launcher))
    closed = _versions(paths)
    assert (
        closed[0] != positive[0]
        and closed[1] != positive[1]
        and closed[2] == positive[2]
    )
    assert gpd.read_file(paths[0], layer="afvoergebied").geometry.area.sum() < area

    goal_path = Path(form["run"]["analyses"]["sets"][0]["path"])
    gpd.GeoDataFrame(geometry=[Point(2.1, 0)], crs=28992).to_file(
        goal_path, layer="doelen"
    )
    run_execution.execute(*_prepare(app, form, launcher))
    edited = _versions(paths)
    assert edited[0] != closed[0] and edited[1:] == closed[1:]
    assert {path.name for path in paths[0].parent.iterdir()} == {"eigen.gpkg"}
    assert not (folder / "controle.gpkg").exists()


def test_uitvinken_en_opnieuw_selecteren_met_dezelfde_bestanden(analysis_run):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    paths = _files(folder)
    initial = _versions(paths)
    assert drainage_results.read_selection(folder)["resultaten"] == [
        path.relative_to(folder).as_posix() for path in paths
    ]
    for scenario in form["run"]["scenarios"]:
        scenario["available"] = False
    run_execution.execute(*_prepare(app, form, launcher))
    assert drainage_results.read_selection(folder)["resultaten"] == []
    assert _versions(paths) == initial

    form["run"]["scenarios"][0]["available"] = True
    run_execution.execute(*_prepare(app, form, launcher))
    assert drainage_results.read_selection(folder)["resultaten"] == [
        path.relative_to(folder).as_posix() for path in paths[:2]
    ]
    assert _versions(paths) == initial

    form["run"]["analyses"]["sets"][0]["id"] = "andere-set"
    with pytest.raises(ValueError, match="ander resultaat"):
        run_execution.execute(*_prepare(app, form, launcher))
    assert _versions(paths) == initial


def test_model_opnieuw_aanwijzen_en_zelfstandige_kopie(analysis_run, tmp_path):
    app, form, launcher, folder = analysis_run
    original_model = Path(form["run"]["basis"])
    run_execution.execute(*_prepare(app, form, launcher))
    initial = _versions(_files(folder))
    moved = tmp_path / "Model verplaatst.gpkg"
    original_model.rename(moved)
    reopened = drainage_design.dispatch(
        app, "open-run", {"path": str(folder / "run.toml")}
    )
    assert reopened["run"]["basis_sha256"] == form["run"]["basis_sha256"]
    assert "ontbreekt" in reopened["run"]["basisError"]
    assert reopened["run"]["analyses"]["sets"][0]["id"] == "set-winter"

    form["run"]["basis"] = str(moved)
    run_execution.execute(*_prepare(app, form, launcher))
    assert _versions(_files(folder)) == initial
    assert read_form(folder / "run.toml")["run"]["basis"] == str(moved)
    saved = drainage_design.dispatch(
        app,
        "save-run",
        form | {"save_as": True, "run": form["run"] | {"name": "kopie"}},
    )
    config = Path(saved["run_file"])
    assert config.parent != folder
    assert (config.parent / "waterverdeling.gpkg").is_file()
    assert not (config.parent / moved.name).exists()
    assert not (config.parent / "stationaire_afvoer").exists()
    with moved.open("ab") as stream:
        stream.write(b"andere inhoud")
    with pytest.raises(ValueError, match="inhoud.*gewijzigd"):
        _prepare(app, form, launcher)
    assert _versions(_files(folder)) == initial


def test_fout_bij_vervanging_en_gelijktijdige_schrijver(analysis_run, monkeypatch):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    paths = _files(folder)
    initial = _versions(paths)
    form["run"]["scenarios"][0]["load"]["mmd"] = 4
    args = _prepare(app, form, launcher)
    with monkeypatch.context() as patch:
        replace = Path.replace

        def block(path, target):
            if target == paths[1]:
                raise PermissionError("GeoPackage staat open")
            return replace(path, target)

        patch.setattr(Path, "replace", block)
        with pytest.raises(PermissionError, match="staat open"):
            run_execution.execute(*args)
    assert _versions(paths) == initial
    progress = drainage_results.read_selection(folder)
    assert progress["status"] == "mislukt"
    assert progress["resultaten"] == ["afwateringsgebieden/eigen.gpkg"]
    assert "staat open" in (folder / progress["log"]).read_text(encoding="utf-8")

    if sys.platform == "win32":
        with (
            paths[1].open("rb"),
            pytest.raises(PermissionError, match="Sluit het GeoPackage"),
        ):
            run_execution.execute(*args)
        assert _versions(paths) == initial

    with monkeypatch.context() as patch:

        def interrupt(step, log):
            staged = Path(step[step.index("--uitvoer") + 1])
            staged.write_bytes(b"onvolledig resultaat")
            raise KeyboardInterrupt

        patch.setattr(drainage_results, "_run_step", interrupt)
        with pytest.raises(KeyboardInterrupt):
            run_execution.execute(*args)
        assert _versions(paths) == initial
        assert "onderbroken" in drainage_results.read_selection(folder)["fout"]

    locking_code = (
        "from pathlib import Path; import sys\n"
        "from waterlagen._run_lock import production_lock\n"
        "with production_lock(Path(sys.argv[1])):\n"
        " print('gereed', flush=True); sys.stdin.readline()\n"
    )
    with subprocess.Popen(
        [sys.executable, "-c", locking_code, str(folder)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        assert process.stdout.readline().strip() == "gereed"
        try:
            with pytest.raises(ValueError, match="vergrendeld"):
                run_execution.execute(*args)
            with pytest.raises(ValueError, match="vergrendeld"):
                drainage_design.dispatch(app, "save-run", form)
            assert _versions(paths) == initial
        finally:
            process.kill()
            process.wait(timeout=10)
    run_execution.execute(*args)
    restored = _versions(paths)
    assert (
        restored[0] == initial[0]
        and restored[1] != initial[1]
        and restored[2] == initial[2]
    )
    assert drainage_results.read_selection(folder)["status"] == "voltooid"


def test_vreemde_map_pad_en_junction_worden_geweigerd(analysis_run, tmp_path):
    app, form, launcher, folder = analysis_run
    foreign = folder.with_name("vreemd")
    foreign.mkdir(parents=True)
    original = {"run": form["run"] | {"name": foreign.name}}
    with pytest.raises(ValueError, match="runnaam bestaat al"):
        drainage_design.dispatch(app, "save-run", form | original)
    assert not list(foreign.iterdir())
    settings = form["run"]["analyses"]["sets"][0]
    settings["name"] = "../eigen"
    with pytest.raises(ValueError, match="geen pad"):
        _prepare(app, form, launcher)
    settings["name"] = "eigen"
    args = _prepare(app, form, launcher)

    unrelated = tmp_path / "onafhankelijke-resultaten"
    unrelated.mkdir()
    protected = unrelated / "eigen.gpkg"
    protected.write_bytes(b"van een andere productie")
    link = folder / "afwateringsgebieden"
    if sys.platform == "win32":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(unrelated)], check=True
        )
    else:
        link.symlink_to(unrelated, target_is_directory=True)
    try:
        with pytest.raises(ValueError, match="andere locatie"):
            run_execution.execute(*args)
        assert protected.read_bytes() == b"van een andere productie"
    finally:
        if sys.platform == "win32":
            link.rmdir()
        else:
            link.unlink()


def test_browserexport_materieert_eigen_run_bij_uitvoering(analysis_run, tmp_path):
    app, form, _, folder = analysis_run
    model = Path(form["run"]["basis"])
    model_before = model.read_bytes()
    app.dialogs.save.return_value = tmp_path / "Analyse buiten Runmaker.ps1"
    exported = drainage_design.dispatch(app, "export-run", form)
    assert not folder.exists()
    snapshot = Path(exported["snapshot"])
    content = snapshot.read_bytes()
    values = read_form(snapshot)
    assert values["metadata"]["run_directory"] == str(folder)

    run_execution.execute(
        content,
        hashlib.sha256(content).hexdigest(),
        run_execution._input_digest(values),
        Path.cwd(),
        snapshot_directory=tmp_path,
    )
    saved = read_form(folder / "run.toml")
    assert saved["run"]["basis"] == str(model)
    assert saved["run"]["basis_sha256"] == hashlib.sha256(model_before).hexdigest()
    assert saved["run"]["source"] == "waterverdeling.gpkg"
    assert (folder / "waterverdeling.gpkg").is_file()
    assert all(path.is_file() for path in _files(folder))
    assert list(model.parent.iterdir()) == [model]
    assert model.read_bytes() == model_before
