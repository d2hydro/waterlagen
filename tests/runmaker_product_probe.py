"""Probe the Runmaker copied into an unpacked production archive."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace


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
    assert missing not in sys.modules
    print(
        f"Runmaker {product}: bootstrap, opgeslagen/directe Pixi-route, heropenen en product-CLI geslaagd"
    )


if __name__ == "__main__":
    main()
