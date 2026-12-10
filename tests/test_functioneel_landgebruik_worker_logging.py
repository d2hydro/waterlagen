import json
import logging

import geopandas as gpd
import pytest
from shapely.geometry import Point

from waterlagen._run_logging import production_logging, run_log
from wswo_lagen.functioneel_landgebruik import parallel
from wswo_lagen.functioneel_landgebruik.bronnen_voorbereiden import _assign_source_codes
from wswo_lagen.functioneel_landgebruik.landgebruik_berekenen import (
    FunctioneelLandgebruikLayers,
    FunctioneelLandgebruikSources,
)
from waterlagen.raster.config import RasterOutputConfig


@pytest.mark.parametrize("fails", [False, True])
def test_worker_logs_details_to_file_and_restores_logger(
    tmp_path, monkeypatch, capsys, caplog, fails
):
    def build(**kwargs):
        assert parallel.logger.isEnabledFor(logging.INFO)
        data = gpd.GeoDataFrame(
            {"type": ["bouwland", "bouwland", "fruitteelt"]},
            geometry=[Point(0, 0)] * 3,
            crs="EPSG:28992",
        )
        _assign_source_codes(
            data, {}, field="type", buitendijks_area=None, source_layer="bgt_terrein"
        )
        if fails:
            raise ValueError("testfout")
        return kwargs["target_path"]

    monkeypatch.setattr(parallel, "bouw_functioneel_landgebruik", build)
    job = parallel.FunctioneelLandgebruikTileJob(
        tile_id="test",
        bounds=(0, 0, 1, 1),
        target_path=tmp_path / "test.tif",
        overwrite=False,
        resolution_m=0.5,
        crs="EPSG:28992",
        sources=FunctioneelLandgebruikSources(),
        layers=FunctioneelLandgebruikLayers(),
        output_config=RasterOutputConfig(),
    )
    caplog.set_level(logging.WARNING, logger="wswo_lagen")
    logger = logging.getLogger("wswo_lagen")
    assert not parallel.logger.isEnabledFor(logging.INFO)
    original = (logger.handlers[:], logger.level, logger.propagate)
    if fails:
        with pytest.raises(ValueError, match="testfout"):
            parallel._build_tile_worker(job)
    else:
        assert parallel._build_tile_worker(job) == job.target_path
    assert (logger.handlers, logger.level, logger.propagate) == original
    assert not parallel.logger.isEnabledFor(logging.INFO)
    console = capsys.readouterr()
    assert "CSV-indeling" not in console.err + console.out
    log = (tmp_path / "workflow.log").read_text(encoding="utf-8")
    assert "Start tegel test" in log
    assert "laag=bgt_terrein; veld=type; 3 van 3" in log
    assert "'bouwland': 2" in log
    assert "'fruitteelt': 1" in log
    assert ("mislukt" if fails else "gereed in") in log
    metadata = json.loads((tmp_path / "status.json").read_text())
    assert metadata["status"] == ("failed" if fails else "complete")


@pytest.mark.parametrize("fails", [False, True])
def test_worker_creates_tile_directory_with_central_logging(
    tmp_path, monkeypatch, fails
):
    target = tmp_path / "run" / "tiles" / "test" / "functioneel_landgebruik.tif"
    marker = target.parent / "status.json"

    def build(**kwargs):
        assert json.loads(marker.read_text())["status"] == "running"
        if fails:
            raise ValueError("testfout")
        kwargs["target_path"].write_bytes(b"test output")
        return kwargs["target_path"]

    monkeypatch.setattr(parallel, "bouw_functioneel_landgebruik", build)
    job = parallel.FunctioneelLandgebruikTileJob(
        tile_id="test",
        bounds=(0, 0, 1, 1),
        target_path=target,
        overwrite=False,
        resolution_m=0.5,
        crs="EPSG:28992",
        sources=FunctioneelLandgebruikSources(),
        layers=FunctioneelLandgebruikLayers(),
        output_config=RasterOutputConfig(),
    )
    with production_logging(namespaces=("wswo_lagen",)), run_log(tmp_path / "run"):
        assert not target.parent.exists()
        if fails:
            with pytest.raises(ValueError, match="testfout"):
                parallel._build_tile_worker(job)
        else:
            assert parallel._build_tile_worker(job) == target
            assert target.read_bytes() == b"test output"
    assert json.loads(marker.read_text())["status"] == (
        "failed" if fails else "complete"
    )
    assert not marker.with_suffix(".tmp.json").exists()
