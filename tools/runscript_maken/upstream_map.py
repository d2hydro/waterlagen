"""Lokale kaartselectie en reproduceerbare invoer voor bovenstroomse analyses."""

import json
import os
import re
import sqlite3
import subprocess
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from shutil import copy2, rmtree
from tempfile import TemporaryDirectory, TemporaryFile, gettempdir, mkdtemp
from threading import RLock
from typing import BinaryIO
from uuid import uuid4

import geopandas as gpd
import pandas as pd
import pyogrio
from shapely.geometry import Point

from waterlagen._geopandas import read_file
from waterlagen._run_lock import cache_lock
from waterlagen.afwateringseenheden.classificatiebron import (
    BASIS_BESTAND,
    CLASS_LAYER,
    KLASSEN,
    lees_classificaties,
    puntlagen,
)
from waterlagen.afwateringseenheden.upstream import resolve_goals
from waterlagen.afwateringseenheden.upstream_classes import (
    assess,
    basisclassificaties,
    incoming_segments,
    structures,
)
from waterlagen.afwateringseenheden.upstream_network import CompletedRun
from waterlagen.datastore import DataStore

from .map_tiles import tile_layout
from .native_dialogs import NativeDialogs
from .script import build_batch_script, format_command, save_script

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
OBJECT_FIELDS = ("kunstwerktype", "kunstwerkcode", "waterbeheercode", "nen3610id")


def _map_layer(frame: gpd.GeoDataFrame, fields: tuple[str, ...] | None = None) -> list:
    if fields is not None:
        frame = frame[[*(field for field in fields if field in frame), "geometry"]]
    return json.loads(frame.to_json(drop_id=True))["features"]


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


@dataclass
class _AnalysisProcess:
    script: Path
    output: Path
    process: subprocess.Popen[bytes]
    log: BinaryIO

    @property
    def identifier(self) -> str:
        """Identify a running analysis, including those with a fixed output filename."""
        if self.output.name == "afvoergebied.gpkg":
            return sha256(os.fsencode(self.output.resolve())).hexdigest()[:16]
        return self.output.stem


def _launch_analysis(
    arguments: list[str | Path], project: Path, script: Path, output: Path
) -> _AnalysisProcess:
    log = TemporaryFile(mode="w+b")
    try:
        process = subprocess.Popen(
            [*map(str, arguments), "--analyse-uitvoer", str(output)],
            cwd=project,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        log.close()
        raise
    return _AnalysisProcess(script, output, process, log)


class UpstreamMap:
    """Houd keuzes bij voor één geopende kaart in de lokale Runmaker."""

    def __init__(self, project: Path, dialogs: NativeDialogs) -> None:
        self.project = project
        self.dialogs = dialogs
        self.lock = RLock()
        self.run: CompletedRun | None = None
        self.analysis: _AnalysisProcess | None = None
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
                path = (
                    recent
                    if values.get("use_recent")
                    else self.dialogs.directory(
                        "Kies een voltooide afwateringseenhedenrun", initialdir=recent
                    )
                )
                if path is None:
                    return {}
                run = CompletedRun(path)
                objects = structures(run).reset_index(drop=True)
                objects["object_id"] = objects.index
                points, blocked = basisclassificaties(run, objects)
                self.run, self.objects = run, objects
                self._remember_run(run.path)
                self.classes = points if points is not None else self._frame([])
                self.classes_edited = False
                self.goals: dict[str, gpd.GeoDataFrame] = {}
                self.blocked = blocked
                self.reference_path = None
                self.class_token = None
                self.class_import = None
                self.goal_token = None
                network = run.network
                return {
                    "path": str(path),
                    "basisclassificaties": str(run.path / BASIS_BESTAND) if points is not None else None,
                    "bounds": network.segments.total_bounds.tolist(),
                    "tolerance": run.tolerance,
                    "lines": _map_layer(network.segments[["segment_id", "geometry"]]),
                    "objects": _map_layer(
                        objects[[*OBJECT_FIELDS, "naam", "object_id", "geometry"]]
                    ),
                }
            if self.run is None:
                raise ValueError("Kies eerst een voltooide run.")
            handlers = {
                "goal-propose": self._propose_goal,
                "goal-save": self._save_goal,
                "goal-remove": self._remove_goal,
                "goal-rename": self._rename_goal,
                "goals-open": self._open_goals,
                "goals-export": self._export_goals,
                "classes-open": self._open_classes,
                "classes-load": self._load_chosen_classes,
                "classes-new": self._new_classes,
                "classes-export": self._export_classes,
                "reference-open": self._open_reference,
                "reference-load": self._load_reference,
                "class-edit": self._edit_class,
                "class-save": self._save_class,
                "class-remove": self._remove_class,
                "selection": self._selection,
                "tiles": self._tiles,
                "script": self._script,
                "scenario-preview": self._scenario_preview,
                "scenario-folder": self._scenario_folder,
                "scenario-save": self._save_scenario,
                "scenario-open": self._open_scenario,
                "scenario-edit": self._edit_result_scenario,
                "analysis-status": self._analysis_status,
                "analysis-open": self._open_analysis,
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
            if (self.run.metadata.get("kunstwerkclassificaties")
                and path.resolve() == self.run.path / BASIS_BESTAND):
                raise ValueError("Kies een eigen bestand voor de gewijzigde punten van dit scenario.")
            _write_layer(frame, path, layer, preserve_layers=True)
        return {"path": str(path) if path else None}

    def _open_reference(self, values: dict) -> dict:
        path = self.dialogs.open("Open een GeoPackage met aanvoerreferenties", "*.gpkg")
        if path is None:
            return {}
        area_layers = []
        direction_layers = []
        for name, kind in pyogrio.list_layers(path):
            if kind in {"Polygon", "MultiPolygon"}:
                area_layers.append(name)
            if kind in {"LineString", "MultiLineString"}:
                direction_layers.append(name)
        if not area_layers and not direction_layers:
            raise ValueError(
                "Het bestand bevat geen vlakken of lijnen voor de kaartreferentie."
            )
        self.reference_path = path
        return {
            "source": str(path),
            "areas": area_layers,
            "directions": direction_layers,
        }

    def _load_reference(self, values: dict) -> dict:
        if self.reference_path is None:
            raise ValueError("Kies eerst een GeoPackage met aanvoerreferenties.")
        scenario = str(values.get("scenario", "")).strip()
        names = {role: values.get(role) for role in ("areas", "directions")}
        if not any(names.values()) or not scenario:
            raise ValueError("Kies minstens één laag en vermeld het aanvoerscenario.")
        features = {}
        for role, name in names.items():
            features[role] = []
            if not name:
                continue
            frame = read_file(self.reference_path, layer=name, columns=[])
            if frame.crs is None:
                raise ValueError(
                    f"De laag {name} heeft geen bekend coördinatenstelsel."
                )
            allowed = (
                {"Polygon", "MultiPolygon"}
                if role == "areas"
                else {"LineString", "MultiLineString"}
            )
            frame = frame.loc[
                frame.geometry.geom_type.isin(allowed) & ~frame.geometry.is_empty
            ]
            frame = frame.to_crs(self.run.network.crs)
            features[role] = _map_layer(frame)
        return {**features, "source": str(self.reference_path), "scenario": scenario}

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
            row = existing.loc[existing.punt_id == key].iloc[0].to_dict()
        else:
            row.update(punt_id=uuid4().hex, classificatie="Inlaat", herkomst="Runmaker")
        draft, _ = assess(self.run, self._frame([row]), self.objects)
        self.class_draft = draft
        self.new_class_draft = not key
        self.class_token = uuid4().hex
        passages = json.loads(draft.passages.iloc[0])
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
            selected = network.select(active.segment_id.tolist(), self.blocked)
            limits = {
                int(row.segment_id): Point(row.cel_x, row.cel_y)
                for row in active.itertuples()
                if not row.heel_segment
            }
            response["lines"] = _map_layer(network.lines(selected, limits))
            if "inspect" in values:
                step = values["inspect"]
                if step not in selected:
                    response["route"] = None
                    return response
                route = {}
                while step is not None:
                    route[step] = selected[step]
                    step = selected[step]
                clipped = {
                    segment: point
                    for segment, point in limits.items()
                    if segment in route
                }
                response["route"] = _map_layer(network.lines(route, clipped))
        return response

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
        return (
            DataStore().processed_data_dir.resolve()
            / "bovenstrooms-afvoergebied"
            / self.run.metadata["scope"]
            / self.run.metadata["run_id"]
        )

    def _scenario_folder(self, values: dict) -> dict:
        initial = self._scenario_root(values)
        while not initial.is_dir() and initial != initial.parent:
            initial = initial.parent
        path = self.dialogs.directory(
            "Kies een map voor bovenstroomse scenario’s", initialdir=initial
        )
        return {"root": str(path)} if path else {}

    def _scenario_preview(self, values: dict) -> dict:
        root = self._scenario_root(values)
        name = values.get("name")
        if name is None:
            number = 1
            while (root / f"scenario-{number}").exists():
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
            raise ValueError(
                "Kies een scenarionaam die als mapnaam kan worden gebruikt."
            )
        scenario = root / folder
        if scenario.exists() and not scenario.is_dir():
            raise ValueError(
                f"Deze scenariomap is al in gebruik als bestand: {scenario}"
            )
        editions = scenario.iterdir() if scenario.is_dir() else ()
        number = (
            max(
                (
                    int(item.name)
                    for item in editions
                    if re.fullmatch(r"[0-9]{3,}", item.name)
                ),
                default=0,
            )
            + 1
        )
        return {
            "name": name,
            "root": str(root),
            "path": str(scenario / f"{number:03d}"),
        }

    def _open_scenario(self, values: dict) -> dict:
        root = self._scenario_root({})
        chosen = self.dialogs.directory(
            "Kies een opgeslagen scenario of uitvoering",
            fallback=root if root.is_dir() else self.project,
        )
        if chosen is None:
            return {}
        directory = chosen
        if not (directory / "analyse.json").is_file():
            editions = (
                entry
                for entry in directory.iterdir()
                if re.fullmatch(r"[0-9]{3,}", entry.name)
                and (entry / "analyse.json").is_file()
            )
            directory = max(editions, key=lambda entry: int(entry.name), default=None)
        if directory is None:
            raise ValueError("Kies een scenariomap of een uitvoering met analyse.json.")
        info = json.loads((directory / "analyse.json").read_text(encoding="utf-8"))
        if info.get("bronrun") != self.run.identity:
            raise ValueError(
                f"Open eerst de basisrun van dit scenario: {info.get('basisrun', '')}"
            )
        output = directory / "afvoergebied.gpkg"
        if output.is_file():
            return {"result": self._analysis_map(output)}
        goals = directory / "doelen.gpkg"
        if not goals.is_file():
            raise ValueError("In deze uitvoering ontbreekt het bestand doelen.gpkg.")
        classes = directory / "inlaten-en-doorlaten.gpkg"
        if not self._load_scenario_inputs(
            goals, classes if classes.is_file() else None
        ):
            return {}
        return {
            "scenario": {
                "name": info["scenario"],
                "root": str(directory.resolve().parents[1]),
                "edition": info["uitvoering"],
            }
        }

    def _edit_result_scenario(self, values: dict) -> dict:
        path = Path(values["path"])
        layers = {name for name, _ in pyogrio.list_layers(path)}
        return {
            "loaded": self._load_scenario_inputs(
                path, path if CLASS_LAYER in layers else None
            )
        }

    def _load_scenario_inputs(
        self, goals_path: Path, classes_path: Path | None
    ) -> bool:
        if self.analysis and self.analysis.process.poll() is None:
            raise ValueError("Wacht tot de huidige analyse klaar is.")
        rows = self._read_layer(goals_path, "doelen")
        if "bronrun" not in rows or not rows.bronrun.eq(self.run.identity).all():
            raise ValueError("Open eerst de basisrun van dit scenario.")
        goals = resolve_goals(self.run, rows)
        points = (
            self._read_layer(classes_path, CLASS_LAYER)
            if classes_path
            else self._frame([])
        )
        if len(points) and "punt_id" not in points:
            points["punt_id"] = [uuid4().hex for _ in range(len(points))]
        if len(points):
            points, blocked = assess(self.run, points, self.objects)
        else:
            blocked = set()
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
        if not self.goals:
            raise ValueError("Voeg minstens één afwateringsdoel toe.")
        start = bool(values.get("start"))
        if self.analysis and self.analysis.process.poll() is None:
            raise ValueError("Wacht tot de huidige analyse klaar is.")
        preview = self._scenario_preview(values)
        directory = Path(preview["path"])
        directory.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                directory.mkdir()
                break
            except FileExistsError:
                directory = directory.with_name(f"{int(directory.name) + 1:03d}")
        path = directory / "run.bat"
        goals_path = directory / "doelen.gpkg"
        class_path = directory / "inlaten-en-doorlaten.gpkg"
        output = directory / "afvoergebied.gpkg"
        metadata = {
            "scenario": preview["name"],
            "uitvoering": directory.name,
            "basisrun": str(self.run.path.resolve()),
            "bronrun": self.run.identity,
        }
        arguments = self._analysis_arguments(goals_path, class_path)
        command = format_command([*arguments, "--analyse-uitvoer", output])
        script = build_batch_script([command], self.project, path)
        goals = pd.concat(list(self.goals.values()), ignore_index=True)
        self._write_analysis_files(
            path, script, goals, goals_path, class_path, metadata
        )
        response = self._analysis_response(
            path, command, arguments, output if start else None
        )
        response["edition"] = directory.name
        return response

    def _script(self, values: dict) -> dict:
        if not self.goals:
            raise ValueError("Voeg minstens één afwateringsdoel toe.")
        path = self.dialogs.save(
            "Bewaar het runscript voor deze analyse",
            ".bat",
            "bovenstrooms-gebied.bat",
            confirmoverwrite=False,
        )
        if path is None:
            return {}
        if path.suffix.lower() != ".bat":
            raise ValueError("Bewaar het runscript als .bat.")
        lock_key = sha256(os.path.normcase(str(path.resolve())).encode()).hexdigest()
        with cache_lock(Path(gettempdir()) / f"waterlagen-analyse-{lock_key}"):
            return self._save_analysis(path, start=bool(values.get("start")))

    def _save_analysis(self, path: Path, *, start: bool) -> dict:
        if self.analysis and self.analysis.process.poll() is None:
            if start or path == self.analysis.script:
                raise ValueError("Wacht tot de huidige analyse klaar is.")
        goals_path = path.with_name(f"{path.stem}.doelen.gpkg")
        class_path = path.with_name(f"{path.stem}.classificaties.gpkg")
        existing = [file for file in (path, goals_path, class_path) if file.exists()]
        if existing:
            changes = [
                f"{file.name} (verwijderen)"
                if file == class_path and self.classes.empty
                else file.name
                for file in existing
            ]
            if not self.dialogs.confirm(
                "Analyse overschrijven",
                f"Bestaande bestanden voor ‘{path.name}’ overschrijven?",
                detail=f"{path.parent}\n\n" + "\n".join(changes),
            ):
                return {}
        goals = pd.concat(list(self.goals.values()), ignore_index=True)
        arguments = self._analysis_arguments(goals_path, class_path)
        command = format_command(arguments)
        script = build_batch_script([command], self.project, path)
        self._write_analysis_files(path, script, goals, goals_path, class_path)
        output = (
            goals_path.with_name(f"bovenstrooms-{uuid4().hex[:12]}.gpkg")
            if start
            else None
        )
        return self._analysis_response(path, command, arguments, output)

    def _analysis_arguments(
        self, goals_path: Path, class_path: Path
    ) -> list[str | Path]:
        arguments = [
            "pixi",
            "run",
            "--locked",
            "afwateringseenheden",
            "--bestaande-run",
            self.run.path,
            "--bovenstrooms-gebied",
            goals_path,
        ]
        if not self.classes.empty:
            arguments.extend(["--kunstwerkclassificaties", class_path])
        else:
            arguments.append("--zonder-basisclassificaties")
        return arguments

    def _analysis_response(
        self, path: Path, command: str, arguments: list[str | Path], output: Path | None
    ) -> dict:
        response = {
            "command": command,
            "path": str(path),
            "output_directory": str(path.parent),
        }
        if output is not None:
            analysis = _launch_analysis(arguments, self.project, path, output)
            if self.analysis:
                self.analysis.log.close()
            self.analysis = analysis
            response["analysis_id"] = analysis.identifier
        return response

    def _analysis_status(self, values: dict) -> dict:
        analysis = self.analysis
        if analysis is None or analysis.identifier != values["analysis_id"]:
            raise ValueError("Deze analyse is niet bekend in de Runmaker.")
        code = analysis.process.poll()
        if code is None:
            return {"state": "running"}
        if code:
            size = analysis.log.seek(0, os.SEEK_END)
            analysis.log.seek(max(0, size - 4096))
            message = analysis.log.read().decode("utf-8", errors="replace").strip()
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
        return {"state": "complete", **self._analysis_map(analysis.output)}

    def _open_analysis(self, values: dict) -> dict:
        path = self.dialogs.open("Berekend afvoergebied openen", "*.gpkg")
        return self._analysis_map(path) if path is not None else {}

    def _analysis_map(self, path: Path) -> dict:
        layers = {name for name, _ in pyogrio.list_layers(path)}
        if "afvoergebied" not in layers:
            raise ValueError("Kies een resultaat-GeoPackage met de laag afvoergebied.")
        areas = read_file(path, layer="afvoergebied", columns=["doel_id", "status"])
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
        metadata = path.with_name("analyse.json")
        title = None
        scenario = None
        if path.name == "afvoergebied.gpkg" and metadata.is_file():
            try:
                info = json.loads(metadata.read_text(encoding="utf-8"))
                title = f"{info['scenario']} · uitvoering {info['uitvoering']}"
                if (
                    info["bronrun"] == self.run.identity
                    and path.parent.name == info["uitvoering"]
                ):
                    scenario = {
                        "name": info["scenario"],
                        "root": str(path.resolve().parents[2]),
                        "edition": info["uitvoering"],
                    }
            except (OSError, ValueError, TypeError, KeyError):
                pass

        classes = []
        if CLASS_LAYER in layers:
            points = self._read_layer(path, CLASS_LAYER)
            classes = _map_layer(points, CLASS_FIELDS)
        return {
            "path": str(path),
            "goals": goals,
            "classes": classes,
            "title": title,
            "scenario": scenario,
            "canEdit": can_edit,
            "inputsKnown": CLASS_LAYER in layers or "doelen" in layers,
            "areas": features,
            "bounds": areas.total_bounds.tolist() if len(areas) else None,
        }

    def _write_analysis_files(
        self,
        path: Path,
        script: str,
        goals: gpd.GeoDataFrame,
        goals_path: Path,
        class_path: Path,
        metadata: dict | None = None,
    ) -> None:
        staging = Path(mkdtemp(prefix=".analyse-", dir=path.parent))
        keep_backups = False
        try:
            prepared_goals = staging / goals_path.name
            _write_layer(goals, prepared_goals, "doelen")
            prepared_classes = None
            if not self.classes.empty:
                prepared_classes = staging / class_path.name
                _write_layer(self.classes, prepared_classes, CLASS_LAYER)
            prepared_script = staging / path.name
            save_script(script, prepared_script, self.project)
            files = {
                goals_path: prepared_goals,
                class_path: prepared_classes,
                path: prepared_script,
            }
            if metadata is not None:
                prepared_metadata = staging / "analyse.json"
                prepared_metadata.write_text(
                    json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                files[path.with_name("analyse.json")] = prepared_metadata
            _publish_analysis_files(files, staging / "reservekopie")
        except _AnalysisRestoreError:
            keep_backups = True
            raise
        finally:
            if not keep_backups:
                rmtree(staging, ignore_errors=True)
