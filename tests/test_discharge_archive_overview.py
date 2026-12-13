import json
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from shutil import copytree
from sqlite3 import connect

import geopandas as gpd
import pytest
import test_afwateringseenheden_upstream
from afwateringseenheden.discharge_project_data import (
    comparison_data,
    native_selection,
    overview_data,
)
from afwateringseenheden.management_input import (
    create_management_input,
    write_management_metadata,
)

completed_run = test_afwateringseenheden_upstream.completed_run
RUN_IDENTITY = "test|basis|2026-01-01"
AREA = {10: 1.0, 20: 2.0, 30: 3.0, 40: 4.0, 50: 5.0, 60: 6.0}


def _save_scenario(directory: Path, **metadata: object) -> Path:
    directory.mkdir()
    (directory / "scenario.json").write_text(
        json.dumps({"status": "compleet", **metadata}), encoding="utf-8-sig"
    )
    area = directory / "afvoerkaart.gpkg"
    with closing(connect(area)) as db, db:
        db.execute("CREATE TABLE debieten (segment_id INTEGER, oppervlak_ha REAL)")
        db.executemany("INSERT INTO debieten VALUES (?, ?)", AREA.items())
    return area


def _save_passages(area: Path, passages: list[tuple[int, int]]) -> None:
    with closing(connect(area.with_name("controle.gpkg"))) as db, db:
        db.execute("CREATE TABLE actieve_passages (van_segment, naar_segment)")
        db.executemany("INSERT INTO actieve_passages VALUES (?, ?)", passages)


@pytest.fixture
def base_with_stuw(completed_run: Path) -> Path:
    waters = completed_run / "watersysteem.gpkg"
    links = gpd.read_file(waters, layer="hydroobject_verbinding")
    links["objecttype"] = links.kunstwerk_bron_id.notna().map({True: "Stuw", False: ""})
    links.to_file(waters, layer="hydroobject_verbinding", index=False)
    return completed_run


def test_overzicht_gebruikt_bewaarde_route_ook_als_die_afwijkt_van_basis(
    tmp_path, base_with_stuw
):
    area = _save_scenario(
        tmp_path / "editie",
        basisrun="../basis",
        bronrun=RUN_IDENTITY,
        scenario="zomer_hoogwater",
    )
    # De bewaarde route slaat segment 20 over en loopt via een virtueel groepsknooppunt.
    _save_passages(area, [(10, 30), (30, -1), (-1, 50), (50, 60)])
    overview = overview_data([area])
    (scenario,) = overview["scenarios"]
    assert overview["base"] == str(base_with_stuw)
    assert scenario["name"] == "zomer"
    assert overview["goals"] == {"38.stuw.1": [50]}
    assert scenario["stored_routes"] is True

    selection = native_selection(overview)
    stuw = selection["goals"]["38.stuw.1"]
    summer = selection["scenarios"]["zomer"]
    assert set(summer["membership"]) == {10, 30, 50}
    assert summer["stats"][stuw] == {
        "status": "berekend",
        "oppervlak_ha": 9.0,
        "aantal_segmenten": 3,
    }


def test_overzicht_reconstrueert_legacy_routes_maar_laat_doeloppervlak_ontbreken(
    tmp_path, base_with_stuw
):
    area = _save_scenario(tmp_path / "historisch", basisrun="../basis")
    with closing(connect(area.with_name("controle.gpkg"))) as db, db:
        db.executescript(
            """
            CREATE TABLE geblokkeerde_passages (van_segment, naar_segment);
            INSERT INTO geblokkeerde_passages VALUES (10, 20);
            CREATE TABLE verdeelrelaties (van_segment, naar_segment, grensbestemming);
            INSERT INTO verdeelrelaties VALUES (10, 50, 0), (40, 50, 1);
            CREATE TABLE koppelingen_waterverdeling
                (segment_id, naar_segment, grensbestemming);
            INSERT INTO koppelingen_waterverdeling VALUES (20, 50, 1);
            """
        )
    overview = overview_data([area], basisrun=base_with_stuw)
    (scenario,) = overview["scenarios"]
    assert scenario["stored_routes"] is False
    assert scenario["parents"] == {30: [10], 40: [20, 30], 50: [10, 30], 60: [50]}
    selection = native_selection(overview)
    stuw = selection["goals"]["38.stuw.1"]
    assert selection["scenarios"]["historisch"]["stats"][stuw] == {
        "status": "ontbreekt",
        "oppervlak_ha": None,
        "aantal_segmenten": None,
    }


@pytest.mark.parametrize("schema", ["historisch", "beheer"])
def test_overzicht_gebruikt_alleen_het_vastgelegde_beheerscenario(tmp_path, schema):
    folder = tmp_path / "editie"
    area = _save_scenario(
        folder,
        beheerscenario={
            "code": "zomer",
            "naam": "Zomer bij hoogwater",
            "scenarioid": "s1",
        },
        bestanden={"waterverdeling": {"naam": "invoer.gpkg"}},
    )
    saved = folder / "invoer.gpkg"
    if schema == "historisch":
        with closing(connect(saved)) as db, db:
            db.execute("CREATE TABLE scenario (code TEXT, scenarioid TEXT)")
            db.execute("INSERT INTO scenario VALUES ('zomer', 's1')")
    else:
        create_management_input(saved, scenarios=("zomer",))
        with closing(connect(saved)) as db, db:
            write_management_metadata(db, {"scenarios": {"1": "s1"}})
    (scenario,) = overview_data([area])["scenarios"]
    assert (scenario["input_code"], scenario["name"], scenario["id"]) == (
        "zomer",
        "Zomer bij hoogwater",
        "s1",
    )
    assert scenario["snapshot"] == str(saved)

    manifest = folder / "scenario.json"
    changed = json.loads(manifest.read_text(encoding="utf-8-sig"))
    changed["beheerscenario"]["scenarioid"] = "s2"
    manifest.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(ValueError, match="Scenario.*zomer"):
        overview_data([area])


def test_overzicht_controleert_het_bewaarde_raster_tegen_het_manifest(tmp_path):
    payload = b"bevroren afvoerbelasting"
    checksum = sha256(payload).hexdigest()
    area = _save_scenario(
        tmp_path / "editie",
        bestanden={"raster": {"naam": "belasting.tif", "sha256": checksum}},
    )
    raster = area.with_name("belasting.tif")
    with pytest.raises(ValueError, match="Ontbrekende scenariobron: .*belasting.tif"):
        overview_data([area])
    raster.write_bytes(payload)
    (scenario,) = overview_data([area])["scenarios"]
    assert (scenario["raster"], scenario["raster_sha"]) == (str(raster), checksum)
    raster.write_bytes(b"later gewijzigde belasting")
    with pytest.raises(ValueError, match="wijkt af van het manifest: .*belasting.tif"):
        overview_data([area])


def test_overzicht_controleert_voltooiing_naam_en_herkomst(tmp_path, completed_run):
    with pytest.raises(ValueError, match="ten minste"):
        overview_data([])
    unfinished = _save_scenario(tmp_path / "bezig", status="bezig")
    with pytest.raises(ValueError, match="nog niet compleet: bezig"):
        overview_data([unfinished])

    first = _save_scenario(tmp_path / "editie1", scenario="zomer")
    second = _save_scenario(tmp_path / "editie2", scenario="zomer")
    with pytest.raises(ValueError, match="dubbele scenarionamen"):
        overview_data([first, second])
    based = _save_scenario(
        tmp_path / "met-basis", basisrun="../basis", bronrun="gewijzigd"
    )
    with pytest.raises(ValueError, match="dezelfde basisrun"):
        overview_data([first, based])
    with pytest.raises(ValueError, match="met-basis: .*andere basisrun"):
        overview_data([based])
    with pytest.raises(ValueError, match="andere basisrun"):
        overview_data([based], basisrun=tmp_path)


def test_basisvergelijking_vergelijkt_dezelfde_geometrie_met_eigen_routes(
    tmp_path, base_with_stuw
):
    other_base = tmp_path / "dicht"
    copytree(base_with_stuw, other_base)
    manifest = other_base / "run.json"
    metadata = json.loads(manifest.read_text(encoding="utf-8"))
    metadata["run_id"] = "dicht"
    manifest.write_text(json.dumps(metadata), encoding="utf-8")
    summer = _save_scenario(
        tmp_path / "zomer", basisrun="../basis", bronrun=RUN_IDENTITY
    )
    winter = _save_scenario(
        tmp_path / "winter", basisrun="../dicht", bronrun="test|dicht|2026-01-01"
    )
    _save_passages(summer, [(10, 20), (20, 50)])
    with pytest.raises(ValueError, match="opgeslagen scenarioroutes"):
        comparison_data([summer, winter], other_base)
    _save_passages(winter, [(30, 50)])
    combined = comparison_data([summer, winter], other_base)
    assert combined["reference_identity"] == "test|dicht|2026-01-01"
    selection = native_selection(combined)
    stuw = selection["goals"]["38.stuw.1"]
    assert selection["scenarios"]["zomer"]["stats"][stuw]["oppervlak_ha"] == 8.0
    assert selection["scenarios"]["winter"]["stats"][stuw]["oppervlak_ha"] == 8.0
    assert set(selection["scenarios"]["zomer"]["membership"]) == {10, 20, 50}
    assert set(selection["scenarios"]["winter"]["membership"]) == {30, 50}

    with pytest.raises(ValueError, match="Kies als kaartbasis de basisrun"):
        comparison_data([summer, winter], tmp_path)
    with closing(connect(winter)) as db, db:
        db.execute("UPDATE debieten SET oppervlak_ha = 9 WHERE segment_id = 50")
    with pytest.raises(ValueError, match="lokale oppervlakten verschillen"):
        comparison_data([summer, winter], other_base)
    with closing(connect(winter)) as db, db:
        db.execute("UPDATE debieten SET oppervlak_ha = 5 WHERE segment_id = 50")
    waters = other_base / "watersysteem.gpkg"
    layer = "hydroobject_segment"
    lines = gpd.read_file(waters, layer=layer)
    # Extra vormpunten veranderen de bewaarde geometrie zonder de eindknopen te wijzigen.
    index = lines.index[lines.segment_id == 10][0]
    lines.at[index, "geometry"] = lines.at[index, "geometry"].segmentize(0.5)
    lines.to_file(waters, layer=layer, index=False)
    with pytest.raises(
        ValueError, match="fysieke basis verschilt in watersysteem.gpkg"
    ):
        comparison_data([summer, winter], other_base)
