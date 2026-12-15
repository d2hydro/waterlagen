"""Laat de Runmaker dezelfde stationaire afvoerkaart berekenen als de terminal."""

import json
import os
import subprocess
from pathlib import Path
from threading import Lock
from uuid import uuid4

from afwateringseenheden.discharge_cli import (
    DischargeAnalysis,
    DischargeOptions,
    analyse_discharge,
    write_stationary_discharge,
)
from afwateringseenheden.discharge_supply import validate_discharge_raster
from afwateringseenheden.management_input import (
    ManagementInput,
    managed_input,
)
from afwateringseenheden.model import read_model
from afwateringseenheden.upstream_network import network_selection

from .native_dialogs import NativeDialogs


def _network_label(path: Path) -> str:
    if path.is_file():
        return network_selection({"parameters": read_model(path).parameters})
    metadata = json.loads((path / "run.json").read_text(encoding="utf-8-sig"))
    if (
        metadata.get("dataset") != "afwateringseenheden"
        or metadata.get("status") != "complete"
    ):
        raise ValueError("Kies een voltooide afwateringseenhedenrun.")
    return network_selection(metadata)


def _path(values: dict, key: str) -> Path | None:
    value = str(values.get(key, "")).strip()
    return Path(value).resolve() if value else None


def _constant(values: dict) -> float:
    try:
        return float(str(values.get("constant", "")).strip().replace(",", "."))
    except ValueError as error:
        raise ValueError("Vul een specifieke afvoer in mm/dag in.") from error


class DischargeWorkspace:
    """Houd de berekening vast tot de gebruiker de meldingen heeft beoordeeld."""

    def __init__(self, dialogs: NativeDialogs) -> None:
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
            self.result = write_stationary_discharge(
                analysis, confirmed=values.get("confirmed") is True
            )
            self.pending = None
            return self._result()
        if action == "open-result":
            if self.result is None:
                raise ValueError("Open of bereken eerst een afvoerkaartscenario.")
            if os.name == "nt":
                os.startfile(self.result)
            else:
                subprocess.Popen(["xdg-open", str(self.result)])
            return {}
        raise ValueError("Onbekende actie voor de stationaire afvoerkaart.")

    def _choose(self, kind: str) -> dict:
        if kind == "basis":
            path = self.dialogs.open("Kies het zelfstandige model", "*.gpkg")
            if path is not None:
                return {"path": str(path), "networkSelection": _network_label(path)}
        elif kind == "distribution":
            path = self.dialogs.open("Kies een beheerbestand", "*.gpkg")
            if path is not None:
                return {"path": str(path)} | self._distribution_selection(path)
        elif kind == "raster":
            path = self.dialogs.open("Kies een raster in mm/dag", "*.tif *.tiff")
            if path is not None:
                validate_discharge_raster(path)
        else:
            raise ValueError("Onbekend type invoer.")
        return {"path": str(path)} if path is not None else {}

    @staticmethod
    def _distribution_selection(path: Path | None) -> dict:
        if path is None:
            return {"choices": [], "requiresSupply": False}
        data = managed_input(path)
        needs_supply = isinstance(data, ManagementInput) and not {
            "rasterpad",
            "mm_per_dag",
        } & set(data.scenarios)
        return {
            "choices": [
                {
                    "id": row.scenarioid,
                    "label": f"{row.naam} ({row.code})"
                    if row.naam and row.naam != row.code
                    else row.code,
                }
                for row in data.scenarios.itertuples()
            ],
            "requiresSupply": needs_supply,
        }

    def _options(self, values: dict) -> DischargeOptions:
        basis = _path(values, "basis")
        if basis is None:
            raise ValueError("Kies eerst een voltooide afwateringseenhedenrun.")
        if values.get("mode") == "distribution":
            package = _path(values, "distribution")
            selection = str(values.get("selected") or "").strip()
            if package is None or not selection:
                raise ValueError("Kies een beheerbestand en een beheerscenario.")
            raster = constant = None
            if self._distribution_selection(package)["requiresSupply"]:
                if values.get("supply") == "raster":
                    raster = _path(values, "raster")
                    if raster is None:
                        raise ValueError("Kies een afvoerraster in mm/dag.")
                elif values.get("supply") == "constant":
                    constant = _constant(values)
                else:
                    raise ValueError(
                        "Kies een afvoerraster of constante specifieke afvoer voor de run."
                    )
            return DischargeOptions(
                basis,
                constant=constant,
                raster=raster,
                distribution=package,
                selected=selection,
                managed_raster_percentage=float(values["percentage"])
                if raster is not None and values.get("percentage")
                else None,
            )
        if values.get("mode") == "raster":
            raster = _path(values, "raster")
            if raster is None:
                raise ValueError("Kies een afvoerraster in mm/dag.")
            constant = None
        else:
            raster = None
            constant = _constant(values)
        return DischargeOptions(
            basis,
            constant=constant,
            raster=raster,
            selected="alles_open",
            managed_raster_percentage=float(values.get("percentage") or 100)
            if raster is not None
            else None,
        )

    def _result(self) -> dict:
        assert self.result is not None
        return {
            "directory": str(self.result.parent),
            "output": str(self.result),
        }
