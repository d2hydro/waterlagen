"""Directed upstream selection for a completed drainage production."""

from collections import defaultdict, deque
from functools import cached_property
from pathlib import Path
import json
import math

import geopandas as gpd
from shapely import get_point, get_coordinates
from shapely.geometry import LineString, Point
from shapely.ops import substring

from waterlagen._geopandas import read_file


class DrainageNetwork:
    """Reconstruct incoming and outgoing ends using the production's actual nodes."""

    def __init__(
        self, segments: gpd.GeoDataFrame, connections: gpd.GeoDataFrame
    ) -> None:
        self.segments = segments.set_index(
            "segment_id", drop=False, verify_integrity=True
        )
        self.raster_ids = dict(zip(segments.segment_id, segments.index, strict=True))
        self.connections = connections
        if (
            not segments.crs
            or connections.crs != segments.crs
            or not segments.crs.is_projected
        ):
            raise ValueError(
                "Netwerk en verbindingen vereisen hetzelfde geprojecteerde CRS."
            )
        self.crs = segments.crs
        self.parents: dict[int, set[int]] = defaultdict(set)
        self.passages_at_end: dict[
            tuple[float, float, int], frozenset[tuple[int, int]]
        ] = {}
        self.divide_ends: set[tuple[float, float, int]] = set()
        starts = get_coordinates(get_point(segments.geometry, 0)).tolist()
        ends = get_coordinates(get_point(segments.geometry, -1)).tolist()
        endpoints = dict(
            zip(segments.segment_id, zip(starts, ends, strict=True), strict=True)
        )
        by_node: dict[tuple[float, float], list[tuple[int, int]]] = defaultdict(list)
        for x, y, a, b in zip(
            connections.geometry.x,
            connections.geometry.y,
            connections.van_segment,
            connections.naar_segment,
            strict=True,
        ):
            by_node[x, y].append((a, b))
        # Separate disconnected groups at the same XY (e.g. culvert cuts).
        for xy, pairs in by_node.items():
            groups: list[set[int]] = []
            for a, b in pairs:
                group = {int(a), int(b)}
                for other in groups.copy():
                    if group & other:
                        group.update(other)
                        groups.remove(other)
                groups.append(group)
            for group in groups:
                incoming, outgoing = [], []
                for identifier in group:
                    start, end = endpoints[identifier]
                    distance_start = math.dist(start, xy)
                    distance_end = math.dist(end, xy)
                    if distance_end <= distance_start:
                        incoming.append(identifier)
                    if distance_start <= distance_end:
                        outgoing.append(identifier)
                passages = frozenset(
                    (a, b) for a in incoming for b in outgoing if a != b
                )
                for a, b in passages:
                    self.parents[b].add(a)
                for segment in group:
                    self.passages_at_end[(*xy, segment)] = passages
                    if not incoming and len(outgoing) >= 2:
                        self.divide_ends.add((*xy, segment))

    def select(
        self, targets: list[int], blocked: set[tuple[int, int]]
    ) -> dict[int, int | None]:
        """Map every reachable segment to a next step toward a target."""
        if not targets or any(i not in self.segments.index for i in targets):
            raise ValueError("Kies een geldig doelsegment uit deze run.")
        next_step: dict[int, int | None] = dict.fromkeys(targets)
        pending = deque(targets)
        while pending:
            downstream = pending.popleft()
            for upstream in sorted(self.parents.get(downstream, ())):
                if upstream not in next_step and (upstream, downstream) not in blocked:
                    next_step[upstream] = downstream
                    pending.append(upstream)
        return next_step

    def lines(self, selected: dict, limits: dict[int, Point]) -> gpd.GeoDataFrame:
        lines = self.segments.loc[
            list(selected), ["segment_id", "bron_id", "geometry"]
        ].copy()
        for identifier, cell in limits.items():
            line = lines.at[identifier, "geometry"]
            part = substring(line, 0, line.project(cell))
            if part.geom_type == "Point":
                part = LineString([part.coords[0], part.coords[0]])
            lines.at[identifier, "geometry"] = part
        return lines


class CompletedRun:
    """Read the vector network and raster catalogue belonging to one production."""

    def __init__(self, path: Path, *, allow_running: bool = False) -> None:
        self.path = path.resolve()
        if path.is_file() and path.suffix.lower() == ".gpkg":
            raise ValueError(
                "Je hebt een GeoPackage gekozen. Kies hier de runmap met run.json. "
                "Een bestand met inlaten en doorlaten open je bij ‘Inlaten en doorlaten’."
            )
        metadata_path = path / "run.json"
        if not metadata_path.is_file():
            raise ValueError("Kies de map van de voltooide run waarin run.json staat.")
        self.metadata = json.loads(metadata_path.read_text(encoding="utf-8-sig"))
        if (
            self.metadata.get("status") not in ({"complete", "running"} if allow_running else {"complete"})
            or self.metadata.get("dataset") != "afwateringseenheden"
        ):
            raise ValueError("Kies een voltooide afwateringseenhedenrun.")
        self.identity = "|".join(
            self.metadata.get(k, "") for k in ("scope", "run_id", "created")
        )
        gpkg = path / "watersysteem.gpkg"
        segments = read_file(
            gpkg,
            layer="hydroobject_segment",
            fid_as_index=True,
            columns=["segment_id", "bron_id", "afwateringsdoel"],
        )
        connections = read_file(gpkg, layer="hydroobject_verbinding")
        self.network = DrainageNetwork(segments, connections)
        self.units_path = path / "afwateringseenheden.gpkg"
        if not self.units_path.is_file():
            raise ValueError(f"Ontbreekt: {self.units_path}")
        self.tile_dir = path / "berekening" / "tegels"
        self.tiles = read_file(self.tile_dir / "tiles.gpkg", layer="tiles").set_index(
            "tile_id"
        )
        skipped = self.metadata.get("tegels_zonder_doelcellen", [])
        self.tiles = self.tiles.drop(index=skipped)
        if self.tiles.empty or self.tiles.crs != self.network.crs:
            raise ValueError("Ongeldige tegeldekking of afwijkend CRS.")
        for tile in self.tiles.index:
            for name in ("hydroobject_segment", "ldd", "subcatchments"):
                raster = self.tile_dir / str(tile) / f"{name}.tif"
                if not raster.is_file():
                    raise ValueError(f"Ontbrekend tegelraster: {raster}")
        self.resolution = float(self.metadata["parameters"]["resolution_m"])
        self.tolerance = math.sqrt(2) * self.resolution
        self.coverage = self.tiles.geometry.union_all()

    @cached_property
    def structure_references(self):
        """Load the available structure layers on first use."""
        from .upstream_source_check import load_structure_references

        return load_structure_references(self)
