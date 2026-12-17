"""Toets bestandsvergrendeling en SQLite-herstel vóór vervangen."""

import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest
from afwateringseenheden import runmaker_package as package


def test_vrijgekomen_windowsbestand_wordt_opnieuw_gecontroleerd(tmp_path, monkeypatch):
    path = tmp_path / "alle_stuwen-inlaten_dicht.gpkg"
    path.touch()
    probe = Mock(side_effect=[True, True, True, False])
    monkeypatch.setattr(package, "_in_use_on_windows", probe)
    monkeypatch.setattr(package.time, "sleep", Mock())

    package.check_writable_package(path, "Controle herhalen")

    assert probe.call_count == 4


def test_blijvende_windowsvergrendeling_noemt_geen_eigenaar(tmp_path, monkeypatch):
    path = tmp_path / "alle_stuwen-inlaten_dicht.gpkg"
    path.touch()
    monkeypatch.setattr(package, "_in_use_on_windows", lambda _: True)
    monkeypatch.setattr(package.time, "sleep", Mock())

    with pytest.raises(
        package.OpenPackageError, match=r"in gebruik.*Controle herhalen"
    ) as error:
        package.check_writable_package(path, "Controle herhalen")

    assert "is open in QGIS" not in str(error.value)


def test_sqlite_herstelt_commits_uit_achtergebleven_wal(tmp_path):
    path = tmp_path / "afvoergebied.gpkg"
    create_wal = """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
db.execute("PRAGMA wal_autocheckpoint=0")
db.execute("CREATE TABLE water(q REAL)")
db.execute("INSERT INTO water VALUES (1.25)")
db.commit()
os._exit(0)
"""
    subprocess.run([sys.executable, "-c", create_wal, str(path)], check=True)
    wal = Path(f"{path}-wal")
    assert wal.stat().st_size > 0

    package.check_writable_package(path, "Controle herhalen")

    assert not wal.exists()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT q FROM water").fetchall() == [(1.25,)]


def test_sqlite_hulpbestand_zonder_model_heeft_eigen_melding(tmp_path, monkeypatch):
    path = tmp_path / "afvoergebied.gpkg"
    wal = Path(f"{path}-wal")
    wal.touch()
    monkeypatch.setattr(package.time, "sleep", Mock())

    with pytest.raises(
        package.OpenPackageError, match=r"SQLite-hulpbestanden.*afvoergebied.gpkg-wal"
    ):
        package.check_writable_package(path, "Starten")

    assert wal.is_file()


def test_sqlite_bezet_wordt_herkend_bij_een_uitgebreide_foutcode(tmp_path, monkeypatch):
    path = tmp_path / "afvoergebied.gpkg"
    path.touch()
    wal = Path(f"{path}-wal")
    wal.touch()
    busy = sqlite3.OperationalError("database is locked")
    busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_RECOVERY
    connect = Mock(side_effect=busy)
    monkeypatch.setattr(package, "_in_use_on_windows", lambda _: False)
    monkeypatch.setattr(package.sqlite3, "connect", connect)
    monkeypatch.setattr(package.time, "sleep", Mock())

    with pytest.raises(
        package.OpenPackageError, match=r"in gebruik.*Controle herhalen"
    ):
        package.check_writable_package(path, "Controle herhalen")

    assert connect.call_count == 4
    assert wal.is_file()
