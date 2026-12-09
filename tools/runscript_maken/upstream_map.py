"""Lokale kaartselectie en reproduceerbare invoer voor bovenstroomse analyses."""

import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing, suppress
from dataclasses import asdict, dataclass
from hashlib import sha256
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from uuid import uuid4

import geopandas as gpd
import pandas as pd
import pyogrio
from afwateringseenheden.classificatiebron import (
    BASIS_BESTAND,
    CLASS_LAYER,
    KLASSEN,
    lees_classificaties,
    puntlagen,
)
from afwateringseenheden.upstream import goal_paths, resolve_goals
from afwateringseenheden.upstream_classes import (
    MissingHydamoSource,
    assess,
    basisclassificaties,
    incoming_segments,
    lees_opgeslagen_classificaties,
    structures,
)
from afwateringseenheden.upstream_files import (
    analysis_arguments,
    save_scenario_files,
    scenario_script,
)
from afwateringseenheden.upstream_network import CompletedRun
from afwateringseenheden.upstream_scenario import (
    ALL_WEIRS,
    APPLIED_INLETS_LAYER,
    AREA_FILE,
    GOALS_FILE,
    OBJECT_FIELDS,
    SCRIPT_FILE,
    WeirSelection,
    read_scenario,
    reserve_scenario,
    scenario_classifications,
    scenario_metadata,
    scenario_output,
    scenario_preview,
    select_weirs,
)
from shapely import get_parts
from shapely.geometry import Point

from waterlagen._geopandas import read_file
from waterlagen.datastore import DataStore

from .analysis_console import read_progress
from .map_tiles import tile_layout
from .native_dialogs import NativeDialogs
from .script import format_command

CLASS_FIELDS = (
    "punt_id",
    "kunstwerkcode",
    "kunstwerktype",
    "bronklasse",
    "bron_type",
    "bron_kunstwerkcode",
    "bron_opmerking",
    "nen3610id",
    "bronmelding",
    "hydamo_type_nabij",
    "hydamo_id_nabij",
    "hydamo_afstand_m",
    "bgt_type_nabij",
    "bgt_id_nabij",
    "bgt_id",
    "koppelbron",
    "bgt_afstand_m",
    "classificatie",
    "koppelstatus",
    "beoordelingsreden",
    "kandidaten",
    "passages",
)
GOAL_FIELDS = (
    "doel_id",
    "naam",
    "segment_id",
    "cel_x",
    "cel_y",
    "heel_segment",
    "celstatus",
)


def _map_layer(frame: gpd.GeoDataFrame, fields: tuple[str, ...] | None = None) -> list:
    if fields is not None:
        frame = frame[[*(field for field in fields if field in frame), "geometry"]]
    return json.loads(frame.to_json(drop_id=True))["features"]


def _result_review_points(
    rows: pd.DataFrame, applied_ids: set[str] | None
) -> list[dict]:
    """Maak de controlelijst uit de beoordelingen die bij deze uitvoering horen."""
    fields = (
        "classificatie",
        "koppelstatus",
        "punt_id",
        "kunstwerkcode",
        "bron_kunstwerkcode",
        "CODE",
        "CODE_1",
        "naam",
        "beoordelingsreden",
        "bronmelding",
    )
    values = rows.reindex(columns=fields).astype("string").fillna("")
    review = []
    for row in values.to_dict("records"):
        kind = row["classificatie"]
        status = row["koppelstatus"]
        if kind == "Inlaat":
            if applied_ids is not None and row["punt_id"]:
                applied = row["punt_id"] in applied_ids
            else:
                applied = status == "gekoppeld"
            if applied:
                continue
        elif kind not in {"Doorlaat", "Uitlaat"} or status not in {
            "te beoordelen",
            "ongekoppeld",
            "overgeslagen",
        }:
            continue
        code = (
            row["kunstwerkcode"]
            or row["bron_kunstwerkcode"]
            or row["CODE"]
            or row["CODE_1"]
            or row["naam"]
            or row["punt_id"]
            or "Punt zonder code"
        )
        reason = (
            row["beoordelingsreden"] or row["bronmelding"] or "Geen reden vastgelegd."
        )
        review.append({"kind": kind, "code": code, "reason": reason})
    return review


def _write_layer(
    frame: gpd.GeoDataFrame, path: Path, layer: str, *, preserve_layers: bool = False
) -> None:
    with TemporaryDirectory(dir=path.parent) as temp:
        prepared = Path(temp) / path.name
        if preserve_layers and path.exists():
            with (
                closing(
                    sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
                ) as source,
                closing(sqlite3.connect(prepared)) as destination,
            ):
                source.backup(destination)
        frame.to_file(prepared, layer=layer, driver="GPKG", index=False)
        prepared.replace(path)


@dataclass
class _AnalysisProcess:
    output: Path
    process: subprocess.Popen[bytes]
    log: Path

    @property
    def identifier(self) -> str:
        """Identify a running analysis by its output path."""
        return sha256(os.fsencode(self.output.resolve())).hexdigest()[:16]

    def log_tail(self) -> str:
        """Lees de laatste regels met voortgang of een foutmelding."""
        try:
            with self.log.open("rb") as log:
                size = log.seek(0, os.SEEK_END)
                log.seek(max(0, size - 4096))
                return log.read().decode("utf-8", errors="replace").strip()
        except FileNotFoundError:
            return ""


def _launch_analysis(
    arguments: list[str | Path], project: Path, output: Path
) -> _AnalysisProcess:
    log = output.with_name("analyse.log")
    console = Path(__file__).with_name("analysis_console.py").resolve()
    process = subprocess.Popen(
        [
            sys.executable,
            str(console),
            str(log),
            *map(str, arguments),
            "--uitvoer",
            str(output),
        ],
        cwd=project,
        creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
    )
    return _AnalysisProcess(output, process, log)


class UpstreamMap:
    """Houd keuzes bij voor één geopende kaart in de lokale Runmaker."""

    def __init__(self, project: Path, dialogs: NativeDialogs) -> None:
        self.project = project
        self.dialogs = dialogs
        self.lock = RLock()
        self.run: CompletedRun | None = None
        self.source_warning: str | None = None
        self.analysis: _AnalysisProcess | None = None
        self.weir_batch: WeirSelection | None = None
        identity = sha256(str(project.resolve()).encode()).hexdigest()[:12]
        self.last_run_file = (
            Path(os.getenv("LOCALAPPDATA") or Path.home())
            / "Waterlagen"
            / f"last-upstream-run-{identity}.txt"
        )

    def _last_run_directory(self) -> Path | None:
        if self.run is not None and self.run.path.is_dir():
            return self.run.path
        try:
            path = Path(self.last_run_file.read_text(encoding="utf-8").strip())
            return path if path.is_absolute() and path.is_dir() else None
        except (OSError, UnicodeError):
            return None

    def _remember_run(self, path: Path) -> None:
        try:
            self.last_run_file.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=self.last_run_file.parent) as temp:
                saved = Path(temp) / self.last_run_file.name
                saved.write_text(str(path), encoding="utf-8")
                saved.replace(self.last_run_file)
        except OSError:
            # A local preference is optional. The run can still be opened.
            pass

    def _frame(self, rows: list[dict]) -> gpd.GeoDataFrame:
        return gpd.GeoDataFrame(
            rows, geometry=[row["geometry"] for row in rows], crs=self.run.network.crs
        ).reset_index(drop=True)

    def dispatch(self, action: str, values: dict) -> dict:
        with self.lock:
            if action == "recent":
                recent = self._last_run_directory()
                return {"path": str(recent)} if recent is not None else {}
            if action == "open":
                recent = self._last_run_directory()
                path = recent
                if not values.get("use_recent"):
                    initial = recent
                    if initial is None:
                        results = DataStore().processed_data_dir
                        runs = results / "afwateringseenheden"
                        initial = (
                            runs
                            if runs.is_dir()
                            else results
                            if results.is_dir()
                            else None
                        )
                    selected = self.dialogs.open(
                        "Kies afwateringseenheden.gpkg",
                        "afwateringseenheden.gpkg",
                        initialdir=initial,
                    )
                    if selected is None:
                        return {}
                    if (
                        selected.name.casefold() != "afwateringseenheden.gpkg"
                        or not selected.is_file()
                    ):
                        raise ValueError(
                            "Kies het GeoPackage afwateringseenheden.gpkg "
                            "uit een voltooide run."
                        )
                    path = selected.parent
                if path is None:
                    return {}
                run = CompletedRun(path)
                source_warning = None
                try:
                    objects = structures(run).reset_index(drop=True)
                    objects["object_id"] = objects.index
                except MissingHydamoSource as error:
                    source_warning = str(error)
                    objects = None
                points, blocked = basisclassificaties(run, objects)
                self.run, self.objects = run, objects
                self.source_warning = source_warning
                self._remember_run(run.path)
                self.classes = points if points is not None else self._frame([])
                self.classes_edited = False
                self.goals: dict[str, gpd.GeoDataFrame] = {}
                self.weir_batch = None
                self.blocked = blocked
                self.class_token = None
                self.class_import = None
                self.goal_token = None
                network = run.network
                return {
                    "path": str(path),
                    "basisclassificaties": str(run.path / BASIS_BESTAND)
                    if points is not None
                    else None,
                    "bounds": network.segments.total_bounds.tolist(),
                    "tolerance": run.tolerance,
                    "lines": _map_layer(network.segments[["segment_id", "geometry"]]),
                    "source_warning": source_warning,
                    "objects": _map_layer(
                        objects[[*OBJECT_FIELDS, "naam", "object_id", "geometry"]]
                    )
                    if objects is not None
                    else [],
                }
            if self.run is None:
                raise ValueError("Kies eerst een voltooide run.")
            if self.source_warning and (
                action
                in {
                    "weir-goals",
                    "classes-open",
                    "classes-load",
                    "classes-new",
                    "class-save",
                    "class-remove",
                }
                or action == "goal-propose"
                and "object_id" in values
                or action == "class-edit"
                and ("object_id" in values or not values.get("punt_id"))
            ):
                raise ValueError(self.source_warning)
            handlers = {
                "goal-propose": self._propose_goal,
                "goal-save": self._save_goal,
                "goal-remove": self._remove_goal,
                "goal-rename": self._rename_goal,
                "goals-open": self._open_goals,
                "weir-goals": self._prepare_weir_batch,
                "goals-export": self._export_goals,
                "classes-open": self._open_classes,
                "classes-load": self._load_chosen_classes,
                "classes-new": self._new_classes,
                "classes-export": self._export_classes,
                "class-edit": self._edit_class,
                "class-save": self._save_class,
                "class-remove": self._remove_class,
                "selection": self._selection,
                "unit-boundaries": self._unit_boundaries,
                "tiles": self._tiles,
                "scenario-preview": self._scenario_preview,
                "scenario-folder": self._scenario_folder,
                "scenario-save": self._save_scenario,
                "scenario-open": self._open_scenario,
                "scenario-edit": self._edit_result_scenario,
                "analysis-status": self._analysis_status,
                "analysis-open": self._open_analysis,
                "analysis-goal": self._open_analysis_goal,
            }
            return handlers[action](values)

    def _point(self, values: dict) -> Point:
        return Point(float(values["x"]), float(values["y"]))

    def _read_layer(
        self, path: Path, layer: str, *, optional_points: bool = False
    ) -> gpd.GeoDataFrame:
        rows = read_file(path, layer=layer)
        if rows.crs is None or any(
            (
                not optional_points
                if geom is None or geom.is_empty
                else geom.geom_type != "Point"
            )
            for geom in rows.geometry
        ):
            raise ValueError(f"{layer} vereist punten met een geldig CRS.")
        return rows.to_crs(self.run.network.crs)

    def _propose_goal(self, values: dict) -> dict:
        obj = (
            self.objects.loc[int(values["object_id"])]
            if "object_id" in values
            else None
        )
        point = obj.geometry if obj is not None else self._point(values)
        segment_ids = incoming_segments(self.run, obj) if obj is not None else []
        attached = bool(segment_ids)
        segments = self.run.network.segments
        if not attached:
            nearby = segments.sindex.query(
                point, predicate="dwithin", distance=self.run.tolerance
            )
            segment_ids = segments.index[nearby].tolist()
            if "segment_id" in values:
                segment_ids = [int(values["segment_id"])]
        identifier = values.get("doel_id") or uuid4().hex
        rows = []
        unavailable = []
        for segment in segment_ids:
            row = {
                "doel_id": identifier,
                "geometry": point,
                "segment_id": int(segment),
                "heel_segment": attached or values.get("heel_segment", False),
                "bronrun": self.run.identity,
            }
            if obj is not None:
                row.update(
                    obj[list(OBJECT_FIELDS)].to_dict(),
                    handmatige_koppeling=not attached,
                )
            try:
                rows.append(resolve_goals(self.run, self._frame([row])))
            except ValueError:
                unavailable.append(int(segment))
        self.goal_token = uuid4().hex
        self.goal_candidates = {int(frame.segment_id.iloc[0]): frame for frame in rows}
        return {
            "token": self.goal_token,
            "doel_id": identifier,
            "attached": attached,
            "object": _map_layer(
                self._frame([obj.to_dict()]), (*OBJECT_FIELDS, "naam")
            )[0]
            if obj is not None
            else None,
            "point": list(point.coords[0]),
            "candidates": [_map_layer(frame, GOAL_FIELDS)[0] for frame in rows],
            "unavailable": unavailable,
        }

    def _save_goal(self, values: dict) -> dict:
        if values["token"] != self.goal_token:
            raise ValueError("Open het doelvoorstel opnieuw.")
        selected = [self.goal_candidates[int(i)] for i in values["segments"]]
        name = str(values["naam"]).strip()
        if not selected or not name:
            raise ValueError("Kies een segment en geef het doel een naam.")
        frame = pd.concat(selected, ignore_index=True)
        frame["naam"] = name
        identifier = str(frame.doel_id.iloc[0])
        self.goals[identifier] = frame
        self.goal_token = None
        return {"active": identifier}

    def _rename_goal(self, values: dict) -> dict:
        name = str(values["naam"]).strip()
        if not name:
            raise ValueError("Geef het doel een naam.")
        self.goals[str(values["doel_id"])]["naam"] = name
        return {}

    def _remove_goal(self, values: dict) -> dict:
        del self.goals[str(values["doel_id"])]
        return {}

    def _prepare_weir_batch(self, values: dict) -> dict:
        if self.analysis and self.analysis.process.poll() is None:
            raise ValueError("Wacht tot de huidige analyse klaar is.")
        batch = select_weirs(self.run, self.blocked, self.objects)
        self.weir_batch = batch
        count = batch.goals.doel_id.nunique() if not batch.goals.empty else 0
        excluded = (
            batch.excluded[["naam", "reden"]].to_dict("records")
            if not batch.excluded.empty
            else []
        )
        return {"count": count, "excluded": excluded}

    def _open_goals(self, values: dict) -> dict:
        path = self.dialogs.open("Open doelen", "*.gpkg")
        if path is None:
            return {}
        rows = self._read_layer(path, "doelen", optional_points=True)
        resolved = resolve_goals(self.run, rows)
        resolved["doel_id"] = resolved.doel_id.astype(str)
        if "naam" not in resolved:
            resolved["naam"] = resolved.doel_id.astype(str)
        self.goals = {
            str(key): rows for key, rows in resolved.groupby("doel_id", sort=False)
        }
        return {"active": next(iter(self.goals), None)}

    def _export_goals(self, values: dict) -> dict:
        if not self.goals:
            raise ValueError("Plaats eerst een afwateringsdoel op de kaart.")
        goals = pd.concat(list(self.goals.values()), ignore_index=True)
        return self._export_geopackage(
            goals, "doelen", "Afwateringsdoelen opslaan", "afwateringsdoelen.gpkg"
        )

    def _assess(self, rows: gpd.GeoDataFrame) -> None:
        if len(rows):
            self.classes, self.blocked = assess(self.run, rows, self.objects)
        else:
            self.classes, self.blocked = rows, set()
        self.classes_edited = True

    def _open_classes(self, values: dict) -> dict:
        path = self.dialogs.open("Open inlaten en doorlaten", "*.gpkg")
        if path is None:
            return {"loaded": False}
        if not values.get("choose_attribute"):
            return self._load_classes(path, CLASS_LAYER, "classificatie")

        layers = puntlagen(path)
        token = uuid4().hex
        self.class_import = (path, token)
        return {"name": path.name, "layers": layers, "token": token}

    def _load_chosen_classes(self, values: dict) -> dict:
        if self.class_import is None or values.get("token") != self.class_import[1]:
            raise ValueError("Open het GeoPackage opnieuw om een attribuut te kiezen.")
        path, _ = self.class_import
        result = self._load_classes(path, values["layer"], values["field"])
        self.class_import = None
        return {**result, "field": values["field"]}

    def _load_classes(self, path: Path, layer: str, field: str) -> dict:
        rows = lees_classificaties(path, layer, field)
        self._assess(rows)
        return {"loaded": True, "name": path.name, "path": str(path)}

    def _new_classes(self, values: dict) -> dict:
        self.class_import = None
        self._assess(self._frame([]))
        return {}

    def _export_classes(self, values: dict) -> dict:
        if self.classes.empty:
            raise ValueError("Voeg eerst een classificatiepunt toe.")
        return self._export_geopackage(
            self.classes,
            CLASS_LAYER,
            "Inlaten en doorlaten opslaan",
            "inlaten-en-doorlaten.gpkg",
        )

    def _export_geopackage(
        self, frame: gpd.GeoDataFrame, layer: str, title: str, name: str
    ) -> dict:
        path = self.dialogs.save(title, ".gpkg", name)
        if path is not None:
            if path.suffix.lower() != ".gpkg":
                raise ValueError("Sla het bestand op met de extensie .gpkg.")
            if (
                self.run.metadata.get("kunstwerkclassificaties")
                and path.resolve() == self.run.path / BASIS_BESTAND
            ):
                raise ValueError(
                    "Kies een eigen bestand voor de gewijzigde punten van dit scenario."
                )
            _write_layer(frame, path, layer, preserve_layers=True)
        return {"path": str(path) if path else None}

    def _edit_class(self, values: dict) -> dict:
        point = self._point(values) if "x" in values else None
        key = values.get("punt_id")
        existing = self.classes
        if "object_id" in values:
            obj = self.objects.loc[int(values["object_id"])]
            if not existing.empty:
                identity = existing.get(
                    "nen3610id", pd.Series(index=existing.index, dtype=str)
                )
                if pd.notna(obj.nen3610id) and (identity == obj.nen3610id).any():
                    key = existing.loc[identity == obj.nen3610id, "punt_id"].iloc[0]
                else:
                    conditions = [
                        (existing[field].astype(str) == str(obj[field]))
                        for field in OBJECT_FIELDS[:3]
                        if field in existing
                    ]
                    if len(conditions) == 3:
                        matches = existing.loc[
                            conditions[0] & conditions[1] & conditions[2]
                        ]
                        if len(matches) == 1:
                            key = matches.punt_id.iloc[0]
            row = {field: obj[field] for field in OBJECT_FIELDS}
            row["geometry"] = obj.geometry
        else:
            row = {"geometry": point}
        if key:
            draft = existing.loc[existing.punt_id == key].copy()
        else:
            row.update(punt_id=uuid4().hex, classificatie="Inlaat", herkomst="Runmaker")
            draft, _ = assess(self.run, self._frame([row]), self.objects)
        self.class_draft = draft
        self.new_class_draft = not key
        self.class_token = uuid4().hex
        passages = (
            json.loads(draft.passages.iloc[0])
            if draft.koppelstatus.iloc[0] == "gekoppeld"
            else []
        )
        return {
            "token": self.class_token,
            "point": _map_layer(draft, CLASS_FIELDS)[0],
            "downstream_segments": sorted({target for _, target in passages}),
        }

    def _save_class(self, values: dict) -> dict:
        if values["token"] != self.class_token:
            raise ValueError("Open het punt opnieuw.")
        draft = self.class_draft.copy()
        label = KLASSEN.get(str(values["classificatie"]).strip().casefold())
        if label is None:
            raise ValueError("Kies Inlaat, Doorlaat of Uitlaat.")
        draft["classificatie"] = label
        if "koppelbron" in values:
            source = values["koppelbron"]
            if source not in {"HyDAMO", "BGT"}:
                raise ValueError("Kies een getoonde kunstwerkbron.")
            prefix = source.lower()
            row = draft.iloc[0]
            identifier = row.get(prefix + "_id_nabij")
            if (
                pd.isna(identifier)
                or not identifier
                or values.get("koppelid") != identifier
            ):
                raise ValueError("Open het punt opnieuw en kies het getoonde object.")
            if pd.isna(row.get("koppelbron")):
                draft["bron_kunstwerkcode"] = row.get("kunstwerkcode")
                draft["bron_nen3610id"] = row.get("nen3610id")
                if pd.isna(row.get("bron_type")):
                    draft["bron_type"] = row.get("kunstwerktype")
            draft["koppelbron"] = source
            draft["kunstwerktype"] = row[prefix + "_type_nabij"]
            draft["kunstwerkcode"] = row.get(prefix + "_code_nabij")
            draft["nen3610id"] = identifier if source == "HyDAMO" else None
            draft["bgt_id"] = identifier if source == "BGT" else None
        if self.new_class_draft:
            draft["bronklasse"] = label
        existing = self.classes
        if not existing.empty:
            existing = existing.loc[existing.punt_id != draft.punt_id.iloc[0]]
            draft = pd.concat([existing, draft], ignore_index=True)
        self._assess(draft)
        self.class_token = None
        return {}

    def _remove_class(self, values: dict) -> dict:
        self._assess(self.classes.loc[self.classes.punt_id != values["punt_id"]].copy())
        return {}

    def _selection(self, values: dict) -> dict:
        response = {
            "goals": [_map_layer(frame, GOAL_FIELDS) for frame in self.goals.values()],
            "classes": _map_layer(self.classes, CLASS_FIELDS)
            if not self.classes.empty
            else [],
            "lines": [],
            "route": [],
        }
        active = self.goals.get(values.get("active"))
        if active is not None:
            network = self.run.network
            selected, limits = goal_paths(network, active, self.blocked)
            response["lines"] = _map_layer(network.lines(selected, limits))
            if "inspect" in values:
                step = values["inspect"]
                if step not in selected:
                    response["route"] = None
                    return response
                route = {}
                while selected[step] is not None:
                    downstream = selected[step]
                    route[step] = downstream
                    step = downstream
                route[step] = None
                # A single route stops where it first reaches a target, including a partial one.
                destination = active.loc[
                    active.segment_id.eq(step) & ~active.heel_segment
                ]
                clipped = {
                    step: Point(row.cel_x, row.cel_y)
                    for row in destination.itertuples()
                }
                response["route"] = _map_layer(network.lines(route, clipped))
        return response

    def _unit_boundaries(self, values: dict) -> dict:
        west, south, east, north = bounds = tuple(map(float, values["bounds"]))
        resolution = float(values["metres_per_pixel"])
        if not all(map(isfinite, (*bounds, resolution))) or not (
            west < east and south < north and resolution > 0
        ):
            raise ValueError("Ongeldige kaartuitsnede.")
        units = read_file(
            self.run.units_path,
            layer="afvoergebiedaanvoergebied",
            columns=[],
            bbox=bounds,
        )
        if units.crs != self.run.network.crs:
            raise ValueError("Afwateringseenheden en netwerk hebben verschillende CRS.")
        tolerance = resolution * 0.6
        fill_areas = units.geometry.clip_by_rect(*bounds).simplify(
            tolerance, preserve_topology=False
        )
        # Clip the real boundaries separately so the viewport edge is never stroked.
        boundaries = units.geometry.boundary.clip_by_rect(*bounds)
        boundaries = boundaries.simplify(tolerance, preserve_topology=False)
        return {
            "polygons": [
                area.__geo_interface__["coordinates"]
                for area in get_parts(fill_areas.array)
                if area.geom_type == "Polygon" and not area.is_empty
            ],
            "lines": [
                list(line.coords)
                for line in get_parts(boundaries.array)
                if not line.is_empty
            ],
        }

    def _tiles(self, values: dict) -> dict:
        return {
            "tiles": tile_layout(
                values["provider"],
                values["bounds"],
                values["size"],
                self.run.network.crs,
            )
        }

    def _scenario_root(self, values: dict) -> Path:
        if values.get("root"):
            root = Path(values["root"])
            if not root.is_absolute() or not root.is_dir():
                raise ValueError("Kies een bestaande map voor je scenario’s.")
            return root
        return self.run.path.resolve() / "bovenstrooms"

    def _scenario_folder(self, values: dict) -> dict:
        initial = self._scenario_root(values)
        while not initial.is_dir() and initial != initial.parent:
            initial = initial.parent
        path = self.dialogs.directory(
            "Kies een map voor bovenstroomse scenario’s", initialdir=initial
        )
        return {"root": str(path)} if path else {}

    def _scenario_preview(self, values: dict) -> dict:
        return scenario_preview(self._scenario_root(values), values.get("name"))

    @staticmethod
    def _scenario_reference(directory: Path, info: dict) -> dict:
        root = directory.resolve().parent
        if "scenariomap" not in info:
            root = root.parent
        reference = {
            "name": info["scenario"],
            "root": str(root),
            "edition": info["uitvoering"],
        }
        if info.get("met_waterlopen"):
            reference["includeWaterways"] = True
        if info.get("met_deelvlakken"):
            reference["includeParts"] = True
        if info.get("qgis_project"):
            reference["qgisProject"] = True
        return reference

    def _open_scenario(self, values: dict) -> dict:
        root = self._scenario_root({})
        if not root.is_dir():
            legacy_root = (
                DataStore().processed_data_dir.resolve()
                / "bovenstrooms-afvoergebied"
                / self.run.metadata["scope"]
                / self.run.metadata["run_id"]
            )
            root = legacy_root if legacy_root.is_dir() else self.run.path
        chosen = self.dialogs.directory(
            "Kies een opgeslagen scenario of uitvoering",
            fallback=root,
        )
        if chosen is None:
            return {}
        directory = chosen
        info = read_scenario(directory)
        if info is None:
            editions = sorted(
                (
                    entry
                    for entry in directory.iterdir()
                    if entry.is_dir() and re.fullmatch(r"[0-9]{3,}", entry.name)
                ),
                key=lambda entry: int(entry.name),
                reverse=True,
            )
            for edition in editions:
                info = read_scenario(edition)
                if info is not None:
                    directory = edition
                    break
        if info is None:
            raise ValueError("Kies een map met een opgeslagen bovenstrooms scenario.")
        if info.get("bronrun") != self.run.identity:
            raise ValueError(
                f"Open eerst de basisrun van dit scenario: {info.get('basisrun', '')}"
            )
        output = scenario_output(directory, info)
        if output.is_file():
            return {"result": self._analysis_map(output)}
        goals = directory / GOALS_FILE
        if not goals.is_file():
            raise ValueError("In deze uitvoering ontbreekt het bestand doelen.gpkg.")
        if not self._load_scenario_inputs(
            goals, scenario_classifications(directory, info)
        ):
            return {}
        return {"scenario": self._scenario_reference(directory, info)}

    def _edit_result_scenario(self, values: dict) -> dict:
        path = Path(values["path"])
        layers = {name for name, _ in pyogrio.list_layers(path)}
        classes = path if CLASS_LAYER in layers else None
        if classes is None:
            info = read_scenario(path.parent)
            if info is not None and scenario_output(path.parent, info) == path:
                if info.get("bronrun") != self.run.identity:
                    raise ValueError("Open eerst de basisrun van dit scenario.")
                classes = scenario_classifications(path.parent, info)
        return {"loaded": self._load_scenario_inputs(path, classes)}

    def _load_scenario_inputs(
        self, goals_path: Path, classes_path: Path | None
    ) -> bool:
        if self.analysis and self.analysis.process.poll() is None:
            raise ValueError("Wacht tot de huidige analyse klaar is.")
        rows = self._read_layer(goals_path, "doelen")
        if "bronrun" not in rows or not rows.bronrun.eq(self.run.identity).all():
            raise ValueError("Open eerst de basisrun van dit scenario.")
        goals = resolve_goals(self.run, rows)
        if classes_path is None:
            points, blocked = self._frame([]), set()
        else:
            points, blocked = lees_opgeslagen_classificaties(
                self.run, classes_path, self.objects
            )
        if (self.goals or self.classes_edited) and not self.dialogs.confirm(
            "Scenario openen",
            "Doelen en classificaties uit de opgeslagen uitvoering overnemen?",
            detail="De huidige invoer op de kaart wordt vervangen.",
        ):
            return False
        self.goals = {
            str(key): group for key, group in goals.groupby("doel_id", sort=False)
        }
        self.classes, self.blocked = points, blocked
        self.classes_edited = True
        self.class_token = self.class_import = self.goal_token = None
        return True

    def _save_scenario(self, values: dict) -> dict:
        bulk = bool(values.get("all_weirs"))
        batch = self.weir_batch if bulk else None
        if bulk and (batch is None or batch.goals.empty):
            raise ValueError("Bereid eerst een analyse met gekoppelde stuwen voor.")
        if not bulk and not self.goals:
            raise ValueError("Voeg minstens één afwateringsdoel toe.")
        start = bool(values.get("start"))
        if self.analysis and self.analysis.process.poll() is None:
            raise ValueError("Wacht tot de huidige analyse klaar is.")
        waterways = bool(values.get("include_waterways"))
        parts = bool(values.get("include_parts"))
        qgis_project = bool(values.get("qgis_project"))
        preview = reserve_scenario(self._scenario_root(values), values.get("name"))
        directory = Path(preview["path"])
        path = directory / SCRIPT_FILE
        output = directory / AREA_FILE
        metadata = scenario_metadata(
            self.run,
            output,
            name=preview["name"],
            edition=preview["edition"],
            all_weirs=bulk,
        )
        metadata.update(
            met_waterlopen=waterways, met_deelvlakken=parts, qgis_project=qgis_project
        )
        goals = (
            batch.goals
            if batch is not None
            else pd.concat(list(self.goals.values()), ignore_index=True)
        )
        classes = self.classes if not self.classes.empty else None
        arguments = analysis_arguments(
            self.run.path,
            ALL_WEIRS if bulk else directory / GOALS_FILE,
            directory / BASIS_BESTAND if classes is not None else None,
            inherit=False,
            include_waterways=waterways,
            include_parts=parts,
            qgis_project=qgis_project,
            command=("pixi", "run", "--locked", "bovenstrooms"),
        )
        command = format_command([*arguments, "--uitvoer", output])
        excluded = batch.excluded if batch is not None else None
        script = scenario_script(command, self.project, goals, excluded)
        try:
            save_scenario_files(
                directory,
                script,
                goals,
                classes,
                metadata,
                excluded,
            )
        except (OSError, ValueError, RuntimeError):
            with suppress(OSError):
                directory.rmdir()
            raise
        response = self._analysis_response(
            path, command, arguments, output if start else None
        )
        response["edition"] = preview["edition"]
        return response

    def _analysis_response(
        self, path: Path, command: str, arguments: list[str | Path], output: Path | None
    ) -> dict:
        response = {
            "command": command,
            "path": str(path),
            "output_directory": str(path.parent),
        }
        if output is not None:
            analysis = _launch_analysis(arguments, self.project, output)
            self.analysis = analysis
            response["analysis_id"] = analysis.identifier
        return response

    def _analysis_status(self, values: dict) -> dict:
        analysis = self.analysis
        if analysis is None or analysis.identifier != values["analysis_id"]:
            raise ValueError("Deze analyse is niet bekend in de Runmaker.")
        code = analysis.process.poll()
        if code is None:
            for line in reversed(analysis.log_tail().splitlines()):
                progress = read_progress(line)
                if progress is not None:
                    return {"state": "running", "progress": asdict(progress)}
            return {"state": "running"}
        if code:
            message = analysis.log_tail()
            return {
                "state": "failed",
                "error": message.rsplit("\n", 1)[-1]
                if message
                else f"Foutcode {code}.",
            }
        if not analysis.output.is_file():
            raise ValueError(
                "Het afvoergebied is berekend maar het resultaatbestand ontbreekt."
            )
        data = {"state": "complete", **self._analysis_map(analysis.output)}
        if (data.get("scenario") or {}).get("qgisProject"):
            data["qgisCreated"] = analysis.output.with_suffix(".qgz").is_file()
        return data

    def _open_analysis(self, values: dict) -> dict:
        path = self.dialogs.open("Berekend afvoergebied openen", "*.gpkg")
        return self._analysis_map(path) if path is not None else {}

    def _result_areas(self, path: Path, *, where: str | None = None) -> dict:
        areas = read_file(
            path, layer="afvoergebied", columns=["doel_id", "status"], where=where
        )
        areas = areas.loc[areas.geometry.notna() & ~areas.geometry.is_empty]
        if (
            areas.crs is None
            or not areas.geom_type.isin({"Polygon", "MultiPolygon"}).all()
        ):
            raise ValueError(
                "Het afvoergebied vereist vlakgeometrie met een geldig CRS."
            )
        areas = areas.to_crs(self.run.network.crs)
        features = _map_layer(areas)
        for feature, bounds in zip(
            features, areas.bounds.to_numpy().tolist(), strict=True
        ):
            feature["bounds"] = bounds
        return {
            "areas": features,
            "bounds": areas.total_bounds.tolist() if len(areas) else None,
        }

    def _open_analysis_goal(self, values: dict) -> dict:
        goal = str(values["doel_id"]).replace("'", "''")
        return self._result_areas(Path(values["path"]), where=f"doel_id = '{goal}'")

    def _analysis_map(self, path: Path) -> dict:
        layers = {name for name, _ in pyogrio.list_layers(path)}
        if "afvoergebied" not in layers:
            raise ValueError("Kies een resultaat-GeoPackage met de laag afvoergebied.")
        goals = []
        can_edit = False
        if "doelen" in layers:
            saved_goals = self._read_layer(path, "doelen")
            goals = _map_layer(saved_goals, ("doel_id", "naam"))
            can_edit = (
                bool(goals)
                and "bronrun" in saved_goals
                and bool(saved_goals.bronrun.eq(self.run.identity).all())
            )
        title = None
        scenario = None
        bulk = False
        review_source = None
        review_points = None
        try:
            info = read_scenario(path.parent)
            if (
                info is not None
                and scenario_output(path.parent, info).name == path.name
            ):
                title = f"{info['scenario']} · uitvoering {info['uitvoering']}"
                bulk = bool(info.get("alle_stuwen") and goals)
                source = path.with_name(BASIS_BESTAND)
                if info.get("inlatenbestand", source.is_file()):
                    review_source = source
                else:
                    review_points = []
                scenario_folder = info.get("scenariomap", info["uitvoering"])
                if (
                    info["bronrun"] == self.run.identity
                    and path.parent.name == scenario_folder
                ):
                    scenario = self._scenario_reference(path.parent, info)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            pass

        classes = []
        inlet_layer = (
            APPLIED_INLETS_LAYER if APPLIED_INLETS_LAYER in layers else CLASS_LAYER
        )
        if inlet_layer in layers:
            points = self._read_layer(path, inlet_layer)
            classes = _map_layer(points, CLASS_FIELDS)
        if inlet_layer == CLASS_LAYER and CLASS_LAYER in layers:
            review_points = _result_review_points(points, None)
        elif review_source is not None and review_source.is_file():
            try:
                rows = pyogrio.read_dataframe(
                    review_source, layer=CLASS_LAYER, read_geometry=False
                )
            except (OSError, RuntimeError):
                pass  # The calculated result can still be opened without its input file.
            else:
                ids = {
                    str(f["properties"]["punt_id"])
                    for f in classes
                    if f["properties"].get("punt_id")
                }
                review_points = _result_review_points(rows, ids)
        area_data = (
            {"areas": [], "bounds": self.run.network.segments.total_bounds.tolist()}
            if bulk
            else self._result_areas(path)
        )
        return {
            **area_data,
            "path": str(path),
            "allWeirs": bulk,
            "goals": goals,
            "classes": classes,
            "title": title,
            "scenario": scenario,
            "canEdit": can_edit,
            "reviewPoints": review_points,
            "inputsKnown": inlet_layer in layers or "doelen" in layers,
        }
