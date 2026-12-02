from tkinter import filedialog, messagebox

import pytest

from waterlagen.ahn import storage
from waterlagen.datastore import DataStore


def test_unreachable_source_allows_replacement_or_cancel(tmp_path, monkeypatch):
    monkeypatch.setenv("WATERLAGEN_INTERACTIVE_DOWNLOAD", "1")
    missing = tmp_path / "unavailable"
    monkeypatch.setattr(messagebox, "askyesnocancel", lambda *args: False)
    monkeypatch.setattr(filedialog, "askdirectory", lambda **kwargs: str(tmp_path))
    assert storage.reachable_source(missing, 6) == tmp_path
    monkeypatch.setattr(filedialog, "askdirectory", lambda **kwargs: "")
    with pytest.raises(OSError, match="geannuleerd"):
        storage.reachable_source(missing, 6)
    monkeypatch.setattr(messagebox, "askyesnocancel", lambda *args: None)
    with pytest.raises(OSError, match="geannuleerd"):
        storage.reachable_source(missing, 6)


@pytest.mark.parametrize("interactive", ["0", "1"])
def test_readonly_source_uses_default_download_map(tmp_path, monkeypatch, interactive):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    source = tmp_path / "shared"
    source.mkdir()
    assert storage.download_target(store, source, 6, 1) == source
    monkeypatch.setenv("WATERLAGEN_INTERACTIVE_DOWNLOAD", interactive)
    monkeypatch.setattr(
        storage, "writable", lambda path: path != source and path.is_dir()
    )
    monkeypatch.setattr(
        messagebox, "askyesnocancel", lambda *args: pytest.fail("unexpected prompt")
    )
    monkeypatch.setattr(
        filedialog, "askdirectory", lambda **kwargs: pytest.fail("unexpected picker")
    )

    expected = tmp_path / "source_data" / "ahn_downloads"
    assert storage.download_target(store, source, 6, 1) == expected / "AHN6"
    assert storage.download_target(store, source, 5, 1) == expected / "AHN5"
    assert (expected / "AHN6").is_dir()
    assert list(source.iterdir()) == []


def test_unwritable_default_allows_another_map_for_this_run(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    source = tmp_path / "shared"
    source.mkdir()
    chosen = tmp_path / "other"
    monkeypatch.setenv("WATERLAGEN_INTERACTIVE_DOWNLOAD", "1")
    monkeypatch.setattr(
        storage, "writable", lambda path: path.parent == chosen and path.is_dir()
    )
    monkeypatch.setattr(filedialog, "askdirectory", lambda **kwargs: str(chosen))

    assert storage.download_target(store, source, 6, 1) == chosen / "AHN6"
    monkeypatch.setattr(
        filedialog, "askdirectory", lambda **kwargs: pytest.fail("repeated picker")
    )
    assert storage.download_target(store, source, 5, 1) == chosen / "AHN5"


def test_cancel_alternative_download_map_leaves_default_active(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    monkeypatch.setenv("WATERLAGEN_INTERACTIVE_DOWNLOAD", "1")
    monkeypatch.setattr(storage, "writable", lambda path: False)
    monkeypatch.setattr(filedialog, "askdirectory", lambda **kwargs: "")
    with pytest.raises(OSError, match="geannuleerd"):
        storage.download_target(store, tmp_path, 6, 1)
    assert store.ahn_download_dir is None


def test_unwritable_download_directory_reports_error_noninteractively(
    tmp_path, monkeypatch
):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    monkeypatch.delenv("WATERLAGEN_INTERACTIVE_DOWNLOAD", raising=False)
    monkeypatch.setattr(storage, "writable", lambda path: False)
    with pytest.raises(PermissionError, match="3 AHN6"):
        storage.download_target(store, tmp_path, 6, 3)
