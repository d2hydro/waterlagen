"""Herken een gedeelde basisrun en ongewijzigde afvoerkaartscenario's."""

import json
from functools import cached_property
from pathlib import Path

from afwateringseenheden.discharge_cli import (
    AREA_FILE,
    SCENARIO_FILE,
    DischargeOptions,
    read_discharge_scenario,
)
from afwateringseenheden.distribution_archive import (
    basis_manifest,
    checksum,
    raster_file_pairs,
)
from afwateringseenheden.extra_goals import read_extra_goals
from afwateringseenheden.management_input import (
    OVERRIDES,
    ManagementInput,
    managed_input,
)
from geopandas import GeoDataFrame
from shapely.geometry.base import BaseGeometry
from waterlagen._sources import SourcePreparation
from waterlagen.areas import area_from_bounds, area_from_file, resolve_area
from waterlagen.datastore import DataStore

from .browser_app import area_arguments
from .upstream_run import BASIS_FILENAME, basis_metadata
from .waterlagen import _scope


def production_geometry(production: dict) -> BaseGeometry:
    """Gebruik dezelfde lokale gebiedsgrens als bij de productie."""
    flag, *values = area_arguments(production, validate_file=False)
    if flag == "--bounds":
        return area_from_bounds(values).geometry
    if flag == "--area-file":
        return area_from_file(Path(values[0]), layer=values[2]).geometry
    return resolve_area(
        values[0], DataStore(), SourcePreparation(offline=True)
    ).geometry


def extra_goal_identity(production: dict) -> dict[str, str] | None:
    """Read the identity of the point layer used by the production command."""
    choices = {
        option["flag"]: option["value"]
        for option in production.get("extra_options", [])
        if option["layer"] == "afwateringseenheden"
    }
    source = choices.get("extra-afwateringsdoelen")
    if not source:
        return None
    return read_extra_goals(
        Path(source),
        choices.get("extra-afwateringsdoelen-laag"),
        area=production_geometry(production),
    ).identity()


def _basis_settings(production: dict) -> tuple:
    return (
        _scope(area_arguments(production, validate_file=False)),
        production.get("layers", []),
        int(production.get("workers", 8)),
        production.get("extra_options", []),
        bool(production.get("offline")),
        bool(production.get("refresh_sources")),
        bool(production.get("debug")),
        production.get("ahn_coverage_report") or "",
        production.get("download_root") or "",
    )


def same_basis_settings(current: dict, previous: dict) -> bool:
    """Vergelijk de gebruikte stap-1-instellingen los van naam en uitvoermap."""
    try:
        return _basis_settings(current) == _basis_settings(previous)
    except (ValueError, TypeError, AttributeError):
        return False


def is_completed_basis(path: Path) -> bool:
    """Herken een voltooide basisrun met het bijbehorende kaartbestand."""
    if not (path / BASIS_FILENAME).is_file():
        return False
    try:
        basis_metadata(path)
    except ValueError:
        return False
    return True


def _read_management(path: Path) -> ManagementInput | None:
    data = managed_input(path)
    return data if isinstance(data, ManagementInput) else None


def _scenario_rules(data: ManagementInput, code: str) -> tuple:
    groups = tuple(rule for rule in data.group_rules if rule.scenario == code)
    points = tuple(rule for rule in data.point_rules if rule.scenario == code)
    anchors = {rule.group: data.group_anchors.get(rule.group) for rule in groups}
    return points, groups, anchors


def _common_points(data: ManagementInput) -> GeoDataFrame:
    columns = [
        code + suffix
        for code in data.scenarios.code
        for suffix in ("", *(f"_{field}" for field in OVERRIDES))
    ]
    return data.points.drop(columns=columns, errors="ignore").sort_index(axis=1)


class ScenarioReuse:
    """Vind eerder berekende kaarten via hun gecontroleerde, bewaarde invoer."""

    def __init__(self, basis: Path, root: Path, source: Path | None) -> None:
        self.basis = basis
        self.root = root
        self.source = source

    @cached_property
    def _identity(self) -> str:
        metadata = basis_metadata(self.basis)
        return "|".join(metadata.get(key, "") for key in ("scope", "run_id", "created"))

    @cached_property
    def _manifest(self) -> dict[str, str]:
        return basis_manifest(self.basis, include_classifications=False)

    @cached_property
    def _management(self) -> ManagementInput | None:
        return _read_management(self.source) if self.source is not None else None

    @cached_property
    def _candidates(self) -> list[tuple[Path, dict]]:
        candidates = []
        for file in self.root.glob(f"*/{SCENARIO_FILE}"):
            try:
                if file.is_symlink() or file.parent.is_symlink():
                    continue
                metadata = json.loads(file.read_text(encoding="utf-8"))
                basis = Path(metadata["basisrun"]).resolve()
                if (
                    basis == self.basis
                    and metadata.get("status") == "compleet"
                    and metadata.get("bronrun") == self._identity
                    and (file.parent / AREA_FILE).is_file()
                ):
                    candidates.append((file.parent, metadata))
            except (OSError, ValueError, TypeError, KeyError):
                continue
        return candidates

    def find(self, scenario: dict, discharge: dict) -> Path | None:
        """Geef een voltooide kaart terug bij aantoonbaar gelijke invoer."""
        for directory, metadata in self._candidates:
            try:
                if self._matches(directory, metadata, scenario, discharge):
                    return directory / AREA_FILE
            except (OSError, ValueError, TypeError, KeyError):
                continue
        return None

    def _matches(
        self, directory: Path, metadata: dict, scenario: dict, discharge: dict
    ) -> bool:
        code = scenario["code"]
        if metadata.get("gekozen_scenario") != code:
            return False
        managed = metadata.get("beheerscenario")
        if self.source is None:
            if managed is not None:
                return False
        elif not isinstance(managed, dict) or managed.get("code") != code:
            return False
        if (
            metadata.get("qgis_project") != bool(discharge.get("qgis"))
            or metadata.get("doorgaande_lusroute") is not True
            or metadata.get("kortste_lusroute")
            != (discharge.get("shortestLoopRoute") is not False)
            or discharge.get("qgis")
            and not (directory / "afvoerkaart.qgz").is_file()
        ):
            return False
        saved = read_discharge_scenario(directory)
        load = scenario["load"]
        constant = float(load["mmd"]) if load["type"] == "vast" else None
        raster = None if constant is not None else Path(load["file"]).resolve()
        percentage = float(scenario["factor"]) if raster is not None else 100.0
        saved_percentage = saved.raster_percentage
        if self.source is None:
            if not self._matches_basis_only(directory, saved):
                return False
        else:
            data = self._management
            if (
                data is None
                or saved.distribution is None
                or saved.apply_bypasses
                or saved.expected_manifest != self._manifest
            ):
                return False
            archived = _read_management(saved.distribution)
            if (
                archived is None
                or not _common_points(data).equals(_common_points(archived))
                or data.points.crs != archived.points.crs
                or _scenario_rules(data, code) != _scenario_rules(archived, code)
            ):
                return False
            if code in {"alles_open", "inlaten_dicht"}:
                return (
                    saved.constant == constant
                    and saved_percentage == percentage
                    and _same_raster(raster, saved.raster)
                )
            current = data.select(code, self.source, constant=constant, raster=raster)
            if current.identifier != saved.selected:
                return False
            if saved.raster is not None and saved.managed_raster_percentage is None:
                saved_percentage = archived.select(
                    current.identifier, saved.distribution, raster=saved.raster
                ).raster_percentage
        return (
            saved.constant == constant
            and saved.season is None
            and saved_percentage == percentage
            and _same_raster(raster, saved.raster)
        )

    def _matches_basis_only(self, directory: Path, saved: DischargeOptions) -> bool:
        # Scenario's zonder beheerbestand bevatten geen basismanifest. De
        # runidentiteit en de volgorde op schijf herkennen een herbouwde basis.
        if (
            saved.rule_source is not None
            or (self.basis / "run.json").stat().st_mtime_ns
            > (directory / SCENARIO_FILE).stat().st_mtime_ns
        ):
            return False
        return saved.classifications is None


def _same_raster(current: Path | None, saved: Path | None) -> bool:
    if current is None or saved is None:
        return current is saved
    current_files = raster_file_pairs(current, saved)
    saved_files = raster_file_pairs(saved, saved)
    return current_files.keys() == saved_files.keys() and all(
        checksum(source) == checksum(archived)
        for source, archived in current_files.values()
    )
