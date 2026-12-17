"""Controleer resultaten opnieuw zodra hun snelle vingerafdruk verandert."""

import os
import shutil
import sqlite3
from contextlib import closing
from unittest.mock import Mock

from tools.runscript_maken import drainage_results as results


def _package(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE water(q REAL)")
        db.execute("INSERT INTO water VALUES (1.25)")


def test_ongewijzigd_resultaat_wordt_niet_opnieuw_helemaal_gelezen(
    tmp_path, monkeypatch
):
    path = tmp_path / "afvoergebied.gpkg"
    _package(path)
    digest, fingerprint = results._result_content(path, None, None)
    verify = Mock(wraps=results.package_identity)
    monkeypatch.setattr(results, "package_identity", verify)

    assert results._result_content(path, digest, fingerprint) == (digest, fingerprint)
    verify.assert_not_called()


def test_alleen_ander_tijdstip_geeft_dezelfde_inhoud_en_een_verse_stempel(
    tmp_path, monkeypatch
):
    path = tmp_path / "afvoergebied.gpkg"
    _package(path)
    digest, fingerprint = results._result_content(path, None, None)
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns - 1_000_000_000))
    verify = Mock(wraps=results.package_identity)
    monkeypatch.setattr(results, "package_identity", verify)

    copied_digest, copied_fingerprint = results._result_content(
        path, digest, fingerprint
    )
    assert copied_digest == digest
    assert copied_fingerprint != fingerprint
    verify.assert_called_once_with(path)


def test_sqlite_wijziging_met_herstel_van_mtime_wordt_gevonden(tmp_path):
    path = tmp_path / "afvoergebied.gpkg"
    _package(path)
    digest, fingerprint = results._result_content(path, None, None)
    stat = path.stat()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE water SET q = 2.50")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    changed, fresh = results._result_content(path, digest, fingerprint)
    assert fresh != fingerprint
    assert changed != digest


def test_aanwezig_wal_wordt_volledig_gelezen(tmp_path, monkeypatch):
    path = tmp_path / "afvoergebied.gpkg"
    _package(path)
    digest, fingerprint = results._result_content(path, None, None)
    with closing(sqlite3.connect(path)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        writer.execute("UPDATE water SET q = 4.0")
        writer.commit()
        verify = Mock(wraps=results.package_identity)
        monkeypatch.setattr(results, "package_identity", verify)

        changed, fresh = results._result_content(path, digest, fingerprint)
        assert fresh is None
        assert changed != digest
        verify.assert_called_once_with(path)


def test_ander_bestand_met_hetzelfde_tijdstip_krijgt_een_nieuwe_stempel(tmp_path):
    path = tmp_path / "afvoergebied.gpkg"
    copy = tmp_path / "kopie.gpkg"
    _package(path)
    digest, fingerprint = results._result_content(path, None, None)
    shutil.copy2(path, copy)

    copied_digest, copied_fingerprint = results._result_content(
        copy, digest, fingerprint
    )
    assert copied_digest == digest
    assert copied_fingerprint != fingerprint


def test_wal_modus_zonder_hulpbestanden_gebruikt_ook_de_volledige_controle(
    tmp_path, monkeypatch
):
    path = tmp_path / "afvoergebied.gpkg"
    _package(path)
    digest, fingerprint = results._result_content(path, None, None)
    with closing(sqlite3.connect(path)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    assert not path.with_name(path.name + "-wal").exists()
    verify = Mock(wraps=results.package_identity)
    monkeypatch.setattr(results, "package_identity", verify)

    assert results._result_content(path, digest, fingerprint) == (digest, None)
    verify.assert_called_once_with(path)
