"""Lees de laatste poging uit het productielog van de basisberekening."""

import re
from pathlib import Path

_RECORD = re.compile(
    r"^\d{4}-\d{2}-\d{2}[ T](\d{2}:\d{2}):\d{2}(?:[.,]\d+)?\s+"
    r"(DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+(?:\[.*?\]\s+)?(.*)$"
)
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_STEPS = (
    (("download", "hydamo"), "het downloaden van HyDAMO"),
    (("download", "bgt"), "het ophalen van BGT"),
    (("brandlag",), "het voorbereiden van de brandlagen"),
    (("ahn",), "het voorbereiden van de hoogtegegevens"),
    (("merg", "tile"), "het samenvoegen van de rekentegels"),
    (("samenvoeg",), "het samenvoegen van de rekentegels"),
    (("tile",), "het berekenen van de tegels"),
    (("tegel",), "het berekenen van de tegels"),
)
_ATTEMPT_START = ("Productie-uitvoermap:", "Productiemodus:")


def _line(text: str) -> str:
    return " ".join(_ANSI.sub("", text).strip().split())


def production_stop(
    directory: Path, *, error: str = "", failed: bool = False
) -> dict[str, str]:
    """Gebruik alleen het eind van de actieve poging en houd de bestandsnaam apart."""
    log = directory / "productie.log"
    available = False
    try:
        # Een verwijzing is geen productielog in deze runmap.
        if log.is_symlink() or not log.is_file() or log.resolve() != log:
            raise OSError("Geen lokaal productielog")
        with log.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 128 * 1024))
            if size > 128 * 1024:
                stream.readline()
            lines = stream.read().decode("utf-8-sig", errors="replace").splitlines()
        available = True
    except OSError:
        lines = []
    time = ""
    stage = ""
    log_error = ""
    traceback = False
    for raw in lines:
        line = _line(raw)
        match = _RECORD.match(line)
        if match:
            time, level, detail = match.groups()
            message = detail.split(": ", 1)[-1]
            lower = detail.casefold()
            stage = next(
                (
                    label
                    for terms, label in _STEPS
                    if all(term in lower for term in terms)
                ),
                "",
            )
            if "tegels" in stage and (
                count := re.search(r"\b(\d+)\s*(?:/|van)\s*(\d+)\b", message)
            ):
                stage += f" ({count[1]} van {count[2]})"
            if message.startswith(_ATTEMPT_START):
                log_error = ""
                traceback = False
            if level in {"ERROR", "CRITICAL"}:
                log_error = message
        elif line.startswith("Traceback (most recent call last)"):
            traceback = True
        elif traceback and re.match(
            r"^(?:[\w.]+(?:Error|Exception)|KeyboardInterrupt)(?::|$)", line
        ):
            log_error = line
    failed = failed or bool(log_error) or traceback
    detail = next(
        (
            _line(line)
            for line in (error or log_error).splitlines()
            if line.strip() and not line.startswith("Traceback (")
        ),
        "",
    )
    if len(detail) > 160:
        detail = detail[:157].rsplit(" ", 1)[0] + "…"
    when = (
        f"Gestopt om {time}, tijdens {stage}."
        if time and stage
        else (f"Laatste logregel om {time}." if time else "")
    )
    result = {"status": "mislukt" if failed else "onderbroken"}
    if when:
        result["stop_detail"] = when
    if failed:
        result["error"] = detail or "De berekening is met een fout gestopt."
    if available:
        result["log_path"] = str(log)
    return result
