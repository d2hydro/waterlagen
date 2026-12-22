"""Volledige bestandscontrole met uitgelijnde leesblokken."""

import hashlib
import io
import os
import sys

import pytest

from waterlagen import _filesystem


@pytest.mark.parametrize("size", [0, 1, 4096, 4 * 1024**2, 4 * 1024**2 + 19])
def test_aligned_digest_reads_every_byte(size):
    data = os.urandom(size)
    assert (
        _filesystem._aligned_digest(io.BytesIO(data), size)
        == hashlib.sha256(data).hexdigest()
    )


def test_aligned_digest_requires_exact_length():
    for size in (2, 4):
        with pytest.raises(OSError, match="bloklengte"):
            _filesystem._aligned_digest(io.BytesIO(b"abc"), size)


def test_tiff_direct_mode_is_explicit_and_never_falls_back(tmp_path, monkeypatch):
    path = tmp_path / "kaart.TIF"
    other = tmp_path / "data.json"
    data = b"oorspronkelijke bytes"
    for target in path, other:
        target.write_bytes(data)
    expected = hashlib.sha256(data).hexdigest()

    def fail(_):
        raise OSError("onleesbaar")

    monkeypatch.setattr(_filesystem, "_direct_reader", fail)
    monkeypatch.delenv("WATERLAGEN_TIFF_DIRECT_LEZEN", raising=False)
    assert _filesystem.sha256_file(path) == expected
    monkeypatch.setenv("WATERLAGEN_TIFF_DIRECT_LEZEN", "1")
    assert _filesystem.sha256_file(other) == expected
    with pytest.raises(OSError, match="onleesbaar"):
        _filesystem.sha256_file(path)
    monkeypatch.setattr(
        _filesystem, "_direct_reader", lambda p: p.open("rb", buffering=0)
    )
    assert _filesystem.sha256_file(path) == expected
    monkeypatch.setattr(
        _filesystem, "_direct_reader", lambda p: other.open("rb", buffering=0)
    )
    with pytest.raises(ValueError, match="gewijzigd"):
        _filesystem.sha256_file(path)


def test_native_tiff_read(tmp_path, monkeypatch):
    path = tmp_path / "kaart.tif"
    data = os.urandom(4 * 1024**2 + 13)
    path.write_bytes(data)
    monkeypatch.setenv("WATERLAGEN_TIFF_DIRECT_LEZEN", "1")
    if sys.platform == "win32":
        assert _filesystem.sha256_file(path) == hashlib.sha256(data).hexdigest()
    else:
        with pytest.raises(OSError, match="Windows"):
            _filesystem.sha256_file(path)


def test_direct_archive_only_for_digest_in_matching_subdirectory(tmp_path, monkeypatch):
    data = b"originele download"
    digest = hashlib.sha256(data).hexdigest()
    folder = tmp_path / digest[:2]
    folder.mkdir()
    archived = folder / digest
    paths = [archived, tmp_path / digest, folder / (digest + "z"), folder / "bron.tif"]
    for path in paths:
        path.write_bytes(data)
    calls = []

    def observe(path):
        calls.append(path)
        return path.open("rb", buffering=0)

    monkeypatch.setattr(_filesystem, "_direct_reader", observe)
    monkeypatch.delenv("WATERLAGEN_TIFF_DIRECT_LEZEN", raising=False)
    monkeypatch.setenv("WATERLAGEN_ARCHIEF_DIRECT_LEZEN", "1")
    for path in paths:
        assert _filesystem.sha256_file(path) == digest
    assert calls == [archived]
