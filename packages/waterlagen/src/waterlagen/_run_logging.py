"""Opt-in production logging with one writer for parent and worker processes."""

import logging
import multiprocessing
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from logging.handlers import QueueHandler, QueueListener
from pathlib import Path
from threading import Event, Thread

from tqdm import tqdm

_context: ContextVar[str] = ContextVar(
    "production_log_context", default="voorbereiding"
)
_queue = None
_writer = None
_namespaces: tuple[str, ...] = ("waterlagen",)


class _ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.production = _context.get()
        return True


class _RunWriter(logging.Handler):
    """Keep all file I/O in the listener, including nested-production messages."""

    def __init__(self, level: int, *, terminal_steps: bool) -> None:
        super().__init__(level)
        self.terminal_steps = terminal_steps
        self.file: logging.FileHandler | None = None
        self.terminal = logging.StreamHandler(sys.stderr)
        self.terminal.setFormatter(
            logging.Formatter("%(levelname)s [%(production)s] %(message)s")
        )
        self.pending: list[logging.LogRecord] = []
        self.parent_pid = os.getpid()

    def emit(self, record: logging.LogRecord) -> None:
        step = getattr(record, "terminal_step", False)
        if record.levelno >= logging.WARNING or (
            record.levelno >= logging.INFO
            and record.process == self.parent_pid
            and (step or not self.terminal_steps)
        ):
            if step and self.terminal_steps and record.levelno == logging.INFO:
                tqdm.write(record.getMessage(), file=sys.stderr)
            else:
                pause = (
                    tqdm.external_write_mode(file=sys.stderr)
                    if sys.stderr.isatty()
                    else nullcontext()
                )
                with pause:
                    self.terminal.handle(record)
        if self.file is None:
            self.pending.append(record)
        else:
            self.file.handle(record)

    def attach(self, path: Path) -> None:
        lock = self.lock
        if lock is None:
            raise RuntimeError("Logging handler has no lock")
        with lock:
            if self.file is not None:
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            self.file = logging.FileHandler(path, encoding="utf-8")
            self.file.setFormatter(
                logging.Formatter(
                    "%(asctime)s %(levelname)s [%(production)s] %(name)s: %(message)s"
                )
            )
            for record in self.pending:
                self.file.handle(record)
            self.pending.clear()

    def close(self) -> None:
        if self.file is not None:
            self.file.close()
        self.terminal.close()
        super().close()


def console_progress(
    label: str, total: int, unit: str, *, initial: int = 0, estimate: bool = True
) -> tqdm:
    """Toon een balk voor afgewerkte tegels of stappen in de terminal."""
    try:
        "─━·".encode(sys.stderr.encoding or "utf-8")
    except UnicodeEncodeError:
        bar_characters, separator = " -", " | "
    else:
        bar_characters, separator = "─━", " · "
    layout = "{desc}  {percentage:3.0f}%  {bar:18}  {n_fmt}/{total_fmt} {unit}"
    layout += separator + "{elapsed} verstreken"
    if estimate:
        layout += separator + "nog ca. {remaining}"
    return tqdm(
        total=total,
        initial=initial,
        desc=label,
        unit=unit,
        ascii=bar_characters,
        bar_format=layout,
        colour="blue",
        dynamic_ncols=True,
        disable=not sys.stderr.isatty() or total == 0,
    )


@contextmanager
def refresh_console_progress(progress: tqdm) -> Iterator[None]:
    """Werk de verstreken tijd ook bij terwijl een rekentaak nog loopt."""
    if progress.disable:
        yield
        return
    stopped = Event()

    def refresh() -> None:
        while not stopped.wait(1):
            progress.refresh()

    thread = Thread(target=refresh, name="console-progress", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join()


def _queue_handler(queue, level: int) -> QueueHandler:
    handler = QueueHandler(queue)
    handler.setLevel(level)
    handler.addFilter(_ContextFilter())
    return handler


@contextmanager
def production_logging(
    *,
    debug: bool = False,
    namespaces: tuple[str, ...] = (),
    terminal_steps: bool = False,
) -> Iterator[None]:
    """Collect production logs without permanently changing caller handlers.

    Parameters
    ----------
    debug : bool, optional
        Include diagnostic messages in the run file, default False.
    namespaces : tuple of str, optional
        Collect these producer logger namespaces as well as Waterlagen.
    terminal_steps : bool, optional
        Show marked steps and warnings in the terminal. Keep all records in the log.

    Yields
    ------
    None
        Active logging session. The first production owns ``productie.log``;
        nested productions and worker processes share its queue and writer.
        The root logger is left untouched and package handlers are restored.
    """
    global _queue, _writer, _namespaces
    if _queue is not None:
        yield
        return
    _namespaces = tuple(dict.fromkeys(("waterlagen", *namespaces)))
    loggers = [logging.getLogger(name) for name in _namespaces]
    previous = [(logger.handlers, logger.level, logger.propagate) for logger in loggers]
    level = logging.DEBUG if debug else logging.INFO
    queue = multiprocessing.get_context("spawn").Queue()
    writer = _RunWriter(level, terminal_steps=terminal_steps and not debug)
    listener = QueueListener(queue, writer, respect_handler_level=True)
    _queue, _writer = queue, writer
    handler = _queue_handler(queue, level)
    for logger in loggers:
        logger.handlers = [handler]
        logger.setLevel(level)
        logger.propagate = False
    listener.start()
    try:
        yield
    finally:
        listener.stop()
        for logger, (handlers, previous_level, propagate) in zip(
            loggers, previous, strict=True
        ):
            logger.handlers = handlers
            logger.setLevel(previous_level)
            logger.propagate = propagate
        handler.close()
        writer.close()
        queue.close()
        queue.join_thread()
        _queue, _writer = None, None
        _namespaces = ("waterlagen",)


@contextmanager
def run_log(path: Path, *, filename: str = "productie.log") -> Iterator[None]:
    """Attach the top-level run file; nested runs retain the same writer."""
    if _writer is not None:
        _writer.attach(path / filename)
    with log_context(str(path)):
        yield


@contextmanager
def log_context(description: str) -> Iterator[None]:
    """Add product, run or tile context without changing handler ownership."""
    token = _context.set(description)
    try:
        yield
    finally:
        _context.reset(token)


def initialize_worker(
    queue, context: str, level: int, namespaces: tuple[str, ...]
) -> None:
    """Route spawned-worker records to the parent writer."""
    global _queue
    _queue = queue
    _context.set(context)
    handler = _queue_handler(queue, level)
    for name in namespaces:
        logger = logging.getLogger(name)
        logger.handlers = [handler]
        logger.setLevel(level)
        logger.propagate = False


def executor_logging() -> dict:
    """ProcessPoolExecutor arguments; leave caller-owned logging untouched by default."""
    if _queue is None:
        return {}
    return {
        "initializer": initialize_worker,
        "initargs": (
            _queue,
            _context.get(),
            logging.getLogger("waterlagen").level,
            _namespaces,
        ),
    }


def central_logging_active() -> bool:
    """Whether this process participates in an explicitly enabled logging session."""
    return _queue is not None
