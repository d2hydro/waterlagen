"""Directed upstream selection for a completed drainage production."""

import json
import math
from collections import defaultdict, deque
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import geopandas as gpd
import rasterio
from shapely import get_coordinates, get_point
from shapely.geometry import LineString, Point
from shapely.ops import substring
from waterlagen._geopandas import read_file

from .endpoint_gaps import LEGACY_GAP_CONNECTION
from .lines import (
    StructurePassages,
    connect_near_endpoints,
    restore_exact_structure_nodes,
)
from .model import (
    CONNECTIONS_LAYER,
    DrainageModel,
    MODEL_FILENAME,
    SEGMENTS_LAYER,
    connected_segment_groups,
    read_model,
    read_model_network,
    run_network_path,
)
from .raster import DEM_FILENAME, has_target_cells


@dataclass(frozen=True)
class DrainageNode:
    """Identify a connected group, even when other groups share its coordinates."""

    x: float
    y: float
    member: int
    incoming: tuple[int, ...]
    source_segments: tuple[int, ...] = ()


class DrainageNetwork:
    """Reconstruct incoming and outgoing ends using the production's actual nodes."""

    def __init__(
        self,
        segments: gpd.GeoDataFrame,
        connections: gpd.GeoDataFrame,
        *,
        recover_legacy_gaps: bool = True,
        keep_endpoint_nodes: bool = False,
    ) -> None:
        self.segments = segments.set_index(
            "segment_id", drop=False, verify_integrity=True
        )
        self.raster_ids = dict(zip(segments.segment_id, segments.index, strict=True))
        self.old_structure_passages: StructurePassages = {}
        has_end_sides = "van_eindzijde" in connections
        if not has_end_sides:
            connections = restore_exact_structure_nodes(
                segments,
                connections,
                numbered=True,
                old_passages=self.old_structure_passages,
            )
            if recover_legacy_gaps:
                connections = connect_near_endpoints(
                    segments, connections, numbered=True
                )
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
        self.incoming_at_end: dict[tuple[float, float, int], frozenset[int]] = {}
        self.divide_ends: set[tuple[float, float, int]] = set()
        self.endpoint_nodes: dict[tuple[int, str], set[DrainageNode]] = defaultdict(set)
        starts = get_coordinates(get_point(segments.geometry, 0)).tolist()
        ends = get_coordinates(get_point(segments.geometry, -1)).tolist()
        endpoints = dict(
            zip(segments.segment_id, zip(starts, ends, strict=True), strict=True)
        )
        by_node: dict[tuple[float, float], list[tuple[int, int]]] = defaultdict(list)
        recorded_sides: dict[tuple[float, float, int], set[str]] = defaultdict(set)
        coordinates = get_coordinates(connections.geometry).tolist()
        for row, (x, y) in zip(
            connections.itertuples(index=False), coordinates, strict=True
        ):
            xy = x, y
            by_node[xy].append((row.van_segment, row.naar_segment))
            if has_end_sides:
                recorded_sides[*xy, row.van_segment].add(row.van_eindzijde)
                recorded_sides[*xy, row.naar_segment].add(row.naar_eindzijde)
            elif getattr(row, "verbindingstype", None) == LEGACY_GAP_CONNECTION:
                recorded_sides[*xy, row.van_segment].add("eind")
                recorded_sides[*xy, row.naar_segment].add("begin")
        # Separate disconnected groups at the same XY (e.g. culvert cuts).
        for xy, pairs in by_node.items():
            for group in connected_segment_groups(pairs):
                incoming, outgoing = [], []
                for identifier in group:
                    if sides := recorded_sides.get((*xy, identifier)):
                        if sides & {"eind", "beide"}:
                            incoming.append(identifier)
                        if sides & {"begin", "beide"}:
                            outgoing.append(identifier)
                        continue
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
                incoming_here = frozenset(incoming)
                if keep_endpoint_nodes:
                    node = DrainageNode(
                        *xy,
                        min(group),
                        tuple(sorted(incoming)),
                        tuple(sorted(outgoing)) if not incoming else (),
                    )
                    for segment in incoming:
                        self.endpoint_nodes[segment, "eind"].add(node)
                    for segment in outgoing:
                        self.endpoint_nodes[segment, "begin"].add(node)
                for segment in group:
                    end = (*xy, segment)
                    self.incoming_at_end[end] = incoming_here
                    self.passages_at_end[end] = passages
                    if not incoming and len(outgoing) >= 2:
                        self.divide_ends.add((*xy, segment))

    def select(
        self,
        targets: list[int],
        blocked: set[tuple[int, int]],
        *,
        parents: dict[int, set[int]] | None = None,
    ) -> dict[int, int | None]:
        """Map every reachable segment to a next step toward a target."""
        if not targets or any(i not in self.segments.index for i in targets):
            raise ValueError("Kies een geldig doelsegment uit deze run.")
        next_step: dict[int, int | None] = dict.fromkeys(targets)
        pending = deque(targets)
        if parents is None:
            parents = self.parents
        while pending:
            downstream = pending.popleft()
            for upstream in sorted(parents.get(downstream, ())):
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


def network_selection(metadata: dict) -> str:
    """Describe the drainage targets selected for this run."""
    params = metadata.get("parameters", {})
    codes = params.get("waterbeheercode")
    if not codes:
        return "Rekennetwerk: gebiedsselectie inclusief Rijkswateren"
    label = f"Rekennetwerk: waterschap {codes}"
    if params.get("overige_waterschappen"):
        label += " + overige waterschappen"
    if params.get("met_rijkswateren"):
        label += " + Rijkswateren"
    return label


class CompletedRun:
    """Read the vector network and raster catalogue belonging to one production."""

    def __init__(
        self,
        path: Path,
        *,
        allow_running: bool = False,
        vector_only: bool = False,
        keep_endpoint_nodes: bool = False,
    ) -> None:
        self.path = path.resolve()
        self.model: DrainageModel | None
        self.metadata: dict
        if path.suffix.lower() == ".gpkg" and (vector_only or path.is_file()):
            if vector_only:
                self.model, self.network = read_model_network(
                    self.path, keep_endpoint_nodes=keep_endpoint_nodes
                )
                self.metadata = {"parameters": self.model.parameters}
                self.identity = self.model.identity
                self.units_path = self.model.path
                self.coverage = self.model.coverage
                self.resolution = float(self.model.parameters["resolution_m"])
                self.tolerance = math.sqrt(2) * self.resolution
                return
            raise ValueError(
                "Je hebt een GeoPackage gekozen. Kies hier de runmap met run.json. "
                "Een bestand met inlaten en doorlaten open je bij ‘Inlaten en doorlaten’."
            )
        metadata_path = path / "run.json"
        if not metadata_path.is_file():
            raise ValueError(
                "run.json ontbreekt in de runmap. Gebruik de volledige afwateringseenhedenrun."
            )
        self.metadata = json.loads(metadata_path.read_text(encoding="utf-8-sig"))
        if self.metadata.get("dataset") != "afwateringseenheden":
            raise ValueError("Kies een voltooide afwateringseenhedenrun.")
        status = self.metadata.get("status")
        if status == "failed":
            raise ValueError(
                "Deze run is mislukt. Hervat de productie voordat je de run opent."
            )
        if status == "running" and not allow_running:
            raise ValueError(
                "Status van deze run: bezig. Open de run zodra de productie is voltooid."
            )
        if status not in {"complete", "running"}:
            raise ValueError("Kies een voltooide afwateringseenhedenrun.")
        self.identity = "|".join(
            self.metadata.get(k, "") for k in ("scope", "run_id", "created")
        )
        gpkg = run_network_path(path)
        if not gpkg.is_file():
            raise ValueError(f"Het watersysteem ontbreekt: {gpkg}")
        self.model = read_model(gpkg) if gpkg.name == MODEL_FILENAME else None
        if self.model is not None:
            segments = self.model.segments
            connections = self.model.connections
        else:
            try:
                segments = read_file(gpkg, layer=SEGMENTS_LAYER, fid_as_index=True)
                connections = read_file(gpkg, layer=CONNECTIONS_LAYER)
            except (OSError, RuntimeError) as error:
                raise ValueError(
                    f"Kan het watersysteem niet lezen: {gpkg}. {error}"
                ) from error
        self.network = DrainageNetwork(
            segments,
            connections,
            recover_legacy_gaps="waterloop_snapafstand"
            not in self.metadata.get("parameters", {}),
            keep_endpoint_nodes=keep_endpoint_nodes,
        )
        self.units_path = path / MODEL_FILENAME
        if not self.units_path.is_file():
            raise ValueError(f"Ontbreekt: {self.units_path}")
        self.tile_dir = path / "berekening" / "tegels"
        self.tiles = read_file(self.tile_dir / "tiles.gpkg", layer="tiles").set_index(
            "tile_id"
        )
        recorded = self.metadata.get("tegels_zonder_doelcellen")
        skipped = set(recorded or [])
        for tile in self.tiles.index:
            if tile in skipped:
                continue
            folder = self.tile_dir / str(tile)
            segment, ldd, units = (
                folder / name
                for name in ("hydroobject_segment.tif", "ldd.tif", "subcatchments.tif")
            )
            if (
                recorded is None
                and segment.is_file()
                and not ldd.is_file()
                and not units.is_file()
            ):
                dem = folder / DEM_FILENAME
                try:
                    empty = not has_target_cells(
                        segment, dem if dem.is_file() else None
                    )
                except (OSError, rasterio.errors.RasterioError, ValueError) as error:
                    raise ValueError(
                        f"Kan niet controleren of tegel {tile} doelcellen heeft: {error}"
                    ) from error
                if empty:
                    skipped.add(tile)
                    continue
            for raster in (segment, ldd, units):
                if not raster.is_file():
                    raise ValueError(f"Ontbrekend tegelraster: {raster}")
        self.tiles = self.tiles.drop(index=list(skipped))
        if self.tiles.empty or self.tiles.crs != self.network.crs:
            raise ValueError("Ongeldige tegeldekking of afwijkend CRS.")
        self.resolution = float(self.metadata["parameters"]["resolution_m"])
        self.tolerance = math.sqrt(2) * self.resolution
        self.coverage = self.tiles.geometry.union_all()

    @cached_property
    def structure_references(self):
        """Load the available structure layers on first use."""
        from .upstream_source_check import load_structure_references

        return load_structure_references(self)

    @cached_property
    def omweg_netwerk(self):
        """Cache the directed adjacency and structures used by bypass detection."""
        from .omwegen import OmwegNetwerk

        return OmwegNetwerk.from_run(self)

    @cached_property
    def omweg_bronnen(self):
        """Load evidence once per run and only when a route needs assessment."""
        from .omweg_bronnen import OmwegBronnen

        return OmwegBronnen.from_run(self)
