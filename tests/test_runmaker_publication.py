"""Toets het publicatiescherm met de lokale Runmaker-server."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from threading import Thread

import pytest
from publication_fixtures import (
    build_publication_productions as build_publication_productions,
)
from shapely.geometry import box, mapping
from test_publicatie_cli import export_hydrodem_fixture
from test_software_provenance import release_fixtures as release_fixtures

from tools.runscript_maken.browser_app import RunApplication
from tools.runscript_maken.browser_server import create_server
from tools.runscript_maken.publication import PublicationApplication, publicatiecommando
from tools.runscript_maken.script import (
    build_batch_script,
    format_command,
    runfile_commands,
)
from wswo_lagen.publicatie import maak_publicatie

REPO = Path(__file__).resolve().parents[1]


def test_publicatiestart_zonder_datastore(tmp_path, monkeypatch):
    from tools.runscript_maken import browser_server, datastore_window

    spec = importlib.util.spec_from_file_location(
        "runmaker_launcher", REPO / "tools/runscript_maken.py"
    )
    assert spec is not None and spec.loader is not None
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIXI_ENVIRONMENT_NAME", raising=False)
    monkeypatch.setattr(sys, "argv", ["runscript_maken.py"])
    monkeypatch.setenv("WATERLAGEN_DATASTORE", str(tmp_path / "verdwenen.datastore"))
    choices = []
    opened = []

    def choose(project, *, publication):
        choices.append((project, publication))
        return "publicatie"

    monkeypatch.setattr(datastore_window, "choose_profile", choose)
    monkeypatch.setattr(
        browser_server,
        "open_browser",
        lambda project, **kwargs: opened.append((project, kwargs)),
    )
    assert launcher.main() == 0
    assert choices == [(tmp_path, True)]
    assert opened == [(tmp_path, {"publication": True})]


def test_afwateringsomgeving_biedt_geen_publicatie(tmp_path, monkeypatch):
    monkeypatch.setenv("PIXI_ENVIRONMENT_NAME", "afwateringseenheden")
    application = RunApplication(tmp_path, None)
    assert application.dispatch("workspaces", {})["publication"] is False


def test_publicatiescherm_in_edge(publication_productions, tmp_path, monkeypatch):
    monkeypatch.delenv("PIXI_ENVIRONMENT_NAME", raising=False)
    folder = REPO / "tests/browser"
    if sys.platform != "win32" or (node := shutil.which("node")) is None:
        pytest.skip("Deze proef gebruikt Edge en Node.js op Windows")
    if subprocess.run(
        [node, "-e", "require('playwright-core')"], cwd=folder, capture_output=True
    ).returncode:
        pytest.skip("Installeer playwright-core in tests/browser")

    data = tmp_path / "WSWO data"
    export_hydrodem_fixture(publication_productions, data)
    run = data / "processed_data/dem/nederland/run01"
    profile = data / "lvo.datastore"
    config = data / "publicatie.toml"
    output = data / "publicaties"
    home = tmp_path / "gebruiker"
    browser_environment = os.environ.copy()
    for key in ("HOME", "USERPROFILE", "LOCALAPPDATA"):
        monkeypatch.setenv(key, str(home))
    monkeypatch.setenv("WATERLAGEN_DATASTORE", str(data / "ontbreekt.datastore"))
    good = maak_publicatie(
        run=run,
        datastore=profile,
        config=config,
        uitvoer=output,
        versie="2026.12.2",
        datum="2026-12-14",
        toelichting="Browserproef",
    )
    assert good.package is not None, good.report
    script = data / "run.bat"
    internal_script = data / "intern.bat"
    internal_script.write_text(
        build_batch_script(
            [
                format_command(
                    publicatiecommando(
                        tmp_path,
                        {
                            "opdracht": "verifieer-publicatie",
                            "pakket": str(good.package),
                            "datastore": str(data / "ontbreekt.datastore"),
                            "intern": True,
                        },
                    )
                )
            ],
            tmp_path,
        ),
        encoding="utf-8",
    )

    openings = iter((script, internal_script))
    switches = iter((None, profile))

    class Dialogs:
        def datastore_profile(self):
            return next(switches)

        def directory(self, title):
            return {
                "Kies de landelijke runmap": run,
                "Kies de uitvoermap": output,
                "Kies de publicatiemap": good.package,
            }[title]

        def open(self, title, pattern):
            if title == "Run laden":
                return next(openings)
            return {
                "Kies publicatie.toml": config,
                "Kies het interne datastoreprofiel": profile,
            }[title]

        def save(self, *args):
            return script

    called = []
    launch = PublicationApplication._run

    def run_with_current_python(self, attempt, command, token):
        called.append(command)
        launch(
            self,
            attempt,
            [sys.executable, "-m", "wswo_lagen.publicatie_cli", *command[3:]],
            token,
        )

    # Keep the actual CLI and subprocess transport; the separate installed probe runs Pixi.
    monkeypatch.setattr(PublicationApplication, "_run", run_with_current_python)
    application = RunApplication(tmp_path, Dialogs())
    application.production_profile_selected = False
    polygon = box(5.15, 51.62, 5.85, 51.95)
    authority = {
        "type": "Feature",
        "properties": {"code": "38", "name": "Aa en Maas"},
        "geometry": mapping(polygon),
    }
    application.boundaries = {
        "authorities": {"type": "FeatureCollection", "features": [authority]},
        "country": authority | {"geometry": mapping(box(4.0, 51.3, 6.8, 53.1))},
        "providers": [],
    }
    server = create_server(application.dispatch, tmp_path / "kaartcache")
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            [node, str(folder / "publication.cjs"), server.url],
            cwd=folder,
            env=browser_environment,
            capture_output=True,
            encoding="utf-8",
            timeout=60,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert result.returncode == 0, result.stdout + result.stderr
    assert called == runfile_commands(script)
    assert "--datastore" not in called[0]
    assert (
        len(
            list(
                (home / "Waterlagen/publicatiecontroles").glob(
                    "*/publicatiecontrole.json"
                )
            )
        )
        == 2
    )
    assert json.loads((run / "run.json").read_bytes())["status"] == "complete"
