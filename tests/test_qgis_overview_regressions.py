"""Toets overdraagbare rasterinvoer en historische puntopgaven in de afvoerkaart."""

import json
from hashlib import file_digest
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import rasterio
from afwateringseenheden import qgis_project
from afwateringseenheden.discharge_delivery import package_project
from afwateringseenheden.management_input import create_management_input
from rasterio.transform import from_origin
from shapely.geometry import LineString
from test_qgis_scenario_settings import _check_qgis


def _digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def _edition(folder, name, files, selection=None):
    folder.mkdir()
    area = folder / "afvoerkaart.gpkg"
    gpd.GeoDataFrame(
        {"segment_id": [10], "q_m3s": [0.1]},
        geometry=[LineString([(0, 0), (10, 0)])],
        crs=28992,
    ).to_file(area, layer="debieten", index=False)
    area.with_name("scenario.json").write_text(
        json.dumps({"scenario": name, "bestanden": files, "beheerscenario": selection}),
        encoding="utf-8",
    )
    return area


def _layer_sources(project):
    with ZipFile(project) as qgz:
        (definition,) = [name for name in qgz.namelist() if name.endswith(".qgs")]
        root = ElementTree.fromstring(qgz.read(definition))
    return {
        layer.findtext("layername"): layer.findtext("datasource")
        for layer in root.findall("projectlayers/maplayer")
    }


def _raster(path, value):
    with (
        rasterio.Env(GDAL_TIFF_INTERNAL_MASK=False),
        rasterio.open(
            path,
            "w",
            driver="GTiff",
            count=1,
            width=2,
            height=1,
            dtype="float32",
            crs="EPSG:28992",
            transform=from_origin(0, 1, 1, 1),
        ) as raster,
    ):
        raster.write(np.array([[value, -1]], dtype="float32"), 1)
        raster.write_mask(np.array([[255, 0]], dtype="uint8"))


def test_overzicht_en_zip_behouden_verschillende_afvoerrasters_met_masker(
    tmp_path, pyqgis
):
    distribution = create_management_input(tmp_path / "invoer.gpkg")
    editions = []
    for name, value in (("lente", 7), ("zomer", 11)):
        folder = tmp_path / name
        area = _edition(folder, name, {"raster": {"naam": "Afvoer & bron.tif"}})
        raster = folder / "Afvoer & bron.tif"
        _raster(raster, value)
        assert raster.with_suffix(".tif.msk").is_file()
        editions.append(area)

    project = qgis_project.create_discharge_overview(
        editions, tmp_path / "Scenariokaart.qgz", distribution=distribution
    )
    packaged = package_project(project, tmp_path / "levering.zip")
    outside = tmp_path / "ontvanger"
    with ZipFile(packaged) as archive:
        archive.extractall(outside)
    sources = _layer_sources(outside / project.name)

    for name, value in (("lente", 7), ("zomer", 11)):
        raster = (outside / sources[f"Afvoerraster (mm/dag) · {name}"]).resolve()
        assert raster.is_relative_to(outside)
        assert raster.with_suffix(".tif.msk").is_file()
        with rasterio.open(raster) as dataset:
            assert dataset.read(1, masked=True).compressed().tolist() == [value]
            assert dataset.crs == "EPSG:28992"
    assert (
        sources["Afvoerraster (mm/dag) · lente"]
        != sources["Afvoerraster (mm/dag) · zomer"]
    )


def _write_old_input(path):
    def write(layer, *rows):
        pyogrio.write_dataframe(pd.DataFrame(rows), path, layer=layer, driver="GPKG")

    write("scenario", {"code": "zomer_hoogwater", "scenarioid": "zomer-1"})
    write(
        "verdeelpunt",
        {
            "verdeelpuntid": "P1",
            "code": "REG",
            "bronrol": "inname",
            "toelichting": "Handmatige controle",
        },
        {"verdeelpuntid": "P2", "code": "UIT", "bronrol": "verdeling"},
        {"verdeelpuntid": "P3", "code": "EXT", "bronrol": "externe bron"},
    )
    write(
        "verdeelregel",
        {
            "verdeelpuntid": "P1",
            "scenarioid": "zomer-1",
            "debiet": 0.3,
            "toestand": "open",
        },
        {
            "verdeelpuntid": "P2",
            "scenarioid": "zomer-1",
            "debiet": 0.0,
            "toestand": "dicht",
        },
        {
            "verdeelpuntid": "P3",
            "scenarioid": "zomer-1",
            "debiet": 0.0,
            "toestand": "dicht",
        },
    )
    write(
        "afsprakencontrole",
        {
            "bronpuntid": "P1",
            "code": "REG",
            "scenario": "zomer_hoogwater",
            "status": "gekoppeld",
            "bronkolom": "ZOMER",
        },
        {
            "bronpuntid": "P2",
            "code": "UIT",
            "scenario": "zomer_hoogwater",
            "status": "gekoppeld",
            "bronkolom": "ZOMER",
        },
        {
            "bronpuntid": "P4",
            "code": "VERVANGEN",
            "scenario": "zomer_hoogwater",
            "status": "vervangen",
            "bronkolom": "ZOMER",
        },
    )
    write(
        "broncontrole_chris",
        *(
            {
                "verdeelpuntid": point,
                "code": code,
                "scenario": season,
                "status": status,
                "bronwaarde": value,
                "brongeometrie_wkt": f"POINT({index} 2)",
                "bronattributen": json.dumps(
                    {"KUNSTWERKTYPE": "Stuw", "bronkolom": "ZOMER"}
                ),
            }
            for index, (point, code, season, status, value) in enumerate(
                (
                    ("P1", "REG", "zomer_hoogwater", "gekoppeld", "max. 0,5 m3/s"),
                    ("P2", "UIT", "zomer_hoogwater", "gekoppeld", "0 m3/s"),
                    ("P3", "EXT", "zomer_hoogwater", "gekoppeld", "0 m3/s"),
                    ("P4", "VERVANGEN", "zomer_hoogwater", "gekoppeld", "20%"),
                    ("P5", "LEEG", "zomer_hoogwater", "leeg", ""),
                    ("P6", "WINTER", "winter", "gekoppeld", "30%"),
                    (
                        "P7",
                        "ONLEESBAAR",
                        "zomer_hoogwater",
                        "te beoordelen",
                        "onbekende waarde",
                    ),
                ),
                start=1,
            )
        ),
    )


def test_project_toont_historische_opgave_naast_afwijkende_rekeninvoer(
    tmp_path, pyqgis
):
    folder = tmp_path / "historisch"
    area = _edition(
        folder,
        "zomer_editie",
        {"waterverdeling": {"naam": "historische-invoer.gpkg"}},
        {"code": "zomer_hoogwater", "scenarioid": "zomer-1"},
    )
    snapshot = folder / "historische-invoer.gpkg"
    _write_old_input(snapshot)
    before = _digest(snapshot)

    project = qgis_project.create_discharge_overview([area], tmp_path / "kaart.qgz")
    uri = _layer_sources(project)["Opgegeven debieten en percentages"]
    filename, _, table = uri.partition("|layername=")
    shown = pyogrio.read_dataframe(tmp_path / filename, layer=table).set_index("code")
    assert set(shown.index) == {"REG", "UIT", "VERVANGEN", "ONLEESBAAR"}
    assert shown.loc["REG", "waarde"] == 0.5
    assert shown.loc["REG", "eenheid"] == "m³/s"
    assert "Rekeninvoer wijkt af: 0,3" in shown.loc["REG", "toelichting"]
    assert shown.loc["UIT", "stand"] == "dicht"
    assert shown.loc["VERVANGEN", "debietstatus"] == "Niet van toepassing"
    assert pd.isna(shown.loc["ONLEESBAAR", "waarde"])
    assert _digest(snapshot) == before


def test_historische_beoordeling_geldt_alleen_voor_hetzelfde_punt_en_dezelfde_opgave(
    tmp_path, pyqgis
):
    _check_qgis(
        tmp_path,
        _CHECK_REVIEW,
        WATERLAGEN_QGIS_WRITER_DIR=str(Path(qgis_project.__file__).resolve().parent),
    )


_CHECK_REVIEW = r"""
import os
import sys
from qgis.core import QgsGeometry

sys.path.insert(0, os.environ["WATERLAGEN_QGIS_WRITER_DIR"])
from _discharge_project_findings import (
    audit_for_scenario,
    historical_reason,
    source_check,
    source_message,
    unresolved_reason,
)

location = QgsGeometry.fromWkt("POINT(1 1)")
wrong_location = QgsGeometry.fromWkt("POINT(5 5)")
entry = {
    "code": "S1",
    "scenario": "referentie",
    "verdeelpuntid": "locatie1",
    "brongeometrie_wkt": "POINT(1 1)",
    "status": "te beoordelen",
}
decision = {
    "code": "S1",
    "scenario": "referentie",
    "bronpuntid": "locatie1",
    "status": "te beoordelen",
    "waarde": "0,25",
    "soort": "debiet",
    "reden": "Basisstatus onbekend",
}
external = "De herkomst van de beschikbare levering is onbekend."
report = {
    "historische_scenarios": [{"code": "referentie", "scenarioid": "zelfde-id"}],
    "scenarios": {"referentie": "zomer"},
    "broncontrole_chris": [
        entry,
        entry | {"scenario": "winter"},
        entry | {"verdeelpuntid": "ander", "status": "gekoppeld"},
    ],
    "afsprakencontrole": [decision],
    "externe_broncontrole": [{"code": "S1", "reden": external}],
}
scenario = {"id": "zelfde-id", "input_code": "zomer"}
audit = audit_for_scenario(report, scenario)
assert len(audit["S1"]) == 1
assert not audit_for_scenario(report, scenario | {"id": "andere-id"})
row = {"waarde": 0.25, "eenheid": "m\u00b3/s", "bronkolom": "ZOMER"}
assert historical_reason(audit["S1"], row, location) == external
assert historical_reason(audit["S1"], row, wrong_location) == ""
assert historical_reason(audit["S1"], row | {"waarde": 0.3}, location) == ""
assert (
    historical_reason([(entry, decision | {"waarde": "-"}, None)], row, location) == ""
)
reason = unresolved_reason(
    row,
    location,
    "Bevestig de gerichte waterloop bij S1.",
    [
        (
            {
                "beoordelingsreden": "Geen kunstwerk binnen 2 m.",
                "passages": "[[10, 20]]",
            },
            location,
        )
    ],
    [
        (
            entry,
            decision
            | {
                "reden": "Geen eenduidige ontvangende regionale aansluiting aangetoond."
            },
            None,
        )
    ],
)
assert reason == "Geen kunstwerk binnen 2 m."
assert row["passages"] == "10 → 20"
assert source_check(reason, row)[0] == "Ligging"

reason = historical_reason(
    [(entry | {"bronwaarde": "-2"}, {}, None)], row | {"waarde": None}, location
)
assert reason == ""
invalid = entry | {
    "reden": "Ongeldige bronwaarde. Kies een positieve opgave.",
    "bronwaarde": "-2",
}
reason = historical_reason([(invalid, {}, None)], row | {"waarde": None}, location)
kind, _ = source_check(reason, row)
assert kind == "Ongeldige opgave"
assert (
    source_message(reason, kind)
    == "De bron geeft -2 op in de kolom ZOMER, terwijl een niet-negatieve waarde nodig is."
)
reason = historical_reason(
    [
        (
            entry,
            decision
            | {
                "reden": "Twee Chris-punten voor Vlier; onbekend onderscheid tussen lozingsroutes",
            },
            None,
        )
    ],
    row,
    location,
)
kind, _ = source_check(reason, row)
assert kind == "Mogelijke dubbeltelling"
assert (
    source_message(reason, kind)
    == "De twee punten voor Vlier kunnen dezelfde lozing meetellen."
)
"""
