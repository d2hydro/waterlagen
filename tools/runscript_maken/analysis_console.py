"""Toon de analyse in een console en bewaar dezelfde uitvoer in het scenario."""

import os
import re
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

if TYPE_CHECKING:
    from tqdm import tqdm


@dataclass(frozen=True)
class AnalysisProgress:
    """Voortgang die in het rekenvenster en op de kaart wordt getoond."""

    done: int
    total: int
    elapsed: str
    remaining: str | None


_PROGRESS = re.compile(
    r"(\d+)/(\d+) doelen verwerkt\. Verstreken ([^.]+)\."
    r" (?:Geschat resterend ([^.]+)\.|Resterende tijd volgt\.)$"
)


def read_progress(line: str) -> AnalysisProgress | None:
    """Lees een voortgangsregel uit het analyselog."""
    match = _PROGRESS.search(line.rstrip())
    if match is None:
        return None
    done, total, elapsed, remaining = match.groups()
    if not 0 <= int(done) <= int(total) or int(total) == 0:
        return None
    return AnalysisProgress(int(done), int(total), elapsed, remaining)


def _bar(progress: AnalysisProgress) -> str:
    fraction = progress.done / progress.total
    filled = int(20 * fraction)
    bar = "━" * filled + "─" * (20 - filled)
    remaining = f"  ·  Nog ca. {progress.remaining}" if progress.remaining else ""
    return (
        f"{int(100 * fraction):3}%  {bar}  {progress.done}/{progress.total} doelen"
        f"  ·  {progress.elapsed} verstreken{remaining}"
    )


class AnalysisTimer:
    """Houd één lopende tijdregel onder de berichten in het rekenvenster."""

    def __init__(self, progress: "tqdm", output: TextIO) -> None:
        self.progress = progress
        self.output = output

    @property
    def live(self) -> bool:
        return not self.progress.disable

    def phase(self, message: str) -> None:
        self.progress.set_description_str(message)

    def message(self, message: str) -> None:
        self.progress.write(message.rstrip("\n"), file=self.output)
        self.output.flush()


@contextmanager
def analysis_timer() -> Iterator[AnalysisTimer]:
    """Toon de verstreken tijd, ook voordat het eerste resultaat binnenkomt."""
    from tqdm import tqdm
    from waterlagen._run_logging import refresh_console_progress

    with (
        tqdm(
            desc="Analyses voorbereiden",
            bar_format="{elapsed} verstreken  ·  {desc}",
            dynamic_ncols=True,
            file=sys.stdout,
            disable=not sys.stdout.isatty(),
            leave=False,
        ) as progress,
        refresh_console_progress(progress),
    ):
        yield AnalysisTimer(progress, sys.stdout)


_WORK = re.compile(r"(\d+)/(\d+) (doelen|eenheden) verwerkt\.")


def work_progress(
    message: str, now: float, first: tuple[int, float] | None
) -> tuple[str | None, tuple[int, float] | None]:
    """Schat alleen de resterende tijd van het werk dat wordt geteld."""
    match = _WORK.fullmatch(message)
    if not match:
        return None, first
    done, total = map(int, match.groups()[:2])
    if not 0 <= done <= total or total == 0:
        return None, first
    label = f"{done}/{total} {match[3]}"
    if first is None:
        first = (done, now)
    previous, started = first
    if previous < done < total and started < now:
        seconds = max(1, round((now - started) * (total - done) / (done - previous)))
        label += f" · nog ca. {timedelta(seconds=seconds)}"
    return label, first


def main(log_path: Path, arguments: list[str]) -> int:
    """Voer het Pixi-commando uit en geef de afsluitcode door."""
    with log_path.open("w", encoding="utf-8", buffering=1) as log:
        command = subprocess.list2cmdline(arguments)
        print(command, flush=True)
        print(command, file=log)
        try:
            process = subprocess.Popen(
                arguments,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding="utf-8",
                errors="replace",
                env={
                    **os.environ,
                    "PYTHONIOENCODING": "utf-8",
                    "PYTHONUNBUFFERED": "1",
                    "WATERLAGEN_CONSOLE_LOG": str(log_path.resolve()),
                },
            )
        except OSError as error:
            message = f"Kan de analyse niet starten: {error}"
            print(message, flush=True)
            print(message, file=log)
            return 1

        with process:
            assert process.stdout is not None
            live_bar = sys.stdout.isatty()
            bar_width = 0
            for line in process.stdout:
                log.write(line)
                progress = read_progress(line) if live_bar else None
                if progress is not None:
                    bar = _bar(progress)
                    print("\r" + bar.ljust(bar_width), end="", flush=True)
                    bar_width = len(bar)
                else:
                    if bar_width:
                        print()
                        bar_width = 0
                    print(line, end="", flush=True)
            if bar_width:
                print()
            return process.wait()


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]), sys.argv[2:]))
