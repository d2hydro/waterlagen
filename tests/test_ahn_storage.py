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
    source = tmp_path / "shared"
    source.mkdir()
    store = DataStore(_env_file=(), data_dir=tmp_path, ahn_data_dir=source)
    ahn6 = storage.TileStorage(store, 6, "dtm_05", "km")
    assert ahn6.download_target(1) == source / "ahn6/dtm_05/km"
    monkeypatch.setenv("WATERLAGEN_INTERACTIVE_DOWNLOAD", interactive)
    monkeypatch.setattr(
        storage, "writable", lambda path: source not in path.parents and path.is_dir()
    )
    monkeypatch.setattr(
        messagebox, "askyesnocancel", lambda *args: pytest.fail("unexpected prompt")
    )
    monkeypatch.setattr(
        filedialog, "askdirectory", lambda **kwargs: pytest.fail("unexpected picker")
    )

    expected = tmp_path / "source_data" / "ahn"
    assert ahn6.download_target(1) == expected / "ahn6/dtm_05/km"
    assert (
        storage.TileStorage(store, 5, "dtm_05", "top").download_target(1)
        == expected / "ahn5/dtm_05/top"
    )
    assert (expected / "ahn6/dtm_05/km").is_dir()
    assert not list(source.rglob("*.tif"))


def test_unwritable_default_allows_another_map_for_this_run(tmp_path, monkeypatch):
    source = tmp_path / "shared"
    source.mkdir()
    store = DataStore(_env_file=(), data_dir=tmp_path, ahn_data_dir=source)
    chosen = tmp_path / "other"
    monkeypatch.setenv("WATERLAGEN_INTERACTIVE_DOWNLOAD", "1")
    monkeypatch.setattr(
        storage, "writable", lambda path: chosen in path.parents and path.is_dir()
    )
    monkeypatch.setattr(filedialog, "askdirectory", lambda **kwargs: str(chosen))

    assert (
        storage.TileStorage(store, 6, "dtm_05", "km").download_target(1)
        == chosen / "ahn6/dtm_05/km"
    )
    monkeypatch.setattr(
        filedialog, "askdirectory", lambda **kwargs: pytest.fail("repeated picker")
    )
    assert (
        storage.TileStorage(store, 5, "dtm_05", "top").download_target(1)
        == chosen / "ahn5/dtm_05/top"
    )


def test_cancel_alternative_download_map_leaves_default_active(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    monkeypatch.setenv("WATERLAGEN_INTERACTIVE_DOWNLOAD", "1")
    monkeypatch.setattr(storage, "writable", lambda path: False)
    monkeypatch.setattr(filedialog, "askdirectory", lambda **kwargs: "")
    with pytest.raises(OSError, match="geannuleerd"):
        storage.TileStorage(store, 6, "dtm_05", "km").download_target(1)
    assert store.ahn_download_dir is None


def test_unwritable_download_directory_reports_error_noninteractively(
    tmp_path, monkeypatch
):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    monkeypatch.delenv("WATERLAGEN_INTERACTIVE_DOWNLOAD", raising=False)
    monkeypatch.setattr(storage, "writable", lambda path: False)
    with pytest.raises(PermissionError, match="3 AHN6"):
        storage.TileStorage(store, 6, "dtm_05", "km").download_target(3)
