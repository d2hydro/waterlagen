"""Laat de Runmaker dezelfde stationaire afvoerkaart berekenen als de terminal."""

import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path
from threading import Lock
from uuid import uuid4

from waterlagen.afwateringseenheden.upstream_network import network_selection

from .discharge_cli import (
    AREA_FILE,
    DischargeAnalysis,
    DischargeOptions,
    analyse_discharge,
    read_discharge_scenario,
    write_discharge_scenario,
)
from .native_dialogs import NativeDialogs


def _network_label(path: Path) -> str:
    metadata = json.loads((path / "run.json").read_text(encoding="utf-8-sig"))
    if metadata.get("dataset") != "afwateringseenheden" or metadata.get("status") != "complete":
        raise ValueError("Kies een voltooide afwateringseenhedenrun.")
    return network_selection(metadata)


def _path(values: dict, key: str) -> Path | None:
    value = str(values.get(key, "")).strip()
    return Path(value).resolve() if value else None


class DischargeWorkspace:
    """Houd de berekening vast tot de gebruiker de meldingen heeft beoordeeld."""

    def __init__(self, project: Path, dialogs: NativeDialogs) -> None:
        self.project = project
        self.dialogs = dialogs
        self._lock = Lock()
        self.pending: tuple[str, DischargeAnalysis] | None = None
        self.result: Path | None = None

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    def dispatch(self, action: str, values: dict) -> dict:
        if not self._lock.acquire(blocking=False):
            raise ValueError("Er draait al een afvoerkaartbewerking.")
        try:
            return self._dispatch(action, values)
        finally:
            self._lock.release()

    def _dispatch(self, action: str, values: dict) -> dict:
        if action == "choose":
            return self._choose(values["kind"])
        if action == "prepare":
            self.pending = None
            options = self._options(values)
            analysis = analyse_discharge(options)
            token = uuid4().hex
            self.pending = token, analysis
            return {
                "token": token,
                "warnings": analysis.warnings,
                "networkSelection": network_selection(analysis.run.metadata),
            }
        if action in {"cancel", "save"}:
            if self.pending is None or self.pending[0] != values.get("token"):
                raise ValueError("Bereken de afvoerkaart eerst opnieuw.")
            analysis = self.pending[1]
            if action == "cancel":
                self.pending = None
                return {}
            self.result = write_discharge_scenario(
                analysis, self.project, confirmed=values.get("confirmed") is True
            )
            self.pending = None
            return self._result()
        if action == "open-result":
            if self.result is None:
                raise ValueError("Open of bereken eerst een afvoerkaartscenario.")
            project = self.result / "afvoerkaart.qgz"
            target = project if project.is_file() else self.result
            if os.name == "nt":
                os.startfile(target)
            else:
                subprocess.Popen(["xdg-open", str(target)])
            return {}
        raise ValueError("Onbekende actie voor de stationaire afvoerkaart.")

    def _choose(self, kind: str) -> dict:
        if kind == "basis":
            path = self.dialogs.directory("Kies een voltooide afwateringseenhedenrun")
            if path is not None:
                return {"path": str(path), "networkSelection": _network_label(path)}
        elif kind == "scenario":
            path = self.dialogs.directory("Open een opgeslagen afvoerkaartscenario")
            if path is None:
                return {}
            options = read_discharge_scenario(path)
            self.result = path
            return self._result() | {
                "scenario": str(path),
                "basis": str(options.basisrun),
                "networkSelection": _network_label(options.basisrun),
                "raster": str(options.raster or ""),
                "percentage": options.raster_percentage,
                "constant": options.constant,
                "season": options.season,
                "rules": str(options.rule_source or ""),
                "classes": str(options.classifications or ""),
                "name": options.name,
                "qgis": options.qgis_project,
            }
        else:
            title, filters = {
                "raster": ("Kies een raster in mm/dag", "*.tif *.tiff"),
                "rules": ("Kies verdeelpunten", "*.gpkg *.zip"),
                "classes": ("Kies een bestand met inlaten en doorlaten", "*.gpkg"),
            }[kind]
            path = self.dialogs.open(title, filters)
        return {"path": str(path)} if path is not None else {}

    def _options(self, values: dict) -> DischargeOptions:
        basis = _path(values, "basis")
        if basis is None:
            raise ValueError("Kies eerst een voltooide afwateringseenhedenrun.")
        reopened = _path(values, "scenario")
        options = (
            read_discharge_scenario(reopened)
            if reopened is not None
            else DischargeOptions(basis)
        )
        if values.get("mode") == "raster":
            raster = _path(values, "raster")
            if raster is None:
                raise ValueError("Kies een afvoerraster in mm/dag.")
            constant = None
        else:
            raster = None
            try:
                constant = float(
                    str(values.get("constant", "")).strip().replace(",", ".")
                )
            except ValueError as error:
                raise ValueError("Vul een specifieke afvoer in mm/dag in.") from error
        return replace(
            options,
            basisrun=basis,
            constant=constant,
            raster=raster,
            raster_percentage=float(values.get("percentage", 100)) if raster else 100.0,
            season=values.get("season") or None,
            classifications=_path(values, "classes"),
            rule_source=_path(values, "rules"),
            name=str(values.get("name", "")).strip() or None,
            qgis_project=values.get("qgis") is True,
        )

    def _result(self) -> dict:
        assert self.result is not None
        return {
            "directory": str(self.result),
            "output": str(self.result / AREA_FILE),
            "qgisProject": (self.result / "afvoerkaart.qgz").is_file(),
        }
