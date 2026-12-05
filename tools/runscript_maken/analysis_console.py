"""Toon de analyse in een console en bewaar dezelfde uitvoer in het scenario."""

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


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
