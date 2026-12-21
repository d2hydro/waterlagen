import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import MagicMock

import geopandas as gpd
import pyarrow.parquet as pq
import pytest
from osgeo import gdal
from shapely import Point

from waterlagen import _geoparquet
from wswo_lagen import _publication_formats, publication_embedding
from wswo_lagen.publication_embedding import (
    embed_publication_file,
    read_embedded_metadata,
    validate_embedded_metadata,
)
from wswo_lagen.publication_provenance import PublicationProvenance


@pytest.fixture
def gpkg_and_rights(tmp_path):
    examples = Path(__file__).parents[1] / "docs/reference/voorbeelden/metadata"
    rights = PublicationProvenance.model_validate_json(
        (examples / "inwoners/PROVENANCE.json").read_bytes()
    ).rights
    gpkg = tmp_path / "inwoners.gpkg"
    gpd.GeoDataFrame(
        {"naam": ["één"], "geometry": [Point(100000, 500000)]}, crs="EPSG:28992"
    ).to_file(gpkg, layer="inwoners", dataset_metadata={"bestaand": "één"})
    return gpkg, rights


@pytest.mark.parametrize("same_file", [True, False])
def test_sqlite_checks_drive_path_identity_on_all_platforms(
    gpkg_and_rights, tmp_path, monkeypatch, same_file
):
    source, _ = gpkg_and_rights
    replacement = tmp_path / "replacement.gpkg"
    replacement.write_bytes(source.read_bytes())
    extended = PureWindowsPath(r"\\?\D:\data\inwoners.gpkg")
    requested = MagicMock(spec=Path)
    resolved = requested.resolve.return_value
    resolved.drive = extended.drive
    resolved.__str__.return_value = str(extended)
    resolved.stat.return_value = source.stat()

    def local_drive_path(name):
        assert name == r"D:\data\inwoners.gpkg"
        return source if same_file else replacement

    # Simuleer alleen de Windows-padnamen. Identiteit en SQLite zijn echt.
    monkeypatch.setattr(_publication_formats, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(_publication_formats, "Path", local_drive_path)
    if not same_file:
        with pytest.raises(ValueError, match="Afwijkend GeoPackage-pad"):
            _publication_formats._sqlite_readonly(requested)
    else:
        with closing(_publication_formats._sqlite_readonly(requested)) as db:
            assert db.execute("SELECT COUNT(*) FROM inwoners").fetchone() == (1,)


def test_tiff_link_replaced_by_another_file_is_rejected(tmp_path, monkeypatch):
    source = tmp_path / "source.tif"
    source.write_bytes(b"source")
    target = tmp_path / "target.tif"

    def replaced_link(original, destination):
        destination.write_bytes(original.read_bytes())

    monkeypatch.setattr(os, "link", replaced_link)
    with pytest.raises(OSError, match="TIFF-hardlink kon niet worden bevestigd"):
        _publication_formats._link_or_copy(source, target)
    assert not target.samefile(source)
    assert source.read_bytes() == target.read_bytes() == b"source"


@pytest.mark.skipif(os.name != "nt", reason="Windows-pad met uitgebreide prefix")
def test_extended_local_path_stays_read_only(gpkg_and_rights):
    source, _ = gpkg_and_rights
    prefix = "\\\\?\\"
    extended = Path(prefix + str(source.resolve()).removeprefix(prefix))
    with closing(_publication_formats._sqlite_readonly(extended)) as database:
        assert database.execute("SELECT COUNT(*) FROM inwoners").fetchone() == (1,)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            database.execute("CREATE TABLE verboden (id INTEGER)")


def test_adds_to_existing_geopackage_metadata(gpkg_and_rights, tmp_path):
    source, rights = gpkg_and_rights
    original = source.read_bytes()
    target = tmp_path / "uitgifte" / source.name
    with pytest.raises(ValueError, match="ontbreekt"):
        read_embedded_metadata(source)
    embed_publication_file(source, target, rights)
    assert read_embedded_metadata(target).version == rights.version
    with gdal.OpenEx(str(target), gdal.OF_VECTOR) as dataset:
        assert dataset.GetMetadataItem("bestaand") == "één"
    assert source.read_bytes() == original
    with pytest.raises(ValueError, match="bevat al"):
        embed_publication_file(target, tmp_path / "tweede" / source.name, rights)


def _laagrecord(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(
            "SELECT reference_scope, table_name, timestamp, metadata "
            "FROM gpkg_metadata_reference JOIN gpkg_metadata ON md_file_id = id "
            "WHERE reference_scope = 'table' AND table_name = 'inwoners'"
        ).fetchall()


def test_geopackage_met_laagmetadata(tmp_path):
    examples = Path(__file__).parents[1] / "docs/reference/voorbeelden/metadata"
    rights = PublicationProvenance.model_validate_json(
        (examples / "inwoners/PROVENANCE.json").read_bytes()
    ).rights
    source = tmp_path / "inwoners.gpkg"
    frame = gpd.GeoDataFrame(
        {"naam": ["één"], "geometry": [Point(100_000, 500_000)]}, crs="EPSG:28992"
    )
    frame.to_file(
        source, layer="inwoners", layer_metadata={"omschrijving": "Voorbeeld"}
    )
    with closing(sqlite3.connect(source)) as db, db:
        db.execute(
            "UPDATE gpkg_metadata_reference SET timestamp = ? WHERE reference_scope = ?",
            ("2020-01-02T03:04:05.000Z", "table"),
        )
    before = _laagrecord(source)
    assert len(before) == 1 and "Voorbeeld" in before[0][3]
    assert before[0][2] == "2020-01-02T03:04:05.000Z"
    original = source.read_bytes()

    target = tmp_path / "publicatie" / source.name
    embed_publication_file(source, target, rights)
    validate_embedded_metadata(target, rights)
    assert source.read_bytes() == original
    assert _laagrecord(target) == before
    assert gpd.read_file(target).equals(frame)


def test_geopackage_keeps_existing_dataset_and_layer_references(
    gpkg_and_rights, tmp_path
):
    source, rights = gpkg_and_rights
    with gdal.OpenEx(str(source), gdal.OF_VECTOR | gdal.OF_UPDATE) as dataset:
        dataset.GetLayerByName("inwoners").SetMetadataItem("omschrijving", "Buurt")

    def references(path):
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            return db.execute(
                "SELECT * FROM gpkg_metadata_reference ORDER BY reference_scope"
            ).fetchall()

    with closing(sqlite3.connect(source)) as db, db:
        db.executemany(
            "UPDATE gpkg_metadata_reference SET timestamp = ? WHERE reference_scope = ?",
            [
                ("2020-01-02T03:04:05.000Z", "geopackage"),
                ("2021-01-02T03:04:05.000Z", "table"),
            ],
        )
    before = references(source)
    assert [row[4] for row in before] == [
        "2020-01-02T03:04:05.000Z",
        "2021-01-02T03:04:05.000Z",
    ]
    target = tmp_path / "uitgifte" / source.name
    embed_publication_file(source, target, rights)
    validate_embedded_metadata(target, rights)
    assert references(target) == before
    with gdal.OpenEx(str(target), gdal.OF_VECTOR) as dataset:
        assert dataset.GetMetadataItem("bestaand") == "één"
        assert (
            dataset.GetLayerByName("inwoners").GetMetadataItem("omschrijving")
            == "Buurt"
        )


def test_interrupted_embedding_leaves_no_output(gpkg_and_rights, tmp_path, monkeypatch):
    source, rights = gpkg_and_rights
    original = source.read_bytes()
    target = tmp_path / "uitgifte" / source.name

    def interrupt(origin, staged, payload):
        shutil.copyfile(origin, staged)
        raise OSError("Schrijven afgebroken")

    monkeypatch.setattr(publication_embedding, "write_record", interrupt)
    with pytest.raises(OSError, match="Schrijven afgebroken"):
        embed_publication_file(source, target, rights)
    assert not list(target.parent.iterdir())
    assert source.read_bytes() == original


def test_geopackage_with_pending_wal_is_rejected(gpkg_and_rights, tmp_path):
    source, rights = gpkg_and_rights
    source.with_suffix(".gpkg-wal").touch()
    target = tmp_path / "uitgifte" / source.name
    with pytest.raises(ValueError, match="Sluit de GeoPackage"):
        embed_publication_file(source, target, rights)
    assert not target.exists()


def test_geoparquet_keeps_row_groups_and_covering(
    gpkg_and_rights, tmp_path, monkeypatch
):
    _, rights = gpkg_and_rights
    monkeypatch.setattr(_geoparquet, "GEOPARQUET_ROW_GROUP_SIZE", 2)
    source = tmp_path / "inwoners.parquet"
    data = gpd.GeoDataFrame(
        {"vbo": ["c", "a", "b"], "score": [2.4, None, 4.5]},
        geometry=[Point(1, 2), Point(4, 5), Point(2, 6)],
        crs="EPSG:28992",
    )
    _geoparquet.write_geoparquet_atomically(data, source)
    target = tmp_path / "uitgifte" / source.name
    embed_publication_file(source, target, rights)
    before, after = pq.read_metadata(source), pq.read_metadata(target)
    assert before.metadata[b"geo"] == after.metadata[b"geo"]
    assert before.metadata[b"pandas"] == after.metadata[b"pandas"]
    assert after.num_row_groups == 2
    assert [
        after.row_group(index).num_rows for index in range(after.num_row_groups)
    ] == [2, 1]
    for index in range(after.num_row_groups):
        bounds = after.row_group(index).column(3)
        assert bounds.path_in_schema == "bbox.xmin"
        assert bounds.statistics == before.row_group(index).column(3).statistics
    expected = gpd.read_parquet(source)
    assert gpd.read_parquet(target).equals(expected)
    assert read_embedded_metadata(target).license_uri == rights.license.uri


@pytest.mark.parametrize("fallback", [False, True])
def test_cog_with_private_pam(tmp_path, monkeypatch, fallback):
    source = tmp_path / "dem.tif"
    target = tmp_path / "uitgifte" / source.name
    target.parent.mkdir()
    with gdal.GetDriverByName("MEM").Create("", 32, 32, 1) as data:
        data.GetRasterBand(1).Fill(17)
        gdal.GetDriverByName("COG").CreateCopy(str(source), data).Close()
    pam = source.with_suffix(".tif.aux.xml")
    original = (
        b'<PAMDataset><PAMRasterBand band="1">'
        b'<GDALRasterAttributeTable tableType="thematic"/>'
        b"</PAMRasterBand></PAMDataset>"
    )
    pam.write_bytes(original)
    monkeypatch.setenv("WSWO_TIFF_HARDLINKS_VERPLICHT", "1")
    if fallback:

        def no_link(*args):
            raise OSError("ander volume")

        monkeypatch.setattr(os, "link", no_link)
        with pytest.raises(OSError, match="Verplichte TIFF-hardlink mislukt"):
            _publication_formats.write_record(source, target, "{}")
        assert not target.exists()
        assert not target.with_suffix(".tif.aux.xml").exists()
        assert pam.read_bytes() == original
        monkeypatch.delenv("WSWO_TIFF_HARDLINKS_VERPLICHT")
    payload = '{"title":"water & <hoogte> · één"}'
    _publication_formats.write_record(source, target, payload)
    assert source.samefile(target) == (not fallback)
    assert source.read_bytes() == target.read_bytes()
    assert pam.read_bytes() == original
    sidecar = target.with_suffix(".tif.aux.xml")
    assert not sidecar.samefile(pam)
    assert b"GDALRasterAttributeTable" in sidecar.read_bytes()
    assert _publication_formats.read_record(source) is None
    assert _publication_formats.read_record(target) == payload
    with gdal.config_option("GDAL_PAM_ENABLED", "YES"), gdal.Open(str(target)) as ds:
        assert ds.GetMetadataItem("WSWO_PUBLICATION") == payload
    with pytest.raises(FileExistsError):
        _publication_formats.write_record(source, target, payload)
    assert pam.read_bytes() == original
    sidecar.write_bytes(
        sidecar.read_bytes().replace(b"</PAMDataset>", b"<Metadata/></PAMDataset>")
    )
    with pytest.raises(ValueError, match="dubbele PAM"):
        _publication_formats.read_record(target)
    sidecar.unlink()
    assert _publication_formats.read_record(target) is None
    with pytest.raises(FileExistsError):
        _publication_formats.write_record(source, target, payload)
    assert not sidecar.exists()
    assert source.read_bytes() == target.read_bytes()
