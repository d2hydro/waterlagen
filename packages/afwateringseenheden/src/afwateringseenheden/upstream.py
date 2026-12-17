"""Calculate potential upstream drainage areas on an existing production."""

import json
import os
from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

import geopandas as gpd
import pandas as pd
from pyogrio import list_layers
from pyogrio.errors import DataLayerError
from shapely import get_num_coordinates, get_parts, union_all
from shapely.errors import GEOSException
from shapely.geometry import MultiPolygon, Point
from shapely.geometry.base import BaseGeometry
from waterlagen._geopandas import read_file
from waterlagen.logger import get_logger

from .classificatiebron import CLASS_LAYER, MANAGEMENT_POINTS_LAYER, lees_classificaties
from .scenario_routing import ScenarioRouting, area_scenario, write_scenario_decisions
from .upstream_area_index import index_area_results
from .upstream_classes import (
    assess,
    basisclassificaties,
    incoming_segments,
    lees_opgeslagen_classificaties,
    structures,
)
from .upstream_network import CompletedRun, DrainageNetwork
from .upstream_raster import NoTargetCell, RunGrid
from .upstream_scenario import APPLIED_INLETS_LAYER, GOAL_SOURCE_IDS, raster_goal_points

logger = get_logger(__name__)
_MIN_REUSABLE_SEGMENTS = 128
_MAX_CACHED_AREAS = 64
_MAX_CACHED_COORDINATES = 4_000_000


def goal_layers(path: Path) -> list[str]:
    """List point layers available for an upstream analysis."""
    layers = [
        name
        for name, kind in list_layers(path)
        if kind and kind.split()[0] in {"Point", "Unknown"}
    ]
    if not layers:
        raise ValueError(f"{path.name} bevat geen puntenlaag.")
    return layers


def read_goals(path: Path, layer: str | None = None) -> gpd.GeoDataFrame:
    """Read analysis points and number them when the source has no goal IDs."""
    layers = goal_layers(path)
    if layer is None:
        if "doelen" in layers:
            layer = "doelen"
        elif len(layers) == 1:
            layer = layers[0]
        else:
            raise ValueError(
                f"Kies een puntenlaag met --puntenlaag: {', '.join(layers)}."
            )
    if layer not in layers:
        raise ValueError(f"{layer} is geen puntenlaag in {path.name}.")
    rows = read_file(path, layer=layer)
    if not rows.geometry.dropna().geom_type.eq("Point").all():
        raise ValueError(f"{layer} bevat andere geometrieën dan punten.")
    if "doel_id" not in rows:
        rows["doel_id"] = [f"punt-{n}" for n in range(1, len(rows) + 1)]
    return rows


def resolve_goals(run: CompletedRun, goals: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Resolve clicked points, segment ends and structures and verify saved cells."""
    if (
        goals.empty
        or goals.crs is None
        or "doel_id" not in goals
        or goals.doel_id.isna().any()
    ):
        raise ValueError("Geef per doel een doel_id op, in een laag met CRS.")
    records = []
    objects = None
    with RunGrid(run) as grid:
        for _, row in goals.to_crs(run.network.crs).iterrows():
            goal = row.doel_id
            if pd.notna(row.get("bronrun")) and row.bronrun not in ("", run.identity):
                raise ValueError(
                    f"{goal}: de segmentkoppeling hoort bij een andere basisrun."
                )
            click = row.geometry
            segment = row.get("segment_id")
            nen_id = row.get("nen3610id")
            code = row.get("kunstwerkcode")
            whole = str(row.get("heel_segment", "")).lower() in {"true", "1", "1.0"}
            if pd.notna(segment):
                ids = [int(segment)]
                if click is None or click.is_empty:
                    whole = True
            elif pd.notna(nen_id):
                if objects is None:
                    objects = structures(run)
                matches = objects.loc[objects.nen3610id.eq(nen_id)]
                if len(matches) != 1:
                    raise ValueError(f"{goal}: geen eenduidig HyDAMO-object.")
                obj = matches.iloc[0]
                if pd.isna(code) or not code:
                    code = obj.kunstwerkcode
                ids = incoming_segments(run, obj)
                if not ids:
                    raise ValueError(
                        f"{goal}: geen gekoppelde aanvoerzijde. Kies een segment op de kaart."
                    )
                click = obj.geometry
                whole = True
            elif isinstance(click, Point):
                hits = run.network.segments.sindex.query(click, predicate="intersects")
                ids = run.network.segments.index[hits].tolist()
                if len(ids) != 1:
                    raise ValueError(
                        f"{goal}: kies de waterloop expliciet en bewaar segment_id."
                    )
            else:
                raise ValueError(
                    f"{goal}: een punt, segment_id of kunstwerk-ID is vereist."
                )
            for identifier in ids:
                if identifier not in run.network.segments.index:
                    raise ValueError(f"{goal}: onbekend segment {identifier}.")
                line = run.network.segments.at[identifier, "geometry"]
                anchor = Point(line.coords[-1]) if whole else click
                if not isinstance(anchor, Point):
                    raise ValueError(f"{goal}: verwacht een puntlocatie.")
                try:
                    cell = grid.snap(identifier, anchor, whole)
                except NoTargetCell:
                    # A pump can terminate a very short segment with no burned cell.
                    # Its full upstream branches still feed the structure.
                    if not whole or pd.isna(row.get("nen3610id")):
                        raise
                    if objects is None:
                        objects = structures(run)
                    candidates = objects.loc[objects.nen3610id.eq(row.nen3610id)]
                    if len(candidates) != 1 or identifier not in incoming_segments(
                        run, candidates.iloc[0]
                    ):
                        raise
                    cell = None
                fixed = [row.get("cel_x"), row.get("cel_y")]
                if any(pd.notna(v) for v in fixed) and (
                    cell is None
                    or any(pd.isna(v) for v in fixed)
                    or cell.distance(Point(*fixed)) > 1e-6
                ):
                    raise ValueError(f"{goal}: opgeslagen doelcel is niet meer geldig.")
                records.append(
                    {
                        **row.to_dict(),
                        "naam": row.naam if pd.notna(row.get("naam")) else str(goal),
                        "kunstwerkcode": code,
                        "nen3610id": nen_id,
                        "segment_id": identifier,
                        "heel_segment": whole,
                        "cel_x": cell.x if cell else None,
                        "cel_y": cell.y if cell else None,
                        "celstatus": "doelcel"
                        if cell
                        else "geen rastercel op aanvoersegment",
                        "bronrun": run.identity,
                        "geometry": click
                        if click is not None and not click.is_empty
                        else anchor,
                    }
                )
    result = gpd.GeoDataFrame(records, crs=run.network.crs)
    for field in GOAL_SOURCE_IDS:
        result[field] = result[field].astype("string")
    if result.duplicated(["doel_id", "segment_id"]).any():
        raise ValueError("Dubbel doelsegment binnen dezelfde doel_id.")
    return result


def goal_paths(
    network: DrainageNetwork,
    group: gpd.GeoDataFrame,
    blocked: set[tuple[int, int]],
    routing: ScenarioRouting | None = None,
) -> tuple[dict[int, int | None], dict[int, Point]]:
    """Select the union of open routes and keep only effective target-cell limits."""
    targets = group.segment_id.tolist()

    def select(segments: list[int]) -> dict[int, int | None]:
        if routing is not None:
            return routing.select(network, segments)
        return network.select(segments, blocked)

    selected = select(targets)
    limits = {}
    for row in group.itertuples():
        if row.heel_segment:
            continue
        others = [target for target in targets if target != row.segment_id]
        if others and row.segment_id in select(others):
            # This segment can also drain entirely towards another target in the group.
            continue
        limits[int(row.segment_id)] = Point(row.cel_x, row.cel_y)
    return selected, limits


def _units(run: CompletedRun, selected: dict) -> gpd.GeoDataFrame:
    ids = list(selected)
    frames = []
    for start in range(0, len(ids), 500):
        numbers = ",".join(str(int(i)) for i in ids[start : start + 500])
        frames.append(
            read_file(
                run.units_path,
                layer="afvoergebiedaanvoergebied",
                columns=["segment_id", "bron_id"],
                where=f"segment_id IN ({numbers})",
            )
        )
    units = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=frames[0].crs)
    if units.crs != run.network.crs:
        raise ValueError("Afwateringseenheden en netwerk hebben verschillende CRS.")
    return units


@dataclass(frozen=True)
class _CachedArea:
    targets: frozenset[int]
    segments: set[int]
    geometry: BaseGeometry
    coordinates: int


class _WholeAreaCache:
    """Houd grote, volledig bijdragende gebieden tijdelijk beschikbaar."""

    def __init__(self) -> None:
        self.areas: deque[_CachedArea] = deque()
        self.coordinates = 0

    def union(
        self, parts: gpd.GeoDataFrame, selected: dict, targets: frozenset[int]
    ) -> BaseGeometry:
        """Voeg deelgebieden samen en hergebruik een opgenomen bovenstrooms vlak."""
        if len(selected) < _MIN_REUSABLE_SEGMENTS:
            return parts.geometry.union_all()

        segments = set(selected)
        # Alle aanvoerdelen van een al berekend doel blijven geldig als zijn
        # volledige doelsegmenten ook in de huidige netwerkselectie liggen.
        previous = max(
            (area for area in self.areas if area.targets <= segments),
            key=lambda area: len(area.segments),
            default=None,
        )
        merged = None
        if (
            previous is not None
            and 2 * len(previous.segments) >= len(segments)
            and previous.segments <= segments
        ):
            remaining = parts.loc[~parts.segment_id.isin(previous.segments), "geometry"]
            try:
                merged = union_all([previous.geometry, *remaining])
            except GEOSException:
                logger.debug("Voeg de basisvlakken rechtstreeks samen.")
            else:
                logger.debug(
                    "Hergebruik afvoergebied van %d segmenten.", len(previous.segments)
                )
        if merged is None:
            merged = parts.geometry.union_all()
        coordinates = int(get_num_coordinates(merged))
        if 0 < coordinates <= _MAX_CACHED_COORDINATES:
            while self.areas and (
                len(self.areas) >= _MAX_CACHED_AREAS
                or self.coordinates + coordinates > _MAX_CACHED_COORDINATES
            ):
                self.coordinates -= self.areas.popleft().coordinates
            self.areas.append(_CachedArea(targets, segments, merged, coordinates))
            self.coordinates += coordinates
        return merged


def _result(
    run: CompletedRun,
    grid: RunGrid | None,
    group: gpd.GeoDataFrame,
    blocked: set,
    *,
    units: gpd.GeoDataFrame | None = None,
    area_cache: _WholeAreaCache | None = None,
    include_waterways: bool = True,
    include_parts: bool = True,
    include_raster_points: bool = True,
    routing: ScenarioRouting | None = None,
) -> dict:
    goal = group.doel_id.iloc[0]
    selected, limits = goal_paths(run.network, group, blocked, routing)
    lines = run.network.lines(selected, limits)
    parts = (
        _units(run, selected)
        if units is None
        else units.loc[units.segment_id.isin(selected)].copy()
    )
    for identifier, cell in limits.items():
        assert grid is not None
        local = grid.local_area(identifier, cell)
        mask = parts.segment_id.eq(identifier)
        parts.loc[mask, "geometry"] = parts.loc[mask].geometry.intersection(local)
    # A corner/edge contact between a raster patch and a vector unit has no area.
    parts = parts.loc[parts.area.gt(0)].copy()

    def polygons(geom):
        merged = union_all(
            [p for p in get_parts(geom) if p.geom_type in ("Polygon", "MultiPolygon")]
        )
        return MultiPolygon(get_parts(merged))

    if units is None or limits:
        parts.geometry = parts.geometry.map(polygons)
    boundary = run.coverage.boundary
    crossing = lines.loc[lines.intersects(boundary) | ~lines.within(run.coverage)]
    edge_parts = parts.loc[parts.intersects(boundary)]
    locations = []
    if include_waterways or include_parts:
        for row in pd.concat([crossing, edge_parts], ignore_index=True).itertuples():
            inter = row.geometry.intersection(boundary)
            for part in get_parts(inter):
                if not part.is_empty:
                    locations.append(
                        {
                            "segment_id": row.segment_id,
                            "geometry": part.representative_point(),
                        }
                    )
    edge = locations or len(crossing) or len(edge_parts)
    status = "mogelijk onvolledig" if edge else "volledig"
    if area_cache is not None and not limits:
        merged = area_cache.union(parts, selected, frozenset(group.segment_id))
    else:
        merged = parts.geometry.union_all()
    outline = MultiPolygon(get_parts(merged))
    area = gpd.GeoDataFrame(
        {"status": [status]}, geometry=[outline], crs=run.network.crs
    )
    for field in GOAL_SOURCE_IDS:
        values = group[field].dropna().unique()
        area[field] = pd.array(
            [values[0] if len(values) == 1 else None], dtype="string"
        )
    frames = {"afvoergebied": area}
    if include_waterways:
        frames["waterlopen"] = lines
    if include_parts:
        frames["bijdragen"] = parts
    if include_raster_points and "cel_x" in group:
        frames["doelcellen"] = raster_goal_points(group)
    if locations:
        frames["dekkingsgrens"] = gpd.GeoDataFrame(
            locations, geometry="geometry", crs=group.crs
        )
    return {name: frame.assign(doel_id=goal) for name, frame in frames.items()}


def analyze(
    run_path: Path,
    goals_path: Path,
    classifications: Path | None = None,
    output: Path | None = None,
    *,
    inherit_classifications: bool = True,
    areas_only: bool = False,
    classification_layer: str | None = None,
    classification_field: str | None = None,
    selected: str | None = None,
    distribution: Path | None = None,
) -> Path:
    """Write the selected goals, drainage areas and inputs to a new GeoPackage.

    Without an explicit scenario or classification source, use the historical
    classifications stored in the run folder when ``inherit_classifications``
    is true.
    """
    started = monotonic()
    run = CompletedRun(run_path, vector_only=selected is not None)
    output = output or goals_path.with_name(f"bovenstrooms-{uuid4().hex[:12]}.gpkg")
    if output.suffix.lower() != ".gpkg" or output.exists():
        raise ValueError(f"Kies een nieuw uitvoer-GeoPackage: {output}")
    points, blocked, routing = area_routing(
        run,
        selected,
        distribution,
        classifications,
        inherit=inherit_classifications,
        layer=classification_layer,
        field=classification_field,
    )
    logger.info("Bereid de doelcellen voor.")
    goals = read_goals(goals_path)
    if not run.path.is_file():
        goals = resolve_goals(run, goals)
    elif (
        not {"segment_id", "heel_segment"} <= set(goals)
        or not goals.heel_segment.eq(True).all()
    ):
        raise ValueError(
            "Gebruik bij een los model doelen die aan volledige segmenten gekoppeld zijn."
        )
    if run.path.is_file():
        for field in GOAL_SOURCE_IDS:
            if field not in goals:
                goals[field] = None
    return calculate_areas(
        run,
        goals,
        points,
        blocked,
        output,
        include_waterways=not areas_only,
        include_parts=not areas_only,
        started=started,
        routing=routing,
    )


def read_analysis_classifications(
    run: CompletedRun,
    classifications: Path | None,
    *,
    inherit: bool = True,
    layer: str | None = None,
    field: str | None = None,
    saved_scenario_input: bool = False,
) -> tuple[gpd.GeoDataFrame | None, set[tuple[int, int]]]:
    """Lees de inlaten en gebruik bestaande passages voor eigen scenario-invoer."""
    custom_classification = layer is not None or field is not None
    if custom_classification and classifications is None:
        raise ValueError(
            "Gebruik --classificatielaag of --classificatieveld samen met --inlaten."
        )
    blocked: set[tuple[int, int]] = set()
    points = None
    if classifications is not None:
        if not classifications.is_file():
            raise ValueError(f"Het GeoPackage bestaat niet: {classifications}")
        if layer is None:
            available = {
                name.casefold(): name for name, kind in list_layers(classifications)
            }
            layer = available.get(CLASS_LAYER) or available.get(
                MANAGEMENT_POINTS_LAYER, CLASS_LAYER
            )
        field = "classificatie" if field is None else field
        if saved_scenario_input and not custom_classification and layer == CLASS_LAYER:
            points, blocked = lees_opgeslagen_classificaties(run, classifications)
        else:
            try:
                rows = lees_classificaties(
                    classifications,
                    layer,
                    field,
                    require_recognized=(layer.casefold(), field.casefold())
                    not in {
                        (CLASS_LAYER, "classificatie"),
                        (MANAGEMENT_POINTS_LAYER, "classificatie"),
                    },
                )
            except ValueError as error:
                if not isinstance(error.__cause__, DataLayerError):
                    raise
                names = ", ".join(
                    name
                    for name, kind in list_layers(classifications)
                    if kind and (kind.startswith("Point") or kind == "Unknown")
                )
                if not names:
                    raise ValueError(
                        f"{classifications.name} bevat geen puntenlagen."
                    ) from error
                raise ValueError(
                    f"Kan puntenlaag '{layer}' in {classifications.name} niet openen. "
                    f"Beschikbare puntenlagen: {names}. Kies een laag met --classificatielaag."
                ) from error
            points, blocked = assess(run, rows)
        logger.info(
            "Inlaten uit %s (laag %s, veld %s). Afgesloten passages: %d.",
            classifications,
            layer,
            field,
            len(blocked),
        )
    elif inherit:
        points, blocked = basisclassificaties(run)
        if points is None:
            logger.info("Geen inlaten opgeslagen in de basisrun.")
        else:
            logger.info(
                "Inlaten uit de basisrun. Afgesloten passages: %d.", len(blocked)
            )
    else:
        logger.info("Inlaten uit de basisrun overgeslagen.")
    if points is not None and not points.empty:
        count = int(points.koppelstatus.isin(["te beoordelen", "overgeslagen"]).sum())
        if count:
            logger.warning(
                "%d classificatiepunten niet toegepast. Zie beoordelingsreden in de resultaatlaag.",
                count,
            )
    return points, blocked


def area_routing(
    run: CompletedRun,
    selection: str | None,
    distribution: Path | None,
    classifications: Path | None,
    *,
    inherit: bool = True,
    layer: str | None = None,
    field: str | None = None,
    saved_scenario_input: bool = False,
) -> tuple[gpd.GeoDataFrame | None, set[tuple[int, int]], ScenarioRouting | None]:
    """Kies één scenarionetwerk of lees een historische classificatieopdracht."""
    vispassages = run.model.vispassages if run.model is not None else None
    if selection is not None:
        if (
            classifications is not None
            or not inherit
            or layer is not None
            or field is not None
        ):
            raise ValueError(
                "Gebruik de gekozen scenarioregels zonder losse inlaatopties."
            )
        routing = area_scenario(
            run.network, vispassages, selection, distribution, run.tolerance
        )
        return None, routing.blocked, routing
    if distribution is not None:
        raise ValueError("Kies een scenario bij de waterverdeling.")
    points, blocked = read_analysis_classifications(
        run,
        classifications,
        inherit=inherit and run.path.is_dir(),
        layer=layer,
        field=field,
        saved_scenario_input=saved_scenario_input,
    )
    if run.model is None:
        return points, blocked, None

    # Gebruik beide sluitingen bij de selectie van bijdragende segmenten.
    routing = area_scenario(run.network, vispassages, "alles_open", None, run.tolerance)
    routing = replace(routing, blocked=routing.blocked | blocked)
    return points, routing.blocked, routing


def calculate_areas(
    run: CompletedRun,
    goals: gpd.GeoDataFrame,
    points: gpd.GeoDataFrame | None,
    blocked: set[tuple[int, int]],
    output: Path,
    *,
    include_waterways: bool = False,
    include_parts: bool = False,
    started: float | None = None,
    scenario_result: bool = False,
    routing: ScenarioRouting | None = None,
) -> Path:
    """Bereken afvoergebieden en gebruik bij scenario-uitvoer de aparte controlekaart."""
    if output.suffix.lower() != ".gpkg" or output.exists():
        raise ValueError(f"Kies een nieuw uitvoer-GeoPackage: {output}")
    if started is None:
        started = monotonic()
    units = None
    area_cache = None
    if not include_parts:
        area_cache = _WholeAreaCache()
        units = read_file(
            run.units_path, layer="afvoergebiedaanvoergebied", columns=["segment_id"]
        )
        if units.crs != run.network.crs:
            raise ValueError("Afwateringseenheden en netwerk hebben verschillende CRS.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp, ExitStack() as stack:
        grid = None if goals.heel_segment.all() else stack.enter_context(RunGrid(run))
        target = Path(temp) / "analyse.gpkg"
        goals.to_file(target, layer="doelen", index=False)
        write_scenario_decisions(target, routing)
        if points is not None and not scenario_result:
            points.to_file(target, layer=CLASS_LAYER, index=False)
        if points is not None and scenario_result and not points.empty:
            inlets = points.loc[
                points.classificatie.eq("Inlaat") & points.koppelstatus.eq("gekoppeld")
            ]
            applied = inlets.passages.map(
                lambda passages: any(
                    tuple(edge) in blocked for edge in json.loads(passages)
                )
            ).astype(bool)
            if applied.any():
                inlets.loc[applied].to_file(
                    target, layer=APPLIED_INLETS_LAYER, index=False
                )
        pending: dict[str, list[gpd.GeoDataFrame]] = {}
        created = set()
        groups = goals.groupby("doel_id", sort=False)
        total = groups.ngroups
        area_started = monotonic()
        logger.info(
            "0/%d doelen verwerkt. Verstreken %s. Resterende tijd volgt.",
            total,
            timedelta(seconds=int(area_started - started)),
        )
        next_report = area_started + 15
        for position, (goal, group) in enumerate(groups, start=1):
            logger.debug("Bepaal potentieel bovenstrooms afvoergebied voor %s", goal)
            result = _result(
                run,
                grid,
                group,
                blocked,
                units=units,
                area_cache=area_cache,
                include_waterways=include_waterways,
                include_parts=include_parts,
                include_raster_points=not scenario_result,
                routing=routing,
            )
            for name, frame in result.items():
                pending.setdefault(name, []).append(frame)
            now = monotonic()
            if position < total and (position == 5 or now >= next_report):
                elapsed = timedelta(seconds=int(now - started))
                remaining = "Resterende tijd volgt."
                if position >= 5:
                    seconds_per_goal = (now - area_started) / position
                    estimate = timedelta(
                        seconds=round(seconds_per_goal * (total - position))
                    )
                    remaining = f"Geschat resterend {estimate}."
                logger.info(
                    "%d/%d doelen verwerkt. Verstreken %s. %s",
                    position,
                    total,
                    elapsed,
                    remaining,
                )
                next_report = now + 15
            if (
                not (include_waterways or include_parts)
                and position % 32
                and position < total
            ):
                continue
            for name, frames in pending.items():
                frame = (
                    frames[0]
                    if len(frames) == 1
                    else pd.concat(frames, ignore_index=True)
                )
                frame.to_file(
                    target,
                    layer=name,
                    index=False,
                    mode="a" if name in created else "w",
                )
                created.add(name)
            pending.clear()
        index_area_results(target)
        # A concurrent run must never overwrite an existing analysis.
        if os.name == "nt":
            target.rename(output)
        else:
            os.link(target, output)
    elapsed = timedelta(seconds=int(monotonic() - started))
    logger.info("Analyse klaar. %d doelen verwerkt in %s.", total, elapsed)
    return output
