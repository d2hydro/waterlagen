"""Behoud de externe ligging van een GeoTIFF bij archiveren en herberekenen."""

import json
from contextlib import closing
from sqlite3 import connect

import numpy as np
import pytest
import rasterio
from afwateringseenheden.discharge_cli import (
    DischargeOptions,
    analyse_discharge,
    read_discharge_scenario,
    write_discharge_scenario,
)
from afwateringseenheden.distribution_archive import checksum, snapshot_raster
from rasterio.transform import from_origin
from test_afwateringseenheden_upstream import completed_run as completed_run
from test_water_distribution import package as package


@pytest.mark.parametrize(
    ("suffix", "archived_suffix", "managed"),
    [(".tfw", ".tfw", True), (".tiffw", ".tifw", False), (".wld", ".wld", True)],
)
def test_verplaatst_scenario_behoudt_ligging_masker_en_afvoer(
    request, tmp_path, suffix, archived_suffix, managed
):
    origin = tmp_path / "rasterbron"
    origin.mkdir()
    raster = origin / "afvoer.2026.tiff"
    mask = np.full((5, 11), 255, dtype="uint8")
    mask[0, 0] = 0
    with (
        rasterio.Env(GDAL_TIFF_INTERNAL_MASK=False),
        rasterio.open(
            raster,
            "w",
            driver="GTiff",
            width=11,
            height=5,
            count=1,
            dtype="float32",
            crs=28992,
        ) as dataset,
    ):
        dataset.write(np.full(mask.shape, 2, dtype="float32"), 1)
        dataset.write_mask(mask)
    world = raster.with_suffix(suffix)
    world.write_text("1\n0\n0\n-1\n0.5\n4.5\n", encoding="ascii")
    expected = from_origin(0, 5, 1, 1)
    with rasterio.open(raster) as source:
        assert source.transform == expected
        assert source.crs.to_epsg() == 28992
    hashes = {p.name: checksum(p) for p in origin.iterdir()}
    basis = request.getfixturevalue("completed_run")
    if managed:
        distribution = request.getfixturevalue("package")
        with closing(connect(distribution)) as db, db:
            db.execute(
                "UPDATE scenario SET belastingtype='raster', mm_per_dag=NULL, "
                "rasterpad=?, rasterpercentage=100 WHERE code='droog'",
                (str(raster.relative_to(distribution.parent)),),
            )
        options = DischargeOptions(
            basis, distribution=distribution, selected="id-droog"
        )
    else:
        options = DischargeOptions(basis, raster=raster)
    analysis = analyse_discharge(options)
    assert any(flow.known > 0 for flow in analysis.local.flows.values())
    edition = write_discharge_scenario(analysis, tmp_path, confirmed=True)
    assert {p.name: checksum(p) for p in origin.iterdir()} == hashes

    origin.rename(tmp_path / "origineel_verplaatst")
    edition = edition.rename(tmp_path / "archief_verplaatst")
    replay = read_discharge_scenario(edition)
    archived_world = replay.raster.with_suffix(archived_suffix)
    manifest = json.loads((edition / "scenario.json").read_text(encoding="utf-8"))
    assert manifest["rasterzijbestanden_vastgelegd"] is True
    records = manifest["bestanden"]
    assert records[f"raster{archived_suffix}"] == {
        "naam": archived_world.name,
        "sha256": hashes[world.name],
    }
    assert checksum(replay.raster) == hashes[raster.name]
    with rasterio.open(replay.raster) as saved:
        assert saved.transform == expected
        assert saved.crs.to_epsg() == 28992
        np.testing.assert_array_equal(saved.dataset_mask(), mask)
    assert analyse_discharge(replay).result.flows == analysis.result.flows

    archived_world.write_text("1\n0\n0\n-1\n100.5\n4.5\n", encoding="ascii")
    with pytest.raises(ValueError, match="gewijzigd"):
        read_discharge_scenario(edition)


def test_archivering_meldt_ligging_uit_mapinfo_tab(tmp_path):
    raster = tmp_path / "bron.tif"
    with rasterio.open(
        raster,
        "w",
        driver="GTiff",
        width=10,
        height=10,
        count=1,
        dtype="uint8",
        crs=28992,
    ) as dataset:
        dataset.write(np.ones((10, 10), dtype="uint8"), 1)
    raster.with_suffix(".tab").write_text(
        "!table\n!version 300\n!charset WindowsLatin1\nDefinition Table\n"
        '  File "bron.tif"\n  Type "RASTER"\n'
        '  (100,200) (0,0) Label "P1",\n  (120,200) (10,0) Label "P2",\n'
        '  (100,180) (0,10) Label "P3"\n  CoordSys NonEarth Units "m"\n  Units "m"\n',
        encoding="ascii",
    )
    with rasterio.open(raster) as source:
        assert source.transform == from_origin(100, 200, 2, 2)
    with pytest.raises(ValueError, match="Exporteer het raster als GeoTIFF"):
        snapshot_raster(raster, tmp_path / "archief.tif")
