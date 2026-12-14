"""Coordinate tile-download concurrency and cooldown within an AHN batch."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Condition, Event, TIMEOUT_MAX
from urllib.parse import urlsplit

from waterlagen._downloads import overload_retry_delay
from waterlagen.logger import get_logger

logger = get_logger(__name__)

MAX_DOWNLOAD_WORKERS = 4


class DownloadBatch:
    """Reduce concurrent requests and pause the affected server on overload."""

    def __init__(self, workers: int) -> None:
        self._condition = Condition()
        self._stopped = Event()
        self._limit = workers
        self._active = 0
        self._server_ready_at: dict[str, float] = {}

    def stop(self) -> None:
        """Cancel pending requests when the calling workflow is interrupted."""
        with self._condition:
            self._stopped.set()
            self._condition.notify_all()

    def wait_before_retry(self, delay: float) -> None:
        """Wait for the next attempt or batch cancellation."""
        self._stopped.wait(delay)

    @contextmanager
    def request_slot(self, url: str, *, retry_delay: float) -> Iterator[None]:
        """Apply overload feedback before freeing the request slot."""
        host = urlsplit(url).netloc.lower()
        with self._condition:
            while not self._stopped.is_set():
                remaining = self._server_ready_at.get(host, 0) - time.monotonic()
                if remaining <= 0 and self._active < self._limit:
                    self._active += 1
                    break
                self._condition.wait(
                    min(remaining, TIMEOUT_MAX) if remaining > 0 else None
                )
            else:
                raise InterruptedError("AHN-download afgebroken")

        try:
            yield
        except Exception as error:
            delay = overload_retry_delay(error, fallback=retry_delay)
            if delay is not None:
                self._back_off(host, delay)
            raise
        finally:
            with self._condition:
                self._active -= 1
                self._condition.notify_all()

    def _back_off(self, host: str, delay: float) -> None:
        with self._condition:
            now = time.monotonic()
            previous = self._server_ready_at.get(host, 0)
            if previous <= now:
                self._limit = max(1, self._limit // 2)
            self._server_ready_at[host] = max(previous, now + delay)
            logger.warning(
                "AHN-downloads naar %s pauzeren %.1f s na overbelasting; "
                "daarna maximaal %s tegelijk",
                host,
                self._server_ready_at[host] - now,
                self._limit,
            )
