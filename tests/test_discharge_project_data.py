"""Toets native stuwselecties uit bewaarde gerichte routes."""

from contextlib import closing
from sqlite3 import connect

from afwateringseenheden.discharge_project_data import native_selection


def _scenario(code, parents, *, stored=True):
    return {
        "code": code,
        "name": code,
        "parents": parents,
        "hectares": {1: 1.0, 2: 2.0, 3: 3.0, 4: 4.0, 5: 5.0, 6: 6.0},
        "run_identity": "basis",
        "stored_routes": stored,
    }


def _selected(result, scenario, goal):
    identifier = result["goals"][goal]
    selection = result["scenarios"][scenario]
    return {
        segment
        for segment, packed in selection["membership"].items()
        if f",{identifier}," in packed
    }, selection["stats"][identifier]


def test_selectie_volgt_alleen_werkelijke_ouders_ook_bij_lus_en_omleiding():
    # Segmenten 5 en 6 blijven op hun eigen streng. -1 is een virtueel groepsknooppunt.
    data = {
        "goals": {"stuw-a": [3], "alias-a": [3, 3], "stuw-b": [6], "gemengd": [2, 6]},
        "scenarios": [
            _scenario("zomer", {3: [-1, 2], -1: [1, 4], 4: [2], 2: [4, 1], 6: [5]}),
            _scenario("winter", {3: [2], 6: [5]}),
        ],
    }
    selection = native_selection(data)
    assert selection["goals"]["stuw-a"] == selection["goals"]["alias-a"]
    assert _selected(selection, "zomer", "stuw-a") == (
        {1, 2, 3, 4},
        {"status": "berekend", "oppervlak_ha": 10.0, "aantal_segmenten": 4},
    )
    assert _selected(selection, "zomer", "gemengd")[0] == {1, 2, 4, 5, 6}
    assert _selected(selection, "zomer", "stuw-b")[0] == {5, 6}
    assert _selected(selection, "winter", "stuw-a")[0] == {2, 3}
    assert -1 not in selection["scenarios"]["zomer"]["membership"]


def test_leeg_doel_ontbrekende_route_en_lokaal_vlak_zonder_ouders_zijn_verschillend():
    data = {
        "goals": {"leeg": [], "fysiek": [3], "onbekend": [99]},
        "scenarios": [
            _scenario("bekend", {}),
            _scenario("historisch", {3: [2]}, stored=False),
        ],
    }
    result = native_selection(data)
    assert _selected(result, "bekend", "leeg") == (
        set(),
        {"status": "leeg", "oppervlak_ha": 0.0, "aantal_segmenten": 0},
    )
    assert _selected(result, "bekend", "fysiek")[0] == {3}
    missing = (
        set(),
        {"status": "ontbreekt", "oppervlak_ha": None, "aantal_segmenten": None},
    )
    assert _selected(result, "bekend", "onbekend") == missing
    assert _selected(result, "historisch", "fysiek") == missing


def test_bewaarde_doelsegmenten_vervangen_geometrische_afleiding_en_delen_aliassen(
    tmp_path,
):
    reference = tmp_path / "afvoergebied.gpkg"
    with closing(connect(reference)) as db, db:
        db.execute(
            "CREATE TABLE doelen (doel_id TEXT, nen3610id TEXT, segment_id INTEGER, heel_segment INTEGER, bronrun TEXT)"
        )
        db.executemany(
            "INSERT INTO doelen VALUES (?, ?, ?, ?, 'basis')",
            [
                ("a", "NL.WBHCODE.38.Stuw.A", 3, 1),
                ("a", "NL.WBHCODE.38.Stuw.A", 5, 1),
                ("eigen", None, 2, 1),
                ("kort", "NL.WBHCODE.38.Stuw.Kort", 2, 0),
                ("dubbel-1", "NL.WBHCODE.38.Stuw.Dubbel", 1, 1),
                ("dubbel-2", "NL.WBHCODE.38.Stuw.Dubbel", 2, 1),
            ],
        )
    data = {
        "goals": {"38.stuw.a": [6], "38.stuw.kort": [2], "38.stuw.dubbel": [1]},
        "scenarios": [_scenario("zomer", {3: [1], 5: [4], 6: [2]})],
    }
    result = native_selection(data, reference)
    assert result["goals"]["38.stuw.a"] == result["goals"]["NL.WBHCODE.38.Stuw.A"]
    assert _selected(result, "zomer", "38.stuw.a")[0] == {1, 3, 4, 5}
    assert _selected(result, "zomer", "doel:eigen")[0] == {2}
    assert _selected(result, "zomer", "38.stuw.kort")[1]["status"] == "ontbreekt"
    assert _selected(result, "zomer", "38.stuw.dubbel")[1]["status"] == "ontbreekt"
    data["scenarios"][0]["run_identity"] = "andere basis"
    assert _selected(native_selection(data, reference), "zomer", "38.stuw.a")[0] == {
        2,
        6,
    }
