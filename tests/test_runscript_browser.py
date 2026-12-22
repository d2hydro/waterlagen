"""De kaartinterface gebruikt dezelfde bestanden en commando's als productie."""

import importlib
import json
import os
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Point, box, mapping, shape
from test_afwateringseenheden_watersysteem import standalone_model as standalone_model
from test_runmaker_results import _prepare, analysis_run as analysis_run
from test_runscript_maken import REPOSITORY, generator

app = importlib.import_module("runscript_tool_tests.browser_app")
server_module = importlib.import_module("runscript_tool_tests.browser_server")
maps = importlib.import_module("runscript_tool_tests.map_data")
tiles = importlib.import_module("runscript_tool_tests.map_tiles")


def test_map_downloads_keep_production_receipts(tmp_path, monkeypatch):
    from test_administratieve_gebieden import FakeResponse
    from waterlagen.administratieve_gebieden.download import (
        WATERSCHAPSGRENZEN_URL,
        bestuurlijke_gebieden_url,
    )
    from waterlagen.source_provenance import has_source_receipt, read_evidence

    store = maps.DataStore(data_dir=tmp_path / "data")
    monkeypatch.setattr(maps, "DataStore", lambda: store)
    frame = gpd.GeoDataFrame(
        {
            "naam": ["Test"],
            "code": ["01"],
            "waterbeheerdercode": ["01"],
            "nen3610id": ["NL.WBHCODE.01.test.1"],
        },
        geometry=[box(100000, 400000, 101000, 401000)],
        crs="EPSG:28992",
    )
    payloads = {}
    for url, layer in [
        (WATERSCHAPSGRENZEN_URL, "waterschap"),
        (bestuurlijke_gebieden_url(2026), "landgebied"),
    ]:
        path = tmp_path / f"{layer}.gpkg"
        frame.to_file(path, layer=layer)
        payloads[url] = path.read_bytes()

    def get(url, **kwargs):
        return FakeResponse(payloads.pop(url))

    monkeypatch.setattr("waterlagen._http.requests.get", get)
    for _ in range(2):
        result = maps.map_boundaries({"01": "Test"}, lambda message: None)
        assert result["country"]["geometry"]
    assert not payloads
    for name, source in [
        (maps.WATERSCHAPSGRENZEN_FILENAME, "Waterschapsgrenzen"),
        ("BestuurlijkeGebieden_2026.gpkg", "Bestuurlijke Gebieden"),
    ]:
        receipt = read_evidence(store.administratieve_gebieden_dir / name)
        assert has_source_receipt(receipt, "conversion")
        assert receipt.origin.source == source
        assert receipt.origin.supplier == "PDOK"
        assert receipt.software.outputs["file"] == receipt.reference.sha256
        assert (
            receipt.software.inputs["input_1"]
            == receipt.parents["input_1"].reference.sha256
        )


class Dialogs:
    def __init__(self, path):
        self.path = path

    def save(self, *args):
        return self.path

    def open(self, *args):
        return self.path


@pytest.fixture
def values():
    return {
        "mode": "authorities",
        "authorities": ["13", "12"],
        "layers": ["dem", "functioneel_landgebruik"],
        "run_id": "kaartproef",
        "workers": 8,
        "run_mode": "resume",
        "extra_options": [],
    }


@pytest.fixture
def application(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        generator,
        "DataStore",
        lambda: SimpleNamespace(processed_data_dir=tmp_path / "processed"),
    )
    return app.RunApplication(tmp_path, Dialogs(tmp_path / "run.bat"))


def test_startup_status_follows_bootstrap(application, monkeypatch):
    def read_boundaries(names, progress):
        progress("Waterschapsgrenzen downloaden…")
        assert (
            application.dispatch("startup_status", {})["message"]
            == "Waterschapsgrenzen downloaden…"
        )
        return {}

    monkeypatch.setattr(app, "map_boundaries", read_boundaries)
    assert "datastore" in application.dispatch("startup_status", {})["message"]
    application.bootstrap()


def test_scenario_lifecycle_in_edge(application, tmp_path, monkeypatch):
    _run_edge_probe(application, tmp_path, monkeypatch, "run_maken_scenarios.cjs")


def test_distribution_groups_in_edge(application, tmp_path, monkeypatch):
    from shapely.geometry import box, mapping

    application.boundaries = {
        "authorities": {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"code": "38", "name": "Aa en Maas"},
                    "geometry": mapping(box(5.1, 51.3, 5.85, 51.85)),
                }
            ],
        },
        "country": None,
    }
    _run_edge_probe(application, tmp_path, monkeypatch, "run_maken_verdeelpunt.cjs")


def test_point_review_in_edge(application, tmp_path, monkeypatch, request):
    """Toets met het echte netwerk en dezelfde webserver als de Runmaker."""
    drainage = importlib.import_module("runscript_tool_tests.drainage_design")
    model = request.getfixturevalue("standalone_model")
    source = os.environ.get("WATERLAGEN_CONTROLE_RUN")
    if source:
        run = drainage.drainage_runfile.read_form(Path(source) / "run.toml")["run"]
        if distribution := os.environ.get("WATERLAGEN_CONTROLE_INVOER"):
            data = drainage.drainage_input.read_input(Path(distribution))
            points = {point["code"]: point for point in data["points"]}
            assert set(points) == {point["code"] for point in run["points"]}
            run["points"] = [
                point | {k: v for k, v in points[point["code"]].items() if k != "id"}
                for point in run["points"]
            ]
    else:
        run = {"basis": str(model), "basis_sha256": drainage.model_checksum(model)}
    fixture = tmp_path / "model.json"
    fixture.write_text(json.dumps(run), encoding="utf-8")
    store = SimpleNamespace(
        processed_data_dir=tmp_path / "processed",
        source_data_dir=tmp_path / "source_data",
    )
    for module in (app, drainage):
        monkeypatch.setattr(module, "DataStore", lambda: store)
    monkeypatch.setattr(drainage, "recent_basis", lambda root: None)
    server = server_module.create_server(
        application.dispatch, tmp_path / "tiles", entry="drainage_design.html"
    )
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        _run_edge_probe(
            application,
            tmp_path,
            monkeypatch,
            "run_maken_puntstatus.cjs",
            server.url,
            str(fixture),
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_failed_analysis_can_restart_in_edge(tmp_path, monkeypatch, request):
    from tools.runscript_maken import browser_app as real_browser
    from tools.runscript_maken import drainage_design, drainage_results

    application, form, launcher, folder = request.getfixturevalue("analysis_run")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "voorkeuren"))
    store = SimpleNamespace(
        processed_data_dir=folder.parents[2], source_data_dir=tmp_path / "source_data"
    )
    for module in (real_browser, drainage_design):
        monkeypatch.setattr(module, "DataStore", lambda: store)
    monkeypatch.setattr(
        real_browser,
        "available_layers",
        lambda: {"afwateringseenheden": "Afwateringseenheden"},
    )
    monkeypatch.setattr(drainage_design, "_managed_run_root", lambda: tmp_path / "oud")
    form["run"]["points"] = []
    _prepare(application, form, launcher)
    config = folder / "run.toml"
    stored = drainage_design.drainage_runfile.read_form(config)
    error = drainage_results._AnalysisStepFailure(
        "Afwateringsgebieden · Alles open niet opgeslagen. Schijf D: was vol. Maak ruimte vrij en kies opnieuw Starten.",
        disk_needed=6_000_000_000,
    )
    drainage_results.record_planning_failure(
        folder,
        stored["metadata"]["run_owner"],
        drainage_results.status_checksum(config),
        stored["run"]["basis_sha256"],
        error,
    )
    free_marker = tmp_path / "ruimte-vrij"
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _: SimpleNamespace(
            free=30_000_000_000 if free_marker.exists() else 100_000_000
        ),
    )
    launcher.reset_mock()
    server = server_module.create_server(
        application.dispatch, tmp_path / "tiles", entry="drainage_design.html"
    )
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        _run_edge_probe(
            application,
            tmp_path,
            monkeypatch,
            "run_maken_schijfruimte.cjs",
            server.url,
            str(config),
            str(free_marker),
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert launcher.call_count == 1


def test_complete_workspace_in_edge(application, tmp_path, monkeypatch, request):
    """Doorloop de echte Runmaker-server met lokale bestanden en vervang de systeemdialogen."""
    drainage = importlib.import_module("runscript_tool_tests.drainage_design")
    execution = importlib.import_module("runscript_tool_tests.run_execution")
    model = request.getfixturevalue("standalone_model")
    processed = tmp_path / "processed"
    store = SimpleNamespace(
        processed_data_dir=processed, source_data_dir=tmp_path / "source_data"
    )
    for module in (app, drainage):
        monkeypatch.setattr(module, "DataStore", lambda: store)
    monkeypatch.setattr(drainage, "_managed_run_root", lambda: tmp_path / "oud")
    monkeypatch.setattr(drainage, "recent_basis", lambda root: None)
    monkeypatch.setattr(drainage, "remember_basis", lambda root, path: None)
    polygon = box(5.15, 51.62, 5.85, 51.95)
    authority = {
        "type": "Feature",
        "properties": {"code": "38", "name": "Aa en Maas"},
        "geometry": mapping(polygon),
    }
    bounds = {
        "authorities": {"type": "FeatureCollection", "features": [authority]},
        "country": authority | {"geometry": mapping(box(4.0, 51.3, 6.8, 53.1))},
    }
    area = tmp_path / "Eigen gebied.gpkg"
    gpd.GeoDataFrame(geometry=[polygon], crs=4326).to_file(area, layer="grens")
    goals = tmp_path / "Doelen buiten het model.gpkg"
    # Eén punt ligt binnen het model maar te ver van een lijn, het andere buiten de selectie.
    gpd.GeoDataFrame(geometry=[Point(3, -3), Point(10, 0)], crs=28992).to_file(
        goals, layer="doelen"
    )
    export = tmp_path / "Gecontroleerde opzet.ps1"
    relocated = tmp_path / "Ander model.gpkg"
    shutil.copyfile(model, relocated)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "voorkeuren"))
    broken = tmp_path / "verplaatst" / "run.toml"
    broken.parent.mkdir()
    broken.write_bytes(
        drainage.drainage_runfile.encode_form(
            {
                "run": {
                    "name": "verplaatst",
                    "basis": str(tmp_path / "ontbrekende-run"),
                    "basis_sha256": drainage.model_checksum(model),
                    "discharge": {"zip": True},
                },
                "when": "analyse",
            }
        )
    )

    def model_config(path):
        config = path.parent / "run.toml"
        config.write_bytes(
            drainage.drainage_runfile.encode_form(
                {
                    "run": {
                        "name": "bronrun",
                        "basis": str(path),
                        "basis_sha256": drainage.model_checksum(path),
                    },
                    "when": "analyse",
                }
            )
        )
        return config

    model_choices = iter([area, model_config(model), model_config(relocated)])
    open_broken = iter([False, True])
    culverts = tmp_path / "Eigen duikers.gpkg"
    gpd.GeoDataFrame(
        geometry=[LineString([(5.40, 51.8), (5.45, 51.81)])], crs=4326
    ).to_crs(28992).to_file(culverts, layer="duikers")
    hydamo = tmp_path / "Eigen HyDAMO.gpkg"
    gpd.GeoDataFrame(
        {"nen3610id": ["p1"], "categorieoppwaterlichaam": ["primair"]},
        geometry=[LineString([(5.40, 51.8), (5.45, 51.81)])],
        crs=4326,
    ).to_file(hydamo, layer="hydroobject")
    for kind in ("stuw", "gemaal", "duikersifonhevel"):
        gpd.GeoDataFrame(
            {"nen3610id": [kind]}, geometry=[Point(5.41, 51.8)], crs=4326
        ).to_file(hydamo, layer=kind)
    own_files = iter([area, culverts, goals])

    def open_file(purpose, *args, **kwargs):
        if purpose == "Kies run.toml van de bronrun":
            assert args == ("run.toml",)
            return next(model_choices)
        if purpose == "Run openen":
            if next(open_broken):
                return broken
            return next(processed.glob("afwateringseenheden/*/*/run.toml"))
        if purpose == "Eigen HyDAMO (.gpkg)":
            return hydamo
        if purpose == "Bestand kiezen":
            return next(own_files)
        return area

    basis_starts = []
    opened_logs = []
    monkeypatch.setattr(drainage.os, "startfile", opened_logs.append, raising=False)

    def simulate_production(project, content):
        launch = drainage.drainage_runfile.read_form_bytes(content)
        commands = drainage._commands(application, launch)
        basis_argv = execution._planned_steps(project, commands)[0]
        version_index = basis_argv.index("--ahn-version")
        assert basis_argv[version_index + 1] == "4"
        path = drainage._run_path(launch)
        basis_starts.append("--resume" in basis_argv)
        failed = len(basis_starts) == 3
        (path.parent / "run.json").write_text(
            json.dumps(
                {
                    "status": "failed" if failed else "running",
                    "error": "Synthetische rekenfout" if failed else "",
                }
            ),
            encoding="utf-8",
        )
        (path.parent / "productie.log").write_text(
            "2026-12-17 10:05:21,000 INFO [proef] waterlagen.hydamo.download: Downloading GKW HYDAMO GeoPackage\n"
            + (
                "2026-12-17 10:05:22,000 ERROR [proef] afwateringseenheden: Synthetische rekenfout\n"
                if failed
                else ""
            ),
            encoding="utf-8",
        )
        return Mock()

    monkeypatch.setattr(execution, "start_run", simulate_production)
    application.boundaries = bounds
    application.dialogs = Mock(
        open=Mock(side_effect=open_file), save=Mock(return_value=export)
    )
    server = server_module.create_server(
        application.dispatch, tmp_path / "tiles", entry="drainage_design.html"
    )
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        _run_edge_probe(
            application, tmp_path, monkeypatch, "run_maken_werkruimte.cjs", server.url
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert basis_starts == [False, True, True]
    assert len(opened_logs) == 1
    assert opened_logs[0].name == "productie.log" and opened_logs[0].is_relative_to(
        tmp_path
    )
    configs = list(processed.glob("afwateringseenheden/*/*/run.toml"))
    # Zowel de nieuwe run als de analyse met een onvolledige puntenkeuze is opgeslagen.
    assert len(configs) == 2
    forms = [drainage.drainage_runfile.read_form(path) for path in configs]
    (saved,) = [form for form in forms if not form["run"].get("basis")]
    (draft,) = [form for form in forms if form["run"].get("basis")]
    assert Path(draft["run"]["basis"]) == model
    assert draft["run"]["analyses"]["sets"][0]["source"] == "puntenbestand"
    settings = saved["run"]
    assert settings["brand"]["own"][0]["layer"] == "grens"
    assert len(settings["area"]["draw"]) == 3
    assert Path(settings["area"]["file"]).is_file()
    assert export.with_suffix(".toml").is_file() and export.is_file()
    snapshot = drainage.drainage_runfile.read_form(export.with_suffix(".toml"))
    for form in (saved, snapshot):
        assert [
            option
            for option in form["production"]["extra_options"]
            if option["flag"] == "ahn-version"
        ] == [{"layer": "afwateringseenheden", "flag": "ahn-version", "value": "4"}]
    assert not list(processed.rglob("brandlagen.toml"))


def test_berekende_run_aanpassen_in_nieuwe_run_in_edge(
    application, tmp_path, monkeypatch, request
):
    """Een nieuwe run krijgt eigen invoer en geen verwijzing naar berekende resultaten."""
    drainage = importlib.import_module("runscript_tool_tests.drainage_design")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "voorkeuren"))
    store = SimpleNamespace(
        processed_data_dir=tmp_path / "actief", source_data_dir=tmp_path / "bronnen"
    )
    for module in (app, drainage):
        monkeypatch.setattr(module, "DataStore", lambda: store)
    root = store.processed_data_dir / "afwateringseenheden"
    source = root / "testgebied" / "proef"
    source.mkdir(parents=True)
    model = source / "afwateringseenheden.gpkg"
    shutil.copyfile(request.getfixturevalue("standalone_model"), model)
    run = {
        "name": "proef",
        "basis": str(model),
        "basis_local": True,
        "basis_sha256": drainage.model_checksum(model),
        "area": {"mode": "waterschap", "codes": ["38"]},
        "settings": {"workers": 7, "ahn": "4"},
        "scenarios": [{"code": "winter", "calc": True, "load": {"mmd": 2}}],
        "points": [
            {
                "code": "S1",
                "klass": "doorlaat",
                "functie": "verdelen",
                "eenheid": "%",
                "aansl": "passage",
                "vals": {"winter": {"v": 50}},
                "van": "a",
                "naar": "c",
                "x": 400,
                "y": 350,
            }
        ],
        "analyses": {
            "sets": [{"name": "stuwen", "source": "alle-stuwen", "scenario": "winter"}]
        },
    }
    (source / "run.toml").write_bytes(
        drainage.drainage_runfile.encode_form(
            {"run": run, "when": "analyse", "production": {}},
            metadata={"name_locked": True, "run_owner": "test"},
        )
    )
    (source / "kaartselectie.json").write_text(
        json.dumps(
            {"format": 1, "run": "test", "status": "voltooid", "resultaten": []}
        ),
        encoding="utf-8",
    )
    other = source.with_name("proef_tweede")
    other.mkdir()
    other_model = other / model.name
    shutil.copyfile(model, other_model)
    (other / "run.toml").write_bytes(
        drainage.drainage_runfile.encode_form(
            {
                "run": run | {"name": other.name, "basis": str(other_model)},
                "when": "analyse",
                "production": {},
            },
            metadata={"name_locked": True, "run_owner": "test-tweede"},
        )
    )
    from tools.runscript_maken.native_dialogs import remember_directory

    remember_directory(drainage._recent_run_key(), source)
    before = {p: p.read_bytes() for p in source.iterdir()}
    server = server_module.create_server(
        application.dispatch, tmp_path / "tiles", entry="drainage_design.html"
    )
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        _run_edge_probe(
            application, tmp_path, monkeypatch, "run_maken_kopie.cjs", server.url
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert before == {p: p.read_bytes() for p in source.iterdir()}
    target = root / "waterschap_38" / "proef_2"
    saved = drainage.drainage_runfile.read_form(target / "run.toml")
    assert not saved["run"].get("basis")
    assert not saved["run"].get("basis_sha256")
    assert not (target / model.name).exists()
    assert saved["production"]["run_id"] == "proef_2"
    assert saved["run"]["settings"]["workers"] == 8
    assert saved["run"]["analyses"]["sets"][0]["name"] == "stuwen"
    package = drainage.drainage_input.read_input(target / "waterverdeling.gpkg")
    assert package["points"][0]["vals"]["winter"]["v"] == 50


def test_run_uit_andere_map_in_edge(application, tmp_path, monkeypatch, request):
    """Open, bewaar en ontkoppel een echte basis zonder de bronmap te wijzigen."""
    drainage = importlib.import_module("runscript_tool_tests.drainage_design")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "voorkeuren"))
    store = SimpleNamespace(
        processed_data_dir=tmp_path / "actief", source_data_dir=tmp_path / "bronnen"
    )
    for module in (app, drainage):
        monkeypatch.setattr(module, "DataStore", lambda: store)
    source = tmp_path / "ontvangen" / "testgebied" / "voorbeeld"
    source.mkdir(parents=True)
    model = source / "afwateringseenheden.gpkg"
    shutil.copyfile(request.getfixturevalue("standalone_model"), model)
    config = source / "run.toml"
    config.write_bytes(
        drainage.drainage_runfile.encode_form(
            {
                "run": {
                    "name": "voorbeeld",
                    "basis": str(model),
                    "basis_local": True,
                    "basis_sha256": drainage.model_checksum(model),
                    "area": {"mode": "waterschap", "codes": ["38"]},
                },
                "when": "analyse",
                "production": {"output_root": str(source.parent.parent.parent)},
            },
            metadata={"name_locked": True},
        )
    )
    before = {p: p.read_bytes() for p in source.iterdir()}
    application.dialogs = Mock(open=Mock(side_effect=[None, config, config]))
    server = server_module.create_server(
        application.dispatch, tmp_path / "tiles", entry="drainage_design.html"
    )
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        _run_edge_probe(
            application,
            tmp_path,
            monkeypatch,
            "run_maken_andere_map.cjs",
            server.url,
            str(config),
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert before == {p: p.read_bytes() for p in source.iterdir()}
    target = store.processed_data_dir / "afwateringseenheden/testgebied/voorbeeld"
    saved = drainage.drainage_runfile.read_form(target / "run.toml")
    assert saved["run"]["basis"] == str(model)
    assert saved["run"]["basis_sha256"] == drainage.model_checksum(model)
    assert not saved["run"]["basis_local"]
    assert not (target / model.name).exists()


def test_run_verwijderen_in_edge(application, tmp_path, monkeypatch):
    from waterlagen._run_lock import production_lock

    drainage = importlib.import_module("runscript_tool_tests.drainage_design")
    folder = tmp_path / "KOPIE-VOOR-TEST"
    folder.mkdir()
    (folder / "KOPIE-VOOR-TEST").touch()
    store = SimpleNamespace(
        processed_data_dir=folder, source_data_dir=folder / "bronnen"
    )
    for module in (app, drainage):
        monkeypatch.setattr(module, "DataStore", lambda: store)
    root = store.processed_data_dir / "afwateringseenheden" / "waterschap_38"
    for name in ("proef", "andere"):
        directory = root / name
        directory.mkdir(parents=True)
        (directory / "KOPIE-VOOR-TEST").touch()
        form = {
            "run": {
                "name": name,
                "label": name,
                "area": {"mode": "waterschap", "codes": ["38"]},
            },
            "when": "hervatten",
            "production": {},
        }
        (directory / "run.toml").write_bytes(
            drainage.drainage_runfile.encode_run(directory, form, {})
        )
    source = root / "proef"
    drainage.remember_directory(drainage._recent_run_key(), source)
    server = server_module.create_server(
        application.dispatch, tmp_path / "tiles", entry="drainage_design.html"
    )
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        with production_lock(root / "andere"):
            _run_edge_probe(
                application,
                tmp_path,
                monkeypatch,
                "run_maken_verwijderen.cjs",
                server.url,
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert not source.exists()
    assert (root / "andere" / "run.toml").is_file()


def test_extra_goals_in_edge(application, tmp_path, monkeypatch):
    _run_edge_probe(application, tmp_path, monkeypatch, "run_maken_extra_goals.cjs")


def test_area_sets_in_edge(application, tmp_path, monkeypatch):
    _run_edge_probe(application, tmp_path, monkeypatch, "run_maken_area_sets.cjs")


def _run_edge_probe(application, tmp_path, monkeypatch, script, *arguments):
    pytest.importorskip("afwateringseenheden")
    if sys.platform != "win32" or (node := shutil.which("node")) is None:
        pytest.skip("Voor deze proef zijn Node.js en Edge op Windows nodig")
    folder = REPOSITORY / "tests/browser"
    available = subprocess.run(
        [node, "-e", "require(process.env.RUNMAKER_PLAYWRIGHT || 'playwright-core')"],
        cwd=folder,
        capture_output=True,
    )
    if available.returncode:
        pytest.skip("Installeer playwright-core in tests/browser")

    monkeypatch.setenv("PIXI_ENVIRONMENT_NAME", "afwateringseenheden")
    monkeypatch.setattr(
        app, "available_layers", lambda: {"afwateringseenheden": "Afwateringseenheden"}
    )
    if application.boundaries is None:
        application.boundaries = {
            "authorities": {"type": "FeatureCollection", "features": []},
            "country": None,
        }
    fixture = tmp_path / "bootstrap.json"
    fixture.write_text(json.dumps(application.bootstrap()), encoding="utf-8")
    result = subprocess.run(
        [node, str(folder / script), str(fixture), *arguments],
        cwd=folder,
        env=os.environ.copy(),
        capture_output=True,
        encoding="utf-8",
        timeout=50,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_output_root_is_saved_loaded_and_used_for_resume(application, values, tmp_path):
    output = tmp_path / "gekozen resultaten"
    layer = output / "dem/waterschappen_12_13/kaartproef"
    layer.mkdir(parents=True)
    (layer / "run.json").write_text("{}")
    values["output_root"] = str(output)
    commands = application.commands(values)
    assert all(
        "--output-root" in command and str(output) in command for command in commands
    )
    assert "--resume" not in commands[0]
    assert "--resume" in commands[1]
    application.dispatch("save", values)
    loaded = application.dispatch("run_load", {})
    assert loaded["output_root"] == str(output)
    assert application.commands(loaded) == commands
    values["output_root"] = ""
    assert all(
        "--output-root" not in cmd and "--resume" not in cmd
        for cmd in application.commands(values)
    )


def test_main_opens_real_browser_layout(monkeypatch, tmp_path):
    (tmp_path / "pixi.toml").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(generator.sys, "argv", ["runscript_maken.py"])
    opened = []
    monkeypatch.setattr(server_module, "open_browser", opened.append)
    assert generator.main() == 0
    assert opened == [tmp_path]
    html = (server_module.ASSETS / "index.html").read_text("utf-8")
    assert 'src="publication.js"' in html and 'id="rm-map"' in html
    assert 'import("./app.js")' in (server_module.ASSETS / "publication.js").read_text(
        "utf-8"
    )
    assert "data-demo=" not in html
    assert 'id="rm-start"' in html
    assert (
        "tools\\runscript_maken.py" in (REPOSITORY / "envs/run-maken.bat").read_text()
    )


def test_failure_to_open_browser_closes_server(monkeypatch, tmp_path):
    def unexpected_mainloop():
        pytest.fail("A failed browser launch should not start the main loop")

    calls = []
    root = SimpleNamespace(
        withdraw=lambda: None,
        after=lambda *_: None,
        mainloop=unexpected_mainloop,
        destroy=lambda: calls.append("destroy"),
    )
    server = SimpleNamespace(
        url="http://127.0.0.1/",
        serve_forever=lambda: None,
        shutdown=lambda: calls.append("shutdown"),
        server_close=lambda: calls.append("close"),
    )
    native = importlib.import_module("runscript_tool_tests.native_dialogs")
    monkeypatch.setattr(native, "create_run_window", lambda: root)
    monkeypatch.setattr(server_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(server_module, "create_server", lambda *_: server)
    monkeypatch.setattr(server_module.webbrowser, "open", lambda *_, **__: False)
    with pytest.raises(RuntimeError, match="browser kon niet worden geopend"):
        server_module.open_browser(tmp_path)
    assert calls == ["shutdown", "close", "destroy"]


def test_bgt_file_extension_is_shown_in_field_and_picker(application, monkeypatch):
    selection = {"layer": "functioneel_landgebruik", "flag": "bgt-path"}
    application.boundaries = {}
    choices = application.bootstrap()["options"][selection["layer"]]
    option = next(item for item in choices if item["flag"] == selection["flag"])
    assert option["label"] == "Voorbereid BGT-bestand (.gpkg)"
    calls = []
    monkeypatch.setattr(application.dialogs, "open", lambda *args: calls.append(args))
    assert application.dispatch("browse", selection) == {"cancelled": True}
    assert calls == [("Voorbereid BGT-bestand (.gpkg)", "*.gpkg")]


def test_browse_checks_selected_file_and_invalid_path_stops_save(application, values):
    path = application.dialogs.path
    path.write_text("Verkeerd bestand")
    selection = {"layer": "afwateringseenheden", "flag": "eigen-hydamo"}
    chosen = application.dispatch("browse", selection)
    assert chosen == {
        "path": str(path),
        "error": "Kies een bestand van het type .gpkg.",
    }
    assert (
        application.dispatch("validate_path", {**selection, "path": str(path)})
        == chosen
    )
    values["layers"] = ["afwateringseenheden"]
    values["extra_options"] = [{**selection, "value": str(path)}]
    with pytest.raises(ValueError, match="Eigen HyDAMO.*.gpkg"):
        application.dispatch("preview", values)
    with pytest.raises(ValueError, match="Eigen HyDAMO.*.gpkg"):
        application.dispatch("save", {**values, "start": True})
    assert path.read_text() == "Verkeerd bestand"


def test_commands_order_union_and_workers(application, values):
    commands = application.dispatch("preview", values)["commands"]
    assert commands[0].startswith("pixi run --locked functioneel_landgebruik")
    assert commands[1].startswith("pixi run --locked dem")
    assert all("--waterbeheercode '12,13'" in command for command in commands)
    assert all("--workers 8" in command for command in commands)
    assert not any("--resume" in command for command in commands)


@pytest.mark.parametrize(
    "mode,flag", [("resume", "--resume"), ("overwrite", "--overwrite")]
)
def test_existing_run_policy_is_per_layer(application, values, mode, flag):
    target = (
        application.project
        / "processed/functioneel_landgebruik/waterschappen_12_13/kaartproef"
    )
    target.mkdir(parents=True)
    (target / "run.json").write_text("{}")
    values["run_mode"] = mode
    commands = application.commands(values)
    assert flag in commands[0]
    assert flag not in commands[1]


def test_existing_refresh_is_rejected(application, values):
    target = application.project / "processed/dem/waterschappen_12_13/kaartproef"
    target.mkdir(parents=True)
    (target / "run.json").write_text("{}")
    values["refresh_sources"] = True
    with pytest.raises(ValueError, match="nieuwe run"):
        application.commands(values)


def test_save_and_reload_preserves_options(application, values):
    values.update(
        workers=32,
        debug=True,
        extra_options=[{"layer": "dem", "flag": "building-workers", "value": "3"}],
    )
    result = application.dispatch("save", values)
    assert not result["started"]
    path = Path(result["path"])
    assert path.suffix == ".bat"
    assert "pixi run --locked dem" in path.read_text("utf-8")
    loaded = application.dispatch("run_load", {})
    assert loaded["authorities"] == ["12", "13"]
    assert loaded["workers"] == 32 and loaded["debug"]
    assert loaded["extra_options"] == values["extra_options"]


def test_save_start_uses_saved_batch(application, values, monkeypatch):
    scripts = importlib.import_module("runscript_tool_tests.script")
    started = []
    monkeypatch.setattr(
        scripts,
        "start_batch",
        lambda path, project: started.append((path, project)) or SimpleNamespace(pid=1),
    )
    result = application.dispatch("save", {**values, "start": True})
    assert result["started"]
    assert started == [(application.dialogs.path, application.project)]
    assert started[0][0].is_file()


def test_cancel_does_not_start_or_write(application, values, monkeypatch):
    application.dialogs.path = None
    monkeypatch.setattr(
        app, "save_script", lambda *args, **kwargs: pytest.fail("Opslaan na annuleren")
    )
    assert application.dispatch("save", {**values, "start": True}) == {
        "cancelled": True
    }


def test_polygon_roundtrip_crs_and_other_layers(tmp_path):
    target = tmp_path / "gebied.gpkg"
    other = gpd.GeoDataFrame(
        {"naam": ["behouden"]},
        geometry=[box(100000, 500000, 100010, 500010)],
        crs=28992,
    )
    other.to_file(target, layer="ander", driver="GPKG")
    coordinates = [[4.7, 52.6], [4.71, 52.6], [4.71, 52.61], [4.7, 52.61]]
    result = maps.save_polygon(coordinates, target)
    loaded = app.area_from_file(target, layer="gebied")
    assert str(loaded.crs).upper() == "EPSG:28992"
    assert gpd.read_file(target, layer="ander").naam.tolist() == ["behouden"]
    assert (
        shape(result["geometry"])
        .symmetric_difference(
            shape({"type": "Polygon", "coordinates": [coordinates + [coordinates[0]]]})
        )
        .area
        < 1e-9
    )


def test_invalid_polygon_never_replaces_file(tmp_path):
    target = tmp_path / "bestaand.gpkg"
    target.write_bytes(b"niet vervangen")
    with pytest.raises(ValueError):
        maps.save_polygon([[4, 52], [5, 53], [4, 53], [5, 52]], target)
    assert target.read_bytes() == b"niet vervangen"


def test_polygon_layers_and_geometry(application, tmp_path, values):
    target = tmp_path / "selectie.gpkg"
    for layer, x in [("west", 100000), ("oost", 110000)]:
        gpd.GeoDataFrame(geometry=[box(x, 500000, x + 100, 500100)], crs=28992).to_file(
            target, layer=layer, driver="GPKG"
        )
    application.dialogs.path = target
    assert set(application.dispatch("polygon_file", {})["layers"]) == {"west", "oost"}
    result = application.dispatch(
        "polygon_layer", {"path": str(target), "layer": "oost"}
    )
    assert result["feature"]["geometry"]["type"] == "Polygon"
    values.update(mode="file", area_file=str(target), area_layer="oost")
    assert "--area-layer oost" in application.commands(values)[0]


@pytest.mark.parametrize(
    "change",
    [
        {"workers": "1.5"},
        {"workers": 0},
        {"layers": []},
        {"authorities": []},
        {"authorities": ["999"]},
        {"mode": "draw", "drawing_saved": False},
    ],
)
def test_invalid_form_is_rejected(application, values, change):
    with pytest.raises(ValueError):
        application.commands({**values, **change})


@pytest.fixture
def http_server(application, tmp_path):
    server = server_module.create_server(application.dispatch, tmp_path / "tiles")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


def test_http_preview_and_actual_layout(http_server, values):
    with urlopen(http_server.url) as response:
        text = response.read().decode()
        assert response.headers.get_content_type() == "text/html"
        for control in ("rm-choose-authorities", "rm-map", "rm-preview"):
            assert f'id="{control}"' in text
    request = Request(
        http_server.url + "api/preview",
        json.dumps(values).encode(),
        {"Content-Type": "application/json"},
    )
    with urlopen(request) as response:
        assert len(json.load(response)["commands"]) == 2


def test_http_rejects_foreign_origin_and_unknown_session(http_server, values):
    for address, headers in [
        (http_server.url + "api/save", {"Origin": "https://example.com"}),
        (
            http_server.url.split(http_server.url.split("/")[-2])[0] + "wrong/api/save",
            {},
        ),
    ]:
        request = Request(
            address,
            json.dumps(values).encode(),
            {"Content-Type": "application/json", **headers},
        )
        with pytest.raises(HTTPError) as error:
            urlopen(request)
        assert error.value.code == 403


def test_pdok_tiles_support_detail_and_reuse_cache(tmp_path, monkeypatch):
    requested = []

    class Response:
        headers = {"Content-Type": "image/jpeg"}
        content = b"\xff\xd8test"

        def raise_for_status(self):
            pass

    monkeypatch.setattr(
        tiles.requests, "get", lambda url, **kwargs: requested.append(url) or Response()
    )
    first = tiles.tile(tmp_path, "aerial", 21, 1076114, 687430)
    assert tiles.tile(tmp_path, "aerial", 21, 1076114, 687430) == first
    assert len(requested) == 1
    assert "Actueel_orthoHR/EPSG:3857/21/" in requested[0]
    with pytest.raises(ValueError):
        tiles.tile(tmp_path, "streets", 21, 1, 1)


@pytest.mark.parametrize("mixed", [False, True])
def test_another_file_after_unsuitable_area(http_server, application, tmp_path, mixed):
    from shapely.geometry import Point

    unsuitable = tmp_path / "ongeschikt.gpkg"
    geometries = [Point(100000, 500000)]
    if mixed:
        geometries.append(box(100000, 500000, 100100, 500100))
    gpd.GeoDataFrame(geometry=geometries, crs=28992).to_file(
        unsuitable, layer="gemengd", driver="GPKG"
    )
    valid = tmp_path / "gebied.gpkg"
    gpd.GeoDataFrame(geometry=[box(110000, 500000, 110100, 500100)], crs=28992).to_file(
        valid, layer="gebied", driver="GPKG"
    )

    def request(action, values):
        with urlopen(
            Request(
                http_server.url + "api/" + action,
                json.dumps(values).encode(),
                {"Content-Type": "application/json"},
            )
        ) as response:
            return json.load(response)

    application.dialogs.path = unsuitable
    with pytest.raises(HTTPError) as error:
        if mixed:
            request("polygon_layer", {"path": str(unsuitable), "layer": "gemengd"})
        else:
            request("polygon_file", {})
    assert error.value.code == 400
    application.dialogs.path = valid
    assert request("polygon_file", {}) == {"path": str(valid), "layers": ["gebied"]}
    result = request("polygon_layer", {"path": str(valid), "layer": "gebied"})
    assert shape(result["feature"]["geometry"]).is_valid


def test_native_dialog_recovers_after_cancel_and_error(tmp_path, monkeypatch):
    native = importlib.import_module("runscript_tool_tests.native_dialogs")
    try:
        root = native.tk.Tk()
    except native.tk.TclError as error:
        if "display" not in str(error).lower():
            raise
        pytest.skip("Voor de venstercontrole is een grafisch scherm nodig")
    root.withdraw()
    dialogs = native.NativeDialogs(root, tmp_path)
    monkeypatch.setattr(dialogs, "_call", lambda action: action())
    results = iter(
        ["", OSError("Bestand niet bereikbaar"), str(tmp_path / "ander.gpkg")]
    )
    owners = []

    def choose(**options):
        owner = options["parent"]
        owners.append(owner)
        assert owner.winfo_viewable()
        assert not owner.overrideredirect()
        assert (owner.winfo_width(), owner.winfo_height()) == (1, 1)
        if sys.platform == "win32":
            # X11 reports window-manager state; Xvfb has no window manager.
            assert owner.attributes("-alpha") == 0
            assert owner.attributes("-toolwindow")
            assert owner.attributes("-topmost")
        value = next(results)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(native.filedialog, "askopenfilename", choose)
    try:
        assert dialogs.open("Gebied", "*.gpkg") is None
        with pytest.raises(OSError, match="bereikbaar"):
            dialogs.open("Gebied", "*.gpkg")
        assert dialogs.open("Gebied", "*.gpkg") == tmp_path / "ander.gpkg"
        assert all(not owner.winfo_exists() for owner in owners)
    finally:
        root.destroy()


def test_file_dialog_disposes_owner_after_cancel_and_error(tmp_path, monkeypatch):
    native = importlib.import_module("runscript_tool_tests.native_dialogs")
    dialogs = native.NativeDialogs(Mock(), tmp_path)
    owners = [Mock(), Mock(), Mock()]
    monkeypatch.setattr(native.tk, "Toplevel", Mock(side_effect=owners))
    monkeypatch.setattr(dialogs, "_call", lambda action: action())
    selected = tmp_path / "gebied.gpkg"
    choose = Mock(side_effect=["", OSError("Geen toegang"), str(selected)])
    monkeypatch.setattr(native.filedialog, "askopenfilename", choose)

    assert dialogs.open("Eigen DTM-VRT", "*.vrt") is None
    assert choose.call_args.kwargs["title"] == "Eigen DTM-VRT"
    assert choose.call_args.kwargs["filetypes"][0] == ("*.vrt", "*.vrt")
    with pytest.raises(OSError, match="Geen toegang"):
        dialogs.open("Gebied", "*.gpkg")
    assert dialogs.open("Gebied", "*.gpkg *.geojson *.json") == selected
    assert choose.call_args.kwargs["filetypes"][0] == (
        "*.gpkg; *.geojson; *.json",
        "*.gpkg *.geojson *.json",
    )
    assert [call.kwargs["parent"] for call in choose.call_args_list] == owners
    for owner in owners:
        owner.attributes.assert_any_call("-alpha", 0)
        owner.attributes.assert_any_call("-topmost", True)
        owner.destroy.assert_called_once_with()


def test_save_dialog_shows_batch_type_and_extension(tmp_path, monkeypatch):
    native = importlib.import_module("runscript_tool_tests.native_dialogs")
    dialogs = native.NativeDialogs(Mock(), tmp_path)
    monkeypatch.setattr(dialogs, "_call", lambda action: action())
    monkeypatch.setattr(dialogs, "_file_dialog", lambda action: action(None))
    filename = "bovenstrooms-gebied.bat"
    choose = Mock(return_value=str(tmp_path / filename))
    monkeypatch.setattr(native.filedialog, "asksaveasfilename", choose)

    assert dialogs.save("Bewaar het runscript voor deze analyse", ".bat", filename) == (
        tmp_path / filename
    )
    options = choose.call_args.kwargs
    assert options["filetypes"] == [("Batchbestand (*.bat)", "*.bat")]
    assert options["defaultextension"] == ".bat"
    assert options["initialfile"] == filename


def test_native_dialog_remembers_directory_by_purpose_after_restart(
    tmp_path, monkeypatch
):
    native = importlib.import_module("runscript_tool_tests.native_dialogs")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "preferences"))
    monkeypatch.setattr(native.NativeDialogs, "_call", lambda self, action: action())
    monkeypatch.setattr(
        native.NativeDialogs, "_file_dialog", lambda self, action: action(None)
    )
    files = tmp_path / "invoer"
    exports = tmp_path / "uitvoer"
    files.mkdir()
    exports.mkdir()

    choose_open = Mock(side_effect=[str(files / "kunstwerken.gpkg"), "", "", "", ""])
    choose_save = Mock(side_effect=[str(exports / "uitvoer.gpkg"), ""])
    monkeypatch.setattr(native.filedialog, "askopenfilename", choose_open)
    monkeypatch.setattr(native.filedialog, "asksaveasfilename", choose_save)
    dialogs = native.NativeDialogs(Mock(), tmp_path)
    title = "Open inlaten en doorlaten"

    assert dialogs.open(title, "*.gpkg") == files / "kunstwerken.gpkg"
    assert dialogs.save(title, ".gpkg", "uitvoer.gpkg") == exports / "uitvoer.gpkg"

    dialogs = native.NativeDialogs(Mock(), tmp_path)
    assert dialogs.open("Open doelen", "*.gpkg") is None
    assert choose_open.call_args.kwargs["initialdir"] == tmp_path
    assert dialogs.open(title, "*.gpkg") is None
    assert choose_open.call_args.kwargs["initialdir"] == files
    assert dialogs.open(title, "*.gpkg") is None
    assert choose_open.call_args.kwargs["initialdir"] == files
    assert dialogs.save(title, ".gpkg", "voorgestelde-naam.gpkg") is None
    assert choose_save.call_args.kwargs["initialdir"] == exports
    assert choose_save.call_args.kwargs["initialfile"] == "voorgestelde-naam.gpkg"

    files.rmdir()
    assert dialogs.open(title, "*.gpkg") is None
    assert choose_open.call_args.kwargs["initialdir"] == tmp_path


def test_native_directory_prefers_current_run_and_remembers_selected_folder(
    tmp_path, monkeypatch
):
    native = importlib.import_module("runscript_tool_tests.native_dialogs")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "preferences"))
    monkeypatch.setattr(native.NativeDialogs, "_call", lambda self, action: action())
    monkeypatch.setattr(
        native.NativeDialogs, "_file_dialog", lambda self, action: action(None)
    )
    selected = tmp_path / "gekozen"
    current = tmp_path / "huidige-run"
    fallback = tmp_path / "standaard"
    for folder in (selected, current, fallback):
        folder.mkdir()
    choose = Mock(side_effect=[str(selected), "", "", ""])
    monkeypatch.setattr(native.filedialog, "askdirectory", choose)
    dialogs = native.NativeDialogs(Mock(), tmp_path)
    title = "Kies de resultatenmap"

    assert dialogs.directory(title, fallback=fallback) == selected
    assert choose.call_args.kwargs["initialdir"] == fallback
    assert dialogs.directory(title, initialdir=current, fallback=fallback) is None
    assert choose.call_args.kwargs["initialdir"] == current
    assert dialogs.directory(title, fallback=fallback) is None
    assert choose.call_args.kwargs["initialdir"] == selected
    assert dialogs.directory("Kies een voltooide afwateringseenhedenrun") is None
    assert choose.call_args.kwargs["initialdir"] == tmp_path


def test_confirm_overwriting_defaults_to_no(tmp_path, monkeypatch):
    native = importlib.import_module("runscript_tool_tests.native_dialogs")
    dialogs = native.NativeDialogs(Mock(), tmp_path)
    monkeypatch.setattr(dialogs, "_call", lambda action: action())
    monkeypatch.setattr(dialogs, "_file_dialog", lambda action: action(None))
    ask = Mock(side_effect=[native.messagebox.NO, native.messagebox.YES])
    monkeypatch.setattr(native.messagebox, "askquestion", ask)

    files = "afvoer.bat\nafvoer.doelen.gpkg"
    assert not dialogs.confirm(
        "Analyse overschrijven", "Bestanden vervangen?", detail=files
    )
    assert dialogs.confirm(
        "Analyse overschrijven", "Bestanden vervangen?", detail=files
    )
    assert ask.call_args.kwargs["default"] == native.messagebox.NO
    assert ask.call_args.kwargs["detail"] == files


def test_native_dialog_rejects_second_request_and_accepts_retry(monkeypatch):
    native = importlib.import_module("runscript_tool_tests.native_dialogs")
    root = SimpleNamespace(after=lambda *_: None)
    dialogs = native.NativeDialogs(root, Path.cwd())
    queued = threading.Event()
    put = dialogs.pending.put

    def enqueue(request):
        put(request)
        queued.set()

    monkeypatch.setattr(dialogs.pending, "put", enqueue)
    monkeypatch.setattr(dialogs, "_file_dialog", lambda *_: "")
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(dialogs.open, "Openen", "*.toml")
        try:
            assert queued.wait(timeout=2)
            second = pool.submit(dialogs.directory, "Map kiezen")
            with pytest.raises(ValueError, match="Sluit eerst"):
                second.result(timeout=2)
        finally:
            dialogs._poll()
            if not dialogs.pending.empty():
                dialogs._poll()
        assert first.result(timeout=2) is None
        queued.clear()
        retry = pool.submit(dialogs.open, "Openen", "*.toml")
        assert queued.wait(timeout=2)
        dialogs._poll()
        assert retry.result(timeout=2) is None


@pytest.mark.parametrize("host_result", ["blocked", "uninitialized", "closed"])
@pytest.mark.parametrize("browser_works", [True, False])
def test_windows_host_uses_existing_session_on_fallback(
    monkeypatch, tmp_path, host_result, browser_works, capsys
):
    monkeypatch.setenv("PIXI_ENVIRONMENT_NAME", "afwateringseenheden")
    native = importlib.import_module("runscript_tool_tests.native_dialogs")
    original_server = server_module.create_server
    pending = []
    quitting = []
    opened = []

    def create_server(dispatch, cache):
        return original_server(lambda action, values: {}, cache)

    def after(delay, callback):
        pending.append(callback)

    def mainloop():
        while not quitting:
            assert pending, "Session stopped scheduling lifecycle checks"
            pending.pop(0)()

    root = SimpleNamespace(
        withdraw=lambda: None,
        after=after,
        mainloop=mainloop,
        quit=lambda: quitting.append(True),
        destroy=lambda: None,
    )
    monkeypatch.setattr(native, "create_run_window", lambda: root)
    monkeypatch.setattr(server_module, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(server_module, "create_server", create_server)
    monkeypatch.setattr(
        server_module.subprocess,
        "STARTUPINFO",
        lambda: SimpleNamespace(dwFlags=0),
        raising=False,
    )
    monkeypatch.setattr(
        server_module.subprocess, "STARTF_USESHOWWINDOW", 1, raising=False
    )

    def host(args, **kwargs):
        if host_result == "blocked":
            raise PermissionError("start geblokkeerd")
        return SimpleNamespace(poll=lambda: 0 if host_result == "closed" else 1)

    def fallback(url, **kwargs):
        opened.append(url)
        with urlopen(url, timeout=3) as response:
            assert response.status == 200
        if browser_works:
            assert "De Runmaker is geopend" not in capsys.readouterr().out
            for _ in range(2):
                req = Request(
                    url + "api/bootstrap", b"{}", {"Content-Type": "application/json"}
                )
                with urlopen(req, timeout=3) as reply:
                    assert json.load(reply) == {}
            root.after(0, lambda: root.after(0, root.quit))
        return browser_works

    monkeypatch.setattr(server_module.subprocess, "Popen", host)
    monkeypatch.setattr(server_module.webbrowser, "open", fallback)
    if host_result != "closed" and not browser_works:
        with pytest.raises(RuntimeError, match="browser kon niet"):
            server_module.open_browser(tmp_path)
    else:
        server_module.open_browser(tmp_path)
    assert len(opened) == (0 if host_result == "closed" else 1)
    output = capsys.readouterr().out
    assert "http://" not in output
    assert output.count("De Runmaker is geopend. Laat dit venster open.") == int(
        bool(opened) and browser_works
    )


def test_empty_authority_selection_shows_runmaker_message(application, values):
    with pytest.raises(ValueError, match="Kies minstens één waterschap"):
        application.commands({**values, "authorities": []})
    assert (
        "--waterbeheercode"
        in application.commands({**values, "authorities": ["12"]})[0]
    )


def test_afvoerraster_kaartvoorbeeld(tmp_path):
    import base64
    from io import BytesIO

    import numpy as np
    import rasterio
    from PIL import Image

    design = importlib.import_module("runscript_tool_tests.drainage_design")
    path = tmp_path / "afvoer.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=1024,
        height=128,
        count=1,
        dtype="float32",
        nodata=-999,
        crs=28992,
        transform=rasterio.transform.from_origin(160000, 400000, 5, 5),
    ) as dst:
        data = np.ones((128, 1024), dtype="float32")
        data[:, 0:50] = -999
        data[:, 500:] = 2
        dst.write(data, 1)
    result = design.dispatch(None, "raster-preview", {"path": str(path)})
    image = Image.open(BytesIO(base64.b64decode(result["png"])))
    assert image.size == (512, 64)
    assert image.getpixel((1, 32))[3] == 0
    assert image.getpixel((100, 32))[0] > image.getpixel((400, 32))[0]
    assert 5 < result["bounds"][0] < 6
