"""Koppel de twee publicatieopdrachten aan de WSWO-Runmaker."""

import json
import os
import secrets
import subprocess
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock, Thread
from typing import TYPE_CHECKING

from wswo_lagen._publication_paths import (
    plain_path,
    publication_write_path,
    same_or_below,
)
from wswo_lagen.publicatie import (
    publicatiedatum,
    publicatielaag,
    publicatieversie,
    stel_publicatieversie_voor,
)
from wswo_lagen.publicatie_cli import (
    MAAK,
    OPDRACHTEN,
    RESULT_PREFIX,
    RESULT_TOKEN_ENV,
    VERIFIEER,
    publicatieparser,
)
from wswo_lagen.publication_config import load_publication_config
from wswo_lagen.publication_inventory import LAYER_DIRECTORIES
from wswo_lagen.publication_report import publication_reports_root
from wswo_lagen.publication_rights import publication_config_findings

from .native_dialogs import last_directory, last_file, remember_directory
from .script import build_batch_script, format_command, save_script
from .waterlagen import _product_environment

if TYPE_CHECKING:
    from .native_dialogs import NativeDialogs

_CONFIG = "publicatie-config"
_UITVOER = "publicatie-uitvoer"
_MAAK_OPTIES = (
    "run",
    "datastore",
    "config",
    "versie",
    "datum",
    "toelichting",
    "uitvoer",
)
_LAGEN = {
    "dem": "HydroDEM",
    "functioneel_landgebruik": "Functioneel landgebruik",
    "inwoners": "Inwoners",
    "autos": "Personenauto’s",
}


def _literal(value: object) -> str:
    if not isinstance(value, str) or any(c in value for c in "\r\n\0"):
        raise ValueError("Gebruik één regel tekst per veld.")
    return value


def _verify_profile(values: dict) -> str:
    return _literal(values.get("datastore", "")) if values.get("intern") else ""


def publicatiecommando(project: Path, values: dict) -> list[str]:
    """Bouw de letterlijke Pixi-argumenten voor het batchbestand en direct starten."""
    opdracht = values["opdracht"]
    if opdracht not in OPDRACHTEN:
        raise ValueError("Kies maken of verifiëren.")
    command = [
        "pixi",
        "run",
        "--locked",
        *_product_environment(project, "dem"),
        opdracht,
    ]
    if opdracht == MAAK:
        for key in _MAAK_OPTIES:
            value = _literal(values.get(key, ""))
            if key == "datum":
                value = publicatiedatum(value or None).isoformat()
            if key in {"run", "datastore", "config", "uitvoer"} and value:
                value = str((project / value).absolute())
            if value.startswith("-"):
                command.append(f"--{key}={value}")
            else:
                command.extend((f"--{key}", value))
    else:
        path = _literal(values.get("pakket", ""))
        command.append(str((project / path).absolute()) if path else path)
        if profile := _verify_profile(values):
            command.extend(("--datastore", str((project / profile).absolute())))
    return command


def _pixi_task(command: list[str]) -> list[str]:
    if command[:2] != ["pixi", "run"]:
        return []
    words = command[2:]
    if words[:1] == ["--locked"]:
        words = words[1:]
    return words[2:] if words[:1] == ["--environment"] else words


def read_publication_commands(commands: list[list[str]], project: Path) -> dict | None:
    """Herstel één publicatieopdracht zonder bestanden te openen of te starten."""
    if not any(
        _pixi_task(command)[:1] in ([MAAK], [VERIFIEER]) for command in commands
    ):
        return None
    if len(commands) != 1:
        raise ValueError("Een publicatierunscript bevat één actie.")
    command = commands[0]
    offset = 3 if command[2:3] == ["--locked"] else 2
    if command[offset : offset + 1] == ["--environment"] and command[
        offset : offset + 2
    ] != ["--environment", "wswo"]:
        raise ValueError("Kies de Pixi-omgeving wswo voor publicatie.")
    words = _pixi_task(command)
    action, *arguments = words
    parsed = vars(publicatieparser(action, runfile=True).parse_args(arguments))
    values = {
        key: str((project / value).absolute()) if isinstance(value, Path) else value
        for key, value in parsed.items()
    }
    if action == MAAK:
        values["datum"] = publicatiedatum(values.get("datum")).isoformat()
        publicatieversie(values["versie"])
    return {
        "opdracht": action,
        "intern": action == VERIFIEER and "datastore" in values,
        **values,
    }


def _selection_preferences(values: dict) -> None:
    if config := values.get("config"):
        remember_directory(_CONFIG, Path(config))
    if output := values.get("uitvoer"):
        remember_directory(_UITVOER, Path(output))


def _preview(values: dict) -> dict:
    action = values.get("opdracht")
    notes: list[str] = []
    result: dict = {"blokkades": notes}
    if action == VERIFIEER:
        if not values.get("pakket") or not Path(values["pakket"]).is_dir():
            notes.append("Kies een bestaande publicatiemap.")
        if values.get("intern") and not Path(_verify_profile(values)).is_file():
            notes.append("Kies een leesbaar intern datastoreprofiel.")
        return result
    if action != MAAK:
        notes.append("Kies maken of verifiëren.")
        return result
    layer = None
    issued = None
    try:
        if not values.get("run"):
            raise ValueError("Kies een afgeronde landelijke runmap.")
        layer = publicatielaag(Path(values["run"]))
        result["laag"] = _LAGEN[layer]
    except (ValueError, OSError) as error:
        notes.append(str(error))
    try:
        issued = publicatiedatum(values.get("datum", ""))
    except ValueError as error:
        notes.append(str(error))
    if not Path(values.get("datastore", "")).is_file():
        notes.append("Bevestig of kies het interne datastoreprofiel.")
    config = None
    try:
        if not Path(values.get("config", "")).is_file():
            raise ValueError("Kies het publicatieconfiguratiebestand (TOML).")
        config = load_publication_config(Path(values["config"]))
    except (ValueError, OSError) as error:
        notes.append(str(error))
    if not str(values.get("toelichting", "")).strip():
        notes.append("Vul een versietoelichting in.")
    output = values.get("uitvoer", "")
    if not output or not Path(output).is_dir():
        notes.append("Kies een bestaande uitvoermap.")
    if layer is not None and issued is not None:
        proposal = (
            stel_publicatieversie_voor(Path(output), layer, issued)
            if output
            else f"{issued:%Y.%m}.0"
        )
        result["voorstel"] = proposal
        try:
            version = publicatieversie(
                values.get("versie", "") if values.get("versie_gewijzigd") else proposal
            )
        except ValueError as error:
            notes.append(str(error))
        else:
            result["versie"] = version
            if config is not None:
                notes.extend(publication_config_findings(config, layer, version))
            if output:
                target = Path(output).absolute() / LAYER_DIRECTORIES[layer] / version
                result["bestemming"] = str(target)
                if target.exists() or target.is_symlink():
                    notes.append(
                        f"Versie bestaat al: {target}. Kies een nieuwe revisie."
                    )
    return result


@dataclass
class _Attempt:
    lines: deque[str] = field(default_factory=lambda: deque(maxlen=150))
    result: dict | None = None
    exitcode: int | None = None


class PublicationApplication:
    """Beheer de invoer, scripts en zelfstandige publicatiepogingen."""

    def __init__(self, project: Path, dialogs: "NativeDialogs") -> None:
        self.project = project
        self.dialogs = dialogs
        self._attempts: dict[str, _Attempt] = {}
        self._lock = Lock()

    def _run(self, attempt: _Attempt, command: list[str], token: str) -> None:
        prefix = RESULT_PREFIX + token + " "
        env = os.environ | {
            RESULT_TOKEN_ENV: token,
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
        }
        try:
            with subprocess.Popen(
                command,
                cwd=self.project,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                encoding="utf-8",
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ) as process:
                assert process.stdout is not None
                for line in process.stdout:
                    with self._lock:
                        if line.startswith(prefix):
                            attempt.result = json.loads(line.removeprefix(prefix))
                        else:
                            attempt.lines.append(line.rstrip())
                code = process.wait()
        except (OSError, ValueError) as error:
            with self._lock:
                attempt.lines.append(f"Publicatieopdracht gestopt: {error}")
            code = 1
        with self._lock:
            attempt.exitcode = code

    def _report(self, attempt: _Attempt, kind: str) -> Path:
        if attempt.result is None or kind not in {"json", "html"}:
            raise FileNotFoundError("Het rapport is nog niet beschikbaar.")
        root = publication_reports_root().resolve()
        path = Path(attempt.result[f"{kind}_report"]).resolve(strict=True)
        other = Path(
            attempt.result["html_report" if kind == "json" else "json_report"]
        ).resolve(strict=True)
        if (
            path.name != f"publicatiecontrole.{kind}"
            or other.name
            != (
                "publicatiecontrole.html"
                if kind == "json"
                else "publicatiecontrole.json"
            )
            or path.parent.parent != root
            or path.parent != other.parent
        ):
            raise ValueError(
                "Het rapport staat buiten de map van deze publicatiepoging."
            )
        return path

    def dispatch(self, action: str, values: dict) -> dict:
        """Voer één lokale Runmaker-actie uit."""
        if action == "defaults":
            return {
                "datum": publicatiedatum().isoformat(),
                "config": str(last_file(_CONFIG) or ""),
                "uitvoer": str(last_directory(_UITVOER) or ""),
            }
        if action == "preview":
            return _preview(values)
        if action == "choose":
            field_name = values["field"]
            if field_name in {"run", "uitvoer", "pakket"}:
                title = {
                    "run": "Kies de landelijke runmap",
                    "uitvoer": "Kies de uitvoermap",
                    "pakket": "Kies de publicatiemap",
                }[field_name]
                path = self.dialogs.directory(title)
            else:
                title, pattern = {
                    "datastore": (
                        "Kies het interne datastoreprofiel",
                        "*.datastore .datastore",
                    ),
                    "config": ("Kies publicatie.toml", "*.toml"),
                }[field_name]
                path = self.dialogs.open(title, pattern)
            if path is not None:
                _selection_preferences({field_name: path})
            return {"path": str(path) if path is not None else ""}
        if action == "save":
            preview = _preview(values)
            if preview["blokkades"]:
                return preview
            if values["opdracht"] == MAAK:
                values = values | {"versie": preview["versie"]}
            command = publicatiecommando(self.project, values)
            path = self.dialogs.save("Publicatierunscript opslaan", ".bat", "run.bat")
            if path is None:
                return {"cancelled": True}
            if path.suffix.lower() != ".bat":
                raise ValueError("Bewaar het publicatierunscript als .bat-bestand.")
            parent = publication_write_path(path.parent)
            protected = plain_path(
                Path(values["run"] if values["opdracht"] == MAAK else values["pakket"])
            )
            if same_or_below(parent, protected) or path.is_symlink():
                raise ValueError(
                    "Bewaar het runscript buiten de gekozen run of publicatiemap."
                )
            save_script(
                build_batch_script([format_command(command)], self.project),
                path,
                self.project,
            )
            _selection_preferences(values)
            if not values.get("start"):
                return {"path": str(path)}
            token = secrets.token_hex(16)
            attempt = _Attempt()
            with self._lock:
                self._attempts[token] = attempt
            Thread(
                target=self._run, args=(attempt, command, token), daemon=True
            ).start()
            return {"path": str(path), "job": token}
        if action in {"status", "report"}:
            with self._lock:
                attempt = self._attempts[values["job"]]
                if action == "report":
                    return {
                        "text": self._report(attempt, values["kind"]).read_text(
                            encoding="utf-8"
                        )
                    }
                return {
                    "lines": list(attempt.lines),
                    "exitcode": attempt.exitcode,
                    "result": attempt.result,
                }
        raise ValueError("Onbekende publicatieactie.")
