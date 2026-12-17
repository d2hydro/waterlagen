"""Controleer dat het kaartformulier dezelfde Waterlagen-invoer bewaart en uitvoert."""

import importlib
import json
import shutil
import tomllib
from pathlib import Path
from unittest.mock import Mock

import geopandas as gpd
import pytest
from shapely.geometry import Point

pytest.importorskip("afwateringseenheden")
from test_afwateringseenheden_upstream import completed_run as completed_run
from test_afwateringseenheden_watersysteem import standalone_model as standalone_model
from test_runscript_browser import app

drainage_design = importlib.import_module("runscript_tool_tests.drainage_design")
drainage_input = importlib.import_module("runscript_tool_tests.drainage_input")


def test_runmap_geeft_pad_als_windows_openen_weigert(tmp_path, monkeypatch):
    store = Mock(processed_data_dir=tmp_path)
    monkeypatch.setattr(drainage_design, "DataStore", lambda: store)
    folder = tmp_path / "run"
    folder.mkdir()
    startfile = Mock(side_effect=PermissionError)
    monkeypatch.setattr(drainage_design.os, "startfile", startfile, raising=False)

    result = drainage_design.dispatch(Mock(), "open-run-folder", {"path": str(folder)})

    startfile.assert_called_once_with(folder)
    assert result == {"folder_path": str(folder)}


def test_scenario_selectie_blijft_bewaard_en_alleen_uitvoerbare_belastingen_draaien(
    tmp_path, monkeypatch
):
    from tools.runscript_maken.drainage_runfile import encode_form, read_form_bytes

    bases = tmp_path / "basis"
    bases.mkdir()
    (bases / "run.json").write_text(
        '{"dataset":"afwateringseenheden","status":"complete"}', encoding="utf-8"
    )
    monkeypatch.setattr(drainage_design, "_drainage_environment", lambda _: ())
    app_stub = Mock(project=tmp_path)
    run = {
        "basis": str(bases),
        "name": "scenario-test",
        "groups": [{"rules": {"winter": {"active": False, "r": {}}}}],
        "points": [{"klass": "doorlaat", "vals": {"winter": {"v": 20}}}],
        "wvSaved": True,
        "analyses": {
            "upstream": True,
            "upstreamTargets": "alle-stuwen",
            "scenario": "winter",
            "withLines": False,
            "withSub": False,
        },
        "scenarios": [
            {
                "code": "zomer_droog",
                "available": True,
                "calc": True,
                "factor": 5,
                "load": {"type": "vast", "mmd": 0.1, "file": "bewaard.tif"},
            },
            {
                "code": "winter",
                "available": False,
                "calc": True,
                "factor": 100,
                "load": {"type": "vast", "mmd": 6},
            },
            {
                "code": "zomer",
                "available": True,
                "calc": True,
                "factor": 16.67,
                "load": {"type": "kaart", "mmd": 1, "file": str(tmp_path / "weg.tif")},
            },
            {
                "code": "inlaten_dicht",
                "available": True,
                "calc": True,
                "factor": 100,
                "load": {"type": "vast", "mmd": 6},
            },
        ],
        "discharge": {"replay": [], "qgis": False, "references": False, "root": ""},
    }
    form = read_form_bytes(encode_form({"run": run, "when": "analyse"}))
    assert form["run"] == run
    source = tmp_path / "waterverdeling.gpkg"
    source.touch()
    form["run"]["source"] = str(source)
    outputs = drainage_design.AnalysisOutputs()
    commands = drainage_design._commands(app_stub, form, outputs=outputs)
    assert not any("bovenstrooms" in command for command in commands)
    cards = [command for command in commands if "afvoerkaart --" in command]
    assert len(cards) == 1
    assert "--kies-scenario zomer_droog" in cards[0]
    assert str(bases / "stationaire_afvoer" / "zomer_droog.gpkg") in cards[0]
    assert "--mm-per-dag 0.1" in cards[0]
    assert "--rasterpercentage" not in cards[0]
    assert "--waterverdeling" in cards[0]
    assert outputs.skipped_scenarios == {
        "zomer": f"Het afvoerraster ontbreekt: {tmp_path / 'weg.tif'}."
    }
    for item in form["run"]["scenarios"]:
        item["available"] = False
    with pytest.raises(
        ValueError, match="beschikbaar scenario voor Afwateringsgebieden"
    ):
        drainage_design._commands(app_stub, form)
    assert form["run"]["analyses"]["scenario"] == "winter"

    # Een oude archiefkeuze mag bij openen of export geen stilzwijgende herhaling starten.
    form["run"]["discharge"]["replay"] = ["afvoerkaart/winter", "afvoerkaart/oud"]
    with pytest.raises(ValueError, match="afvoerkaart --opnieuw"):
        drainage_design._commands(app_stub, form)

    form["run"]["discharge"]["replay"] = []
    winter = form["run"]["scenarios"][1]
    winter["available"] = True
    winter["load"]["mmd"] = 2.5
    form["run"]["analyses"]["inlets"] = "allebei"
    resumed = drainage_design._commands(app_stub, form)
    (area,) = (command for command in resumed if "bovenstrooms" in command)
    assert "--kies-scenario winter --waterverdeling" in area
    assert "--zonder-inlaten" not in area
    (card,) = (
        command
        for command in resumed
        if "afvoerkaart" in command and "--kies-scenario winter" in command
    )
    assert str(bases / "stationaire_afvoer" / "winter.gpkg") in card
    assert "--waterverdeling" in card
    assert any("--mm-per-dag 2.5" in command for command in resumed)


@pytest.mark.parametrize("kind", ["inlaat", "doorlaat", "uitlaat"])
def test_punt_en_scenario_opnieuw_openen(tmp_path, kind):
    target = tmp_path / "verdeling.gpkg"
    point = {
        "code": "IN1",
        "klass": kind,
        "functie": "inlaten",
        "eenheid": "m3/s",
        "xy": [5.5, 51.5],
        "aansl": "passage",
        "van": "",
        "naar": "",
        "vals": {"winter": {"v": 0.0}},
    }
    run = {
        "scenarios": [
            {"code": "zomer", "factor": 5},
            {"code": "winter", "factor": 100},
        ],
        "points": [point],
        "groups": [],
    }
    drainage_input.save_input(target, run)
    first = drainage_input.read_input(target)
    assert first["points"][0]["klass"] == kind
    assert first["points"][0]["vals"] == {
        "zomer": {"v": None, "status": ""},
        "winter": {"v": 0.0, "status": ""},
    }
    assert [s["factor"] for s in first["scenarios"]] == [5, 100]
    other = tmp_path / "bewerkt.gpkg"
    first["points"][0]["vals"]["zomer"]["v"] = 0.5
    drainage_input.save_input(other, first | {"source": str(target)})
    assert drainage_input.read_input(other)["points"][0]["vals"]["zomer"]["v"] == 0.5
    assert drainage_input.read_input(target)["points"][0]["vals"]["zomer"]["v"] is None

    removed = tmp_path / "zonder-punt.gpkg"
    drainage_input.save_input(
        removed,
        first | {"source": str(target), "points": [], "removedPointCodes": ["IN1"]},
    )
    assert drainage_input.read_input(removed)["points"] == []
    assert drainage_input.read_input(target)["points"][0]["code"] == "IN1"


def test_bestaande_basis_genereert_analyse_en_heropent_script(tmp_path, monkeypatch):
    basis = tmp_path / "basis"
    basis.mkdir()
    (basis / "run.json").write_text(
        '{"dataset":"afwateringseenheden","status":"complete"}'
    )
    dialogs = Mock()
    dialogs.open.return_value = dialogs.save.return_value = tmp_path / "analyse.bat"
    application = app.RunApplication(tmp_path, dialogs)
    run = {
        "basis": str(basis),
        "name": "analyse",
        "groups": [],
        "points": [],
        "analyses": {
            "upstream": True,
            "upstreamTargets": "alle-stuwen",
            "noInlets": True,
            "withSub": False,
            "withLines": True,
        },
        "scenarios": [
            {
                "code": "zomer",
                "calc": True,
                "load": {"type": "vast", "mmd": 2},
                "factor": 5,
            }
        ],
        "discharge": {"replay": [], "qgis": True, "accept": False, "root": ""},
    }
    form = {"run": run, "production": {}, "when": "analyse"}
    result = drainage_design.dispatch(application, "preview", form)
    preview = result["script"]
    assert "pixi run --locked afvoerkaart" in result["commands"]
    assert ":afvoerkaart_bezet" not in preview
    assert "--bestaande-run" in preview
    assert "stationaire_afvoer" in preview
    preview = result["steps"]
    assert "--zonder-kortste-lusroute" not in preview
    legacy = run | {"discharge": run["discharge"] | {"shortestLoopRoute": False}}
    assert (
        "--zonder-kortste-lusroute"
        in drainage_design.dispatch(application, "preview", form | {"run": legacy})[
            "steps"
        ]
    )
    assert "--mm-per-dag 2.0" in preview
    management = tmp_path / "management"
    monkeypatch.setattr(
        drainage_design,
        "DataStore",
        lambda: Mock(processed_data_dir=management),
    )
    dirty = run | {"points": [{"klass": "inlaat"}], "wvSaved": False}
    draft = drainage_design.dispatch(application, "preview", form | {"run": dirty})
    assert "afwateringseenheden" in draft["steps"]
    assert "waterverdeling.gpkg" in draft["steps"]
    assert not management.exists()
    dialogs.save.assert_not_called()
    raster = tmp_path / "kaarten met afvoer" / "specifieke_afvoer.tif"
    raster.parent.mkdir()
    from rasterio.shutil import copy as copy_raster
    from test_discharge import _raster

    _raster(raster, [[1, 2], [3, 4]])
    dialogs.open.return_value = raster
    assert drainage_design.dispatch(application, "choose", {"kind": "raster"}) == {
        "path": str(raster)
    }
    dialogs.open.assert_called_with("Bestand kiezen", "*.tif *.tiff")
    dialogs.open.return_value = dialogs.save.return_value
    scenario = run["scenarios"][0] | {
        "code": "nieuwe_zomer",
        "out": "oude_resultaatnaam",
        "load": {"type": "kaart", "file": str(raster)},
    }
    raster_form = form | {"run": run | {"scenarios": [scenario]}}
    vrt = raster.with_suffix(".vrt")
    copy_raster(raster, vrt, driver="VRT")
    assert 'relativeToVRT="1"' in vrt.read_text()
    disguised = vrt.with_name("verwijzing.tif")
    disguised.write_bytes(vrt.read_bytes())
    for dependency in (vrt, disguised):
        dialogs.open.return_value = dependency
        with pytest.raises(ValueError, match="GeoTIFF"):
            drainage_design.dispatch(application, "choose", {"kind": "raster"})
        scenario["load"]["file"] = str(dependency)
        checked = drainage_design.dispatch(application, "preview", raster_form)
        assert "GeoTIFF" in checked["skipped_scenarios"]["nieuwe_zomer"]
        assert "bovenstrooms" in checked["steps"]
        assert "--afvoerraster" not in checked["steps"]
        only_raster = raster_form | {
            "run": raster_form["run"] | {"analyses": {"upstream": False}}
        }
        with pytest.raises(ValueError, match="GeoTIFF"):
            drainage_design.dispatch(application, "preview", only_raster)
    dialogs.open.return_value = dialogs.save.return_value
    scenario["load"]["file"] = str(raster)
    script = drainage_design.dispatch(application, "preview", raster_form)["steps"]
    assert f'--afvoerraster "{raster}"' in script
    assert "--kies-scenario nieuwe_zomer" in script
    assert "oude_resultaatnaam" not in script
    assert "--zonder-inlaten" in preview
    drainage_design.dispatch(application, "save", form)
    assert drainage_design.dispatch(application, "open-script", {})["run"] == run
    script = dialogs.open.return_value
    script.write_text(script.read_text().replace("pixi run", "ander-programma"))
    with pytest.raises(ValueError, match="buiten de Runmaker gewijzigd"):
        drainage_design.dispatch(application, "open-script", {})

    monkeypatch.setattr(
        drainage_design, "DataStore", lambda: Mock(processed_data_dir=tmp_path)
    )
    managed_form = form | {"managed": True}
    preview = drainage_design.dispatch(application, "preview", managed_form)
    assert "pixi run --locked afvoerkaart" in preview["commands"]
    assert "stationaire_afvoer" in preview["script"]
    script = tmp_path / "analyse.ps1"
    dialogs.save.return_value = script
    exported = drainage_design.dispatch(application, "export-run", form)
    snapshot = script.with_suffix(".toml")
    assert exported == {"path": str(script), "snapshot": str(snapshot)}
    assert script.is_file()
    design = tomllib.loads(snapshot.read_text(encoding="utf-8"))
    assert design["kind"] == "snapshot"
    assert design["run"] == run
    assert drainage_design.dispatch(application, "listed-runs", {}) == {"runs": []}
    original_script, original_config = script.read_bytes(), snapshot.read_bytes()
    drainage_design.dispatch(application, "save-run", form)
    with pytest.raises(ValueError, match="vrije naam"):
        drainage_design.dispatch(application, "export-run", form)
    assert script.read_bytes() == original_script
    assert snapshot.read_bytes() == original_config


def test_opgeslagen_batch_start_pixi_en_controleert_uitvoer(tmp_path):
    import os
    import subprocess
    from pathlib import Path

    if os.name != "nt":
        pytest.skip("Windows-batchbestand")
    basis = tmp_path / "basis"
    basis.mkdir()
    (basis / "run.json").write_text(
        '{"dataset":"afwateringseenheden","status":"complete"}'
    )
    run = {
        "basis": str(basis),
        "name": "kaart",
        "points": [],
        "groups": [],
        "analyses": {"upstream": False},
        "discharge": {"root": "", "replay": []},
        "scenarios": [
            {
                "code": "zomer",
                "calc": True,
                "factor": 5,
                "load": {"type": "vast", "mmd": 2},
            }
        ],
    }
    folder = tmp_path / "test & 5%"
    folder.mkdir()
    dialogs = Mock()
    dialogs.save.return_value = folder / "kaart.bat"
    application = app.RunApplication(Path(__file__).resolve().parents[1], dialogs)
    drainage_design.dispatch(
        application, "save", {"when": "analyse", "production": {}, "run": run}
    )
    output = basis / "stationaire_afvoer" / "zomer.gpkg"
    output.parent.mkdir()
    output.write_bytes(b"bestaande uitvoer")
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", r".\kaart.bat"],
        cwd=folder,
        input=b"\n",
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode != 0
    assert b"Uitvoer bestaat al" in result.stderr, result.stderr
    assert output.read_bytes() == b"bestaande uitvoer"
    assert set(output.parent.iterdir()) == {output}


def test_afgebroken_analyse_geeft_het_processlot_vrij(tmp_path):
    import json
    import subprocess
    import sys
    from pathlib import Path

    from afwateringseenheden.analysis_plan import run_plan

    plan = tmp_path / "run.json"
    output = tmp_path / "bestaat.gpkg"
    output.touch()
    plan.write_text(
        json.dumps(
            {
                "resultatenmap": str(tmp_path),
                "stappen": [["bovenstrooms"]],
                "uitvoer": [str(output)],
            }
        )
    )
    code = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from waterlagen._run_lock import _file_guard\n"
        "with _file_guard(Path(sys.argv[1])) as held:\n"
        " print(held, flush=True)\n"
        " time.sleep(20)\n"
    )
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            code,
            str(Path(tmp_path, ".runmaker-afvoerkaart.guard")),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout.readline().strip() == "True"
        with pytest.raises(ValueError, match="bezet"):
            run_plan(plan)
    finally:
        child.kill()
        child.wait(timeout=10)
        child.stdout.close()
    with pytest.raises(ValueError, match="Uitvoer bestaat al"):
        run_plan(plan)


def test_afvoeranalyses_controleert_en_draait_na_start(request, tmp_path):
    import json
    from afwateringseenheden.analysis_plan import run_plan

    basis_dir = request.getfixturevalue("completed_run")
    root = tmp_path / "kaarten & 5%"
    output = root / "open" / "gebied.gpkg"
    plan = tmp_path / "instellingen.json"
    plan.write_text(
        json.dumps(
            {
                "resultatenmap": str(root),
                "uitvoer": [str(output)],
                "stappen": [
                    [
                        "bovenstrooms",
                        "--bestaande-run",
                        str(basis_dir),
                        "--waterdoelen",
                        "alle-stuwen",
                        "--zonder-inlaten",
                        "--uitvoer",
                        str(output),
                    ]
                ],
            }
        )
    )
    lock = root / ".runmaker-afvoerkaart.lock"
    lock.mkdir(parents=True)
    with pytest.raises(ValueError, match="bezet"):
        run_plan(plan)
    assert lock.is_dir()
    lock.rmdir()
    run_plan(plan)
    assert output.is_file()
    assert not lock.exists()
    with pytest.raises(ValueError, match="Uitvoer bestaat al"):
        run_plan(plan)
    assert not lock.exists()


def test_kaart_behoudt_bron_id_en_markeert_dubbel_eindpunt(tmp_path):
    import geopandas as gpd
    from shapely.geometry import LineString

    (tmp_path / "run.json").write_text(
        '{"dataset":"afwateringseenheden","status":"complete"}'
    )
    lines = gpd.GeoDataFrame(
        {
            "bron_id": ["hydroobject:a", "hydroobject:a", "hydroobject:b"],
            "code": ["A", "A", "B"],
            "segment_id": [1, 2, 3],
            "naam": ["{292FA265-9CE2-47DD-B4CE-81553FC27567}"] * 3,
            "categorieoppwaterlichaam": [1, 1, 2],
        },
        geometry=[
            LineString([(150000, 400000), (150002, 400003)]),
            LineString([(150003, 400003), (150002.003, 400003)]),
            LineString([(150005, 400000), (150002, 400003)]),
        ],
        crs=28992,
    )
    lines.to_file(tmp_path / "watersysteem.gpkg", layer="hydroobject_segment")
    props = [
        row["properties"]
        for row in drainage_design._network(tmp_path)["lines"]["features"]
    ]
    assert [row["bron_id"] for row in props] == list(lines.bron_id)
    assert [row["ambigu_begin"] for row in props] == [False, False, False]
    assert [row["ambigu_einde"] for row in props] == [True, True, False]


def test_waterverdeling_in_browser_en_ankers_in_afvoerberekening(tmp_path):
    import json
    import subprocess

    import geopandas as gpd
    from afwateringseenheden.discharge_cli import downstream
    from afwateringseenheden.management_input import (
        CUSTOM_SCENARIO_LOAD,
        RUN_SCENARIOS,
        managed_input,
    )
    from afwateringseenheden.management_link import link_management
    from afwateringseenheden.upstream_network import DrainageNetwork
    from shapely.geometry import box, mapping
    from test_runscript_dom import _browser_node, _browser_options

    node, folder = _browser_node()
    area = {
        "type": "Feature",
        "properties": {"code": "38", "name": "Aa en Maas"},
        "geometry": mapping(box(5.1, 51.3, 5.85, 51.85)),
    }
    fixture = tmp_path / "basis.json"
    fixture.write_text(
        json.dumps(
            {
                "authorities": {"type": "FeatureCollection", "features": [area]},
                "country": area,
                "run_id": "testbasis",
                "scenario_defaults": {
                    "standard": [
                        {"code": code, "label": label, "mmd": mmd, "factor": factor}
                        for code, (label, mmd, factor) in RUN_SCENARIOS.items()
                    ],
                    "custom": {
                        "mmd": CUSTOM_SCENARIO_LOAD[0],
                        "factor": CUSTOM_SCENARIO_LOAD[1],
                    },
                },
                "options": _browser_options(),
            }
        ),
        encoding="utf-8",
    )
    payload = tmp_path / "browser.json"
    process = subprocess.run(
        [
            node,
            str(folder / "run_maken.cjs"),
            str(fixture),
            "--waterverdeling",
            str(payload),
        ],
        cwd=folder,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert process.returncode == 0, process.stdout + process.stderr
    result = json.loads(payload.read_text(encoding="utf-8"))
    for i, (run, value, unit) in enumerate(
        zip(result["firstPointValues"], [40, 0.5, 0], ["%", "m3/s", "%"], strict=True)
    ):
        package = tmp_path / f"eerste-punt-{i}.gpkg"
        drainage_input.save_input(package, run)
        reopened = drainage_input.read_input(package)
        assert [s["code"] for s in run["scenarios"] if s["available"]] == ["winter"]
        assert [s["code"] for s in reopened["scenarios"]] == list(RUN_SCENARIOS)
        assert all(
            cell["v"] is None
            for key, cell in reopened["points"][1]["vals"].items()
            if key != "winter"
        )
        assert reopened["points"][0]["vals"]["winter"]["v"] is None
        point = reopened["points"][1]
        assert point["code"] == "211EHP"
        assert point["vals"]["winter"]["v"] == value
        assert point["vals"]["winter"].get("eenheid", point["eenheid"]) == unit
    named = tmp_path / "benoemde-scenarios.gpkg"
    drainage_input.save_input(named, result["namedPointScenarios"])
    restored_point = drainage_input.read_input(named)["points"][0]
    scenarios = restored_point["vals"]
    assert scenarios["zomer_droog"]["v"] == 40
    assert scenarios["zomer_droog"].get("eenheid", restored_point["eenheid"]) == "%"
    assert scenarios["zomer"]["v"] == 0
    assert scenarios["zomer"]["status"] == "dicht"
    assert scenarios["winter"]["v"] == 0.5
    assert scenarios["winter"].get("functie", restored_point["functie"]) == "begrenzen"
    original = tmp_path / "puntregels.gpkg"
    edited = tmp_path / "groepsregels.gpkg"
    drainage_input.save_input(original, result["beforeTransfer"])
    transfer = result["afterTransfer"]
    for point in transfer["points"]:
        point["original"] = point["code"]
    drainage_input.save_input(edited, transfer | {"source": str(original)})
    for file, expected in ((original, 0), (edited, None)):
        content = drainage_input.read_input(file)
        intake = next(p for p in content["points"] if p["code"] == "INL-2")
        assert intake["vals"]["scenario_1"]["v"] == expected
        assert intake["vals"]["winter"]["v"] == 5
        assert ("INL-2" in content["groups"][0]["ins"]) == (file == edited)

    path = tmp_path / "waterverdeling.gpkg"
    drainage_input.save_input(path, result["saved"])
    data = managed_input(path)
    segments = gpd.GeoDataFrame.from_features(
        result["network"]["lines"]["features"][:2], crs=4326
    ).to_crs(28992)
    connections = gpd.GeoDataFrame(
        {"van_segment": [], "naar_segment": []}, geometry=[], crs=28992
    )
    network = DrainageNetwork(segments, connections)
    linked = link_management(
        data,
        data.select("scenario_1", path, constant=2),
        network,
        downstream(network),
        gpd.GeoDataFrame(geometry=[], crs=28992),
        2.83,
    )
    points = linked.distribution.points.set_index("aansluiting")
    assert points.at["einde", "segment_id"] == 1
    assert points.at["begin", "segment_id"] == 2

    updated = tmp_path / "geplaatst.gpkg"
    drainage_design._write_distribution(updated, result["withPlacedPoints"])
    reopened = drainage_input.read_input(updated)
    group = reopened["groups"][0]
    assert group["name"] == "Verdeling beek"
    assert group["bindings"][group["ins"][0]]["label"] == "Bakelse Aa"
    assert group["bindings"]["RWS"]["bestemming"] == "rws"
    # De kaart rondt een RD-coördinaat via WGS84 terug af op minder dan 1 mm.
    assert group["pos"]["RWS"] == pytest.approx(
        result["withPlacedPoints"]["groups"][0]["pos"]["RWS"], abs=1e-8
    )
    rules = group["rules"]["scenario_1"]
    assert rules["in"][group["ins"][0]] == {"regel": "%", "v": 50, "prio": None}
    assert rules["r"][group["outs"][0]] == {"regel": "max", "v": 2, "prio": None}
    assert rules["r"]["RWS"] == {"regel": "m3/s", "v": 0, "prio": None}
    restored = reopened["points"]
    assert restored[2]["code"] == "211EHP"
    assert restored[2]["workType"] == "stuw"
    assert restored[3]["waterloop"] == "hydroobject:38.Hydroobject.1180880"


def test_oude_groep_zonder_prioriteit_opnieuw_opslaan(tmp_path):
    from contextlib import closing
    from sqlite3 import connect

    source = tmp_path / "oud.gpkg"
    group = {
        "name": "Bestaande groep",
        "xy": [5.5, 51.5],
        "ins": ["IN"],
        "outs": ["RWS"],
        "pos": {},
        "rules": {
            "winter": {"active": True, "r": {}},
            "zomer": {
                "active": True,
                "in": {"IN": {"regel": "%", "v": 0}},
                "r": {"RWS": {"regel": "max", "v": 2}},
            },
        },
    }
    point = {
        "code": "IN",
        "klass": "inlaat",
        "functie": "inlaten",
        "eenheid": "%",
        "xy": [5.5, 51.5],
        "aansl": "",
        "van": "",
        "naar": "",
        "vals": {},
    }
    drainage_input.save_input(
        source,
        {
            "points": [point],
            "groups": [group],
            "scenarios": [
                {"code": "winter", "factor": 100},
                {"code": "zomer", "factor": 100},
            ],
        },
    )
    with closing(connect(source)) as db, db:
        db.execute("ALTER TABLE verdeelgroepen DROP COLUMN prioriteit")
    before = source.read_bytes()
    restored = drainage_input.read_input(source)
    target = tmp_path / "opgeslagen.gpkg"
    drainage_input.save_input(target, restored | {"source": str(source)})
    after = drainage_input.read_input(target)
    assert source.read_bytes() == before
    assert after["groups"] == restored["groups"]
    with closing(connect(target)) as db:
        rows = db.execute(
            "SELECT scenario, richting, regel, waarde, prioriteit "
            "FROM verdeelgroepen ORDER BY scenario, richting"
        ).fetchall()
    assert rows == [
        ("winter", "In", None, None, None),
        ("winter", "Uit", None, None, None),
        ("zomer", "In", "%", 0.0, None),
        ("zomer", "Uit", "m³/s max", 2.0, None),
    ]


def test_basisrunscript_accepteert_oude_opties_en_schrijft_ze_niet(tmp_path):
    browser = app.RunApplication(tmp_path, Mock())
    production = {
        "mode": "authorities",
        "authorities": ["38"],
        "layers": ["afwateringseenheden"],
        "run_id": "test",
        "workers": "1",
        "extra_options": [
            {
                "layer": "afwateringseenheden",
                "flag": "inlaten-doorlaten",
                "value": "oude-bron.gpkg",
            },
        ],
    }
    preview = drainage_design.dispatch(
        browser,
        "preview",
        {"run": {"name": "test"}, "production": production, "when": "hervatten"},
    )
    assert "--inlaten-doorlaten" not in preview["script"]
    path = tmp_path / "oud.bat"
    path.write_text(
        preview["script"].replace(
            "--run-id test", "--run-id test --inlaten-doorlaten oud.gpkg"
        )
    )
    browser.dialogs.open.return_value = path
    restored = drainage_design.dispatch(browser, "open-script", {})
    assert restored["production"]["extra_options"] == []


def test_runmaker_geeft_een_beheerbestand_aan_beide_analyses(tmp_path):
    basis = tmp_path / "basis"
    basis.mkdir()
    (basis / "run.json").write_text(
        '{"dataset":"afwateringseenheden","status":"complete"}'
    )
    source = tmp_path / "verdeling.gpkg"
    source.touch()
    browser = app.RunApplication(tmp_path, Mock())
    run = {
        "basis": str(basis),
        "name": "analyse",
        "groups": [],
        "points": [{"klass": "inlaat"}],
        "wvSaved": True,
        "source": str(source),
        "analyses": {
            "upstream": True,
            "upstreamTargets": "alle-stuwen",
            "noInlets": False,
            "withSub": False,
            "withLines": True,
        },
        "scenarios": [
            {
                "code": "zomer",
                "calc": True,
                "load": {"type": "vast", "mmd": 2},
                "factor": 100,
            }
        ],
        "discharge": {
            "replay": [],
            "qgis": True,
            "accept": False,
            "root": "",
            "references": False,
        },
    }
    preview = drainage_design.dispatch(
        browser, "preview", {"run": run, "production": {}, "when": "analyse"}
    )["steps"]
    commands = [line for line in preview.splitlines() if line.startswith("pixi run")]
    assert len(commands) == 2
    assert (
        "bovenstrooms" in commands[0]
        and "--inlaten" in commands[0]
        and "%WATERVERDELING%" in commands[0]
    )
    assert (
        "afvoerkaart" in commands[1]
        and "--waterverdeling" in commands[1]
        and "%WATERVERDELING%" in commands[1]
    )
    assert "--qgis-project" not in commands[1]


def test_puntregels_per_scenario_na_opslaan_en_openen(tmp_path):
    path = tmp_path / "regels.gpkg"
    scenarios = ["winter", "zomer", "zomer_droog"]
    point = {
        "code": "DRL-114CHS",
        "klass": "doorlaat",
        "functie": "verdelen",
        "eenheid": "m3/s",
        "aansl": "",
        "van": "",
        "naar": "",
        "xy": [5.5, 51.5],
        "vals": {
            "winter": {"v": 40, "eenheid": "%", "functie": "verdelen"},
            "zomer": {"v": 60, "eenheid": "%", "functie": "verdelen"},
        },
    }
    run = {
        "scenarios": [{"code": c, "factor": 100} for c in scenarios],
        "points": [point],
        "groups": [],
    }
    drainage_input.save_input(path, run)
    reopened = drainage_input.read_input(path)
    rules = drainage_input.managed_input(path).point_rules
    assert {(r.scenario, r.kind, r.value) for r in rules} == {
        ("winter", "percentage", 40),
        ("zomer", "percentage", 60),
    }
    assert reopened["points"][0]["eenheid"] == "%"
    assert "eenheid" not in reopened["points"][0]["vals"]["winter"]
    reopened["source"] = str(path)
    reopened["points"][0]["vals"].update(
        zomer={"v": 1.5, "functie": "begrenzen", "eenheid": "m3/s"},
        zomer_droog={"v": 0, "functie": "externe aanvoer", "eenheid": "m3/s"},
    )
    other = tmp_path / "bewerkt.gpkg"
    drainage_input.save_input(other, reopened)
    assert {
        (r.scenario, r.function, r.kind, r.value, r.state)
        for r in drainage_input.managed_input(other).point_rules
    } == {
        ("winter", "verdelen", "percentage", 40, "open"),
        ("zomer", "begrenzen", "maximum", 1.5, "open"),
        ("zomer_droog", "externe aanvoer", "debiet", 0, "open"),
    }


def test_waterverdeling_bewaren_en_opslaan_als(tmp_path, monkeypatch):
    from afwateringseenheden.runmaker_draft import is_runmaker_draft
    from waterlagen.datastore import DataStore

    store = DataStore(data_dir=tmp_path / "data", _env_file=None)
    monkeypatch.setattr(drainage_design, "DataStore", lambda: store)
    dialogs = Mock()
    browser = app.RunApplication(tmp_path, dialogs)
    source = tmp_path / "bron.gpkg"
    point = {
        "code": "IN1",
        "klass": "inlaat",
        "functie": "inlaten",
        "eenheid": "m3/s",
        "xy": [5.5, 51.5],
        "aansl": "",
        "van": "waterloop-1",
        "naar": "",
        "vals": {"zomer": {"v": 0.0, "status": "dicht"}},
    }
    drainage_input.save_input(
        source, {"points": [point], "groups": [], "scenarios": [{"code": "zomer"}]}
    )
    before = source.read_bytes()
    scenarios = [
        {"code": "alles_open", "available": True},
        {"code": "winter", "available": False, "factor": 25},
        {"code": "eigen", "available": False, "factor": 75, "load": {"mmd": 2}},
    ]
    values = {
        "run": {
            "name": "proef",
            "points": [],
            "groups": [],
            "scenarios": scenarios,
        },
        "production": {
            "mode": "authorities",
            "authorities": ["38"],
            "run_id": "proef",
            "layers": ["afwateringseenheden"],
            "output_root": str(store.processed_data_dir),
        },
        "area_confirmed": True,
    }
    dialogs.water_distribution.return_value = source
    preview = browser.dispatch("drainage-design-open-input", {})
    data = browser.dispatch(
        "drainage-design-import-input",
        preview
        | {
            "scenarios": ["winter", "eigen"],
            "mapping": [{"field": "zomer", "scenario": s} for s in ("winter", "eigen")],
        },
    )
    values["run"].update(data, wvSaved=False)
    assert source.read_bytes() == before

    script = tmp_path / "overdracht met spaties.ps1"
    dialogs.save.return_value = script
    result = browser.dispatch("drainage-design-export-run", values)
    snapshot = Path(result["snapshot"])
    snapshot_values = drainage_design.drainage_runfile.read_form_bytes(
        snapshot.read_bytes(), snapshot_directory=tmp_path
    )
    export_input = tmp_path / "overdracht met spaties-waterverdeling.gpkg"
    assert Path(snapshot_values["run"]["source"]) == export_input
    assert (
        drainage_input.read_input(export_input)["points"][0]["vals"]["eigen"]["v"] == 0
    )
    assert not list(store.processed_data_dir.glob("**/run.toml"))
    assert source.read_bytes() == before
    dialogs.save.assert_called_once()
    dialogs.save.reset_mock()

    def save(form):
        return browser.dispatch("drainage-design-save-run", form)

    def open_run(path):
        return browser.dispatch("drainage-design-open-run", {"path": str(path)})

    saved = save(values)
    config, target = Path(saved["run_file"]), Path(saved["waterverdeling"])
    assert target == config.with_name("waterverdeling.gpkg")
    assert is_runmaker_draft(config.parent)
    (config.parent / "vreemd.gpkg").touch()
    assert not is_runmaker_draft(config.parent)
    (config.parent / "vreemd.gpkg").unlink()
    assert (
        tomllib.loads(config.read_text(encoding="utf-8"))["run"]["source"]
        == target.name
    )
    assert drainage_input.read_input(target)["points"][0]["vals"] == {
        "winter": {"v": 0.0, "status": "dicht"},
        "eigen": {"v": 0.0, "status": "dicht"},
    }
    reopened = open_run(config)
    assert reopened["run"]["source"] == str(target)
    assert [s["available"] for s in reopened["run"]["scenarios"]] == [
        True,
        False,
        False,
    ]
    assert reopened["run"]["scenarios"][2]["load"] == {"mmd": 2}
    assert [s["factor"] for s in drainage_input.read_input(target)["scenarios"]] == [
        25,
        75,
    ]
    saved_package = target.read_bytes()
    save(reopened | {"area_confirmed": True})
    assert target.read_bytes() == saved_package
    clean_script = tmp_path / "ongewijzigd.ps1"
    dialogs.save.return_value = clean_script
    browser.dispatch("drainage-design-export-run", reopened | {"area_confirmed": True})
    assert drainage_design.drainage_runfile.read_form(
        clean_script.with_suffix(".toml")
    )["run"]["source"] == str(target)
    assert not (tmp_path / "ongewijzigd-waterverdeling.gpkg").exists()
    dialogs.save.reset_mock()

    run = reopened["run"]
    run["scenarios"][1]["available"] = True
    run["scenarios"][2].update(code="eigen_nieuw", available=True)
    imported = run["points"][0]
    imported["vals"]["eigen_nieuw"] = imported["vals"].pop("eigen")
    imported["vals"]["eigen_nieuw"] = {"v": 2.5, "status": ""}
    original_toml, original_gpkg = config.read_bytes(), target.read_bytes()
    with monkeypatch.context() as patch:
        write_form = Mock(side_effect=PermissionError("vergrendeld"))
        patch.setattr(drainage_design.drainage_runfile, "write_form", write_form)
        with pytest.raises(PermissionError, match="vergrendeld"):
            save(reopened | {"area_confirmed": True})
        write_form.assert_called_once()
    assert config.read_bytes() == original_toml
    assert target.read_bytes() == original_gpkg

    save(reopened | {"area_confirmed": True})
    edited = drainage_input.read_input(target)["points"][0]["vals"]
    assert edited["winter"] == {"v": 0.0, "status": "dicht"}
    assert edited["eigen_nieuw"] == {"v": 2.5, "status": ""}
    assert "eigen" not in edited

    copy_form = open_run(config) | {"area_confirmed": True, "save_as": True}
    copy_form["run"]["name"] = "kopie"
    copied = save(copy_form)
    copy = Path(copied["waterverdeling"])
    assert copy.parent != target.parent
    assert drainage_input.read_input(copy)["points"][0]["vals"] == edited
    with copy.open("ab") as stream:
        stream.write(b"gewijzigd")
    copy_run = open_run(copied["run_file"])["run"]
    assert not copy_run["wvSaved"]
    assert copy_run["points"][0]["vals"] == edited
    assert "gewijzigd" in copy_run["reopenWarning"]
    assert drainage_input.read_input(target)["points"][0]["vals"] == edited
    assert (
        drainage_input.read_input(export_input)["points"][0]["vals"]["eigen"]["v"] == 0
    )
    assert source.read_bytes() == before
    dialogs.save.assert_not_called()
    dialogs.confirm.assert_not_called()


def test_onvolledig_verdeelpunt_blijft_bewerkbaar_en_blokkeert_eigen_scenario(
    tmp_path, monkeypatch
):
    from afwateringseenheden.management_input import managed_input
    from waterlagen.datastore import DataStore

    store = DataStore(data_dir=tmp_path / "data", _env_file=None)
    monkeypatch.setattr(drainage_design, "DataStore", lambda: store)
    browser = app.RunApplication(tmp_path, Mock())
    group = {
        "name": "Stuwpand",
        "xy": [5.5, 51.5],
        "spot": True,
        "ins": [],
        "outs": [],
        "pos": {},
        "rules": {"winter": {"active": True, "r": {}}},
    }
    saved = browser.dispatch(
        "drainage-design-save-run",
        {
            "run": {
                "name": "onvolledig",
                "points": [],
                "groups": [group],
                "scenarios": [
                    {"code": "alles_open"},
                    {"code": "winter"},
                    {"code": "zomer"},
                ],
            },
            "production": {
                "mode": "authorities",
                "authorities": ["38"],
                "run_id": "onvolledig",
                "layers": ["afwateringseenheden"],
            },
            "area_confirmed": True,
        },
    )
    target = Path(saved["waterverdeling"])
    reopened = browser.dispatch("drainage-design-open-run", {"path": saved["run_file"]})
    assert reopened["run"]["groups"] == [group | {"original": "Stuwpand"}]
    assert not managed_input(target, selection="zomer").group_rules
    assert not managed_input(target, selection="alles_open").group_rules
    with pytest.raises(ValueError, match="winter.*Stuwpand"):
        managed_input(target, selection="winter")


def test_waterverdeling_vraagt_om_uitpakken_bij_zip(tmp_path):
    dialogs = Mock()
    dialogs.water_distribution.return_value = tmp_path / "levering.zip"
    with pytest.raises(ValueError, match="Pak het ZIP-bestand uit"):
        app.RunApplication(tmp_path, dialogs).dispatch("drainage-design-open-input", {})
    dialogs.water_distribution.assert_called_once_with()
    dialogs.save.assert_not_called()


@pytest.mark.parametrize("extension", [".shp", ".gdb", ".gpkg"])
def test_runmaker_importeert_locaties_zonder_opslag(tmp_path, extension):
    import geopandas as gpd
    import pyogrio
    from shapely.geometry import Point

    frame = gpd.GeoDataFrame(
        {"code": ["IN1", "DL2"], "soort": ["Inlaat", "Onbekend"]},
        geometry=[Point(172000, 398000), Point(172050, 398050)],
        crs=28992,
    )
    source = tmp_path / f"locaties{extension}"
    if extension == ".gdb":
        pyogrio.write_dataframe(frame, source, layer="punten", driver="OpenFileGDB")
        pyogrio.write_dataframe(
            frame.iloc[:1], source, layer="andere_punten", driver="OpenFileGDB"
        )
        original = {p.name: p.read_bytes() for p in source.iterdir() if p.is_file()}
    else:
        pyogrio.write_dataframe(frame, source)
        original = {p.name: p.read_bytes() for p in tmp_path.glob("locaties.*")}

    dialogs = Mock()
    dialogs.water_distribution.return_value = source
    browser = app.RunApplication(tmp_path, dialogs)
    preview = browser.dispatch("drainage-design-open-input", {})
    assert preview["format"] == "points"
    layer = next(layer for layer in preview["layers"] if layer["count"] == 2)
    assert layer["examples"]["code"] == ["IN1", "DL2"]
    assert len(preview["layers"]) == (2 if extension == ".gdb" else 1)

    selection = preview | {
        "layer": layer["name"],
        "code": "code",
        "kind_field": "soort",
        "kind": "",
        "scenarios": ["winter"],
    }
    result = browser.dispatch("drainage-design-import-input", selection)
    assert "path" not in result
    assert [(p["code"], p["klass"], p["aansl"]) for p in result["points"]] == [
        ("IN1", "inlaat", ""),
        ("DL2", "", "te beoordelen"),
    ]
    assert not result["groups"]
    assert all(not p["vals"] for p in result["points"])
    dialogs.save.assert_not_called()
    dialogs.confirm.assert_not_called()
    files = source.iterdir() if extension == ".gdb" else tmp_path.glob("locaties.*")
    assert {p.name: p.read_bytes() for p in files if p.is_file()} == original


def test_import_koppelt_scenarios_functies_en_eenheden(tmp_path):
    import geopandas as gpd
    import pyogrio
    from shapely.geometry import Point

    import_input = drainage_design.drainage_import.import_input

    src = tmp_path / "locaties.gpkg"
    frame = gpd.GeoDataFrame(
        {
            "id": ["S1", "S2", "S3"],
            "soort": ["Inlaat", "Inlaat", "Doorlaat"],
            "rol": ["Verdelen", "RWZI", "onduidelijk"],
            "unit": ["%", "m³/s", "m³/s"],
            "ZOM": ["0", "1,5", "2"],
            "WIN": [None, "0", "1"],
        },
        geometry=[Point(170000 + i, 400000) for i in range(3)],
        crs=28992,
    )
    pyogrio.write_dataframe(frame, src, layer="punten")
    choices = {
        "format": "points",
        "layer": "punten",
        "code": "id",
        "kind_field": "soort",
        "kind": "",
        "function_field": "rol",
        "unit_field": "unit",
        "scenarios": ["zomer", "zomer_droog", "eigen"],
        "mapping": [
            {"field": "ZOM", "scenario": "zomer"},
            {"field": "ZOM", "scenario": "zomer_droog"},
            {"field": "WIN", "scenario": "eigen"},
        ],
    }
    out = import_input(src, choices)
    assert "scenarios" not in out
    a, b, c = out["points"]
    assert a["vals"]["zomer"] == {"v": 0, "status": "dicht"}
    assert a["vals"]["eigen"]["v"] is None
    assert a["vals"]["zomer_droog"] == a["vals"]["zomer"]
    assert a["vals"]["zomer_droog"] is not a["vals"]["zomer"]
    assert b["klass"] == "lozing"
    assert (b["bronfunctie"], b["functie"], b["vals"]["zomer"]["v"]) == (
        "RWZI",
        "externe aanvoer",
        1.5,
    )
    assert b["vals"]["eigen"]["status"] != "dicht"
    assert c["bronfunctie"] == "onduidelijk" and c["aansl"] == "te beoordelen"
    with pytest.raises(ValueError, match="maximaal één bronkolom"):
        import_input(src, choices | {"mapping": choices["mapping"] * 2})
    with pytest.raises(ValueError, match="geen bewerkbaar scenario"):
        import_input(
            src, choices | {"mapping": [{"field": "WIN", "scenario": "hoogwater"}]}
        )


def test_opgeslagen_run_zonder_berekening_is_te_heropenen(tmp_path, monkeypatch):
    from waterlagen.datastore import DataStore

    store = DataStore(data_dir=tmp_path / "data", _env_file=None)
    monkeypatch.setattr(drainage_design, "DataStore", lambda: store)
    monkeypatch.setattr(app, "DataStore", lambda: store)
    dialogs = Mock()
    browser = app.RunApplication(tmp_path, dialogs)
    form = {
        "run": {
            "name": "run-20261214",
            "label": "Peelkanaal",
            "area": {"label": "Aa en Maas"},
            "scenarios": [
                {"code": "winter", "calc": False, "load": {"mmd": None}},
                {"code": "zomer", "calc": True, "load": {"mmd": 2.5}},
            ],
            "wvOwned": True,
        },
        "production": {
            "mode": "authorities",
            "authorities": ["38"],
            "layers": ["afwateringseenheden"],
            "run_id": "run-20261214",
            "workers": "1",
            "output_root": str(store.processed_data_dir),
        },
        "when": "hervatten",
    }

    with pytest.raises(ValueError, match="bevestig het gebied"):
        browser.dispatch("drainage-design-save-run", form)
    assert not list(store.processed_data_dir.glob("**/run.toml"))
    assert browser.dispatch("drainage-design-confirm-area", form) == {"confirmed": True}
    assert not list(store.processed_data_dir.glob("**/run.toml"))
    form["area_confirmed"] = True
    saved = browser.dispatch("drainage-design-save-run", form)
    drafts = browser.dispatch("drainage-design-listed-runs", {})["runs"]
    assert len(drafts) == 1
    (draft,) = drafts
    assert draft["status"] == "draft"
    assert draft["label"] == "Peelkanaal"
    assert draft["products"] == ["Stationaire afvoer"]
    assert draft["scope"] == "Aa en Maas"
    run_file = Path(draft["path"])
    assert run_file == (
        store.processed_data_dir
        / "afwateringseenheden/waterschap_38/run-20261214/run.toml"
    )
    assert run_file.is_file()
    assert run_file.name == "run.toml"
    assert run_file.parent == Path(draft["run_directory"])
    assert {path.name for path in run_file.parent.iterdir()} == {
        ".run.guard",
        "run.toml",
    }
    assert (
        len(tomllib.loads(run_file.read_text(encoding="utf-8"))["run"]["scenarios"])
        == 2
    )
    dialogs.save.assert_not_called()
    assert saved["run_id"] == "run-20261214"

    reopened = browser.dispatch("drainage-design-open-run", {"path": str(run_file)})
    assert reopened["run"]["label"] == "Peelkanaal"
    assert reopened["run"]["saved_at"] == draft["saved_at"]
    dialogs.open.assert_not_called()

    assert reopened["run"]["scenarios"] == form["run"]["scenarios"]

    previous = run_file.read_bytes()
    copy = reopened | {
        "run": reopened["run"] | {"name": "tweede-run", "label": "Tweede run"},
        "save_as": True,
        "area_confirmed": True,
    }
    copied = browser.dispatch("drainage-design-save-run", copy)
    copy_path = Path(copied["path"])
    assert copy_path != run_file
    assert run_file.read_bytes() == previous
    copied_form = tomllib.loads(copy_path.read_text(encoding="utf-8"))
    assert copied_form["run"]["wvOwned"] is False
    assert copied_form["production"]["run_id"] == "tweede-run"
    with pytest.raises(ValueError, match="runnaam bestaat al"):
        browser.dispatch("drainage-design-save-run", copy)

    moved = tmp_path / "externe run.toml"
    moved.write_bytes(previous)
    dialogs.open.return_value = moved
    imported = browser.dispatch("drainage-design-open-run", {})
    assert imported["imported_from"] == str(moved)
    assert "run_file" not in imported["run"]
    assert imported["run"]["scenarios"] == form["run"]["scenarios"]
    assert dialogs.open.call_args.args[1] == "*.toml"


def test_run_heropent_ingebedde_brandlagen_zonder_oud_bestand(tmp_path, monkeypatch):
    from tools.runscript_maken.drainage_runfile import encode_form, read_form

    monkeypatch.setattr(drainage_design, "_managed_run_root", lambda: tmp_path)
    browser = app.RunApplication(tmp_path, Mock())
    old_file = str(tmp_path / "ontbrekende-brandlagen.toml")
    old_option = {
        "layer": "afwateringseenheden",
        "flag": "brandlagen-config",
        "value": old_file,
    }
    own = {
        "path": str(tmp_path / "Eigen duikers.gpkg"),
        "layer": "duikers",
        "on": True,
        "value": -4,
        "prio": 2,
    }
    brand = {"own": [own], "iso": 7}
    path = tmp_path / "duikers" / "run.toml"
    path.parent.mkdir()
    path.write_bytes(
        encode_form(
            {
                "run": {
                    "name": "duikers",
                    "brand": brand | {"file": old_file, "saved": True},
                    "importedOptions": [old_option],
                },
                "production": {
                    "mode": "authorities",
                    "authorities": ["38"],
                    "output_root": str(tmp_path / "uitvoer"),
                    "extra_options": [old_option],
                },
            }
        )
    )

    opened = browser.dispatch("drainage-design-open-run", {"path": str(path)})
    assert opened["run"]["brand"] == brand
    assert opened["run"]["importedOptions"] == []
    assert opened["production"]["extra_options"] == []
    previous = path.read_bytes()
    saved = browser.dispatch(
        "drainage-design-save-run", opened | {"area_confirmed": True}
    )
    assert (
        Path(saved["path"])
        == tmp_path / "uitvoer/afwateringseenheden/waterschap_38/duikers/run.toml"
    )
    assert read_form(Path(saved["path"]))["run"]["brand"] == brand
    assert path.read_bytes() == previous
    assert not Path(old_file).exists()


def test_gewijzigde_branddiepte_gebruikt_een_andere_basis(tmp_path):
    values = {
        "run": {"name": "duikers", "brand": {"iso": 5}},
        "production": {
            "mode": "authorities",
            "authorities": ["38"],
            "output_root": str(tmp_path),
        },
    }
    saved = drainage_design._save_run(values, basis=tmp_path / "basis")
    values["run"]["run_file"] = saved["run_file"]
    assert drainage_design._execution_values(values)["production"]["run_id"] == "basis"
    values["run"]["brand"]["iso"] = 6
    production = drainage_design._execution_values(values)["production"]
    assert production["run_id"] != "basis"
    assert production["run_mode"] == "new"


def test_extra_doelen_bewaard_heropend_en_gecontroleerd_voor_hergebruik(tmp_path):
    from afwateringseenheden.extra_goals import EXTRA_GOALS, read_extra_goals

    path = tmp_path / "doelen.gpkg"
    points = gpd.GeoDataFrame(geometry=[Point(3, 5)], crs=28992)
    points.to_file(path, layer="gemalen")
    points.to_file(path, layer="uitlaten")
    extra_goals = {"path": str(path), "layer": "gemalen"}
    browser = app.RunApplication(tmp_path, Mock())
    browser.dialogs.open.return_value = path
    assert drainage_design.dispatch(browser, "choose", {"kind": "extra-goals"}) == {
        "path": str(path),
        "layers": ["gemalen", "uitlaten"],
        "requires_layer": True,
    }
    assert (
        drainage_design.dispatch(browser, "extra-goal-layer", extra_goals)
        == extra_goals
    )
    values = {
        "run": {"name": "extra-doelen", "network": {"extraGoals": extra_goals}},
        "production": {
            "mode": "bounds",
            "bounds": [0, 0, 20, 20],
            "layers": ["afwateringseenheden"],
            "output_root": str(tmp_path),
            "extra_options": [
                {
                    "layer": "afwateringseenheden",
                    "flag": "extra-afwateringsdoelen",
                    "value": str(path),
                },
                {
                    "layer": "afwateringseenheden",
                    "flag": "extra-afwateringsdoelen-laag",
                    "value": "gemalen",
                },
            ],
        },
    }
    basis = tmp_path / "basis"
    basis.mkdir()
    (basis / "afwateringseenheden.gpkg").touch()
    (basis / "run.json").write_text(
        json.dumps(
            {
                "dataset": "afwateringseenheden",
                "status": "complete",
                "parameters": {
                    EXTRA_GOALS: read_extra_goals(path, "gemalen").identity()
                },
            }
        ),
        encoding="utf-8",
    )
    saved = drainage_design._save_run(values, basis=basis)
    browser.drainage_run_directory = Path(saved["run_directory"])

    def reopen():
        return drainage_design.dispatch(
            browser, "open-run", {"path": saved["run_file"]}
        )

    reopened = reopen()
    assert reopened["run"]["network"]["extraGoals"] == extra_goals
    assert reopened["completed_basis"] == str(basis)
    assert (
        drainage_design._execution_values(reopened)["production"]["run_id"]
        == basis.name
    )

    points.assign(geometry=[Point(4, 5)]).to_file(path, layer="gemalen")
    reopened = reopen()
    assert "completed_basis" not in reopened
    assert reopened["run"]["network"]["extraGoals"] == extra_goals
    production = drainage_design._execution_values(reopened)["production"]
    assert production["run_id"] != basis.name
    assert production["run_mode"] == "new"


def test_getekend_gebied_en_runinstellingen_worden_samen_bewaard(tmp_path, monkeypatch):
    from waterlagen.areas import area_from_file, area_name
    from waterlagen.datastore import DataStore

    store = DataStore(data_dir=tmp_path / "data", _env_file=None)
    monkeypatch.setattr(drainage_design, "DataStore", lambda: store)
    dialogs = Mock()
    browser = app.RunApplication(tmp_path, dialogs)
    drawing = [[5.0, 52.0], [5.1, 52.0], [5.1, 52.1]]
    output = tmp_path / "andere uitvoer"
    form = {
        "run": {
            "name": "run-tekening",
            "label": "Eigen gebied",
            "area": {"mode": "eigen", "how": "teken"},
        },
        "production": {
            "mode": "draw",
            "layers": ["afwateringseenheden"],
            "run_id": "run-tekening",
            "output_root": str(output),
        },
        "drawing": drawing,
        "when": "hervatten",
    }
    assert browser.dispatch("drainage-design-confirm-area", form) == {"confirmed": True}
    assert not output.exists()
    with pytest.raises(ValueError, match="bevestig het gebied"):
        browser.dispatch("drainage-design-save-run", form)
    assert not output.exists()

    form["area_confirmed"] = True
    saved = browser.dispatch("drainage-design-save-run", form)
    path = Path(saved["area"]["file"])
    scope = area_name(area_from_file(path, layer="gebied"))
    assert scope.startswith("polygoon_")
    assert path.parent == output / "afwateringseenheden" / scope / "run-tekening"
    assert Path(saved["run_file"]) == path.with_name("run.toml")
    dialogs.open.return_value = path.with_name("run.toml")
    reopened = browser.dispatch("drainage-design-open-run", {})
    assert reopened["run"]["area"]["file"] == str(path)
    assert reopened["run"]["name"] == "run-tekening"
    assert reopened["run"]["label"] == "Eigen gebied"
    assert "run_directory" not in reopened["run"]

    original = path.read_bytes()
    updated = browser.dispatch(
        "drainage-design-save-run",
        form
        | {
            "run": reopened["run"],
            "drawing": [[5.0, 52.0], [5.2, 52.0], [5.1, 52.1]],
        },
    )
    assert Path(updated["run_directory"]).parent != path.parent.parent
    assert path.read_bytes() == original
    assert Path(saved["run_file"]).is_file()
    dialogs.save.assert_not_called()


def test_start_bewaart_het_formulier_en_beschermt_een_voltooide_basis(
    tmp_path, monkeypatch
):
    from waterlagen.datastore import DataStore

    execution = importlib.import_module("runscript_tool_tests.run_execution")
    store = DataStore(data_dir=tmp_path / "data", _env_file=None)
    monkeypatch.setattr(drainage_design, "DataStore", lambda: store)
    browser = app.RunApplication(tmp_path, Mock())
    basis_root = store.processed_data_dir / "afwateringseenheden" / "waterschap_38"

    def commands(_app, values, *, outputs, preview):
        assert preview
        basis = values["run"].get("basis")
        outputs.basis_directory = (
            Path(basis) if basis else (basis_root / values["production"]["run_id"])
        )
        return ["pixi run afwateringseenheden"]

    config = basis_root / "eerste" / "run.toml"
    started = []

    def start(project, content):
        assert project == tmp_path
        assert config.is_file()
        started.append(tomllib.loads(content.decode()))
        return Mock()

    monkeypatch.setattr(drainage_design, "_commands", commands)
    monkeypatch.setattr(execution, "start_run", start)
    run = {"name": "eerste", "scenarios": [{"code": "zomer", "calc": True}]}
    form = {
        "run": run,
        "production": {
            "mode": "authorities",
            "authorities": ["38"],
            "run_id": "eerste",
            "layers": ["afwateringseenheden"],
        },
        "when": "hervatten",
        "area_confirmed": True,
    }
    result = browser.dispatch("drainage-design-start-run", form)
    assert result["started"]
    assert result["path"] == str(config)
    assert started[0]["production"]["run_id"] == "eerste"
    assert (
        browser.dispatch("drainage-design-open-run", {"path": str(config)}).get(
            "completed_basis"
        )
        is None
    )

    basis = basis_root / "eerste"
    (basis / "run.json").write_text(
        '{"dataset":"afwateringseenheden","status":"complete"}', encoding="utf-8"
    )
    (basis / "afwateringseenheden.gpkg").touch()
    assert browser.dispatch("drainage-design-open-run", {"path": str(config)})[
        "completed_basis"
    ] == str(basis)
    form["run"]["run_file"] = str(config)
    original = config.read_bytes()
    copied = browser.dispatch(
        "drainage-design-save-run",
        form | {"save_as": True, "run": form["run"] | {"name": "tweede"}},
    )
    assert copied["completed_basis"] == str(basis)
    assert Path(copied["path"]) == basis_root / "tweede" / "run.toml"
    reopened = browser.dispatch("drainage-design-open-run", {"path": copied["path"]})
    assert reopened["run"]["basis"] == str(basis)
    assert reopened["when"] == "analyse"
    assert config.read_bytes() == original

    browser.dispatch("drainage-design-start-run", form)
    assert started[1]["run"]["basis"] == str(basis)
    assert started[1]["when"] == "analyse"

    # Een basis die alleen in metadata.basis_result staat blijft bij import gekoppeld.
    source_bytes = config.read_bytes()
    with monkeypatch.context() as patch:
        active = DataStore(data_dir=tmp_path / "actief", _env_file=None)
        patch.setattr(drainage_design, "DataStore", lambda: active)
        assert tomllib.loads(source_bytes.decode())["metadata"]["basis_result"] == "."
        received = tmp_path / "ontvangen" / basis.name
        shutil.copytree(basis, received)
        received_config = received / "run.toml"
        browser.dialogs.open.return_value = received_config
        imported = browser.dispatch("drainage-design-open-run", {})
        assert imported["run"]["basis"] == str(received)
        assert not imported["run"]["basis_local"]
        assert not imported["run"]["name_locked"]
        assert imported["when"] == "analyse"
        assert imported["run"]["basis_sha256"] == drainage_design.model_checksum(basis)
        assert received_config.read_bytes() == source_bytes
        assert (received / "run.json").read_bytes() == (basis / "run.json").read_bytes()
        # Ook zonder run.basis blijft een opgeslagen controlegetal leidend.
        saved = tomllib.loads(source_bytes.decode())
        saved["run"]["basis_sha256"] = imported["run"]["basis_sha256"]
        received_config.write_bytes(
            drainage_design.drainage_runfile.encode_form(
                saved, metadata=saved["metadata"]
            )
        )
        (received / "afwateringseenheden.gpkg").write_bytes(b"andere inhoud")
        for action in ("drainage-design-open-run", "drainage-design-basis"):
            with pytest.raises(ValueError, match="inhoud.*gewijzigd"):
                browser.dispatch(action, {})
    assert config.read_bytes() == source_bytes

    form["production"]["workers"] = 2
    browser.dispatch("drainage-design-save-run", form)
    browser.dispatch("drainage-design-start-run", form)
    assert (basis / "run.json").is_file()
    assert started[2]["production"]["run_id"] != "eerste"
    assert started[2]["production"]["run_mode"] == "new"
    assert "basis" not in started[2]["run"]


def test_basisrun_menu_en_bestandskeuze(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "voorkeuren"))
    from waterlagen.datastore import DataStore

    store = DataStore(data_dir=tmp_path / "data", _env_file=None)
    monkeypatch.setattr(drainage_design, "DataStore", lambda: store)
    monkeypatch.setattr(app, "DataStore", lambda: store)
    root = store.processed_data_dir / "afwateringseenheden"
    completed = root / "waterschap_38" / "voltooid"
    failed = root / "waterschap_38" / "mislukt"
    for folder, status in ((completed, "complete"), (failed, "failed")):
        folder.mkdir(parents=True)
        (folder / "run.json").write_text(
            '{"dataset":"afwateringseenheden","status":"' + status + '"}',
            encoding="utf-8",
        )
    file = completed / "afwateringseenheden.gpkg"
    file.touch()
    dialogs = Mock()
    browser = app.RunApplication(tmp_path, dialogs)
    assert browser.dispatch("drainage-design-listed-runs", {}) == {"runs": []}
    (entry,) = browser.dispatch("drainage-design-listed-bases", {})["runs"]
    assert entry["path"] == str(completed)
    assert entry["name"] == "voltooid"
    assert entry["scope"] == "waterschap_38"
    assert entry["status"] == "complete"
    assert entry["saved_at"]
    monkeypatch.setattr(
        drainage_design, "_network", lambda folder: {"path": str(folder)}
    )
    dialogs.open.return_value = file
    for action in ("drainage-design-open-run", "drainage-design-basis"):
        with pytest.raises(ValueError, match=r"Kies run\.toml"):
            browser.dispatch(action, {})
    dialogs.open.return_value = None
    assert browser.dispatch("drainage-design-basis", {}) == {"cancelled": True}
    config = completed / "run.toml"
    dialogs.open.return_value = config
    form = {"run": {"name": "voltooid"}, "when": "analyse"}
    config.write_bytes(drainage_design.drainage_runfile.encode_form(form))
    # Ook naast een bestaand model moet de TOML de afwateringseenheden aanwijzen.
    with pytest.raises(ValueError, match="geen bruikbare afwateringseenheden"):
        browser.dispatch("drainage-design-basis", {})
    form["run"]["basis"] = str(completed)
    config.write_bytes(drainage_design.drainage_runfile.encode_form(form))
    assert browser.dispatch("drainage-design-basis", {})["path"] == str(completed)
    assert dialogs.open.call_args.args[1] == "run.toml"
    assert dialogs.open.call_args.kwargs["initialdir"] == root
    dialogs.open.return_value = file
    assert browser.dispatch("upstream-run-choose", {"kind": "basis"}) == {
        "path": str(completed)
    }
    assert dialogs.open.call_args.kwargs["initialdir"] == completed
    reopened = app.RunApplication(tmp_path, dialogs)
    recent = reopened.dispatch("drainage-design-listed-bases", {})["runs"]
    assert recent == [entry | {"recent": True}]
    file.unlink()
    assert reopened.dispatch("drainage-design-listed-bases", {}) == {"runs": []}


def test_gewoon_begin_vraagt_expliciete_externe_aanvoer(tmp_path):
    import geopandas as gpd
    from afwateringseenheden.management_input import managed_input
    from afwateringseenheden.management_link import link_management
    from afwateringseenheden.specific_discharge import downstream
    from afwateringseenheden.upstream_network import DrainageNetwork
    from pyproj import Transformer
    from shapely.geometry import LineString

    point = {
        "code": "IN1",
        "klass": "inlaat",
        "functie": "inlaten",
        "eenheid": "m3/s",
        "xy": Transformer.from_crs(28992, 4326, always_xy=True).transform(
            150000, 400000
        ),
        "aansl": "",
        "van": "",
        "naar": "",
        "vals": {"zomer": {"v": 0.25, "status": ""}},
    }
    source = tmp_path / "inlaat.gpkg"
    drainage_input.save_input(
        source,
        {
            "points": [point],
            "groups": [],
            "scenarios": [{"code": "zomer", "factor": 100}],
        },
    )
    data = managed_input(source)
    lines = gpd.GeoDataFrame(
        {"segment_id": [10], "bron_id": ["hydroobject:a"]},
        geometry=[LineString([(150000, 400000), (150100, 400005)])],
        crs=28992,
    )
    connections = gpd.GeoDataFrame(
        {"van_segment": [], "naar_segment": []}, geometry=[], crs=28992
    )
    network = DrainageNetwork(lines, connections)
    result = link_management(
        data,
        data.select("zomer", source, constant=0),
        network,
        downstream(network),
        gpd.GeoDataFrame(geometry=[], crs=28992),
        2.83,
    )
    assert result.distribution.points.empty
    assert result.notices[0]["segment_id"] == 10
    assert "m³/s altijd" in result.notices[0]["reden"]


@pytest.mark.parametrize(
    ("upstream", "inlets", "has_points", "references", "own_points", "analysis_count"),
    [
        (False, "allebei", True, True, False, 0),
        (True, "allebei", True, True, False, 2),
        (True, "dicht", True, True, False, 1),
        (True, "open", True, False, False, 1),
        (True, "allebei", False, True, False, 1),
        (False, "allebei", True, False, False, 0),
        (True, "dicht", True, True, True, 1),
        (True, "open", True, False, True, 1),
    ],
)
def test_runmaker_gebruikt_alleen_geplande_scenarios_en_analyses(
    tmp_path,
    request,
    upstream,
    inlets,
    has_points,
    references,
    own_points,
    analysis_count,
):
    import geopandas as gpd
    from shapely.geometry import Point
    from runscript_tool_tests.script import read_commands

    basis = request.getfixturevalue("completed_run")
    root = tmp_path / "gedeelde resultaten"
    root.mkdir()
    (root / "winter").mkdir()
    (root / "test-scenarios.qgz").touch()
    (root / "test-scenarios.zip").touch()
    source = tmp_path / "waterverdeling.gpkg"
    source.touch()
    goals = tmp_path / "doelpunten.gpkg"
    if own_points:
        gpd.GeoDataFrame(geometry=[Point(10, 2.5)], crs=28992).to_file(
            goals, layer="eigen_punten"
        )
    run = {
        "basis": str(basis),
        "name": "test",
        "source": str(source),
        "wvSaved": True,
        "points": [{"klass": "inlaat"}] if has_points else [],
        "groups": [],
        "discharge": {
            "root": str(root),
            "replay": [],
            "references": references,
            "zip": True,
        },
        "analyses": {
            "upstream": upstream,
            "upstreamTargets": str(goals) if own_points else "alle-stuwen",
            "goalLayer": "eigen_punten",
            "inlets": inlets,
            "withLines": False,
            "withSub": False,
        },
        "scenarios": [
            {
                "code": code,
                "out": output,
                "calc": True,
                "factor": 100,
                "load": {"type": "vast", "mmd": 2},
            }
            for code, output in (
                ("winter", "winter"),
                ("zomer", "winter-2"),
                ("zomer_droog", "zomer_droog"),
            )
        ],
    }
    app_instance = app.RunApplication(tmp_path, Mock())
    commands = drainage_design._commands(
        app_instance, {"run": run, "production": {}, "when": "analyse"}
    )
    rows = [read_commands(line)[0] for line in commands]

    def value(words, flag):
        return words[words.index(flag) + 1]

    analyses = [row for row in rows if "bovenstrooms" in row]
    assert len(analyses) == analysis_count
    cards = [row for row in rows if "afvoerkaart" in row]
    names = [value(card, "--kies-scenario") for card in cards]
    assert names == ["winter", "zomer", "zomer_droog"]
    assert [value(row, "--uitvoer") for row in cards] == [
        str(basis / "stationaire_afvoer" / f"{name}.gpkg") for name in names
    ]
    assert all(
        "--qgis-project" not in row and "--scenariomap" not in row for row in cards
    )
    assert all(("--waterverdeling" in row) == has_points for row in cards)
    assert all("afvoerkaart-leveren" not in row for row in rows)
    if own_points:
        (point_run,) = [
            row for row in analyses if value(row, "--waterdoelen") == str(goals)
        ]
        assert value(point_run, "--puntenlaag") == "eigen_punten"
        assert all(
            "--puntenlaag" not in row
            for row in analyses
            if value(row, "--waterdoelen") == "alle-stuwen"
        )
    for row in analyses:
        assert not any("referentie" in argument for argument in row)
        if "--inlaten" in row:
            assert value(row, "--inlaten") == str(source)
            assert value(row, "--classificatielaag") == "inlaten_doorlaten"
        else:
            assert "--zonder-inlaten" in row


@pytest.mark.parametrize("recreate", [False, True])
def test_scenario_verwijderen_pruimt_de_velden_en_metadata(tmp_path, recreate):
    import sqlite3
    from contextlib import closing

    from afwateringseenheden.management_input import _read_metadata, managed_input

    source = tmp_path / "oorspronkelijk.gpkg"
    target = tmp_path / "nieuw.gpkg"
    inlet = {
        "code": "IN1",
        "klass": "inlaat",
        "functie": "inlaten",
        "eenheid": "m3/s",
        "xy": [5.5, 51.5],
        "aansl": "passage",
        "van": "",
        "naar": "",
        "vals": {"winter": {"v": 0.25}, "zomer": {"v": 1.5}},
    }
    group_inlet = inlet | {"code": "IN2", "vals": {}}
    group = {
        "name": "Peelkanaal",
        "xy": [5.51, 51.5],
        "ins": ["IN2"],
        "outs": ["RWS"],
        "pos": {"RWS": [5.515, 51.5]},
        "bindings": {"RWS": {"bestemming": "rws"}},
        "rules": {
            code: {"active": True, "r": {"RWS": {"regel": "restant"}}}
            for code in ("winter", "zomer")
        },
    }
    drainage_input.save_input(
        source,
        {
            "points": [inlet, group_inlet],
            "groups": [group],
            "scenarios": [{"code": c, "factor": 100} for c in ("winter", "zomer")],
        },
    )
    with closing(sqlite3.connect(source)) as db, db:
        for field in ("zomer_status", "zomer_functie", "zomer_eenheid"):
            db.execute(f"ALTER TABLE inlaten_doorlaten ADD COLUMN {field} TEXT")
        before_fid = db.execute(
            "SELECT fid FROM scenario WHERE scenario='zomer'"
        ).fetchone()[0]
    before = managed_input(source)
    run = drainage_input.read_input(source)
    run["source"] = str(source)
    run["scenarios"] = [s for s in run["scenarios"] if s["code"] != "zomer"]
    for point in run["points"]:
        point["vals"].pop("zomer")
    if recreate:
        run["scenarios"].append({"code": "zomer", "original": None, "factor": 25})
        run["groups"][0]["rules"].pop("zomer")
    drainage_input.save_input(target, run)
    after = managed_input(target)
    assert after.points.loc["IN1", "winter"] == before.points.loc["IN1", "winter"]
    assert after.group_rules == tuple(
        rule for rule in before.group_rules if rule.scenario == "winter"
    )
    assert set(before.scenarios.index) == {"winter", "zomer"}
    with closing(sqlite3.connect(target)) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(inlaten_doorlaten)")}
        assert not columns.intersection(
            {"zomer_status", "zomer_functie", "zomer_eenheid"}
        )
        assert ("zomer" in columns) == recreate
        row = db.execute("SELECT fid FROM scenario WHERE scenario='zomer'").fetchone()
        overrides = _read_metadata(db)["punten"]["IN1"]["overrides"]
        if recreate:
            assert row[0] != before_fid
            assert overrides["zomer"]["waarde"] is None
        else:
            assert row is None
            assert "zomer" not in overrides


def test_runmaker_weigert_oude_kaartpunten(tmp_path, request):
    basis = request.getfixturevalue("completed_run")
    run = {
        "basis": str(basis),
        "name": "basis",
        "points": [],
        "groups": [],
        "scenarios": [],
        "discharge": {"root": "", "replay": []},
        "analyses": {
            "upstream": True,
            "upstreamTargets": "punten",
            "goals": [{"doel_id": "half-segment", "segment_id": 50}],
            "withLines": False,
            "withSub": False,
        },
    }
    form = {"run": run, "production": {}, "when": "analyse"}
    with pytest.raises(ValueError, match="Oude kaartpunten"):
        drainage_design.dispatch(Mock(project=tmp_path), "preview", form)
    assert not (basis / "bovenstrooms").exists()


def test_twee_sets_uit_run_toml_en_export_zonder_bronmap(tmp_path, request):
    from hashlib import sha256

    from tools.runscript_maken.drainage_runfile import encode_form, read_form
    from tools.runscript_maken.run_execution import _input_digest, execute, export_run
    from tools.runscript_maken.script import read_commands

    model = request.getfixturevalue("standalone_model")
    goals = tmp_path / "Eigen doelen.gpkg"
    gpd.GeoDataFrame(geometry=[Point(2, 0), Point(0, 0)], crs=28992).to_file(
        goals, layer="uitlaten"
    )
    gpd.GeoDataFrame(geometry=[Point(-3, 0)], crs=28992).to_file(
        goals, layer="andere_punten"
    )
    reference = {
        "name": "alle_stuwen-alles_open",
        "scenario": "alles_open",
        "source": "alle-stuwen",
        "withLines": True,
        "withSub": True,
    }
    own = {
        "name": "eigen-punten-winter",
        "scenario": "winter",
        "source": "puntenbestand",
        "path": str(goals),
        "layer": "uitlaten",
    }
    inactive = own | {
        "name": "uitgeschakeld",
        "scenario": "zomer",
        "path": str(tmp_path / "ontbreekt.gpkg"),
    }
    form = {
        "run": {
            "name": "sets",
            "basis": str(model),
            "points": [],
            "groups": [],
            "discharge": {"root": "", "replay": []},
            "scenarios": [
                {"code": code, "calc": False, "available": available}
                for code, available in [
                    ("alles_open", True),
                    ("winter", True),
                    ("zomer", False),
                ]
            ],
            "analyses": {"sets": [reference, own, inactive]},
        },
        "production": {"output_root": str(tmp_path / "resultaten")},
        "when": "analyse",
    }
    script = tmp_path / "Gebied opnieuw.ps1"
    content = encode_form(form, snapshot=True)
    export_run(script, tmp_path, content)
    reopened = read_form(script.with_suffix(".toml"))
    assert reopened["run"]["analyses"]["sets"] == [reference, own, inactive]
    commands = [
        read_commands(command)[0]
        for command in drainage_design._commands(Mock(project=tmp_path), reopened)
    ]
    assert len(commands) == 2
    assert "--met-waterlopen" in commands[0] and "--met-deelvlakken" in commands[0]
    assert commands[1][commands[1].index("--puntenlaag") + 1] == "uitlaten"
    assert commands[1][commands[1].index("--waterdoelen") + 1] == str(goals)
    digest = _input_digest(reopened)
    model_before = model.read_bytes()
    execute(content, sha256(content).hexdigest(), digest, Path.cwd())

    root = (
        tmp_path / "resultaten/afwateringseenheden/testgebied/sets/afwateringsgebieden"
    )
    assert {path.name for path in root.iterdir()} == {
        "alle_stuwen-alles_open.gpkg",
        "eigen-punten-winter.gpkg",
    }
    all_weirs = root / "alle_stuwen-alles_open.gpkg"
    weirs = gpd.read_file(all_weirs, layer="doelen")
    assert weirs.aanvoersegmenten.tolist() == ["[1, 2]", "[4]"]
    assert weirs.geometry.nunique() == 1
    own_areas = root / "eigen-punten-winter.gpkg"
    controls = gpd.read_file(own_areas, layer="controle").set_index("doel_id")
    assert controls.at["punt-2", "reden"] == "Meerdere even nabije waterlopen."
    assert model.read_bytes() == model_before
    assert list(model.parent.iterdir()) == [model]
    assert not (model.parent / "run.json").exists()
    assert not (model.parent / "berekening").exists()

    paths = (all_weirs, own_areas)
    versions = [(path.stat().st_mtime_ns, path.read_bytes()) for path in paths]
    execute(content, sha256(content).hexdigest(), digest, Path.cwd())
    assert [(path.stat().st_mtime_ns, path.read_bytes()) for path in paths] == versions

    gpd.GeoDataFrame(geometry=[Point(2.1, 0)], crs=28992).to_file(
        goals, layer="uitlaten"
    )
    assert _input_digest(reopened) != digest
    with pytest.raises(ValueError, match="gekoppelde invoer wijkt af"):
        execute(content, sha256(content).hexdigest(), digest, Path.cwd())

    saved = read_form(root.parent / "run.toml")
    metadata = {"run_owner": saved["metadata"]["run_owner"]}
    for snapshot, model_hash in (
        (True, ""),
        (True, "ongeldig"),
        (True, "e" * 64),
        (False, None),
    ):
        invalid_form = form | {"run": form["run"] | {"basis_sha256": model_hash}}
        invalid = encode_form(invalid_form, metadata=metadata, snapshot=snapshot)
        with pytest.raises(ValueError, match="inhoud.*gewijzigd"):
            execute(invalid, sha256(invalid).hexdigest(), None, Path.cwd())

    model.write_bytes(model_before + b"gewijzigd")
    try:
        with pytest.raises(ValueError, match="inhoud.*gewijzigd"):
            execute(content, sha256(content).hexdigest(), None, Path.cwd())
    finally:
        model.write_bytes(model_before)
    assert [(path.stat().st_mtime_ns, path.read_bytes()) for path in paths] == versions

    goals.unlink()
    with pytest.raises(ValueError, match="GeoPackage"):
        drainage_design._commands(Mock(project=tmp_path), reopened, preview=True)
    assert weirs.equals(gpd.read_file(all_weirs, layer="doelen"))


def test_extra_doelen_begrenzen_alleen_het_kaartvoorbeeld(tmp_path, monkeypatch):
    path = tmp_path / "doelen.gpkg"
    gpd.GeoDataFrame(
        geometry=[Point(5, 51), Point(5.1, 51), Point(5.2, 51)], crs=4326
    ).to_file(path, layer="doelen")
    monkeypatch.setattr(drainage_design, "GOAL_PREVIEW_LIMIT", 2)
    values = {"path": str(path), "layer": "doelen"}
    preview = drainage_design.dispatch(
        Mock(), "extra-goal-layer", values | {"preview": True}
    )
    assert preview["total"] == 3
    assert preview["coordinates"] == [[5, 51], [5.1, 51]]
    assert drainage_design.dispatch(Mock(), "extra-goal-layer", values) == values
    assert len(drainage_design.read_extra_goals(path, "doelen").points) == 3


def test_runcontrole_leest_alleen_kenmerken_van_de_puntenlaag(tmp_path, monkeypatch):
    from afwateringseenheden import extra_goals
    from runscript_tool_tests import waterlagen_options as options

    path = tmp_path / "doelen.gpkg"
    gpd.GeoDataFrame(geometry=[Point(5, 51)], crs=4326).to_file(path, layer="stuwen")
    args = [
        "--extra-afwateringsdoelen",
        path,
        "--extra-afwateringsdoelen-laag",
        "stuwen",
    ]
    read = Mock(side_effect=AssertionError("Geen puntcontrole bij Runnen"))
    monkeypatch.setattr(extra_goals, "read_file", read)
    with options.preview_goal_checks() as counts:
        options._extra_goals_from_arguments(args)
        options._extra_goals_from_arguments(args)
        assert counts == {(path, "stuwen"): 1}
        with pytest.raises(ValueError, match="geen puntenlaag"):
            options._extra_goals_from_arguments([*args[:-1], "onbekend"])
    read.assert_not_called()
    with options.preview_goal_checks() as counts:
        assert not counts
