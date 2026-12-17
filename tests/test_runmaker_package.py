"""Toets bestandsvergrendeling en SQLite-herstel vóór vervangen."""

import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest
from afwateringseenheden import runmaker_package as package
from afwateringseenheden.windows_file_use import programs_using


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
    monkeypatch.setattr(package, "programs_using", lambda _: [])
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


def test_meld_programma_pas_als_het_bestand_bezet_blijft(tmp_path, monkeypatch):
    path = tmp_path / "afvoergebied.gpkg"
    path.touch()
    holders = Mock(return_value=["QGIS", "een andere Runmaker"])
    monkeypatch.setattr(package, "programs_using", holders)
    monkeypatch.setattr(package, "_in_use_on_windows", lambda _: True)
    monkeypatch.setattr(package.time, "sleep", Mock())

    with pytest.raises(
        package.OpenPackageError, match="in gebruik door QGIS en een andere Runmaker"
    ):
        package.check_writable_package(path, "Controle herhalen")

    holders.assert_called_once_with(path)


def test_melding_bij_eigen_runmaker_vraagt_te_wachten(tmp_path, monkeypatch):
    path = tmp_path / "afvoergebied.gpkg"
    monkeypatch.setattr(package, "programs_using", lambda _: ["deze Runmaker"])

    assert "Wacht tot de controle klaar is" in str(
        package.package_in_use(path, "Starten")
    )


@pytest.mark.skipif(
    sys.platform != "win32", reason="Restart Manager is beschikbaar op Windows"
)
@pytest.mark.parametrize("runmaker", [False, True])
def test_windows_leest_een_echt_proces_zonder_bestand_te_wijzigen(tmp_path, runmaker):
    path = tmp_path / "afvoergebied.gpkg"
    path.write_bytes(b"synthetisch bestand")
    content = path.read_bytes()
    child = """
import sys
from afwateringseenheden.windows_file_use import register_runmaker
close = register_runmaker() if sys.argv[2] == "True" else None
with open(sys.argv[1], "rb"):
    print("open", flush=True)
    sys.stdin.readline()
if close is not None:
    close()
"""
    with subprocess.Popen(
        [sys.executable, "-c", child, str(path), str(runmaker)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        try:
            assert process.stdout.readline().strip() == "open"
            labels = programs_using(path)
            if runmaker:
                assert "een andere Runmaker" in labels
            else:
                assert labels
                assert all("Runmaker" not in label for label in labels)
            assert path.read_bytes() == content
        finally:
            process.stdin.close()
            process.wait(timeout=10)
    assert "een andere Runmaker" not in programs_using(path)
