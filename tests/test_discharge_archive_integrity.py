"""Toets herberekenen bij onvolledige archieven of veranderende bronbestanden."""

import json
from shutil import copy2

import pytest
from afwateringseenheden import distribution_archive
from afwateringseenheden.discharge_cli import read_discharge_scenario
from afwateringseenheden.distribution_archive import snapshot_raster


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


@pytest.mark.parametrize("change", ["raster", "nieuwe_maskerlaag"])
def test_momentopname_detecteert_gelijktijdige_bronwijziging(
    tmp_path, monkeypatch, change
):
    source, target = tmp_path / "afvoer.tif", tmp_path / "kopie.tif"
    source.write_bytes(b"eerste versie")
    mask = tmp_path / "afvoer.tif.msk"

    def copy_during_update(original, destination):
        if change == "raster":
            source.write_bytes(b"tweede versie")
        else:
            mask.write_bytes(b"nieuw masker")
        return copy2(original, destination)

    monkeypatch.setattr(distribution_archive, "copy2", copy_during_update)
    with pytest.raises(ValueError, match="gewijzigd tijdens vastleggen"):
        snapshot_raster(source, target)
