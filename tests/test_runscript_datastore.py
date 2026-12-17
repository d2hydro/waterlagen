"""Controleer de datastorekeuze, gedeelde scripts en opslagpaden."""

import json
import runpy
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from dotenv import dotenv_values
from waterlagen.datastore import DataStore

LAUNCHER = Path(__file__).resolve().parents[1] / "tools/runscript_maken.py"


def test_choose_named_profile_ignores_env(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(LAUNCHER.parents[1]))
    from tools.runscript_maken import datastore_window

    folder = tmp_path / "team"
    folder.mkdir()
    profile = folder / "HHNK.datastore"
    profile.write_text(
        "DATA_DIR=./data\nAHN_DATA_DIR=maps\nAHN4_DATA_DIR=archive\nTOP10NL_FILE=mine.gpkg\n",
        encoding="utf-8",
    )
    env = tmp_path / ".env"
    env.write_text("SOURCE_DATA_DIR=wrong\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WATERLAGEN_DATASTORE", str(profile))
    monkeypatch.setattr(datastore_window, "choose_profile", lambda project: profile)
    assert runpy.run_path(str(LAUNCHER))["choose_datastore"](tmp_path)
    store = DataStore()
    assert store.source_data_dir == folder / "data/source_data"
    assert store.ahn_tiles(6) == folder / "maps/AHN6"
    assert store.ahn_tiles(4) == folder / "archive"
    assert store.top10nl_path == folder / "mine.gpkg"
    assert env.read_text() == "SOURCE_DATA_DIR=wrong\n"


def test_original_cache_and_cancel(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(LAUNCHER.parents[1]))
    from tools.runscript_maken import datastore_window

    monkeypatch.setattr(datastore_window, "choose_profile", lambda project: None)
    assert not runpy.run_path(str(LAUNCHER))["choose_datastore"](tmp_path)
    assert not (tmp_path / ".env").exists()
    store = DataStore(data_dir=tmp_path)
    assert store.ahn_tiles(4) == store.source_data_dir / "ahn/dtm_05"
    assert store.ahn_tiles(5) == store.source_data_dir / "ahn/ahn5/dtm_05"
    paths = datastore_window.profile_paths(tmp_path / ".datastore", {"DATA_DIR": "."})
    assert paths["AHN4_DATA_DIR"] == paths["AHN_DATA_DIR"] / "ahn4"
    assert paths["AHN_DOWNLOAD_DIR"] == paths["AHN_DATA_DIR"]
    assert not paths["AHN_DATA_DIR"].exists()


def test_save_profile_preserves_comments_and_unrelated_settings(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(LAUNCHER.parents[1]))
    from tools.runscript_maken.datastore_window import write_profile

    profile = tmp_path / "nieuw.datastore"
    before = "# Team HHNK\nDATA_DIR=./data\nEXTRA=waarde\n"
    write_profile(
        profile,
        before,
        {"DATA_DIR": "./data", "AHN_DATA_DIR": "AHN"},
        {"DATA_DIR": "./data"},
    )
    assert "# Team HHNK" in profile.read_text()
    assert dotenv_values(profile) == {
        "DATA_DIR": "./data",
        "AHN_DATA_DIR": "AHN",
        "EXTRA": "waarde",
    }


def test_datastorepad_in_batch_is_leesbaar(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(LAUNCHER.parents[1]))
    from tools.runscript_maken.script import build_batch_script
    from tools.runscript_maken.waterlagen import RunSettings, _commands
    from tools.runscript_maken.waterlagen_runfile import read_runfile

    root = tmp_path / "model"
    root.mkdir()
    profile = tmp_path / "Mijn HHNK.datastore"
    profile.write_text("DATA_DIR=./data")
    path = tmp_path / "run.bat"
    cmd = _commands(
        RunSettings(("dem",), ("--area", "nederland"), "kort", datastore_file=profile)
    )
    assert "--ahn-version latest" in cmd[0]
    path.write_text(build_batch_script(cmd, root), encoding="utf-8")
    assert f'"{profile}"' in path.read_text(encoding="utf-8")
    assert read_runfile(path, root).datastore_file == profile

    legacy = path.read_text(encoding="utf-8").replace(
        f'"{profile}"', '"%~dp0Mijn HHNK.datastore"'
    )
    path.write_text(legacy, encoding="utf-8")
    assert read_runfile(path, root).datastore_file == profile


def test_shared_ahn_download_map_from_datastore_and_override(tmp_path, monkeypatch):
    from waterlagen.ahn import storage

    source = tmp_path / "team"
    source.mkdir()
    profile = tmp_path / "team.datastore"
    profile.write_text("AHN_DOWNLOAD_DIR=./downloads\n", encoding="utf-8")
    monkeypatch.setenv("AHN_DOWNLOAD_DIR", str(tmp_path / "unrelated"))
    monkeypatch.delenv("WATERLAGEN_INTERACTIVE_DOWNLOAD", raising=False)

    store = DataStore(_env_file=profile)
    assert store.ahn_download_directory == tmp_path / "downloads"
    tile_storage = storage.TileStorage(store, 6, "dtm_05", "km")
    assert (
        tile_storage.download_target(3, local_only=True)
        == tmp_path / "downloads/ahn6/dtm_05/km"
    )

    override = tmp_path / "run"
    run_store = DataStore(_env_file=profile, ahn_download_dir=override)
    tile_storage = storage.TileStorage(run_store, 6, "dtm_05", "km")
    assert (
        tile_storage.download_target(3, local_only=True) == override / "ahn6/dtm_05/km"
    )
    assert list(source.iterdir()) == []


@pytest.mark.parametrize("confirm", [True, False], ids=["open", "cancel"])
def test_datastore_window_releases_tk_before_background_collection(tmp_path, confirm):
    profile = tmp_path / ".datastore"
    profile.write_text("DATA_DIR=./data\n", encoding="utf-8")
    script = textwrap.dedent(
        """
        import gc
        import json
        import os
        import runpy
        import sys
        import threading
        import tkinter as tk
        import weakref
        from pathlib import Path
        from tkinter import ttk

        launcher = Path(sys.argv[1])
        project = Path(sys.argv[2])
        confirm = sys.argv[3] == "open"
        sys.path.insert(0, str(launcher.parents[1]))
        os.environ["LOCALAPPDATA"] = str(project / "preferences")
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.kernel32.SetErrorMode(0x0002)

        from tools.runscript_maken import datastore_window

        roots = []
        errors = []
        sys.unraisablehook = lambda error: errors.append(str(error.exc_value))
        gc.disable()

        def hidden_window():
            try:
                root = tk.Tk()
            except tk.TclError as error:
                if "display" in str(error).lower():
                    print("TK_UNAVAILABLE: " + str(error), flush=True)
                    raise SystemExit(0)
                raise
            root.withdraw()
            roots.append(weakref.ref(root))

            def finish():
                if not confirm:
                    root.tk.call(root.protocol("WM_DELETE_WINDOW"))
                    return

                def widgets():
                    pending = list(root.winfo_children())
                    while pending:
                        widget = pending.pop()
                        pending.extend(widget.winfo_children())
                        yield widget

                def find_button(text):
                    for widget in widgets():
                        if isinstance(widget, ttk.Button) and widget.cget("text") == text:
                            return widget
                    raise AssertionError(f"Knop ontbreekt: {text}")

                def datastore_name():
                    for widget in widgets():
                        if isinstance(widget, ttk.Label) and widget.cget("style") == "Group.TLabel":
                            return root.getvar(widget.cget("textvariable"))
                    raise AssertionError("Naam van de datastore ontbreekt")

                assert datastore_name() == "Standaarddatastore"
                named_profile = project / "Aa en Maas.datastore"
                named_profile.write_text("DATA_DIR=./data\\n", encoding="utf-8")
                profiles = iter((named_profile, project / ".datastore"))
                datastore_window.filedialog.askopenfilename = lambda **options: str(next(profiles))
                find_button("Andere kiezen…").invoke()
                assert datastore_name() == named_profile.name
                find_button("Andere kiezen…").invoke()
                assert datastore_name() == "Standaarddatastore"

                reopen = find_button("▸  Mappen en bestanden")
                save_copy = find_button("Opslaan als…")
                assert not save_copy.winfo_manager()
                compact_height = root.winfo_reqheight()
                reopen.invoke()
                assert save_copy.winfo_manager() == "grid"
                assert root.winfo_reqheight() > compact_height
                find_button("▸  AHN").invoke()
                find_button("AHN-downloadmap kiezen")
                datastore_window.filedialog.askdirectory = lambda **options: str(project / "bronnen")
                find_button("Brongegevens kiezen").invoke()
                find_button("▾  Mappen en bestanden").invoke()
                assert not save_copy.winfo_manager()
                assert root.winfo_reqheight() == compact_height
                find_button("Opslaan en openen")
                reopen.invoke()
                find_button("Volg standaardpad").invoke()
                find_button("▾  Mappen en bestanden").invoke()
                find_button("Runmaker openen").invoke()

            root.after(0, finish)
            root.after(5000, root.quit)
            return root

        datastore_window.create_run_window = hidden_window
        selected = runpy.run_path(str(launcher))["choose_datastore"](project)
        worker = threading.Thread(target=gc.collect)
        worker.start()
        worker.join(timeout=15)
        assert not worker.is_alive(), "Background collection did not finish"
        print(json.dumps({
            "selected": selected,
            "roots_released": all(reference() is None for reference in roots),
            "cleanup_errors": errors,
        }), flush=True)
        """
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(LAUNCHER),
            str(tmp_path),
            "open" if confirm else "cancel",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.stdout.startswith("TK_UNAVAILABLE:"):
        pytest.skip(result.stdout.strip())
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == {
        "selected": confirm,
        "roots_released": True,
        "cleanup_errors": [],
    }
    assert "Tcl_AsyncDelete" not in result.stderr
    assert "main thread is not in main loop" not in result.stderr
    assert profile.read_text(encoding="utf-8") == "DATA_DIR=./data\n"


def test_relocated_profile_keeps_references_and_unc_paths(tmp_path, monkeypatch):
    from tools.runscript_maken.datastore_window import (
        profile_paths,
        relocated_profile_values,
        write_profile,
    )

    source = tmp_path / ".datastore"
    target = tmp_path / "new" / "team.datastore"
    target.parent.mkdir()
    text = "# archief\nSOURCE_DATA_DIR=${DATA_DIR}/bronnen\nBAG_FILE=//server/share/bag.gpkg\n"
    source.write_text(text, encoding="utf-8")
    raw = dict(dotenv_values(source, interpolate=False))
    expected = profile_paths(source, raw)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "wrong"))
    values = relocated_profile_values(source, target, raw)
    write_profile(target, text, values, raw)
    assert "# archief" in target.read_text(encoding="utf-8")
    assert (
        profile_paths(target, dict(dotenv_values(target, interpolate=False)))
        == expected
    )
    store = DataStore(_env_file=target)
    assert (
        store.source_data_dir
        == expected["SOURCE_DATA_DIR"]
        == tmp_path / "data/bronnen"
    )
    assert store.bag_file == expected["BAG_FILE"]
    if sys.platform == "win32":
        assert store.bag_file.as_posix() == "//server/share/bag.gpkg"


def test_afwateringseenheden_toont_startmelding(monkeypatch, tmp_path, capsys):
    from tools.runscript_maken import waterlagen

    main = runpy.run_path(str(LAUNCHER))["main"]
    monkeypatch.setitem(
        main.__globals__, "choose_datastore", lambda *args, **kwargs: True
    )
    monkeypatch.setattr(waterlagen, "main", lambda: 0)
    monkeypatch.setattr(sys, "argv", [str(LAUNCHER)])
    monkeypatch.setenv("PIXI_ENVIRONMENT_NAME", "afwateringseenheden")
    monkeypatch.chdir(tmp_path)
    assert main() == 0
    assert capsys.readouterr().out == "Waterlagen wordt gestart...\n"
