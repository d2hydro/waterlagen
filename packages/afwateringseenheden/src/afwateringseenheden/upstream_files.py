"""Schrijf dezelfde scenario-invoer voor de Runmaker en de terminal."""

from pathlib import Path
from shutil import copy2, rmtree
from tempfile import mkdtemp

import geopandas as gpd
from waterlagen_run_script import build_batch_script

from afwateringseenheden.classificatiebron import BASIS_BESTAND, CLASS_LAYER
from afwateringseenheden.distribution_archive import snapshot_package
from afwateringseenheden.upstream_scenario import (
    CONTROL_FILE,
    GOALS_FILE,
    SCRIPT_FILE,
    write_control,
)

WATER_DISTRIBUTION_FILE = "waterverdeling.gpkg"


def analysis_arguments(
    basisrun: Path,
    goals: Path | str,
    classes: Path | None = None,
    *,
    goal_layer: str | None = None,
    inherit: bool = True,
    include_waterways: bool = False,
    include_parts: bool = False,
    qgis_project: bool = False,
    command: tuple[str, ...] = ("bovenstrooms",),
    selection: str | None = None,
    distribution: Path | None = None,
) -> list[str | Path]:
    """Maak de argumenten voor een analyse vanaf kaart of terminal."""
    arguments: list[str | Path] = [
        *command,
        "--bestaande-run",
        basisrun,
        "--waterdoelen",
        goals,
    ]
    if goal_layer:
        arguments.extend(["--puntenlaag", goal_layer])
    if classes is not None:
        arguments.extend(["--inlaten", classes])
    elif not inherit:
        arguments.append("--zonder-inlaten")
    if selection is not None:
        arguments.extend(["--kies-scenario", selection])
    if distribution is not None:
        arguments.extend(["--waterverdeling", distribution])
    if include_waterways:
        arguments.append("--met-waterlopen")
    if include_parts:
        arguments.append("--met-deelvlakken")
    if qgis_project:
        arguments.append("--qgis-project")
    return arguments


def scenario_script(
    command: str,
    project: Path,
    goals: gpd.GeoDataFrame,
    excluded: gpd.GeoDataFrame | None,
) -> str:
    """Maak een leesbaar runscript met de stuwentelling bij een bulkselectie."""
    script = build_batch_script([command], project)
    if excluded is not None:
        count = goals.doel_id.nunique()
        note = f"Alle beschikbare HyDAMO-stuwen. {count} doelen, {len(excluded)} overgeslagen."
        script = script.replace("@echo off\n", f"@echo off\nrem {note}\n", 1)
    return script


def save_scenario_files(
    directory: Path,
    script: str,
    goals: gpd.GeoDataFrame,
    classes: gpd.GeoDataFrame | None,
    metadata: dict,
    excluded: gpd.GeoDataFrame | None = None,
    *,
    distribution: Path | None = None,
) -> None:
    """Publiceer de invoer, het runscript en de controlekaart als één geheel."""
    staging = Path(mkdtemp(prefix=".analyse-", dir=directory))
    keep_backups = False
    try:
        prepared_goals = staging / GOALS_FILE
        goals.to_file(prepared_goals, layer="doelen", driver="GPKG", index=False)
        prepared_classes = None
        if classes is not None and not classes.empty:
            prepared_classes = staging / BASIS_BESTAND
            classes.to_file(
                prepared_classes, layer=CLASS_LAYER, driver="GPKG", index=False
            )
        prepared_script = staging / SCRIPT_FILE
        prepared_script.write_text(script, encoding="utf-8")
        prepared_control = staging / CONTROL_FILE
        write_control(
            prepared_control,
            metadata | {"inlatenbestand": BASIS_BESTAND if prepared_classes else ""},
            excluded,
            goals=goals,
        )
        files = {
            directory / GOALS_FILE: prepared_goals,
            directory / BASIS_BESTAND: prepared_classes,
            directory / SCRIPT_FILE: prepared_script,
            directory / CONTROL_FILE: prepared_control,
        }
        if distribution is not None:
            prepared_distribution = staging / WATER_DISTRIBUTION_FILE
            snapshot_package(distribution, prepared_distribution)
            files[directory / WATER_DISTRIBUTION_FILE] = prepared_distribution
        _publish_analysis_files(files, staging / "reservekopie")
    except _AnalysisRestoreError:
        keep_backups = True
        raise
    finally:
        if not keep_backups:
            rmtree(staging, ignore_errors=True)


class _AnalysisRestoreError(OSError):
    """Keep the backup files when an original could not be restored."""


def _publish_analysis_files(files: dict[Path, Path | None], backup_dir: Path) -> None:
    backup_dir.mkdir()
    originals = {}
    for target in files:
        if target.exists():
            backup = backup_dir / target.name
            copy2(target, backup)
            originals[target] = backup

    published = []
    try:
        for target, prepared in files.items():
            if prepared is not None:
                prepared.replace(target)
            elif target in originals:
                target.unlink()
            else:
                continue
            published.append(target)
    except OSError as error:
        failed = []
        for target in reversed(published):
            try:
                if target in originals:
                    originals[target].replace(target)
                else:
                    target.unlink()
            except OSError:
                failed.append(target.name)
        if failed:
            raise _AnalysisRestoreError(
                f"Opslaan mislukt en herstellen kon niet voor {', '.join(failed)}. "
                f"De reservekopieën staan in {backup_dir}."
            ) from error
        raise
