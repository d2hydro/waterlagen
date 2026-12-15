"""Toets bronimport, publicatie en oude beheerbestanden vanuit Runmaker."""

from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from zipfile import ZipFile

import geopandas as gpd
import pyogrio
import pytest
from afwateringseenheden.discharge_input import read_rule_source, read_season_value
from afwateringseenheden.import_water_supply import convert_water_supply, main
from afwateringseenheden.management_input import create_management_input, managed_input
from afwateringseenheden.management_migration import migrate_management_input
from afwateringseenheden.distribution_cli import create_example_distribution
from shapely.geometry import Point
from test_discharge import DischargeWorkspace
from test_import_water_supply import Dialogs
from test_management_input import _write_points
from tools.runscript_maken import drainage_import

CRS = "EPSG:28992"


@pytest.fixture
def supply_points():
    return gpd.GeoDataFrame(
        {
            "OBJECT": ["Stuw", "Stuw"],
            "CODE_1": ["P1", "P2"],
            "FUNCTIE": ["Verdelen", "Inlaten"],
            "GLOBALID": [
                "{12121212-1212-1212-1212-121212121212}",
                "{34343434-3434-3434-3434-343434343434}",
            ],
            "ZOMER": ["0", "1,25"],
            "ZOMER_DROOG": ["0", "1,25"],
            "WINTER": [None, None],
            "OPMERKING": ["", ""],
            "RIBASIM": ["Uitlaat", "Inlaat"],
        },
        geometry=[Point(150000, 400000), Point(150001, 400000)],
        crs=CRS,
    )


def _write_supply(frame, directory):
    path = directory / "levering.gdb"
    pyogrio.write_dataframe(
        frame, path, layer="Wateraanvoersysteem", driver="OpenFileGDB"
    )
    return path


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("OBJECT", None, "Ontbrekende bronvelden: OBJECT"),
        ("geometry", None, "geldige punten met een CRS"),
        ("GLOBALID", "{12121212-1212-1212-1212-121212121212}", "unieke GLOBALID"),
        ("CODE_1", "", "heeft geen code"),
        ("RIBASIM", "Stuw", "P2: kolom RIBASIM.*Inlaat, Doorlaat of Uitlaat"),
    ],
)
def test_fout_in_filegdb_levert_geen_beheerbestand_of_controle_op(
    tmp_path, supply_points, field, value, message
):
    if field == "OBJECT":
        supply_points = supply_points.drop(columns="OBJECT")
    else:
        supply_points.loc[1, field] = value
    source = _write_supply(supply_points, tmp_path)
    target = tmp_path / "waterverdeling.gpkg"

    with pytest.raises(ValueError, match=message):
        convert_water_supply(source, target)

    assert not target.exists()
    assert not target.with_suffix(".importcontrole.csv").exists()
    assert pyogrio.read_info(source, layer="Wateraanvoersysteem")["features"] == 2


def test_filegdb_import_bewaart_bestand_van_gelijktijdige_schrijver(
    tmp_path, supply_points, monkeypatch
):
    source = _write_supply(supply_points, tmp_path)
    target = tmp_path / "waterverdeling.gpkg"
    hardlink_to = Path.hardlink_to
    other = b"behoud bestand van de gelijktijdige schrijver"

    def concurrently_created(path, staging):
        if path == target:
            path.write_bytes(other)
        hardlink_to(path, staging)

    monkeypatch.setattr(Path, "hardlink_to", concurrently_created)
    with pytest.raises(FileExistsError, match="beheerbestand of de importcontrole"):
        convert_water_supply(source, target)

    assert target.read_bytes() == other
    assert not target.with_suffix(".importcontrole.csv").exists()


def test_import_hulpprogramma_toont_paden_en_begrijpelijke_archieffout(
    tmp_path, supply_points, monkeypatch, capsys
):
    source = _write_supply(supply_points, tmp_path)
    target = tmp_path / "waterverdeling.gpkg"
    monkeypatch.setattr("sys.argv", ["import_water_supply", str(source), str(target)])

    main()

    output = capsys.readouterr().out
    assert str(target) in output
    assert str(target.with_suffix(".importcontrole.csv")) in output
    assert "beoordeel de gerichte passages en bronrollen" in output

    archive = tmp_path / "meer-bronnen.zip"
    with ZipFile(archive, "w") as zipped:
        for folder in ("eerste.gdb", "tweede.gdb"):
            zipped.writestr(f"{folder}/a00000001.gdbtable", b"")
    invalid = tmp_path / "onjuist.gpkg"
    with pytest.raises(ValueError, match=r"nieuw uitvoerbestand.*\.gpkg"):
        convert_water_supply(source, tmp_path / "onjuist.shp")
    with pytest.raises(ValueError, match="bestaande FileGDB of ZIP"):
        convert_water_supply(tmp_path / "niet-gevonden.gdb", invalid)
    monkeypatch.setattr("sys.argv", ["import_water_supply", str(archive), str(invalid)])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "precies één FileGDB" in capsys.readouterr().err
    assert not invalid.exists()


def test_oude_verdeelpunten_koppelen_alleen_aan_bestaande_punten(tmp_path):
    path = tmp_path / "historisch.gpkg"
    frame = gpd.GeoDataFrame(
        {"CODE_1": ["P9"], "FUNCTIE": ["Verdelen"], "RIBASIM": ["Doorlaat"]},
        geometry=[Point(150000, 400000)],
        crs=CRS,
    )
    pyogrio.write_dataframe(frame, path, layer="Wateraanvoersysteem")
    wrong_layer = tmp_path / "verkeerde-laag.gpkg"
    pyogrio.write_dataframe(frame, wrong_layer, layer="punten")
    with pytest.raises(ValueError, match="vereist een puntenlaag verdeelpunten"):
        read_rule_source(wrong_layer)
    first = read_rule_source(path).points.iloc[0]
    assert first.bronfunctie == "Verdelen"
    assert first.functie == "Doorlaat"
    assert first.bronlaag == "Wateraanvoersysteem"
    with closing(connect(path)) as db, db:
        db.execute(
            "CREATE TABLE verdeelregels (punt_id TEXT, in_waterloop TEXT, uit_waterloop TEXT)"
        )
        db.execute(
            "INSERT INTO gpkg_contents (table_name, data_type) VALUES ('verdeelregels', 'attributes')"
        )
        db.execute("INSERT INTO verdeelregels VALUES ('onzinnig', 'boven', 'onder')")
    with pytest.raises(ValueError, match="bij bestaande punten"):
        read_rule_source(path)
    with closing(connect(path)) as db, db:
        db.execute("UPDATE verdeelregels SET punt_id=?", (first.punt_id,))
    data = read_rule_source(path)
    assert data.points.iloc[0].punt_id == first.punt_id
    assert data.branches.iloc[0].to_dict() == {
        "punt_id": first.punt_id,
        "in_waterloop": "boven",
        "uit_waterloop": "onder",
    }


@pytest.mark.parametrize(
    ("raw", "kind", "message"),
    [("20%", "debiet", "eenheid komen niet overeen"), ("onbekend", "", "geldig getal")],
)
def test_legacy_seizoenswaarde_meldt_ongeldige_eenheid_of_waarde(raw, kind, message):
    with pytest.raises(ValueError, match=message):
        read_season_value(raw, kind)


def test_oude_beheerlagen_openen_met_zelfde_rasterfactor_en_groepsregels(tmp_path):
    package = create_management_input(tmp_path / "invoer.gpkg", scenarios=("winter",))
    _write_points(
        package,
        [{"code": "IN1", "geometry": Point(150000, 400000)}],
    )
    with closing(connect(package)) as db, db:
        db.execute("ALTER TABLE scenario ADD COLUMN rasterpad TEXT")
        db.execute(
            "UPDATE scenario SET rasterpad='relatief/belasting.tif', afvoerfactor_pct=25"
        )
        db.execute("ALTER TABLE verdeelgroepen DROP COLUMN regel")
        db.execute("ALTER TABLE verdeelgroepen ADD COLUMN verdeelwijze TEXT")
        db.execute("ALTER TABLE verdeelgroepen ADD COLUMN eenheid TEXT")
        db.executemany(
            """INSERT INTO verdeelgroepen
               (groep, scenario, aansluiting, richting, verdeelwijze, eenheid, waarde)
               VALUES ('Pand', 'winter', ?, ?, ?, ?, ?)""",
            [
                ("IN1", "In", "berekend", None, None),
                ("RWS", "Uit", "percentage", "%", 100.0),
            ],
        )
    workspace = DischargeWorkspace(Dialogs(package))

    chosen = workspace.dispatch("choose", {"kind": "distribution"})
    data = managed_input(package)

    assert chosen["requiresSupply"] is False
    scenario = data.select(chosen["choices"][0]["id"], package)
    assert scenario.raster == tmp_path / "relatief" / "belasting.tif"
    assert scenario.raster_percentage == 25
    assert [(r.kind, r.value) for r in data.group_rules] == [
        ("berekend", None),
        ("percentage", 100.0),
    ]
    with closing(connect(package)) as db, db:
        db.execute("ALTER TABLE inlaten_doorlaten RENAME COLUMN winter TO winter_bron")
        db.execute("ALTER TABLE inlaten_doorlaten RENAME COLUMN winter_bron TO WINTER")
        db.execute("UPDATE scenario SET scenario='WINTER'")
        db.execute("UPDATE verdeelgroepen SET scenario='WINTER'")
    original = package.read_bytes()
    preview = drainage_import.inspect_input(package)
    assert preview["columns"] == ["WINTER"]
    imported = drainage_import.import_input(
        package,
        preview
        | {
            "scenarios": ["winter", "eigen"],
            "mapping": [
                {"field": "WINTER", "scenario": code} for code in ("winter", "eigen")
            ],
        },
    )
    (group,) = imported["groups"]
    assert group["ins"] == ["IN1"]
    assert group["bindings"]["RWS"]["bestemming"] == "rws"
    assert group["rules"]["winter"] == group["rules"]["eigen"]
    group["rules"]["eigen"]["r"]["RWS"]["v"] = 55
    assert group["rules"]["winter"]["r"]["RWS"]["v"] == 100
    assert package.read_bytes() == original
    with closing(connect(package)) as db, db:
        db.execute("ALTER TABLE inlaten_doorlaten RENAME COLUMN WINTER TO winter_bron")
        db.execute("ALTER TABLE inlaten_doorlaten RENAME COLUMN winter_bron TO winter")
        db.execute("UPDATE scenario SET scenario='winter'")
        db.execute("UPDATE verdeelgroepen SET scenario='winter'")
    with pytest.raises(ValueError, match="Onbekend scenario.*winter"):
        data.select("verwijderd", package)

    with closing(connect(package)) as db, db:
        db.execute("UPDATE verdeelgroepen SET eenheid='m3/s' WHERE richting='Uit'")
    with pytest.raises(
        ValueError, match="Pand, aansluiting RWS.*verdeelwijze en eenheid"
    ):
        workspace.dispatch("choose", {"kind": "distribution"})


@pytest.mark.parametrize(
    ("edits", "message"),
    [
        ({"code": ""}, "Kunstwerkcode ontbreekt"),
        ({"aansluiting": "draaikolk"}, "P1: kies begin, einde"),
        ({"winter_status": "misschien"}, "P1, scenario winter: kies dicht, onbekend"),
        ({"winter_status": "dicht"}, "P1, scenario winter: laat de waarde leeg"),
        ({"functie": "pomp"}, "P1, scenario winter: gebruik als functie"),
        (
            {"functie": "externe aanvoer"},
            "P1, scenario winter: geef een passende eenheid",
        ),
    ],
)
def test_invoerfouten_noemen_het_te_herstellen_kunstwerk(tmp_path, edits, message):
    package = create_management_input(tmp_path / "bewerkte-invoer.gpkg")
    point = {
        "code": "P1",
        "functie": "verdelen",
        "eenheid": "%",
        "geometry": Point(150000, 400000),
        "winter": 25.0,
    }
    _write_points(package, [point | edits])
    workspace = DischargeWorkspace(Dialogs(package))

    with pytest.raises(ValueError, match=message):
        workspace.dispatch("choose", {"kind": "distribution"})


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (
            {"selection": {"onbekend": "winter"}},
            "Onbekende historische scenario.*onbekend",
        ),
        (
            {"connection_names": {"onbekend": "uitlaat"}},
            "Onbekende historische aansluitingen",
        ),
        ({"replace_point_rules": {"P1": "gewijzigd"}}, "Geen overlappende.*P1"),
    ],
)
def test_migratie_weigert_dubieuze_keuzes_zonder_de_bron_te_bewerken(
    tmp_path, options, message
):
    source = create_example_distribution(tmp_path / "oude-regels.gpkg")
    original = source.read_bytes()
    target = tmp_path / "migratie.gpkg"

    with pytest.raises(ValueError, match=message):
        migrate_management_input(source, target, **options)

    assert source.read_bytes() == original
    assert not target.exists()
    assert not target.with_suffix(".migratie.json").exists()
