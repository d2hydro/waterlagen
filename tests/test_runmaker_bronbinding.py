"""Toets het winterdebiet bij een tijdelijke wijziging van de bron."""

import geopandas as gpd
from test_runmaker_results import _files, _prepare
from test_runmaker_results import analysis_run as analysis_run
from test_runmaker_results import standalone_model as standalone_model
from tools.runscript_maken import drainage_design, drainage_results, run_execution


def test_winterdebiet_blijft_gebonden_aan_getoetste_bron(
    request, monkeypatch, tmp_path
):
    app, form, launcher, folder = request.getfixturevalue("analysis_run")
    run_execution.execute(*_prepare(app, form, launcher))
    winter = _files(folder)[1]
    expected = gpd.read_file(winter, layer="debieten")["q_m3s"].tolist()
    winter.unlink()
    queued = _prepare(app, form, launcher)
    source = folder / "waterverdeling.gpkg"
    initial = source.read_bytes()
    form["run"]["points"][0]["vals"]["winter"]["v"] = 60.0
    changed = tmp_path / "gewijzigd.gpkg"
    drainage_design._write_distribution(changed, form["run"])
    temporary = changed.read_bytes()
    run_step = drainage_results._run_step

    def calculate(step, log):
        if step[0] != "afvoerkaart" or "winter" not in step:
            run_step(step, log)
            return
        source.write_bytes(temporary)
        try:
            run_step(step, log)
        finally:
            source.write_bytes(initial)

    monkeypatch.setattr(drainage_results, "_run_step", calculate)
    run_execution.execute(*queued)
    assert drainage_results.read_selection(folder)["status"] == "voltooid"
    assert gpd.read_file(winter, layer="debieten")["q_m3s"].tolist() == expected
