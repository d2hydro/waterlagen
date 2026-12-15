"""Toets herberekenen bij onvolledige archieven of veranderende bronbestanden."""

import json
import os

import numpy as np
import pytest
import rasterio
from afwateringseenheden import distribution_archive
from afwateringseenheden.discharge_cli import read_discharge_scenario
from afwateringseenheden.distribution_archive import snapshot_raster
from rasterio.transform import from_origin


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({}, "Ongeldig uitvoeringsmanifest"),
        ({"bestanden": [], "status": "bezig"}, "niet compleet"),
        ({"bestanden": {}, "status": "compleet"}, "Resultaat of log ontbreekt"),
        (
            {"bestanden": {"raster": {"naam": "invoer.tif"}}},
            "Ongeldige bestandsverwijzing",
        ),
        (
            {"bestanden": {"raster": {"naam": "../bron.tif", "sha256": "abc"}}},
            "Ongeldige scenariobestandsnaam",
        ),
        (
            {"bestanden": {}, "beheerscenario": {}, "rekenbron": {"bestanden": {}}},
            "Ongeldig rekenbronmanifest",
        ),
        (
            {
                "bestanden": {},
                "beheerscenario": {},
                "rekenversie_waterverdeling": "onbekend",
            },
            "rekenversie",
        ),
    ],
)
def test_herberekenen_weigert_een_onbruikbaar_manifest(tmp_path, settings, message):
    (tmp_path / "scenario.json").write_text(json.dumps(settings), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        read_discharge_scenario(tmp_path)


@pytest.mark.parametrize("change", ["raster", "nieuwe_maskerlaag", "wereldbestand"])
def test_momentopname_detecteert_gelijktijdige_bronwijziging(
    tmp_path, monkeypatch, change
):
    source, target = tmp_path / "afvoer.tif", tmp_path / "kopie.tif"
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=4,
        height=4,
        count=1,
        dtype="uint8",
        crs=28992,
        transform=from_origin(0, 4, 1, 1),
    ) as dataset:
        dataset.write(np.ones((4, 4), dtype="uint8"), 1)
    worldfile = source.with_suffix(".tfw")
    if change == "wereldbestand":
        worldfile.write_text("1\n0\n0\n-1\n0.5\n3.5\n", encoding="ascii")
    changed = worldfile if change == "wereldbestand" else source
    original_stat = changed.stat()
    original_checksum = distribution_archive.checksum(changed)
    copy_with_checksum = distribution_archive.copy_with_checksum

    def copy_during_update(original, destination):
        if original == source:
            if change == "nieuwe_maskerlaag":
                with (
                    rasterio.Env(GDAL_TIFF_INTERNAL_MASK=False),
                    rasterio.open(source, "r+") as dataset,
                ):
                    dataset.write_mask(np.full((4, 4), 255, dtype="uint8"))
                assert (tmp_path / "afvoer.tif.msk").is_file()
            else:
                if change == "raster":
                    with rasterio.open(source, "r+") as dataset:
                        dataset.write(np.full((4, 4), 2, dtype="uint8"), 1)
                else:
                    worldfile.write_text("1\n0\n0\n-1\n4.5\n3.5\n", encoding="ascii")
                os.utime(
                    changed, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns)
                )
                actual_stat = changed.stat()
                assert actual_stat.st_size == original_stat.st_size
                assert actual_stat.st_mtime_ns == original_stat.st_mtime_ns
                assert distribution_archive.checksum(changed) != original_checksum
        return copy_with_checksum(original, destination)

    monkeypatch.setattr(distribution_archive, "copy_with_checksum", copy_during_update)
    with pytest.raises(ValueError, match="gewijzigd tijdens vastleggen"):
        snapshot_raster(source, target)
