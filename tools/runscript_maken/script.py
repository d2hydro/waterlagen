"""Maak en bewaar zelfstandige PowerShell-scripts voor gekozen opdrachten."""

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from .waterlagen_run_script import (
    build_batch_script as build_batch_script,
)
from .waterlagen_run_script import (
    format_command as format_command,
)
from .waterlagen_run_script import (
    quote as quote,
)
from .waterlagen_run_script import (
    read_commands as read_commands,
)

SIBLING_FLAGS = {
    "--datastore",
    "--ahn-coverage-report",
    "--bovenstrooms-gebied",
    "--waterdoelen",
    "--analyse-uitvoer",
    "--uitvoer",
    "--kunstwerkclassificaties",
}


@dataclass(frozen=True)
class ScriptPlan:
    """Een bestandsnaam en de opdrachten die de gebruiker heeft gekozen."""

    name: str
    commands: tuple[str, ...]


def build_script(commands: Sequence[str], project: Path | None = None) -> str:
    """Schrijf de gekozen commando's, één per regel."""
    if not commands:
        raise ValueError("Kies minstens één opdracht.")
    return "\n".join(commands) + "\n"


def _powershell_command(script: str) -> str:
    """Start de commando's direct; stop bij een fout en houd het venster open."""
    lines = [
        "& {",
        "$ErrorActionPreference = 'Stop'",
        "$global:LASTEXITCODE = 0",
    ]
    for command in script.splitlines():
        lines.extend(
            [
                command,
                "if ($LASTEXITCODE -ne 0) {",
                "    Write-Host 'Opdracht gestopt. Bekijk de melding hierboven.' -ForegroundColor Red",
                "    return",
                "}",
            ]
        )
    lines.append("}")
    return "\n".join(lines)


def save_script(
    script: str,
    path: Path,
    project: Path,
    *,
    start: bool = False,
    replace_file: Callable[[Path, Path], object] = Path.replace,
) -> subprocess.Popen | None:
    """Bewaar een zelfstandige runfile en start die desgewenst."""
    suffix = path.suffix.lower()
    if suffix not in {".bat", ".ps1"}:
        raise ValueError("Sla het runscript op met de extensie .bat of .ps1.")
    # PowerShell gebruikt een BOM; BAT schakelt zelf naar UTF-8.
    encoding = "utf-8" if suffix == ".bat" else "utf-8-sig"
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_text(script, encoding=encoding)
        replace_file(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    if not start:
        return None
    try:
        if suffix == ".bat":
            return start_batch(path, project)
        return start_commands(script, project)
    except OSError as error:
        raise OSError(f"Script opgeslagen in {path}. {error}") from error


def start_batch(path: Path, project: Path) -> subprocess.Popen:
    """Start het BAT-bestand vanuit de projectmap in een eigen venster."""
    if sys.platform != "win32":
        raise OSError("Start een BAT-bestand op Windows.")
    environment = os.environ.copy()
    environment["WATERLAGEN_INTERACTIVE_DOWNLOAD"] = "1"
    environment["RUNSCRIPT_FILE"] = str(path.resolve())
    return subprocess.Popen(
        'cmd.exe /d /s /c ""%RUNSCRIPT_FILE%""',
        cwd=project,
        env=environment,
        creationflags=subprocess.CREATE_NEW_CONSOLE,
    )


def start_commands(
    script: str, project: Path, *, env: dict[str, str] | None = None
) -> subprocess.Popen:
    """Start opdrachten in een apart venster dat de uitvoer leesbaar houdt."""
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if powershell is None:
        raise OSError("PowerShell is niet gevonden.")
    return subprocess.Popen(
        [powershell, "-NoProfile", "-NoExit", "-Command", _powershell_command(script)],
        cwd=project,
        env=env,
        creationflags=subprocess.CREATE_NEW_CONSOLE if sys.platform == "win32" else 0,
    )


def _read_batch_word(word: str) -> str:
    """Lees de letterlijke aanhalingstekens en procenttekens uit één argument."""
    if "%" in word.replace("%%", ""):
        raise ValueError("Gebruik letterlijke waarden in de pixi-commando's.")
    if word.startswith('"'):
        value = word[1:-1]

        def unquote(match: re.Match[str]) -> str:
            backslashes = match.group(1)
            if len(backslashes) % 2:
                raise ValueError("Controleer de aanhalingstekens in de runfile.")
            return "\\" * (len(backslashes) // 2) + '"'

        value = re.sub(r'(\\*)""', unquote, value)
        trailing = len(value) - len(value.rstrip("\\"))
        if trailing % 2:
            raise ValueError("Controleer de afsluitende backslash in de runfile.")
        if trailing:
            value = value[:-trailing] + "\\" * (trailing // 2)
    else:
        value = word
    return value.replace("%%", "%")


def runfile_commands(path: Path) -> list[list[str]]:
    """Lees de letterlijke opdrachten uit een BAT- of PowerShell-runfile."""
    if path.suffix.lower() not in {".bat", ".ps1"} or path.stat().st_size > 2_000_000:
        raise ValueError("Kies een runfile (.bat of .ps1) kleiner dan 2 MB.")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeError:
        raise ValueError("Bewaar de runfile als UTF-8 en probeer opnieuw.") from None
    return (
        read_batch_commands(text)
        if path.suffix.lower() == ".bat"
        else read_commands(text)
    )


def read_batch_commands(text: str) -> list[list[str]]:
    """Lees de commando's uit een BAT-runfile zonder het bestand uit te voeren."""
    wrappers = {
        "@echo off",
        "@echo on",
        "setlocal disabledelayedexpansion",
        "chcp 65001 >nul",
        "if errorlevel 1 goto einde",
        "@if errorlevel 1 goto einde",
        ":einde",
        'set "run_exit_code=%errorlevel%"',
        "pause",
        "exit /b %run_exit_code%",
    }
    pattern = re.compile(r'\s*(?P<word>"(?:[^"]|"")*"|[^\s"^&|<>()%]+)(?=\s|$)')
    commands = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.lower().startswith("rem ") or line.lower() in wrappers:
            continue
        if re.fullmatch(r'cd /d "[^"]+"', line, flags=re.IGNORECASE):
            continue
        words = []
        position = 0
        while position < len(line):
            match = pattern.match(line, position)
            if match is None:
                raise ValueError(
                    "Gebruik losse pixi-commando's zonder extra batchcode."
                )
            word = match.group("word")
            if (
                words
                and words[-1] in SIBLING_FLAGS
                and word.startswith('"%~dp0')
                and word.endswith('"')
            ):
                word = '"' + word[6:]
                value = _read_batch_word(word)
                if Path(value).name != value:
                    raise ValueError("Ongeldig bestandspad naast het runscript.")
                words.append("%~dp0" + value)
            else:
                words.append(_read_batch_word(word))
            position = match.end()
        commands.append(words)
    if not commands:
        raise ValueError("Dit bestand bevat geen pixi-commando's.")
    return commands
