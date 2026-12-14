"""Doelselectie en scenario-informatie voor bovenstrooms afvoergebied."""

import json
import re
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import geopandas as gpd
import pandas as pd
import pyogrio
from waterlagen._geopandas import read_file

from .classificatiebron import BASIS_BESTAND
from .omwegen import write_omwegen
from .scenario_routing import ScenarioRouting
from .upstream_classes import incoming_segments, structures
from .upstream_network import CompletedRun

ALL_WEIRS = "alle-stuwen"
CONTROL_FILE = "controle.gpkg"
CONTROL_TABLE = "scenario"
EXCLUDED_LAYER = "overgeslagen_stuwen"
APPLIED_INLETS_LAYER = "toegepaste_inlaten"
RASTER_POINTS_LAYER = "rasterpunten_bij_doelen"
GOALS_FILE = "doelen.gpkg"
AREA_FILE = "afvoergebied.gpkg"
SCRIPT_FILE = "run.bat"
LOG_FILE = "analyse.log"
OBJECT_FIELDS = ("kunstwerktype", "kunstwerkcode", "waterbeheercode", "nen3610id")
GOAL_SOURCE_IDS = ("kunstwerkcode", "nen3610id")


@dataclass(frozen=True)
class WeirSelection:
    """De gekoppelde stuwdoelen en de locaties die worden overgeslagen."""

    goals: gpd.GeoDataFrame
    excluded: gpd.GeoDataFrame


def _structure_key(row: pd.Series) -> tuple:
    fields = [row.get(field) for field in OBJECT_FIELDS]
    return tuple(str(value) if pd.notna(value) else "" for value in fields) + (
        row.geometry.wkb,
    )


def select_weirs(
    run: CompletedRun,
    blocked: set[tuple[int, int]],
    objects: gpd.GeoDataFrame | None = None,
    *,
    previous_goals: gpd.GeoDataFrame | None = None,
    routing: ScenarioRouting | None = None,
) -> WeirSelection:
    """Kies stuwen met minstens één aanvoertak en bijdragende rastercellen."""
    if run.model is not None:
        weirs = [
            (
                pd.Series(
                    {
                        "kunstwerktype": structure.object_type,
                        "kunstwerkcode": structure.code,
                        "waterbeheercode": structure.authority,
                        "nen3610id": (
                            "NL.WBHCODE." + structure.source_id.removeprefix("stuw:")
                            if structure.source_id
                            and structure.source_id.startswith("stuw:")
                            else None
                        ),
                        "geometry": structure.point,
                    }
                ),
                list(structure.incoming_segments),
            )
            for structure in sorted(
                run.model.linked_structures("stuw"), key=lambda item: item.code or ""
            )
            if run.coverage.covers(structure.point)
        ]
    else:
        if objects is None:
            objects = structures(run)
        selected = objects.loc[
            objects.kunstwerktype.eq("stuw") & objects.geometry.covered_by(run.coverage)
        ].sort_values("kunstwerkcode", kind="stable")
        weirs = [(obj, incoming_segments(run, obj)) for _, obj in selected.iterrows()]
    unit_ids = set(
        read_file(
            run.units_path,
            layer="afvoergebiedaanvoergebied",
            columns=["segment_id"],
            ignore_geometry=True,
        ).segment_id
    )
    previous_ids: dict[tuple, deque[str]] = defaultdict(deque)
    if previous_goals is not None:
        for _, row in previous_goals.drop_duplicates("doel_id").iterrows():
            if row.geometry is not None and not row.geometry.is_empty:
                previous_ids[_structure_key(row)].append(str(row.doel_id))
    goals = []
    excluded = []
    for obj, segments in weirs:
        code = obj.kunstwerkcode if pd.notna(obj.kunstwerkcode) else obj.nen3610id
        name = str(code) if pd.notna(code) else "Stuw zonder code"
        fields = obj[list(OBJECT_FIELDS)].to_dict()
        if not segments:
            reason = "Geen gekoppelde aanvoertak"
        elif unit_ids.isdisjoint(
            routing.select(run.network, segments)
            if routing is not None
            else run.network.select(segments, blocked)
        ):
            reason = "Geen bijdragende rastercellen"
        else:
            candidates = previous_ids.get(_structure_key(obj))
            goal_id = candidates.popleft() if candidates else uuid4().hex
            for segment in segments:
                goals.append(
                    {
                        **fields,
                        "doel_id": goal_id,
                        "naam": name,
                        "segment_id": segment,
                        "heel_segment": True,
                        "bronrun": run.identity,
                        "geometry": obj.geometry,
                    }
                )
            continue
        excluded.append(
            {**fields, "naam": name, "reden": reason, "geometry": obj.geometry}
        )
    return WeirSelection(
        gpd.GeoDataFrame(
            goals, geometry=[row["geometry"] for row in goals], crs=run.network.crs
        ),
        gpd.GeoDataFrame(
            excluded,
            geometry=[row["geometry"] for row in excluded],
            crs=run.network.crs,
        ),
    )


def scenario_preview(root: Path, name: str | None = None) -> dict[str, str]:
    """Kies een vrije map met eventueel een vervolgnummer voor bestaande scenario's."""
    if name is None:
        number = 1
        while (root / f"scenario-{number}").exists() or (
            root / f"scenario-{number}"
        ).is_symlink():
            number += 1
        name = f"Scenario {number}"
    name = name.strip()
    folder = re.sub(r"\s+", "-", name.lower())
    if (
        not folder
        or folder.endswith(".")
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', folder)
        or re.fullmatch(
            r"(?i)(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])", folder.split(".")[0]
        )
    ):
        raise ValueError("Kies een scenarionaam die als mapnaam kan worden gebruikt.")
    scenario = root / folder
    if scenario.is_symlink() or (scenario.exists() and not scenario.is_dir()):
        raise ValueError(f"Deze scenariomap is al in gebruik: {scenario}")
    number = 1
    directory = scenario
    if scenario.is_dir():
        legacy_editions = (
            int(entry.name)
            for entry in scenario.iterdir()
            if re.fullmatch(r"[0-9]{3,}", entry.name) and entry.is_dir()
        )
        number = max(legacy_editions, default=1) + 1
        directory = root / f"{folder}-{number}"
        while directory.exists() or directory.is_symlink():
            number += 1
            directory = root / f"{folder}-{number}"
    return {
        "name": name,
        "root": str(root),
        "path": str(directory),
        "edition": str(number),
    }


def reserve_scenario(root: Path, name: str | None = None) -> dict[str, str]:
    """Maak de gekozen map aan zonder een gelijktijdige uitvoering te overschrijven."""
    root.mkdir(parents=True, exist_ok=True)
    while True:
        preview = scenario_preview(root, name)
        try:
            Path(preview["path"]).mkdir()
        except FileExistsError:
            continue
        return preview


def scenario_metadata(
    run: CompletedRun,
    output: Path,
    *,
    name: str,
    edition: str = "1",
    all_weirs: bool = False,
) -> dict[str, str | bool]:
    """Leg de gekoppelde basisrun, scenariomap en het uitvoerbestand vast."""
    return {
        "scenario": name,
        "uitvoering": edition,
        "scenariomap": output.parent.name,
        "basisrun": str(run.path),
        "bronrun": run.identity,
        "uitvoerbestand": output.name,
        "alle_stuwen": all_weirs,
    }


def raster_goal_points(goals: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Geef het midden van de gekoppelde rastercellen per doel."""
    cells = goals.dropna(subset=["cel_x", "cel_y"])
    return cells.set_geometry(
        gpd.points_from_xy(cells.cel_x, cells.cel_y, crs=goals.crs)
    )


def write_control(
    path: Path,
    metadata: dict,
    excluded: gpd.GeoDataFrame | None = None,
    *,
    goals: gpd.GeoDataFrame | None = None,
    omwegen: gpd.GeoDataFrame | None = None,
) -> None:
    """Schrijf de scenario-informatie en kaartlagen voor controle."""
    pyogrio.write_dataframe(
        pd.DataFrame([metadata]), path, layer=CONTROL_TABLE, driver="GPKG"
    )
    write_omwegen(path, omwegen)
    if excluded is not None and not excluded.empty:
        pyogrio.write_dataframe(
            excluded, path, layer=EXCLUDED_LAYER, driver="GPKG", append=True
        )
    if goals is not None and {"cel_x", "cel_y"} <= set(goals):
        cells = raster_goal_points(goals)
        if not cells.empty:
            pyogrio.write_dataframe(
                cells, path, layer=RASTER_POINTS_LAYER, driver="GPKG"
            )


def read_scenario(directory: Path) -> dict | None:
    """Lees een nieuw scenario of een oudere uitvoering met analyse.json."""
    control = directory / CONTROL_FILE
    if control.is_file() and CONTROL_TABLE in pyogrio.list_layers(control)[:, 0]:
        info = pyogrio.read_dataframe(control, layer=CONTROL_TABLE, read_geometry=False)
        if len(info) != 1:
            raise ValueError(
                f"Het controlebestand bevat geen eenduidig scenario: {control}"
            )
        return info.iloc[0].to_dict()
    legacy = directory / "analyse.json"
    if legacy.is_file():
        return json.loads(legacy.read_text(encoding="utf-8"))
    return None


def scenario_output(directory: Path, info: dict) -> Path:
    """Lees de uitvoernaam en houd het resultaat binnen de scenariomap."""
    name = info.get("uitvoerbestand", AREA_FILE)
    if (
        not isinstance(name, str)
        or Path(name).name != name
        or Path(name).suffix.lower() != ".gpkg"
    ):
        raise ValueError("Ongeldige uitvoernaam in het scenario.")
    return directory / name


def scenario_classifications(directory: Path, info: dict) -> Path | None:
    """Vind het bij het scenario bewaarde bestand met inlaten en doorlaten."""
    source = directory / BASIS_BESTAND
    name = info.get("inlatenbestand", source.name if source.is_file() else "")
    if not name:
        return None
    if name != BASIS_BESTAND:
        raise ValueError(
            "Ongeldige verwijzing naar inlaten en doorlaten in het scenario."
        )
    if source.is_symlink():
        raise ValueError(f"Het scenario vereist een eigen bestand {BASIS_BESTAND}.")
    if not source.is_file():
        raise ValueError(f"Het scenariobestand {BASIS_BESTAND} ontbreekt.")
    return source
