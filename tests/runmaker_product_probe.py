"""Probe the Runmaker copied into an unpacked production archive."""

import importlib.util
import json
import os
import stat
import subprocess
import sys
from datetime import date
from importlib.metadata import distribution
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace


def check_publication(project: Path) -> None:
    """Voer de vier bevestigde voorbeelden uit met geïnstalleerde code."""
    from tools.runscript_maken.publication import (
        publicatiecommando,
        read_publication_commands,
    )
    from tools.runscript_maken.script import (
        build_batch_script,
        format_command,
        runfile_commands,
    )
    from wswo_lagen import publicatie

    assert Path(publicatie.__file__).is_relative_to(project / ".pixi")
    entries = {
        entry.name: entry.value
        for entry in distribution("wswo-lagen").entry_points
        if entry.group == "console_scripts"
    }
    assert entries["maak-publicatie"] == "wswo_lagen.publicatie_cli:maak_cli"
    assert entries["verifieer-publicatie"] == "wswo_lagen.publicatie_cli:verifieer_cli"
    data = project / "WSWO data"
    run = data / "processed_data/dem/nederland/run01"
    profile = data / "lvo.datastore"
    config = data / "publicatie.toml"
    assert profile.is_file() and config.is_file() and (run / "run.json").is_file(), data
    output = data / "publicaties"
    reports = project / "proefgebruiker"
    env = os.environ | {
        "HOME": str(reports),
        "USERPROFILE": str(reports),
        "PYTHONUTF8": "1",
        "WATERLAGEN_DATASTORE": str(data / "ontbreekt.datastore"),
    }
    if not env.get("RATTLER_CACHE_DIR"):
        info = subprocess.run(
            ["pixi", "info", "--json"],
            cwd=project,
            stdout=subprocess.PIPE,
            encoding="utf-8",
            check=True,
        )
        env["RATTLER_CACHE_DIR"] = json.loads(info.stdout)["cache_dir"]
    prefix = ["pixi", "run", "--locked", "--environment", "wswo"]

    def run_command(argv: list[str], *, expected: int = 0) -> str:
        result = subprocess.run(
            argv,
            cwd=project,
            env=env,
            input="\n",
            capture_output=True,
            encoding="utf-8",
            timeout=90,
        )
        assert result.returncode == expected, result.stdout + result.stderr
        return result.stdout + result.stderr

    command = [
        *prefix,
        "maak-publicatie",
        "--run",
        str(run),
        "--datastore",
        str(profile),
        "--config",
        str(config),
        "--versie",
        "2026.12.0",
        "--toelichting",
        "Eerste landelijke uitgifte",
        "--uitvoer",
        str(output),
    ]
    assert "Oordeel: geldig" in run_command(command)
    first = output / "hydrodem/2026.12.0"
    first_metadata = (first / "METADATA.jsonld").read_text(encoding="utf-8")
    assert date.today().isoformat() in first_metadata
    assert len(list(first.iterdir())) == 16

    explicit = {
        "opdracht": "maak-publicatie",
        "run": str(run),
        "datastore": str(profile),
        "config": str(config),
        "versie": "2026.12.1",
        "datum": "2026-12-14",
        "toelichting": "Correctie van de legenda",
        "uitvoer": str(output),
    }
    direct = publicatiecommando(project, explicit)
    assert direct[:6] == [*prefix, "maak-publicatie"]
    script = data / "run.bat"
    script.write_text(
        build_batch_script([format_command(direct)], project), encoding="utf-8"
    )
    assert runfile_commands(script) == [direct]
    reopened = read_publication_commands(runfile_commands(script), project)
    assert reopened is not None and publicatiecommando(project, reopened) == direct
    assert reopened["datum"] == "2026-12-14"
    if sys.platform == "win32":
        assert "Oordeel: geldig" in run_command(["cmd", "/d", "/c", str(script)])
    else:
        assert "Oordeel: geldig" in run_command(direct)
    corrected = output / "hydrodem/2026.12.1"
    assert "14-12-2026" in (corrected / "README.md").read_text(encoding="utf-8")
    assert len(list(corrected.iterdir())) == 16

    public = [*prefix, "verifieer-publicatie", str(first)]
    internal = [*public, "--datastore", str(profile)]
    modes = {file: stat.S_IMODE(file.stat().st_mode) for file in first.iterdir()}
    before = {file.name: sha256(file.read_bytes()).hexdigest() for file in modes}
    try:
        for file in modes:
            file.chmod(stat.S_IREAD)
        assert "niet controleerbaar" in run_command(public)
        assert "Oordeel: geldig" in run_command(internal)
        assert {
            file.name: sha256(file.read_bytes()).hexdigest() for file in first.iterdir()
        } == before
    finally:
        for file, mode in modes.items():
            file.chmod(mode)
    checks = list(
        (reports / "Waterlagen/publicatiecontroles").glob("*/publicatiecontrole.json")
    )
    assert len(checks) == 4
    payloads = [json.loads(path.read_bytes()) for path in checks]
    assert sum(payload["published"] for payload in payloads) == 2
    assert any(
        {"bronbestand", "releasebestand"}
        <= {item["code"] for item in payload["findings"] if item["status"] == "geldig"}
        for payload in payloads
        if payload["operation"] == "verificeren"
    )
    assert all(path.with_suffix(".html").is_file() for path in checks)

    # Quotes, percent signs and shell delimiters must remain part of the text.
    note = 'Legenda 100%: "water" & land | controle'
    special = publicatiecommando(
        project, explicit | {"versie": "2026.12.2", "toelichting": note}
    )
    script.write_text(
        build_batch_script([format_command(special)], project), encoding="utf-8"
    )
    assert runfile_commands(script) == [special]
    assert "Oordeel: geldig" in run_command(
        ["cmd", "/d", "/c", str(script)] if sys.platform == "win32" else special
    )
    proven = json.loads((output / "hydrodem/2026.12.2/PROVENANCE.json").read_bytes())
    assert proven["version_notes"] == note
    assert "optie staat dubbel" in run_command(
        [*internal, "--datastore", str(profile)], expected=2
    )
    print(
        "Runmaker WSWO: vier publicatievoorbeelden en BAT-argumenten met spaties en scheidingstekens geslaagd"
    )


def main() -> None:
    """Check only archive code and installed product entries."""
    project = Path(sys.argv[1]).resolve()
    product = sys.argv[2]
    sys.path.insert(0, str(project))
    os.chdir(project)
    profile = project / "proef.datastore"
    profile.write_text("DATA_DIR=./proefdata\n", encoding="utf-8")
    os.environ["WATERLAGEN_DATASTORE"] = str(profile)

    from tools.runscript_maken import browser_app, waterlagen
    from tools.runscript_maken.script import build_batch_script, read_batch_commands
    from tools.runscript_maken.waterlagen_options import OptionValue
    from tools.runscript_maken.waterlagen_runfile import read_runfile
    from tools.runscript_maken.native_dialogs import create_run_window
    from tools.runscript_maken.waterlagen_run_script import format_command

    if "--skip-native" not in sys.argv:
        window = create_run_window()
        window.withdraw()
        window.update_idletasks()
        window.destroy()
    else:
        print("Native Tk-proef expliciet overgeslagen")

    assert Path(browser_app.__file__).is_relative_to(project)
    missing = (
        "wswo_lagen" if product == "afwateringseenheden" else "afwateringseenheden"
    )
    assert importlib.util.find_spec(missing) is None
    expected = (
        ["afwateringseenheden"]
        if product == "afwateringseenheden"
        else ["functioneel_landgebruik", "dem", "inwoners", "autos"]
    )
    assert list(waterlagen.available_layers()) == expected
    application = browser_app.RunApplication(project, None)
    application.boundaries = {}
    assert [key for key, label in application.bootstrap()["layers"]] == expected
    real_run = subprocess.run
    for layer in expected:
        extras = (
            (OptionValue(layer, "ahn-version", "5"),)
            if layer in {"dem", "afwateringseenheden"}
            else ()
        )
        options = waterlagen.RunSettings(
            (layer,),
            ("--bounds", "1.0", "2.0", "3.0", "4.0"),
            "proef",
            workers=8,
            datastore_file=profile,
            output_root=project / "resultaten",
            offline=True,
            extra_options=extras,
        )
        batch = build_batch_script(waterlagen._commands(options, project), project)
        script = project / "run.bat"
        script.write_text(batch, encoding="utf-8")
        assert read_runfile(script, project) == options
        command = read_batch_commands(batch)[0]
        calls = []

        def capture(command, **kwargs):
            calls.append(command)
            return SimpleNamespace(returncode=0)

        waterlagen.subprocess.run = capture
        try:
            assert waterlagen._start(options, project) == 0
        finally:
            waterlagen.subprocess.run = real_run
        assert calls == [command]
        # Exercise the actual installed product entry with the serialized options.
        checked = real_run(
            [*command, "--help"],
            cwd=project,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert checked.returncode == 0, checked.stdout + checked.stderr
        assert "--run-id" in checked.stdout and "--datastore" in checked.stdout
        if extras:
            assert "--ahn-version" in checked.stdout
        if sys.platform == "win32":
            saved_help = project / "help.bat"
            saved_help.write_text(
                build_batch_script([format_command([*command, "--help"])], project),
                encoding="utf-8",
            )
            executed = real_run(
                ["cmd", "/d", "/c", str(saved_help)],
                cwd=project,
                input="\n",
                capture_output=True,
                text=True,
                timeout=60,
            )
            assert executed.returncode == 0, executed.stdout + executed.stderr
            assert "--run-id" in executed.stdout and "--datastore" in executed.stdout
    if product == "afwateringseenheden":
        from tools.runscript_maken.upstream_map import UpstreamMap

        assert callable(UpstreamMap)

        checked = real_run(
            [
                "pixi",
                "run",
                "--locked",
                "--environment",
                product,
                "bovenstrooms",
                "--help",
            ],
            cwd=project,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert checked.returncode == 0, checked.stdout + checked.stderr
    elif "--check-publication" in sys.argv:
        check_publication(project)
    assert missing not in sys.modules
    print(
        f"Runmaker {product}: bootstrap, opgeslagen/directe Pixi-route, heropenen en product-CLI geslaagd"
    )


if __name__ == "__main__":
    main()
