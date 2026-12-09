import os
from importlib import import_module
from pathlib import Path

from waterlagen.datastore import DataStore, default_data_path

datastore_module = import_module("waterlagen.datastore")


def test_default_data_path_is_repo_data_directory():
    assert default_data_path == Path(__file__).parents[1] / "data"


def test_hydamo_dir_is_created_under_source_data(tmp_path):
    datastore = DataStore(data_dir=tmp_path / "data")

    assert datastore.hydamo_dir == tmp_path / "data" / "source_data" / "hydamo"
    assert datastore.hydamo_dir.is_dir()


def test_cbs_dir_is_created_under_source_data(tmp_path):
    datastore = DataStore(data_dir=tmp_path / "data")

    assert datastore.cbs_dir == tmp_path / "data" / "source_data" / "cbs"
    assert datastore.cbs_dir.is_dir()


def test_vbo_buurt_paths_are_under_processed_data(tmp_path):
    datastore = DataStore(data_dir=tmp_path / "data")

    assert datastore.vbo_buurt_dir == tmp_path / "data" / "processed_data" / "vbo_buurt"
    assert datastore.bag_vbo_path == datastore.vbo_buurt_dir / "bag_vbo.gpkg"
    assert datastore.cbs_buurt_path == datastore.vbo_buurt_dir / "cbs_buurt.gpkg"
    assert datastore.vbo_buurt_path == datastore.bag_vbo_path
    assert (
        datastore.inwoners_path
        == tmp_path / "data" / "processed_data" / "inwoners" / "inwoners.gpkg"
    )
    assert datastore.inwoners_dir.is_dir()
    assert (
        datastore.inwoners_parquet_path
        == tmp_path / "data" / "processed_data" / "inwoners" / "inwoners.parquet"
    )
    assert (
        datastore.autos_path
        == tmp_path / "data" / "processed_data" / "autos" / "autos.gpkg"
    )
    assert datastore.autos_dir.is_dir()
    assert (
        datastore.autos_parquet_path
        == tmp_path / "data" / "processed_data" / "autos" / "autos.parquet"
    )


def test_afwateringseenheden_path_is_created_under_processed_data(tmp_path):
    datastore = DataStore(data_dir=tmp_path / "data")

    assert datastore.afwateringseenheden_path == (
        tmp_path / "data" / "processed_data" / "afwateringseenheden"
    )
    assert datastore.afwateringseenheden_path.is_dir()


def test_cwd_datastore_overrides_repo_datastore(tmp_path, monkeypatch):
    repo_root = tmp_path / "repo"
    monkeypatch.setattr(datastore_module, "repo_root", repo_root)
    repo_datastore = repo_root / ".datastore"
    cwd_datastore = tmp_path / ".datastore"
    repo_root.mkdir()
    repo_datastore.write_text(f"DATA_DIR={tmp_path / 'repo-data'}\n", encoding="utf-8")
    cwd_datastore.write_text(f"DATA_DIR={tmp_path / 'cwd-data'}\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    try:
        datastore = DataStore()
        assert datastore.data_dir == tmp_path / "cwd-data"
    finally:
        repo_datastore.unlink()


def test_repo_datastore_is_used_when_cwd_has_none(tmp_path, monkeypatch):
    repo_root = tmp_path / "repo"
    monkeypatch.setattr(datastore_module, "repo_root", repo_root)
    repo_datastore = repo_root / ".datastore"
    repo_root.mkdir()
    repo_datastore.write_text(f"DATA_DIR={tmp_path / 'repo-data'}\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    try:
        datastore = DataStore()
        assert datastore.data_dir == tmp_path / "repo-data"
    finally:
        repo_datastore.unlink()


def test_named_profile_uses_relative_shared_folders_and_file(tmp_path, monkeypatch):
    import pytest

    names = (
        "ahn",
        "bag",
        "bgt",
        "top10nl",
        "brp",
        "cbs",
        "hydamo",
        "waterketen_damo",
        "dijkringen",
        "administratieve_gebieden",
    )
    profile = tmp_path / "team.datastore"
    monkeypatch.setenv("WATERLAGEN_DATASTORE", str(profile))
    with pytest.raises(FileNotFoundError, match="team.datastore"):
        DataStore()
    profile.write_text(
        "DATA_DIR=local\nBAG_FILE=shared/buildings.gpkg\n"
        + "".join(f"{name.upper()}_DATA_DIR=shared/{name}\n" for name in names),
        encoding="utf-8",
    )
    store = DataStore()
    for name in names:
        assert getattr(store, f"{name}_dir") == tmp_path / "shared" / name
    with pytest.raises(FileNotFoundError, match="buildings.gpkg"):
        store.source_file("bag", "default.gpkg")
    store.bag_file.parent.mkdir(exist_ok=True)
    store.bag_file.touch()
    assert (
        store.source_file("bag", "default.gpkg") == tmp_path / "shared/buildings.gpkg"
    )


def test_installed_package_import_creates_no_folders(tmp_path):
    """An installed package must not write into its Python environment."""
    import shutil
    import subprocess
    import sys

    project = Path(__file__).resolve().parents[1]
    site = tmp_path / "env" / "Lib" / "site-packages"
    site.mkdir(parents=True)
    shutil.copytree(
        project / "packages" / "waterlagen" / "src" / "waterlagen",
        site / "waterlagen",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copy(
        project / "packages" / "waterlagen" / "src" / "waterlagen_paths.py", site
    )
    work = tmp_path / "werkmap"
    work.mkdir()
    code = (
        "import importlib, pkgutil, sys; "
        "sys.path.insert(0, sys.argv[1]); import waterlagen; "
        "for_modules = pkgutil.walk_packages(waterlagen.__path__, 'waterlagen.'); "
        "[importlib.import_module(module.name) for module in for_modules]; "
        "print(waterlagen.datastore.data_dir)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(site)],
        cwd=work,
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "WATERLAGEN_DATASTORE"},
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip().splitlines()[-1]) == work / "data"
    assert not (tmp_path / "env" / "Lib" / "data").exists()
    assert not (work / "data").exists()
