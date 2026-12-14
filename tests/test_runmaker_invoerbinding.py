"""Toets welke gekoppelde invoer een Runmaker-stap gebruikt."""

from pathlib import Path
from shutil import copyfile

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point, box
from test_runmaker_results import _files, _prepare
from test_runmaker_results import analysis_run as analysis_run
from test_runmaker_results import standalone_model as standalone_model
from tools.runscript_maken import drainage_results, run_execution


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
