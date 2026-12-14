"""Toets scenariofuncties en behoud van rijkswaterinlaten in de Runmaker."""

import importlib
import sqlite3
from contextlib import closing

import pytest

pytest.importorskip("afwateringseenheden")
import test_runscript_browser  # noqa: E402, F401

drainage_input = importlib.import_module("runscript_tool_tests.drainage_input")


def point(code, function, rules, *, kind="doorlaat"):
    return {
        "code": code,
        "klass": kind,
        "functie": function,
        "eenheid": "m3/s",
        "xy": [5.5, 51.5],
        "aansl": "begin",
        "van": "",
        "naar": "",
        "vals": rules,
    }


def test_three_point_rules_are_stored_as_default_and_overrides(tmp_path):
    target = tmp_path / "regels.gpkg"
    drainage_input.save_input(
        target,
        {
            "scenarios": [
                {"code": code, "factor": 100}
                for code in ("zomer", "winter", "zomer_droog")
            ],
            "points": [
                point(
                    "ST123",
                    "verdelen",
                    {
                        "zomer": {"v": 40, "functie": "verdelen", "eenheid": "%"},
                        "winter": {"v": 2, "functie": "begrenzen", "eenheid": "m3/s"},
                        "zomer_droog": {
                            "v": 0.3,
                            "functie": "externe aanvoer",
                            "eenheid": "m3/s",
                        },
                    },
                )
            ],
            "groups": [],
        },
    )
    restored = drainage_input.read_input(target)["points"][0]
    assert (restored["functie"], restored["eenheid"]) == ("verdelen", "%")
    assert restored["aansl"] == "begin"
    assert restored["vals"]["zomer"] == {"v": 40.0, "status": ""}
    with closing(sqlite3.connect(target)) as db:
        assert db.execute(
            "SELECT winter_functie, winter_eenheid, zomer_droog_functie, "
            "zomer_droog_eenheid FROM inlaten_doorlaten"
        ).fetchone() == ("begrenzen", "m³/s", "externe aanvoer", "m³/s")
    data = drainage_input.managed_input(target)
    assert {(r.scenario, r.function, r.kind, r.value) for r in data.point_rules} == {
        ("zomer", "verdelen", "percentage", 40),
        ("winter", "begrenzen", "maximum", 2),
        ("zomer_droog", "externe aanvoer", "debiet", 0.3),
    }


def test_scenario_kettinghernoeming_bewaart_identiteit_en_regels(tmp_path):
    import json
    from afwateringseenheden.management_input import METADATA_URI, _read_metadata

    source, target = tmp_path / "bron.gpkg", tmp_path / "bewerkt.gpkg"
    drainage_input.save_input(
        source,
        {
            "scenarios": [{"code": "a", "factor": 10}, {"code": "b", "factor": 20}],
            "points": [
                point(
                    "ST1",
                    "verdelen",
                    {
                        "a": {"v": 40, "functie": "verdelen", "eenheid": "%"},
                        "b": {"v": 2, "functie": "begrenzen", "eenheid": "m3/s"},
                    },
                )
            ],
            "groups": [],
        },
    )
    with closing(sqlite3.connect(source)) as db, db:
        meta = _read_metadata(db)
        rows = dict(db.execute("SELECT scenario, fid FROM scenario"))
        meta["scenarionamen"] = {str(fid): code for code, fid in rows.items()}
        meta["scenarionamen"][str(rows["b"])] = "oude_b"
        for code in rows:
            meta["punten"]["ST1"]["overrides"][code]["bronregel"] = "bron-" + code
        db.execute(
            "UPDATE gpkg_metadata SET metadata=? WHERE md_standard_uri=?",
            (json.dumps(meta), METADATA_URI),
        )
    source_bytes = source.read_bytes()
    source_ids = drainage_input.managed_input(source).scenarios.scenarioid.to_dict()
    run = drainage_input.read_input(source) | {"source": str(source)}
    names = {"a": "b", "b": "c"}
    for scenario in run["scenarios"]:
        scenario["code"] = names[scenario["original"]]
    cells = run["points"][0]["vals"]
    run["points"][0]["vals"] = {names[code]: cell for code, cell in cells.items()}
    drainage_input.save_input(target, run)
    reopened = drainage_input.read_input(target)
    assert [(s["code"], s["factor"]) for s in reopened["scenarios"]] == [
        ("b", 10),
        ("c", 20),
    ]
    assert reopened["points"][0]["vals"] == run["points"][0]["vals"]
    assert drainage_input.managed_input(target).scenarios.scenarioid.to_dict() == {
        names[code]: identifier for code, identifier in source_ids.items()
    }
    with closing(sqlite3.connect(target)) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(inlaten_doorlaten)")}
        assert not {"a", "a_functie", "a_eenheid", "b_functie", "b_eenheid"} & columns
        assert {"b", "c", "c_functie", "c_eenheid"} <= columns
        overrides = _read_metadata(db)["punten"]["ST1"]["overrides"]
        assert {k: v["bronregel"] for k, v in overrides.items()} == {
            "b": "bron-a",
            "c": "bron-b",
        }
    assert source.read_bytes() == source_bytes


def test_existing_rijkswaterinlaat_remains_identical_without_a_rule_edit(tmp_path):
    source = tmp_path / "bron.gpkg"
    target = tmp_path / "bewerkt.gpkg"
    drainage_input.save_input(
        source,
        {
            "scenarios": [{"code": "zomer", "factor": 100}],
            "points": [
                point("IN-1", "rijkswaterinlaat", {"zomer": {"v": 1.5}}, kind="inlaat")
            ],
            "groups": [],
        },
    )
    loaded = drainage_input.read_input(source) | {"source": str(source)}
    drainage_input.save_input(target, loaded)
    with (
        closing(sqlite3.connect(source)) as old,
        closing(sqlite3.connect(target)) as new,
    ):
        sql = "SELECT * FROM inlaten_doorlaten WHERE code = 'IN-1'"
        assert old.execute(sql).fetchone() == new.execute(sql).fetchone()
    assert (
        drainage_input.managed_input(target).point_rules[0].function
        == "rijkswaterinlaat"
    )


def test_kettinghernoeming_bewaart_het_juiste_bronrecord(tmp_path):
    import json
    from afwateringseenheden.management_input import METADATA_URI, _read_metadata

    source = tmp_path / "bron.gpkg"
    target = tmp_path / "bewerkt.gpkg"
    drainage_input.save_input(
        source,
        {
            "scenarios": [{"code": "zomer", "factor": 100}],
            "groups": [],
            "points": [
                point(code, "inlaten", {"zomer": {"v": v}}, kind="inlaat")
                for code, v in (("A", 0.1), ("B", 0.2))
            ],
        },
    )
    with closing(sqlite3.connect(source)) as db, db:
        meta = _read_metadata(db)
        for code in ("A", "B"):
            meta["punten"][code]["bronrecord"] = "bron-" + code
        db.execute(
            "UPDATE gpkg_metadata SET metadata=? WHERE md_standard_uri=?",
            (json.dumps(meta), METADATA_URI),
        )
    run = drainage_input.read_input(source) | {"source": str(source)}
    for entry in run["points"]:
        entry["code"] = {"A": "B", "B": "C"}[entry["original"]]
    drainage_input.save_input(target, run)
    with closing(sqlite3.connect(target)) as db:
        saved = _read_metadata(db)["punten"]
        assert {k: v["bronrecord"] for k, v in saved.items()} == {
            "B": "bron-A",
            "C": "bron-B",
        }
    assert {
        p["code"]: p["vals"]["zomer"]["v"]
        for p in drainage_input.read_input(target)["points"]
    } == {"B": 0.1, "C": 0.2}


@pytest.mark.parametrize("numeric", [False, True])
def test_broncodes_met_spaties_of_getallen_bewerken_en_verwijderen(tmp_path, numeric):
    from osgeo import ogr

    source, target = tmp_path / "bron.gpkg", tmp_path / "bewerkt.gpkg"
    drainage_input.save_input(
        source,
        {
            "scenarios": [{"code": "zomer", "factor": 5}],
            "groups": [],
            "points": [
                point(code, "inlaten", {}, kind="inlaat") for code in ("10", "20")
            ],
        },
    )
    with ogr.Open(str(source), update=1) as ds:
        layer = ds.GetLayerByName("inlaten_doorlaten")
        if numeric:
            assert (
                layer.AlterFieldDefn(
                    layer.FindFieldIndex("code", True),
                    ogr.FieldDefn("code", ogr.OFTInteger),
                    ogr.ALTER_TYPE_FLAG,
                )
                == 0
            )
        else:
            for feature in layer:
                feature.SetField("code", feature.GetField("code") + " ")
                layer.SetFeature(feature)
    run = drainage_input.read_input(source) | {
        "source": str(source),
        "removedPointCodes": ["20"],
    }
    run["points"] = [p for p in run["points"] if p["code"] == "10"]
    run["points"][0]["code"] = "IN-10"
    drainage_input.save_input(target, run)
    assert [p["code"] for p in drainage_input.read_input(target)["points"]] == ["IN-10"]


@pytest.mark.parametrize("both_off", [False, True])
def test_inactieve_verdeelregels_bewaard_tot_herinschakelen(tmp_path, both_off):
    source, target = tmp_path / "uit.gpkg", tmp_path / "aan.gpkg"
    section = {
        "active": False,
        "in": {"IN": {"regel": "%", "v": 0}},
        "r": {"RWS": {"regel": "max", "v": 2, "prio": 1}},
    }
    run = {
        "scenarios": [{"code": code, "factor": 100} for code in ("zomer", "winter")],
        "points": [point("IN", "inlaten", {}, kind="inlaat")],
        "groups": [
            {
                "name": "Kanaal",
                "ins": ["IN"],
                "outs": ["RWS"],
                "xy": [5.51, 51.5],
                "pos": {"RWS": [5.515, 51.5]},
                "bindings": {"RWS": {"bestemming": "rws"}},
                "rules": {
                    "zomer": section,
                    "winter": section | {"active": not both_off},
                },
            }
        ],
    }
    drainage_input.save_input(source, run)
    data = drainage_input.managed_input(source)
    assert {r.scenario for r in data.group_rules} == (set() if both_off else {"winter"})
    restored = drainage_input.read_input(source) | {"source": str(source)}
    (g,) = restored["groups"]
    assert g["name"] == "Kanaal" and g["rules"]["zomer"] == section
    assert g["xy"] == pytest.approx([5.51, 51.5], abs=1e-8)
    assert g["pos"]["RWS"] == pytest.approx([5.515, 51.5], abs=1e-8)
    g["rules"]["zomer"]["active"] = True
    drainage_input.save_input(target, restored)
    rules = [
        r
        for r in drainage_input.managed_input(target).group_rules
        if r.scenario == "zomer"
    ]
    assert [(r.direction, r.kind, r.value) for r in rules] == [
        ("in", "percentage", 0),
        ("uit", "maximum", 2),
    ]


def test_aansluiting_alleen_in_uitgezet_seizoen_blijft_weg_in_actief_seizoen(tmp_path):
    source, target = tmp_path / "bron.gpkg", tmp_path / "kopie.gpkg"
    group = {
        "name": "Beek",
        "ins": ["IN"],
        "outs": ["RWS", "UIT"],
        "pos": {},
        "xy": [5.5, 51.5],
        "rules": {
            "zomer": {"active": False, "r": {"UIT": {"regel": "m3/s", "v": 1}}},
            "winter": {"active": True, "r": {"RWS": {"regel": "restant"}}},
        },
        "skip": {"winter": ["UIT"]},
        "bindings": {"RWS": {"bestemming": "rws"}},
    }
    drainage_input.save_input(
        source,
        {
            "scenarios": [{"code": s, "factor": 100} for s in ("zomer", "winter")],
            "groups": [group],
            "points": [
                point("IN", "inlaten", {}, kind="inlaat"),
                point("UIT", "inlaten", {}, kind="uitlaat"),
            ],
        },
    )
    run = drainage_input.read_input(source) | {"source": str(source)}
    assert run["groups"][0]["skip"]["winter"] == ["UIT"]
    drainage_input.save_input(target, run)
    assert (
        drainage_input.managed_input(target).group_rules
        == drainage_input.managed_input(source).group_rules
    )
