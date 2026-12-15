import os
import sqlite3
from contextlib import closing

import pytest

from waterlagen.source_provenance import sha256_file
from wswo_lagen.functioneel_landgebruik.bag_zoekindex import (
    ensure_bag_link_index,
    find_vbo_fids,
    prepare_bag_link_index,
)


def make_source(path):
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            "CREATE TABLE verblijfsobject (fid INTEGER PRIMARY KEY, pand_identificatie TEXT)"
        )
        connection.executemany(
            "INSERT INTO verblijfsobject VALUES (?, ?)",
            [
                (1, "0012, 0013,0012"),
                (2, "00112"),
                (3, None),
                (4, "0012"),
                (5, "quote'id"),
                (6, ""),
            ],
        )
        connection.commit()


def test_exact_shared_ids_index_lookup_and_reuse(tmp_path):
    source = tmp_path / "bag.gpkg"
    make_source(source)
    original = source.read_bytes()
    index = ensure_bag_link_index(source)
    assert find_vbo_fids(index, ["0012", "0013"]) == [1, 4]
    assert find_vbo_fids(index, ["0013"]) == [1]
    assert find_vbo_fids(index, ["quote'id"]) == [5]
    assert find_vbo_fids(index, ["unknown"]) == []
    assert find_vbo_fids(index, []) == []
    assert find_vbo_fids(index, ["0012"] * 1001) == [1, 4]
    timestamp = index.stat().st_mtime_ns
    assert ensure_bag_link_index(source) == index
    assert index.stat().st_mtime_ns == timestamp
    assert source.read_bytes() == original
    with closing(sqlite3.connect(index)) as connection:
        plan = connection.execute(
            "EXPLAIN QUERY PLAN SELECT vbo_fid FROM links WHERE pand_id IN (?)",
            ("0012",),
        ).fetchall()
    assert any("SEARCH" in row[3] and "links_by_pand" in row[3] for row in plan)


def test_source_change_and_invalid_cache_are_rebuilt(tmp_path):
    source = tmp_path / "bag.gpkg"
    make_source(source)
    index = ensure_bag_link_index(source)
    before = source.stat()
    with closing(sqlite3.connect(source)) as connection:
        connection.execute(
            "UPDATE verblijfsobject SET pand_identificatie='new' WHERE fid=4"
        )
        connection.commit()
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
    ensure_bag_link_index(source)
    assert find_vbo_fids(index, ["0012"]) == [1]
    assert find_vbo_fids(index, ["new"]) == [4]
    index.write_bytes(b"broken cache")
    ensure_bag_link_index(source)
    assert find_vbo_fids(index, ["new"]) == [4]


def test_production_index_uses_content_when_size_and_time_match(tmp_path):
    source = tmp_path / "bag.gpkg"
    make_source(source)
    cache = tmp_path / "cache"
    first = prepare_bag_link_index(source, cache, sha256_file(source))
    before = source.stat()
    with closing(sqlite3.connect(source)) as connection:
        connection.execute(
            "UPDATE verblijfsobject SET pand_identificatie='9999' WHERE fid=4"
        )
        connection.commit()
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert source.stat().st_size == before.st_size
    second = prepare_bag_link_index(source, cache, sha256_file(source))
    assert first != second
    assert find_vbo_fids(first, ["0012"]) == [1, 4]
    assert find_vbo_fids(second, ["9999"]) == [4]


def test_failed_rebuild_keeps_previous_index(tmp_path):
    source = tmp_path / "bag.gpkg"
    make_source(source)
    index = ensure_bag_link_index(source)
    previous = index.read_bytes()
    with closing(sqlite3.connect(source)) as connection:
        connection.execute(
            "ALTER TABLE verblijfsobject RENAME COLUMN pand_identificatie TO missing"
        )
        connection.commit()
    with pytest.raises(sqlite3.OperationalError):
        ensure_bag_link_index(source)
    assert index.read_bytes() == previous


def test_local_cache_reuses_external_bag_index_without_touching_archive(
    tmp_path, monkeypatch
):
    from pathlib import Path

    external = tmp_path / "share"
    external.mkdir()
    source = external / "bag.gpkg"
    make_source(source)
    adjacent = ensure_bag_link_index(source)
    cache = tmp_path / "local"
    assert ensure_bag_link_index(source, cache=cache) == adjacent
    assert not cache.exists()
    adjacent.write_bytes(b"stale")
    original = source.read_bytes()
    real_mkdir = Path.mkdir

    def reject_archive_write(path, *args, **kwargs):
        assert not path.is_relative_to(external)
        return real_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", reject_archive_write)
    index = ensure_bag_link_index(source, cache=cache)
    assert index.parent == cache
    assert find_vbo_fids(index, ["0012"]) == [1, 4]
    assert ensure_bag_link_index(source, cache=cache) == index
    other = tmp_path / "bag.gpkg"
    make_source(other)
    assert ensure_bag_link_index(other, cache=cache) != index
    assert source.read_bytes() == original and adjacent.read_bytes() == b"stale"


def test_local_cache_does_not_publish_index_when_bag_changes_during_build(
    tmp_path, monkeypatch
):
    from wswo_lagen.functioneel_landgebruik import bag_zoekindex as index_module

    source = tmp_path / "bag.gpkg"
    make_source(source)
    cache = tmp_path / "cache"
    write_links = index_module._write_pand_vbo_links

    def modify(*args):
        count = write_links(*args)
        stat = source.stat()
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        return count

    monkeypatch.setattr(index_module, "_write_pand_vbo_links", modify)
    with pytest.raises(RuntimeError, match="gewijzigd tijdens het opbouwen"):
        ensure_bag_link_index(source, cache=cache)
    assert not list(cache.glob("*.sqlite"))
