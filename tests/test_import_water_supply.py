"""Toets de bronconversie en het aanmaken van waterverdeling in Runmaker."""

import csv
import json
from datetime import datetime
import importlib
from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from zipfile import ZipFile

import geopandas as gpd
import pyogrio
import pytest
from afwateringseenheden.discharge_input import read_rule_source
from afwateringseenheden.distribution_cli import create_example_distribution
from afwateringseenheden.import_water_supply import convert_water_supply
from afwateringseenheden.management_input import create_management_input, managed_input
from afwateringseenheden.water_distribution import read_water_distribution
from shapely.geometry import Point
from test_discharge import DischargeWorkspace

drainage_import = importlib.import_module(
    f"{DischargeWorkspace.__module__.rsplit('.', 1)[0]}.drainage_import"
)


def test_import_gebruikt_gerichte_regels_en_behoudt_brongegevens(tmp_path):
    gdb = tmp_path / "levering.gdb"
    frame = gpd.GeoDataFrame(
        {
            "OBJECT": ["Stuw", "Stuw", None, None],
            "CODE_1": ["P1", "257IA", "WSD_WK", "BRON"],
            "FUNCTIE": ["Verdelen", "Inlaten", "Verdelen", "RWZI"],
            "GLOBALID": [
                "{12121212-1212-1212-1212-121212121212}",
                "{2B29D87B-7E8E-43FB-968B-86CB36F75CDA}",
                "{34343434-3434-3434-3434-343434343434}",
                "{56565656-5656-5656-5656-565656565656}",
            ],
            "ZOMER": ["0%", "0", "-0,86", "0"],
            "ZOMER_DROOG": ["1,25", "0", "-0,86", "0,5"],
            "WINTER": [None, None, None, None],
            "OPMERKING": ["", "Regionale terugvoer", "Naar ander stroomgebied", ""],
            "RIBASIM": ["Inlaat", "Inlaat", "Doorlaat", "Inlaat"],
            "gewijzigd": [datetime(2021, 7, 14, 12, 30), None, None, None],
        },
        geometry=[Point(150000 + i, 400000, 3) for i in range(4)],
        crs="EPSG:28992",
    )
    pyogrio.write_dataframe(
        frame, gdb, layer="Wateraanvoersysteem", driver="OpenFileGDB"
    )
    zip_path = tmp_path / "hernoemde-levering.zip"
    with ZipFile(zip_path, "w") as archive:
        for member in gdb.iterdir():
            if member.is_file() and member.suffix.casefold() != ".lock":
                archive.write(member, f"oplevering/{gdb.name}/{member.name}")

    target, report = convert_water_supply(gdb, tmp_path / "waterverdeling.gpkg")
    copied, _ = convert_water_supply(zip_path, tmp_path / "nieuw.gpkg")
    data = read_water_distribution(target)
    other = read_water_distribution(copied)
    assert data.points.index.to_list() == other.points.index.to_list()
    assert data.rules.index.to_list() == other.rules.index.to_list()
    assert data.scenarios.scenarioid.to_list() == other.scenarios.scenarioid.to_list()
    assert set(data.scenarios.index) == {"zomer", "zomer_droog", "winter"}
    assert {"CODE_1", "RIBASIM", "FUNCTIE"}.isdisjoint(data.points.columns)
    assert not data.points.geometry.has_z.any()
    point_id = data.points.loc[data.points.code == "P1", "verdeelpuntid"].item()
    assert data.points.at[point_id, "soortverdeelpunt"] == "inlaat"
    assert data.points.at[point_id, "objecttype"] == "Stuw"
    assert data.points.at[point_id, "bronrol"] == "verdeling"
    assert data.points.at[point_id, "bron"].startswith("urn:uuid:")
    point_rules = data.rules.loc[data.rules.verdeelpuntid == point_id]
    assert set(point_rules.toestand) == {"dicht", "open"}
    assert point_rules.percentage.dropna().item() == 0
    assert point_rules.debiet.dropna().item() == pytest.approx(1.25)
    source_id = data.points.loc[data.points.code == "BRON", "verdeelpuntid"].item()
    assert data.points.at[source_id, "bronrol"] == "externe bron"
    assert set(data.rules.loc[data.rules.verdeelpuntid == source_id, "toestand"]) == {
        "open"
    }
    with report.open(encoding="utf-8-sig", newline="") as stream:
        evidence = list(csv.DictReader(stream, delimiter=";"))
    assert len(evidence) == 12
    assert json.loads(evidence[0]["bronattributen"])["gewijzigd"].startswith(
        "2021-07-14T12:30:00"
    )
    assert json.loads(evidence[-1]["bronattributen"])["gewijzigd"] is None
    schabbert = [row for row in evidence if row["code"] == "257IA"]
    assert {row["status"] for row in schabbert} == {"vervallen", "leeg"}
    assert all(
        not row["verdeelregelid"] and "Regionale terugvoer" in row["bronattributen"]
        for row in schabbert
    )
    negative = [row for row in evidence if row["bronwaarde"] == "-0,86"]
    assert len(negative) == 2
    assert all(
        row["status"] == "te beoordelen"
        and not row["verdeelregelid"]
        and "Naar ander stroomgebied" in row["reden"]
        for row in negative
    )

    preview = drainage_import.inspect_input(gdb)
    assert preview["format"] == "aa-en-maas"
    before = {p.name: p.read_bytes() for p in gdb.iterdir()}
    scenarios = ["winter", "zomer", "zomer_droog", "eigen"]
    imported = drainage_import.import_input(
        gdb,
        preview
        | {
            "scenarios": scenarios,
            "mapping": [
                {
                    "field": ("zomer" if code == "eigen" else code).upper(),
                    "scenario": code,
                }
                for code in scenarios
            ],
        },
    )
    points = {p["code"]: p for p in imported["points"]}
    assert points["P1"]["aansl"] == ""
    assert points["P1"]["vals"]["zomer_droog"]["status"] == ""
    assert points["P1"]["vals"]["zomer"]["status"] == "dicht"
    assert points["P1"]["vals"]["winter"]["v"] is None
    assert points["WSD_WK"]["vals"]["zomer"]["status"] == "te beoordelen"
    assert points["BRON"]["vals"]["zomer_droog"]["v"] == 0.5
    assert points["BRON"]["vals"]["eigen"] == points["BRON"]["vals"]["zomer"]
    locations = drainage_import.import_input(gdb, preview | {"scenarios": scenarios})
    assert len(locations["points"]) == len(imported["points"])
    assert all(not p["vals"] for p in locations["points"])
    assert {p.name: p.read_bytes() for p in gdb.iterdir()} == before

    with closing(connect(target)) as db, db:
        db.execute("UPDATE scenario SET naam='Gewijzigd' WHERE code='zomer'")
    with pytest.raises(FileExistsError, match="beheerbewerkingen"):
        convert_water_supply(zip_path, target)
    assert read_water_distribution(target).scenarios.at["zomer", "naam"] == "Gewijzigd"
    legacy = read_rule_source(zip_path)
    assert legacy.points.loc[legacy.points.code == "P1", "zomer"].item() == "0%"
    assert legacy.points.loc[legacy.points.code == "257IA", "zomer"].item() == "0"


class Dialogs:
    def __init__(self, path: Path) -> None:
        self.path = path

    def save(self, *args: object, confirmoverwrite: bool) -> Path:
        assert not confirmoverwrite
        return self.path

    def open(self, *args: object) -> Path:
        return self.path


def test_runmaker_opent_leeg_beheerbestand_en_kiest_generiek_scenario(tmp_path):
    empty = create_management_input(tmp_path / "nieuw.gpkg")
    dialogs = Dialogs(empty)
    workspace = DischargeWorkspace(dialogs)
    created = workspace.dispatch("choose", {"kind": "distribution"})
    assert created["path"] == str(empty)
    assert created["requiresSupply"] is True
    assert list(managed_input(empty).scenarios.index) == [
        "zomer_droog",
        "zomer",
        "winter",
    ]
    selection = {
        "basis": str(tmp_path),
        "mode": "distribution",
        "distribution": str(empty),
        "selected": created["choices"][1]["id"],
    }
    options = workspace._options(selection | {"supply": "constant", "constant": "8,64"})
    assert options.constant == 8.64 and options.raster is None
    options = workspace._options(
        selection | {"supply": "raster", "raster": str(tmp_path / "aanvoer.tif")}
    )
    assert options.raster == tmp_path / "aanvoer.tif" and options.constant is None
    with pytest.raises(FileExistsError):
        create_management_input(empty)

    dialogs.path = create_example_distribution(tmp_path / "voorbeeld.gpkg")
    preview = drainage_import.inspect_input(dialogs.path)
    assert preview["format"] == "historisch"
    data = drainage_import.import_input(
        dialogs.path,
        preview
        | {
            "scenarios": ["winter", "zomer_droog"],
            "mapping": [{"field": "half", "scenario": "zomer_droog"}],
        },
    )
    (point,) = data["points"]
    assert point["vals"]["zomer_droog"]["v"] == 50
    assert "winter" not in point["vals"]
    assert (
        read_water_distribution(dialogs.path).points.at["punt-1", "soortverdeelpunt"]
        == "doorlaat"
    )
    chosen = workspace.dispatch("choose", {"kind": "distribution"})
    assert chosen["path"] == str(dialogs.path)
    assert chosen["requiresSupply"] is False
    assert [choice["id"] for choice in chosen["choices"]] == [
        "scenario-1",
        "scenario-2",
    ]
    options = workspace._options(
        {
            "basis": str(tmp_path),
            "mode": "distribution",
            "distribution": chosen["path"],
            "selected": chosen["choices"][1]["id"],
        }
    )
    assert options.distribution == dialogs.path
    assert options.selected == "scenario-2"
    assert options.constant is None
