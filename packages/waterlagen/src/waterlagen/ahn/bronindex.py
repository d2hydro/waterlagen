"""Maintain editable AHN cache indexes apart from the selections pinned by runs."""

import json
import re
from hashlib import file_digest, sha256
from dataclasses import replace
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

import pandas as pd
import pyogrio
from shapely import box
from shapely.geometry.base import BaseGeometry

from waterlagen._run_lock import cache_lock
from waterlagen._filesystem import replace_file
from waterlagen.ahn import dekking
from waterlagen.ahn._tile_validation import (
    InvalidTile,
    TileValidationCache,
    open_validation_cache,
)
from waterlagen.ahn.gti import (
    LAYER,
    HeightBand,
    IndexSheet,
    mosaic_grid,
    read_snapshot,
    save_snapshot,
    snapshot_files,
    verify_snapshot,
    write_index,
)
from waterlagen.ahn.storage import TileStorage
from waterlagen.raster.grid import RasterGrid
from waterlagen.raster.hoogtestijl import write_elevation_qml

_METRES = HeightBand("float32", 1.0, 0.0, float("nan"), "m")
_RD = "EPSG:28992"


def managed(storage: TileStorage) -> bool:
    """Return whether this cache holds a terrain product used by production."""
    return storage.product == "dtm_05" and storage.version in (4, 5, 6)


def index_path(storage: TileStorage) -> Path:
    """Return the editable catalogue for one generation, product and layout."""
    return (
        storage.store.ahn_cache()
        / f"ahn{storage.version}_{storage.product}_{storage.layout}.gti.gpkg"
    )


def pin_index(storage: TileStorage) -> Path:
    """Keep the current catalogue stable for a calculation without a run folder."""
    cache = storage.store.ahn_cache()
    current = index_path(storage)
    with cache_lock(cache / "ahn-bronindexen"):
        sheets = list(_read(current).values())
        if not sheets:
            raise FileNotFoundError(f"AHN-bronindex ontbreekt of is leeg: {current}")
        if changed := [sheet.path for sheet in sheets if not _unchanged(sheet)]:
            raise ValueError(f"AHN-bronbestand ontbreekt of is gewijzigd: {changed[0]}")
        with open_validation_cache(cache) as validations:
            for sheet in sheets:
                expected = sheet.grid.bounds if storage.layout == "km" else None
                if validations.validate(sheet.path, expected).grid != sheet.grid:
                    raise ValueError(
                        f"Ongeldig rastergrid in AHN-bronindex: {sheet.path}"
                    )
        identities = snapshot_files(sheets, [])
        write_elevation_qml(current)
        with current.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        key = sha256(
            (digest + json.dumps(identities, sort_keys=True)).encode()
        ).hexdigest()[:20]
        target = cache / "selecties" / key / current.name
        if target.is_file() and read_snapshot(target) is not None:
            verified = verify_snapshot(target)
            write_elevation_qml(target)
            return verified
        target.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=target.parent, prefix=".i-") as directory:
            temporary = Path(directory) / target.name
            copyfile(current, temporary)
            replace_file(temporary, target)
        save_snapshot(target, identities)
        write_elevation_qml(target)
        return target


def _read(index: Path) -> dict[str, IndexSheet]:
    if not index.is_file():
        return {}
    frame = pyogrio.read_dataframe(index, layer=LAYER)
    if frame.empty:
        return {}
    grid = pyogrio.read_info(index, layer=LAYER)["layer_metadata"]["GEOTRANSFORM"]
    resolution = float(grid.split(",")[1])
    return {
        row.name: IndexSheet(
            Path(row.source_path),
            RasterGrid.from_bounds(
                tuple(row.geometry.bounds), resolution=resolution, crs=row.source_crs
            ),
            _METRES,
            row.name,
            row.rd_location,
            row.generation,
            None if pd.isna(row.download_url) else row.download_url,
            opaque=False,
            file_size=row.file_size,
            modified_ns=row.modified_ns,
        )
        for row in frame.itertuples(index=False)
    }


def _unchanged(sheet: IndexSheet) -> bool:
    try:
        stat = sheet.path.stat()
    except FileNotFoundError:
        return False
    return (sheet.file_size, sheet.modified_ns) == (stat.st_size, stat.st_mtime_ns)


def active_paths(storage: TileStorage) -> dict[str, tuple[Path, str | None]]:
    """Return the currently approved local path and URL for each exact sheet name."""
    target = index_path(storage)
    if not target.is_file():
        return {}
    frame = pyogrio.read_dataframe(
        target,
        layer=LAYER,
        columns=["name", "source_path", "download_url"],
        read_geometry=False,
    )
    roots = tuple(directory.resolve() for directory in storage.directories())
    return {
        row.name: (
            Path(row.source_path),
            None if pd.isna(row.download_url) else row.download_url,
        )
        for row in frame.itertuples(index=False)
        if any(Path(row.source_path).is_relative_to(root) for root in roots)
    }


def _product(storage: TileStorage) -> dekking.Product:
    return dekking.Product(f"ahn{storage.version}-{storage.layout}")


def _location(name: str, geometry: BaseGeometry, storage: TileStorage) -> str:
    if storage.layout == "km":
        # A published kilometre location is independent of the file's edition year.
        return f"{round(geometry.bounds[0])}_{round(geometry.bounds[1])}"
    return name


def _catalogue_sheet(
    storage: TileStorage,
    name: str,
    path: Path,
    validations: TileValidationCache,
    download_url: str | None = None,
) -> IndexSheet:
    expected = (
        dekking.kilometer_bounds(dekking.sheet_location(name))
        if storage.layout == "km"
        and re.fullmatch(_product(storage).filename_pattern, name, re.IGNORECASE)
        else None
    )
    tile = validations.validate(path, expected)
    location = _location(name, box(*tile.grid.bounds), storage)
    sheet = tile.index_sheet(
        name, location, storage.version, download_url=download_url, opaque=False
    )
    return replace(sheet, band=_METRES, explicit_mask=False)


def _local_tiles(
    storage: TileStorage,
    validations: TileValidationCache,
    selected: set[str] | None = None,
) -> dict[str, IndexSheet]:
    """Seed an index from local files, fully validating those without proof."""
    product = _product(storage)
    found = {}
    seen = set(selected or ())
    for folder in storage.directories():
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.tif")):
            name = path.stem
            if name in seen or not re.fullmatch(
                product.filename_pattern, name, re.IGNORECASE
            ):
                continue
            try:
                found[name] = _catalogue_sheet(storage, name, path, validations)
            except (FileNotFoundError, InvalidTile):
                continue
            seen.add(name)
    return found


def _current_tiles(
    storage: TileStorage,
    previous: dict[str, IndexSheet],
    validations: TileValidationCache,
) -> dict[str, IndexSheet]:
    """Keep catalogue rows whose approved TIFF and grid still match."""
    roots = tuple(directory.resolve() for directory in storage.directories())
    current = {}
    for name, sheet in previous.items():
        if not _unchanged(sheet) or not any(
            sheet.path.is_relative_to(root) for root in roots
        ):
            continue
        try:
            checked = _catalogue_sheet(
                storage, name, sheet.path, validations, sheet.download_url
            )
        except (FileNotFoundError, InvalidTile):
            continue
        if (checked.file_size, checked.modified_ns) == (
            sheet.file_size,
            sheet.modified_ns,
        ):
            current[name] = checked
    return current


def _write_if_changed(
    target: Path, previous: dict[str, IndexSheet], current: dict[str, IndexSheet]
) -> None:
    if current and current != previous:
        rows = [current[name] for name in sorted(current)]
        write_index(target, rows, mosaic_grid(rows, _RD), _METRES, unscale=True)
    if current:
        write_elevation_qml(target)
    else:
        target.unlink(missing_ok=True)
        target.with_suffix(".qml").unlink(missing_ok=True)


def record_batch(
    storage: TileStorage,
    names: list[str],
    paths: list[Path],
    urls: list[str | None],
    changed: set[int],
    validations: TileValidationCache,
) -> None:
    """Merge a completed source batch and update the latest valid local leaves."""
    cache = storage.store.ahn_cache()
    cache.mkdir(parents=True, exist_ok=True)
    target = index_path(storage)
    with cache_lock(cache / "ahn-bronindexen"):
        previous = _read(target)
        current = (
            _current_tiles(storage, previous, validations)
            if previous
            else _local_tiles(storage, validations, set(names))
        )
        for position, (name, path, url) in enumerate(
            zip(names, paths, urls, strict=True)
        ):
            resolved = path.resolve()
            active = current.get(name)
            if (
                active is not None
                and active.path != resolved
                and active.download_url is not None
                and position not in changed
            ):
                # Another process may have approved a revision during this batch.
                continue
            current[name] = _catalogue_sheet(storage, name, resolved, validations, url)
        _write_if_changed(target, previous, current)
        if storage.layout == "km":
            latest = {}
            for generation in (4, 5, 6):
                other = TileStorage(storage.store, generation, storage.product, "km")
                if generation == storage.version:
                    candidates = current
                else:
                    path = index_path(other)
                    if path.is_file():
                        previous_other = _read(path)
                        candidates = _current_tiles(other, previous_other, validations)
                    else:
                        candidates = _local_tiles(other, validations)
                        _write_if_changed(path, {}, candidates)
                for name in sorted(candidates):
                    sheet = candidates[name]
                    if _unchanged(sheet):
                        latest[sheet.rd_location] = sheet
            path = cache / "ahn_latest_dtm_05.gti.gpkg"
            previous_latest = {
                sheet.rd_location: sheet for sheet in _read(path).values()
            }
            _write_if_changed(path, previous_latest, latest)
