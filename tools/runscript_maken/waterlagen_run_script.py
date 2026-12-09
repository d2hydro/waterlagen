# Generated from packages/waterlagen/src/waterlagen_run_script.py.
# Regenerate with: pixi run python tools/sync_run_script.py

"""Schrijf en lees letterlijke opdrachten in productiescripts."""

import re
from collections.abc import Sequence
from pathlib import Path


def quote(value: str) -> str:
    """Zet een waarde letterlijk tussen PowerShell-aanhalingstekens."""
    return "'" + value.replace("'", "''") + "'"


def format_command(arguments: Sequence[str | Path]) -> str:
    """Maak een leesbaar commando; paden en speciale tekens blijven letterlijk."""
    if not arguments:
        raise ValueError("Een commando moet minstens een programmanaam hebben.")
    words = []
    for argument in arguments:
        value = str(argument)
        if isinstance(argument, Path) or not re.fullmatch(r"[-A-Za-z0-9_./:]+", value):
            words.append(quote(value))
        else:
            words.append(value)
    command = " ".join(words)
    if words[0].startswith("'"):
        command = "& " + command
    return command


def _batch_argument(value: str) -> str:
    """Zet bijzondere tekens letterlijk in een Windows-batchcommando."""
    if re.fullmatch(r"[-A-Za-z0-9_./:\\]+", value):
        return value
    # Verdubbel backslashes voor aanhalingstekens en aan het einde.
    value = re.sub(r'(\\*)"', r'\1\1""', value)
    value = re.sub(r"(\\+)$", r"\1\1", value)
    return '"' + value.replace("%", "%%") + '"'


def build_batch_script(commands: Sequence[str], project: Path) -> str:
    """Maak een zelfstandig BAT-bestand met de gekozen commando's."""
    if not commands:
        raise ValueError("Kies minstens één opdracht.")
    folder = str(project.resolve()).replace("%", "%%")
    lines = [
        "@echo off",
        "setlocal DisableDelayedExpansion",
        "chcp 65001 >nul",
        f'cd /d "{folder}"',
        "if errorlevel 1 goto einde",
        "",
        "@echo on",
    ]
    for command in commands:
        words = read_commands(command.removeprefix("& "))[0]
        lines.append(" ".join(_batch_argument(word) for word in words))
        lines.append("@if errorlevel 1 goto einde")
    lines.extend(
        [
            "",
            ":einde",
            "@echo off",
            'set "run_exit_code=%errorlevel%"',
            "pause",
            "exit /b %run_exit_code%",
        ]
    )
    return "\n".join(lines) + "\n"


def read_commands(text: str) -> list[list[str]]:
    """Lees letterlijke commando's; voer geen PowerShell-code uit."""
    pattern = re.compile(
        r"\s*(?P<word>'(?:[^']|'')*'|\"[^\"$`]*\"|[^\s'\";|&<>$`(){}#]+)(?=\s|$)"
    )
    commands = []
    for line in re.sub(r"`\r?\n", " ", text).splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        words = []
        position = 0
        while position < len(line):
            if line[position:].lstrip().startswith("#"):
                break
            match = pattern.match(line, position)
            if match is None:
                raise ValueError(
                    "Laad een runfile met alleen pixi-commando's, één per regel. "
                    "PowerShell-variabelen en andere opdrachten worden niet ingelezen."
                )
            word = match.group("word")
            if word.startswith("'"):
                word = word[1:-1].replace("''", "'")
            elif word.startswith('"'):
                word = word[1:-1]
            words.append(word)
            position = match.end()
        commands.append(words)
    if not commands:
        raise ValueError("Dit bestand bevat geen pixi-commando's.")
    return commands
