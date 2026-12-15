"""Toets welke gekoppelde invoer een Runmaker-stap gebruikt."""

from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from unittest.mock import Mock

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point, box
from test_runmaker_results import _files, _prepare
from test_runmaker_results import analysis_run as analysis_run
from test_runmaker_results import standalone_model as standalone_model
from tools.runscript_maken import drainage_design, drainage_results, run_execution
from tools.runscript_maken.drainage_runfile import read_form


def test_winterdebiet_blijft_gebonden_aan_getoetst_model(
    request, monkeypatch, tmp_path
):
    app, form, launcher, folder = request.getfixturevalue("analysis_run")
    run_execution.execute(*_prepare(app, form, launcher))
    winter = _files(folder)[1]
    expected = (gpd.read_file(winter, layer="debieten")["q_m3s"] * 2).tolist()
    previous = winter.read_bytes()
    form["run"]["scenarios"][0]["load"]["mmd"] = 4
    queued = _prepare(app, form, launcher)

    model = Path(form["run"]["basis"])
    original = model.read_bytes()
    changed = tmp_path / "gewijzigd-model.gpkg"
    copyfile(model, changed)
    units = gpd.read_file(changed, layer="afvoergebiedaanvoergebied")
    units.loc[units.segment_id == 1, "geometry"] = box(-3, -1, 0, 0)
    units.to_file(changed, layer="afvoergebiedaanvoergebied")
    temporary = changed.read_bytes()
    run_step = drainage_results._run_step

    def calculate(step, log):
        if step[0] != "afvoerkaart" or "winter" not in step:
            run_step(step, log)
            return
        try:
            model.write_bytes(temporary)
        except PermissionError:
            run_step(step, log)
            return
        try:
            run_step(step, log)
        finally:
            model.write_bytes(original)

    monkeypatch.setattr(drainage_results, "_run_step", calculate)
    try:
        run_execution.execute(*queued)
    except ValueError as error:
        assert "model" in str(error) and "gewijzigd" in str(error)
        assert model.read_bytes() == original
        assert winter.read_bytes() == previous
        return
    assert model.read_bytes() == original
    assert drainage_results.read_selection(folder)["status"] == "voltooid"
    actual = gpd.read_file(winter, layer="debieten")["q_m3s"].tolist()
    assert actual == expected


def _wissel_tijdens_stap(monkeypatch, taak, bron, alternatief):
    origineel = bron.read_bytes()
    reken = drainage_results._run_step

    def wissel(opdracht, log):
        if opdracht[0] != taak:
            return reken(opdracht, log)
        bron.write_bytes(alternatief.read_bytes())
        try:
            return reken(opdracht, log)
        finally:
            bron.write_bytes(origineel)

    monkeypatch.setattr(drainage_results, "_run_step", wissel)


def test_werkelijke_doelpositie(request, tmp_path, monkeypatch):
    app, form, launcher, folder = request.getfixturevalue("analysis_run")
    for scenario in form["run"]["scenarios"]:
        scenario["calc"] = False
    run_execution.execute(*_prepare(app, form, launcher))
    resultaat = _files(folder)[0]
    vorige = resultaat.read_bytes()
    selectie = form["run"]["analyses"]["sets"][0]
    selectie["withLines"] = True
    wachtrij = _prepare(app, form, launcher)
    alternatief = tmp_path / "alternatief.gpkg"
    gpd.GeoDataFrame(geometry=[Point(-3, 0)], crs=28992).to_file(
        alternatief, layer="doelen"
    )
    _wissel_tijdens_stap(
        monkeypatch, "bovenstrooms", Path(selectie["path"]), alternatief
    )
    try:
        run_execution.execute(*wachtrij)
    except ValueError as fout:
        assert "gewijzigd" in str(fout)
        assert resultaat.read_bytes() == vorige
        return
    assert gpd.read_file(resultaat, layer="doelen")["origineel_x"].tolist() == [2.0]


def test_werkelijke_rasterbelasting(request, tmp_path, monkeypatch):
    app, form, launcher, folder = request.getfixturevalue("analysis_run")
    bron = tmp_path / "belasting.tif"
    alternatief = tmp_path / "ander.tif"
    for pad, waarde in ((bron, 2), (alternatief, 7)):
        with rasterio.open(
            pad,
            "w",
            driver="GTiff",
            height=10,
            width=10,
            count=1,
            transform=from_origin(-5, 5, 1, 1),
            crs=28992,
            dtype="float32",
        ) as ds:
            ds.write(np.full((10, 10), waarde, dtype="float32"), 1)
    run = form["run"]
    run["analyses"]["sets"] = []
    run["scenarios"][0].update(load={"type": "kaart", "file": str(bron)}, factor=100)
    run["scenarios"][1]["calc"] = False
    run_execution.execute(*_prepare(app, form, launcher))
    resultaat = _files(folder)[1]
    vorige = resultaat.read_bytes()
    verwacht = gpd.read_file(resultaat, layer="debieten")["q_m3s"] / 2
    run["scenarios"][0]["factor"] = 50
    wachtrij = _prepare(app, form, launcher)
    _wissel_tijdens_stap(monkeypatch, "afvoerkaart", bron, alternatief)
    try:
        run_execution.execute(*wachtrij)
    except ValueError as fout:
        assert "gewijzigd" in str(fout)
        assert resultaat.read_bytes() == vorige
        return
    werkelijk = gpd.read_file(resultaat, layer="debieten")["q_m3s"]
    assert werkelijk.tolist() == pytest.approx(verwacht.tolist(), abs=1e-14)


def test_export_bindt_rasterzijbestand_en_bewaart_bronpaden(request, tmp_path):
    app, form, launcher, folder = request.getfixturevalue("analysis_run")
    raster = tmp_path / "belasting.tif"
    with rasterio.open(
        raster,
        "w",
        driver="GTiff",
        height=10,
        width=10,
        count=1,
        transform=from_origin(-5, 5, 1, 1),
        crs=28992,
        dtype="float32",
    ) as dataset:
        dataset.write(np.full((10, 10), 2, dtype="float32"), 1)
    sidecar = raster.with_suffix(".tif.aux.xml")
    sidecar.write_text("<PAMDataset/>", encoding="utf-8")
    run = form["run"]
    run["points"] = []
    run["scenarios"][0].update(load={"type": "kaart", "file": str(raster)}, factor=100)
    run["scenarios"][1]["calc"] = False
    run_execution.execute(*_prepare(app, form, launcher))

    areas, winter, _ = _files(folder)
    area_metadata = gpd.read_file(areas, layer="scenario")
    assert area_metadata["doelbron"].item() == run["analyses"]["sets"][0]["path"]
    winter_metadata = gpd.read_file(winter, layer="scenario")
    assert winter_metadata["basisrun"].item() == run["basis"]
    assert winter_metadata["afvoerraster"].item() == str(raster)
    log = (folder / drainage_results.ANALYSIS_LOG).read_text(encoding="utf-8")
    assert run["basis"] in log
    assert "waterlagen-analyse-" not in log

    app.dialogs.save.return_value = tmp_path / "raster.ps1"
    snapshot = Path(drainage_design.dispatch(app, "export-run", form)["snapshot"])
    inputs = run_execution._input_digest(read_form(snapshot))
    content = snapshot.read_bytes()
    before = [(path.stat().st_mtime_ns, path.read_bytes()) for path in (areas, winter)]
    sidecar.write_text("<PAMDataset></PAMDataset>", encoding="utf-8")
    with pytest.raises(ValueError, match="gekoppelde invoer wijkt af"):
        run_execution.execute(
            content,
            sha256(content).hexdigest(),
            inputs,
            app.project,
            snapshot_directory=snapshot.parent,
        )
    assert [
        (path.stat().st_mtime_ns, path.read_bytes()) for path in (areas, winter)
    ] == before
    run_execution.execute(
        content,
        sha256(content).hexdigest(),
        inputs.partition("-raster-")[0],
        app.project,
        snapshot_directory=snapshot.parent,
    )
    assert drainage_results.read_selection(folder)["status"] == "voltooid"


def test_status_en_uitvinken_maken_geen_bronkopie(request, monkeypatch):
    app, form, launcher, folder = request.getfixturevalue("analysis_run")
    run_execution.execute(*_prepare(app, form, launcher))
    capture = Mock(side_effect=AssertionError("Geen bronkopie nodig."))
    monkeypatch.setattr(run_execution, "_capture_sources", capture)
    assert drainage_results.read_selection(folder)["status"] == "voltooid"
    for scenario in form["run"]["scenarios"]:
        scenario["available"] = False
    run_execution.execute(*_prepare(app, form, launcher))
    assert drainage_results.read_selection(folder)["resultaten"] == []
    capture.assert_not_called()


def test_export_controleert_bewaarde_waterverdeling_voor_planning(
    request, monkeypatch, tmp_path
):
    app, form, launcher, folder = request.getfixturevalue("analysis_run")
    _prepare(app, form, launcher)
    opened = drainage_design.dispatch(
        app, "open-run", {"path": str(folder / "run.toml")}
    )
    app.dialogs.save.return_value = tmp_path / "bewaarde-bron.ps1"
    snapshot = Path(drainage_design.dispatch(app, "export-run", opened)["snapshot"])
    values = read_form(snapshot)
    source = folder / "waterverdeling.gpkg"
    assert values["run"]["source"] == str(source)
    assert "waterverdeling" not in values["metadata"]
    content = snapshot.read_bytes()
    inputs = run_execution._input_digest(values)
    source.write_bytes(source.read_bytes() + b"gewijzigd")

    plan = Mock(side_effect=AssertionError("Geen plan met afwijkende bron."))
    monkeypatch.setattr(run_execution, "_analysis_steps", plan)
    with pytest.raises(ValueError, match="gekoppelde invoer wijkt af"):
        run_execution.execute(
            content,
            sha256(content).hexdigest(),
            inputs,
            app.project,
            snapshot_directory=snapshot.parent,
        )
    plan.assert_not_called()


def test_ruimtegebrek_bij_vastleggen_behoudt_eerdere_bestanden(request, monkeypatch):
    app, form, launcher, folder = request.getfixturevalue("analysis_run")
    run_execution.execute(*_prepare(app, form, launcher))
    paths = _files(folder)
    previous = [(path.stat().st_mtime_ns, path.read_bytes()) for path in paths]
    with monkeypatch.context() as patch:
        patch.setattr(
            "afwateringseenheden.distribution_archive.copy_with_checksum",
            Mock(side_effect=OSError("Onvoldoende schijfruimte.")),
        )
        with pytest.raises(OSError, match="Onvoldoende schijfruimte"):
            run_execution.execute(*_prepare(app, form, launcher))
    assert [(path.stat().st_mtime_ns, path.read_bytes()) for path in paths] == previous
    status = drainage_results.read_selection(folder)
    assert status["status"] == "mislukt"
    assert status["resultaten"] == []


@pytest.mark.parametrize("source_kind", ["model", "doelen", "raster"])
def test_blijvende_bronwijziging_behoudt_eerder_resultaat(
    request, monkeypatch, tmp_path, source_kind
):
    app, form, launcher, folder = request.getfixturevalue("analysis_run")
    run = form["run"]
    winter, summer = run["scenarios"]
    summer["calc"] = False
    if source_kind == "doelen":
        winter["calc"] = False
        goals = run["analyses"]["sets"][0]
        source = Path(goals["path"])
        target = _files(folder)[0]
    else:
        run["analyses"]["sets"] = []
        target = _files(folder)[1]
        source = Path(run["basis"])
    if source_kind == "raster":
        source = tmp_path / "blijvende-belasting.tif"
        with rasterio.open(
            source,
            "w",
            driver="GTiff",
            height=10,
            width=10,
            count=1,
            transform=from_origin(-5, 5, 1, 1),
            crs=28992,
            dtype="float32",
        ) as dataset:
            dataset.write(np.full((10, 10), 2, dtype="float32"), 1)
        winter.update(load={"type": "kaart", "file": str(source)}, factor=100)

    run_execution.execute(*_prepare(app, form, launcher))
    expected = target.stat().st_mtime_ns, target.read_bytes()
    if source_kind == "doelen":
        goals["withLines"] = True
    elif source_kind == "raster":
        winter["factor"] = 50
    else:
        winter["load"]["mmd"] = 4
    queued = _prepare(app, form, launcher)
    calculate = drainage_results._run_step

    def remove_or_change_source(step, log):
        calculate(step, log)
        if source_kind == "model":
            with source.open("ab") as stream:
                stream.write(b"gewijzigd")
        else:
            source.unlink()

    monkeypatch.setattr(drainage_results, "_run_step", remove_or_change_source)
    with pytest.raises((OSError, ValueError)):
        run_execution.execute(*queued)
    assert (target.stat().st_mtime_ns, target.read_bytes()) == expected
    selection = drainage_results.read_selection(folder)
    assert selection["status"] != "voltooid"
    assert selection["resultaten"] == []
    assert selection["eerdere_resultaten"] == [target.relative_to(folder).as_posix()]
