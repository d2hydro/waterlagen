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
