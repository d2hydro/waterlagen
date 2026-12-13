"""Use the published kilometer sheets and benchmark only missing downloads."""

import logging
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from random import Random
from threading import Event, Thread
from types import TracebackType
from typing import Self

import psutil
import rasterio
import requests
from shapely.geometry import box

from waterlagen._downloads import stream_download_to_temp
from waterlagen.ahn import dekking
from waterlagen.ahn.download import (
    CM_NODATA,
    _is_reusable_ahn_tile,
    _temporary_tile_path,
    _write_ahn_tile,
)
from waterlagen.ahn.productie import _encoding, _validate_kilometer
from waterlagen.datastore import DataStore

LOG = logging.getLogger(__name__)
REGION = (100000, 421000, 120000, 441000)
ENCODING = ("int16", 0.01, 0.0, CM_NODATA)
Bounds = tuple[int, int, int, int]


@dataclass(frozen=True)
class Sheet:
    location: str
    generation: dekking.AHNVersion
    name: str
    url: str
    path: Path

    @property
    def bounds(self) -> Bounds:
        return dekking.kilometer_bounds(self.location)


def published_sheets(
    store: DataStore,
) -> tuple[dict[dekking.AHNVersion, dekking.Publication], dict[str, Sheet]]:
    """Choose the newest generation in the bundled 30 November snapshot."""
    publications = {
        generation: dekking.publication(dekking.DATA, product)
        for generation, product in dekking.KILOMETER.items()
    }
    sheets: dict[str, Sheet] = {}
    for generation, publication in sorted(publications.items()):
        root = (
            store.source_folder("ahn").absolute() / f"ahn{generation}" / "dtm_05" / "km"
        )
        for location, name in publication.by_location.items():
            path = root / f"{name}.tif"
            sheets[location] = Sheet(
                location, generation, name, publication.urls[name], path
            )
    return publications, sheets


class PeakMemory:
    """Sample process resident memory every 20 ms while timing a phase."""

    def __init__(self) -> None:
        self._process = psutil.Process()
        self._stop = Event()
        self._thread = Thread(target=self._sample)
        self.start_bytes = self._process.memory_info().rss
        self.peak_bytes = self.start_bytes

    def _sample(self) -> None:
        while not self._stop.wait(0.02):
            self.peak_bytes = max(self.peak_bytes, self._process.memory_info().rss)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._stop.set()
        self._thread.join()
        self.peak_bytes = max(self.peak_bytes, self._process.memory_info().rss)


def _validate_sheet(sheet: Sheet, path: Path) -> None:
    _validate_kilometer(path, box(*sheet.bounds))
    with rasterio.open(path) as src:
        if _encoding(src) != ENCODING:
            raise ValueError(
                f"{sheet.name} heeft een afwijkende hoogtecodering: {path}"
            )


def _reusable(sheet: Sheet) -> bool:
    if not _is_reusable_ahn_tile(sheet.path):
        return False
    try:
        _validate_sheet(sheet, sheet.path)
    except ValueError:
        return False
    return True


def _download_one(sheet: Sheet) -> int:
    payload = stream_download_to_temp(
        sheet.url,
        sheet.path,
        suffix=".download.tif",
        progress=False,
        timeout=60,
        logger=LOG,
    )
    converted: Path | None = None
    try:
        converted = _temporary_tile_path(sheet.path)
        _write_ahn_tile(converted, payload.target_path.read_bytes())
        _validate_sheet(sheet, converted)
        with rasterio.open(converted) as src:
            src.read(1)
        converted.replace(sheet.path)
        LOG.info("Gevalideerd AHN-blad %s", sheet.name)
    finally:
        payload.target_path.unlink(missing_ok=True)
        if converted is not None:
            converted.unlink(missing_ok=True)
    return payload.downloaded_bytes


@dataclass
class DownloadPhase:
    phase: str
    workers: int
    planned: int
    completed: int
    attempts: int
    wire_bytes: int
    seconds: float
    rss_start_bytes: int
    rss_peak_bytes: int
    errors: dict[str, int]

    @property
    def mib_per_second(self) -> float:
        return self.wire_bytes / (1024**2 * self.seconds)


def _download_phase(
    sheets: list[Sheet], workers: int, phase: str
) -> tuple[DownloadPhase, list[Exception]]:
    """Drain in-flight work after a failure and leave the rest queued locally."""
    start = time.perf_counter()
    size = 0
    completed = 0
    next_sheet = 0
    errors: list[Exception] = []
    pending: dict[Future[int], Sheet] = {}
    with PeakMemory() as memory, ThreadPoolExecutor(max_workers=workers) as pool:
        while pending or (not errors and next_sheet < len(sheets)):
            while not errors and len(pending) < workers and next_sheet < len(sheets):
                sheet = sheets[next_sheet]
                pending[pool.submit(_download_one, sheet)] = sheet
                next_sheet += 1
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for job in done:
                sheet = pending.pop(job)
                try:
                    size += job.result()
                    completed += 1
                except Exception as error:
                    LOG.error("Download %s: %s", sheet.name, error)
                    errors.append(error)
    labels = Counter(
        f"HTTP {error.response.status_code}"
        if isinstance(error, requests.HTTPError) and error.response is not None
        else type(error).__name__
        for error in errors
    )
    result = DownloadPhase(
        phase,
        workers,
        len(sheets),
        completed,
        next_sheet,
        size,
        time.perf_counter() - start,
        memory.start_bytes,
        memory.peak_bytes,
        dict(labels),
    )
    LOG.info(
        "%s: %s workers, %s/%s bladen, %.2f MiB/s, fouten %s",
        phase,
        workers,
        completed,
        len(sheets),
        result.mib_per_second,
        result.errors,
    )
    return result, errors


def _overload_wait(error: Exception) -> float | None:
    if isinstance(
        error, (requests.Timeout, requests.ConnectionError)
    ) and not isinstance(error, requests.exceptions.SSLError):
        return 30
    if not isinstance(error, requests.HTTPError) or error.response is None:
        return None
    if error.response.status_code not in {429, 500, 502, 503, 504}:
        return None
    retry_after = error.response.headers.get("Retry-After", "").strip()
    if retry_after.isdecimal():
        return max(30, int(retry_after))
    if retry_after:
        try:
            delay = (
                parsedate_to_datetime(retry_after) - datetime.now(UTC)
            ).total_seconds()
            return max(30, delay)
        except (ValueError, TypeError, OverflowError):
            pass
    return 30


def _balanced_groups(sheets: list[Sheet], levels: tuple[int, ...]) -> list[list[Sheet]]:
    """Assign equal, seeded samples from each generation without replacement."""
    by_generation = [
        sorted((s for s in sheets if s.generation == generation), key=lambda s: s.name)
        for generation in (5, 6)
    ]
    rng = Random(148)
    for group in by_generation:
        rng.shuffle(group)
    per_generation = min(24, min(map(len, by_generation)) // len(levels))
    if per_generation * 2 < max(levels):
        return []
    groups = []
    for index in range(len(levels)):
        start = index * per_generation
        end = start + per_generation
        group = [s for tiles in by_generation for s in tiles[start:end]]
        rng.shuffle(group)
        groups.append(group)
    return groups


def download_missing(
    sheets: list[Sheet], *, allow_32: bool = False, offline: bool = False
) -> tuple[int, list[DownloadPhase], int | None, bool]:
    """Measure disjoint cohorts and fill the cache at the lowest near-peak concurrency."""
    missing = [sheet for sheet in sheets if not _reusable(sheet)]
    reused = len(sheets) - len(missing)
    if not missing:
        return reused, [], None, True
    if offline:
        raise FileNotFoundError(f"{len(missing)} benodigde Int16-tegels ontbreken")
    levels = (4, 8, 16, 32) if allow_32 else (4, 8, 16)
    groups = _balanced_groups(missing, levels)
    phases: list[DownloadPhase] = []
    measured: set[Sheet] = set()
    workers = 4
    for level, group in zip(levels[: len(groups)], groups, strict=True):
        if level == 32 and phases[-1].mib_per_second <= 1.05 * max(
            result.mib_per_second for result in phases[:2]
        ):
            break
        result, errors = _download_phase(group, level, "steekproef")
        phases.append(result)
        measured.update(group)
        if errors:
            return _recover(missing, reused, phases, level, errors)
    if phases:
        near_peak = max(result.mib_per_second for result in phases) * 0.95
        workers = min(
            result.workers for result in phases if result.mib_per_second >= near_peak
        )
    remaining = [sheet for sheet in missing if sheet not in measured]
    if remaining:
        result, errors = _download_phase(remaining, workers, "resterend")
        phases.append(result)
        if errors:
            return _recover(remaining, reused, phases, workers, errors)
    return reused, phases, workers if groups else None, True


def _recover(
    sheets: list[Sheet],
    reused: int,
    phases: list[DownloadPhase],
    workers: int,
    errors: list[Exception],
) -> tuple[int, list[DownloadPhase], None, bool]:
    delays = [_overload_wait(error) for error in errors]
    longer = [delay for delay in delays if delay is not None and delay > 120]
    if longer:
        LOG.error(
            "Download gestopt. Wacht minstens %.0f s voor een volgende run.",
            max(longer),
        )
        return reused, phases, None, False
    if any(delay is None for delay in delays):
        LOG.error("Download gestopt. Een volgende run hergebruikt de voltooide bladen.")
        return reused, phases, None, False
    cooldown = max(delay for delay in delays if delay is not None)
    reduced = max(1, workers // 2)
    LOG.warning(
        "Wacht %.0f s na overbelasting; daarna maximaal %s workers", cooldown, reduced
    )
    time.sleep(cooldown)
    remaining = [sheet for sheet in sheets if not _reusable(sheet)]
    result, errors = _download_phase(remaining, reduced, "herstel")
    phases.append(result)
    return reused, phases, None, not errors
