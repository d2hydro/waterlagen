"""Bereken afwateringsgebieden uit volledige eenheden van een zelfstandig model."""

import json
import os
from collections import defaultdict
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from tempfile import TemporaryDirectory

import geopandas as gpd
import pandas as pd
import pyogrio
from pyproj import CRS
from shapely import get_num_coordinates, get_parts, union_all
from shapely.errors import GEOSException
from shapely.geometry import MultiPolygon, Point
from shapely.geometry.base import BaseGeometry
from waterlagen._geopandas import read_file
from waterlagen._production import validate_run_options
from waterlagen.logger import get_logger

from .extra_goals import EXTRA_GOAL_DISTANCE_M, read_extra_goals
from .lines import POSITION_TOLERANCE
from .model import MODEL_FILENAME, UNITS_LAYER, DrainageModel
from .scenario_routing import (
    ScenarioRouting,
    area_scenario,
    scenario_decisions,
    write_scenario_decisions,
)
from .upstream_area_index import index_area_results
from .upstream_network import CompletedRun, DrainageNetwork, DrainageNode
from .upstream_scenario import ALL_WEIRS

logger = get_logger(__name__)
AREA_DIRECTORY = "afwateringsgebieden"


@dataclass(frozen=True)
class _Goal:
    identifier: str
    name: str
    original: Point
    node: Point | None
    segments: tuple[int, ...] = ()
    along_line: float | None = None
    line_distance: float | None = None
    source_id: str | None = None
    structure_code: str | None = None
    finding: str | None = None
    source_segments: tuple[int, ...] = ()


def calculate_area_set(
    basis: Path,
    source: str | Path,
    scenario: str,
    name: str,
    *,
    layer: str | None = None,
    distribution: Path | None = None,
    output: Path | None = None,
    include_waterways: bool = False,
    include_parts: bool = False,
) -> Path:
    """Schrijf gebieden, doelkoppelingen en controles voor één gekozen scenario.

    Parameters
    ----------
    basis : pathlib.Path
        Zelfstandig GeoPackage of map waarin het model staat.
    source : str or pathlib.Path
        Gekoppelde stuwen (`alle-stuwen`) of een eigen GeoPackage met punten.
    scenario : str
        Scenariocode of ID uit de waterverdeling.
    name : str
        Setnaam voor het bestand en de metadata.
    layer : str, optional
        Naam van de gekozen puntenlaag.
    distribution : pathlib.Path, optional
        GeoPackage met waterverdeling.
    output : pathlib.Path, optional
        Nieuw uitvoerbestand. Standaard `afwateringsgebieden/<setnaam>.gpkg`
        naast het model.
    include_waterways, include_parts : bool, optional
        Voeg afzonderlijke bijdragende waterlopen en vlakken per doel toe.

    Returns
    -------
    pathlib.Path
        Pad naar het GeoPackage van de set.
    """
    validate_run_options(name, resume=False, overwrite=False)
    if not scenario:
        raise ValueError(f"{name}: kies een scenario voor de set.")
    model_path = basis / MODEL_FILENAME if basis.is_dir() else basis
    output = output or model_path.parent / AREA_DIRECTORY / f"{name}.gpkg"
    if output.suffix.casefold() != ".gpkg" or output.exists() or output.is_symlink():
        raise ValueError(f"Kies een nieuw uitvoer-GeoPackage: {output}")
    started = perf_counter()
    run = CompletedRun(
        model_path, vector_only=True, keep_endpoint_nodes=source != ALL_WEIRS
    )
    if launch := os.environ.get("WATERLAGEN_AREA_START"):
        logger.info(
            "Opstarten %.2f s, model laden %.2f s.",
            started - float(launch),
            perf_counter() - started,
        )
    assert run.model is not None
    routing = area_scenario(
        run.network, run.model.vispassages, scenario, distribution, run.tolerance
    )
    if source == ALL_WEIRS:
        if layer is not None:
            raise ValueError(
                "Gebruik --puntenlaag bij een GeoPackage met eigen punten."
            )
        goals = weir_goals(run.model)
    else:
        points = read_extra_goals(
            Path(source), layer, layer_option="--puntenlaag", area=run.model.coverage
        )
        layer = points.layer
        source = points.path
        goals = [
            _point_goal(run.network, int(fid), point)
            for fid, point in points.points.to_crs(run.network.crs).geometry.items()
        ]

    logger.info("Bereken set %s (%s) voor %d doelen.", name, scenario, len(goals))
    metadata = {
        "setnaam": name,
        "scenario": scenario,
        "bronrun": run.identity,
        "doelbron": str(source),
        "puntenlaag": layer,
        "waterverdeling": str(distribution) if distribution is not None else None,
        "met_waterlopen": include_waterways,
        "met_deelvlakken": include_parts,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        target = Path(temp) / output.name
        _write_areas(run, routing, goals, target, include_waterways, include_parts)
        write_scenario_decisions(target, routing, include_discharge=False)
        passages = _passage_records(routing)
        if passages:
            data = pd.DataFrame(passages).astype({"waarde": "float64"})
            pyogrio.write_dataframe(data, target, layer="passages")
        pyogrio.write_dataframe(pd.DataFrame([metadata]), target, layer="scenario")
        index_area_results(target)
        # Publish only a closed GeoPackage and protect an existing result.
        if os.name == "nt":
            target.rename(output)
        else:
            output.hardlink_to(target)
    logger.info("Set %s opgeslagen in %s.", name, output)
    return output


def weir_goals(model: DrainageModel) -> list[_Goal]:
    """Gebruik dezelfde gekoppelde stuwen en aanvoersegmenten voor beide kaarten."""
    return [
        _Goal(
            f"stuw-{i}",
            structure.name or structure.code or f"Stuw {i}",
            structure.point,
            structure.point,
            structure.incoming_segments,
            source_id=structure.source_id,
            structure_code=structure.code,
            source_segments=structure.source_segments,
        )
        for i, structure in enumerate(model.linked_structures("stuw"), start=1)
    ]


def _point_goal(network: DrainageNetwork, fid: int, point: Point) -> _Goal:
    identifier, name = f"punt-{fid}", f"Punt {fid}"
    lines = network.segments.geometry
    nearby = lines.iloc[
        lines.sindex.query(point, predicate="dwithin", distance=EXTRA_GOAL_DISTANCE_M)
    ]
    if nearby.empty:
        return _Goal(
            identifier, name, point, None, finding="Geen waterloop binnen 2 m."
        )

    distances = nearby.distance(point)
    line_distance = float(distances.min())
    nearest = nearby.loc[distances - line_distance <= POSITION_TOLERANCE]
    matches = []
    for segment, line in nearest.items():
        position = line.project(point)
        lengths = {"begin": position, "eind": line.length - position}
        along_line = min(lengths.values())
        endpoints = {}
        for side, distance in lengths.items():
            if distance - along_line > POSITION_TOLERANCE:
                continue
            # Equidistant lines only identify one waterloop at a shared node.
            if len(nearest) > 1 and distance > POSITION_TOLERANCE:
                continue
            nodes = network.endpoint_nodes.get((segment, side))
            if not nodes:
                x, y = line.coords[0 if side == "begin" else -1][:2]
                nodes = {
                    DrainageNode(
                        x,
                        y,
                        segment,
                        (segment,) if side == "eind" else (),
                        (segment,) if side == "begin" else (),
                    )
                }
            endpoints.update(dict.fromkeys(nodes, distance))
        matches.append(endpoints)
    common = set.intersection(*(set(ends) for ends in matches))
    if len(common) != 1:
        reason = (
            "Meerdere even nabije waterlopen."
            if len(nearest) > 1
            else "Geen eenduidig dichtstbijzijnd knooppunt."
        )
        return _Goal(
            identifier, name, point, None, line_distance=line_distance, finding=reason
        )
    node = common.pop()
    return _Goal(
        identifier,
        name,
        point,
        Point(node.x, node.y),
        node.incoming,
        min(ends[node] for ends in matches),
        line_distance,
        source_segments=node.source_segments,
    )


# Begrens de gedeelde geometrieën en netwerkselecties per scenario.
_MAX_GOALS = 2048
_MIN_SHARE = 16


@dataclass(frozen=True)
class _AreaLimits:
    workers: int
    segments: int
    waterways: int
    areas: int


def _area_limits() -> _AreaLimits:
    """Houd ruimte over voor de Runmaker, QGIS en andere toepassingen."""
    try:
        from psutil import virtual_memory

        available = virtual_memory().available
    except (ImportError, OSError, NotImplementedError):
        available = 0
    cores = os.cpu_count() or 1
    limit = os.environ.get("WATERLAGEN_AREA_THREADS", "")
    if limit.isdecimal():
        cores = min(cores, max(1, int(limit)))
    if available >= 8 * 1024**3:
        return _AreaLimits(min(8, cores), 3_000_000, 3_000_000, _MAX_GOALS)
    return _AreaLimits(min(4, cores), 700_000, 100_000, 128)


def _merge_units(
    geometries: dict[int, list[BaseGeometry]],
    ids: frozenset[int],
    remaining: frozenset[int],
    upstream: list[Future[BaseGeometry]],
) -> BaseGeometry:
    """Combineer volledige deelverzamelingen met de nog ontbrekende eenheden."""
    # Alle afhankelijke taken staan eerder in de wachtrij en zijn strikte deelverzamelingen.
    pieces = [task.result() for task in upstream]
    try:
        if remaining:
            pieces.append(
                union_all([g for sid in sorted(remaining) for g in geometries[sid]])
            )
        # Voeg de grote, al samengevoegde vlakken als laatste toe.
        pieces.sort(key=get_num_coordinates)
        merged = pieces[0]
        for part in pieces[1:]:
            merged = merged.union(part)
    except GEOSException:
        if not upstream:
            raise
        return union_all([g for sid in sorted(ids) for g in geometries[sid]])
    return merged


def _plan_unions(
    pool: ThreadPoolExecutor,
    geometries: dict[int, list[BaseGeometry]],
    groups: list[frozenset[int]],
) -> dict[frozenset[int], Future[BaseGeometry]]:
    """Plan eerst kleine gebieden. Gebruik nooit een eenheid twee keer binnen één doel."""
    reusable: list[frozenset[int]] = []
    jobs: dict[frozenset[int], Future[BaseGeometry]] = {}
    for ids in sorted(dict.fromkeys(groups), key=len):
        if not ids:
            continue
        remaining = ids
        upstream = []
        for prior in reversed(reusable):
            if len(remaining) < _MIN_SHARE:
                break
            if prior <= remaining:
                upstream.append(jobs[prior])
                remaining = remaining - prior
        jobs[ids] = pool.submit(_merge_units, geometries, ids, remaining, upstream)
        if len(ids) >= _MIN_SHARE:
            reusable.append(ids)
    return jobs


def _goal_areas(
    run: CompletedRun,
    routing: ScenarioRouting,
    goals: list[_Goal],
    units: gpd.GeoDataFrame,
    limits: _AreaLimits,
) -> Iterator[tuple[_Goal, tuple[int, ...], BaseGeometry | None]]:
    """Houd de invoervolgorde aan bij schrijven, ook als grote gebieden later klaar zijn."""
    geometries = defaultdict(list)
    for segment, geometry in units.geometry.items():
        geometries[segment].append(geometry)
    available = set(geometries)
    todo = iter(goals)
    with ThreadPoolExecutor(max_workers=limits.workers) as pool:
        while True:
            batch = []
            count = 0
            for goal in todo:
                selected: tuple[int, ...] = ()
                if goal.segments and not goal.finding:
                    selected = tuple(routing.select(run.network, list(goal.segments)))
                ids = frozenset(available.intersection(selected))
                batch.append((goal, selected, ids))
                count += len(selected)
                if count >= limits.segments or len(batch) >= _MAX_GOALS:
                    break
            if not batch:
                return
            jobs = _plan_unions(pool, geometries, [ids for _, _, ids in batch])
            for goal, selected, ids in batch:
                yield goal, selected, jobs[ids].result() if ids else None
            jobs.clear()


def _edge_controls(
    frame: gpd.GeoDataFrame, coverage: BaseGeometry
) -> dict[int, list[Point]]:
    """Bereken de dekkingscontrole per lijn of vlak maar één keer voor de hele set."""
    boundary = coverage.boundary
    edge = frame.loc[frame.intersects(boundary) | ~frame.covered_by(coverage)]
    controls = defaultdict(list)
    for row in edge.itertuples():
        crossing = row.geometry.intersection(boundary)
        location = row.geometry if crossing.is_empty else crossing
        controls[row.segment_id].append(location.representative_point())
    return controls


def _write_areas(
    run: CompletedRun,
    routing: ScenarioRouting,
    goals: list[_Goal],
    path: Path,
    include_waterways: bool,
    include_parts: bool,
) -> None:
    crs = run.network.crs
    units = read_file(run.units_path, layer=UNITS_LAYER).set_index(
        "segment_id", drop=False
    )
    edge_lines = _edge_controls(run.network.segments, run.coverage)
    edge_parts = _edge_controls(units, run.coverage)
    goal_records = []
    areas = []
    controls = []
    areas_written = False
    lines_written = False
    line_batches = []
    line_count = 0
    parts_written = False
    limits = _area_limits()
    logger.info(
        "Bereken gebieden voor %d doelen met maximaal %d rekenthreads.",
        len(goals),
        limits.workers,
    )
    results = _goal_areas(run, routing, goals, units, limits)
    for i, (goal, selected, merged) in enumerate(results, start=1):
        goal_id = {"doel_id": goal.identifier}
        goal_records.append(
            goal_id
            | {
                "naam": goal.name,
                "origineel_x": goal.original.x,
                "origineel_y": goal.original.y,
                "afstand_m": goal.original.distance(goal.node)
                if goal.node is not None
                else None,
                "afstand_waterloop_m": goal.line_distance,
                "langs_waterloop_m": goal.along_line,
                "aanvoersegmenten": json.dumps(list(map(int, goal.segments))),
                "bron_id": goal.source_id,
                "kunstwerkcode": goal.structure_code,
                "geometry": goal.node,
            }
        )
        if goal.finding:
            controls.append(
                goal_id | {"reden": goal.finding, "geometry": goal.original}
            )
            continue
        part_ids = (
            units.index.intersection(selected) if edge_parts or include_parts else ()
        )

        geometry = None
        status = "volledig"
        if merged is None:
            status = "geen bijdragende eenheden"
            controls.append(goal_id | {"reden": status, "geometry": goal.node})
        else:
            geometry = (
                merged
                if isinstance(merged, MultiPolygon)
                else MultiPolygon(get_parts(merged))
            )
        for ids, checks in ((selected, edge_lines), (part_ids, edge_parts)):
            if not checks:
                continue
            for segment in ids:
                for location in checks.get(segment, ()):
                    status = "mogelijk onvolledig"
                    controls.append(
                        goal_id
                        | {
                            "segment_id": segment,
                            "reden": "Beperkte modeldekking",
                            "geometry": location,
                        }
                    )
        areas.append(goal_id | {"status": status, "geometry": geometry})
        # Alleen deze thread schrijft naar het tijdelijke GeoPackage.
        if len(areas) >= limits.areas:
            _write_area_batch(path, areas, crs, append=areas_written)
            areas.clear()
            areas_written = True
        if include_waterways and selected:
            lines = run.network.lines(dict.fromkeys(selected), {})
            line_batches.append(lines.assign(**goal_id))
            line_count += len(lines)
            if line_count >= limits.waterways:
                _write_lines(path, line_batches, append=lines_written)
                line_batches.clear()
                line_count = 0
                lines_written = True
        if include_parts and len(part_ids):
            parts = units.loc[part_ids]
            pyogrio.write_dataframe(
                parts.assign(**goal_id),
                path,
                layer="bijdragen",
                append=parts_written,
                geometry_type="MultiPolygon",
                promote_to_multi=True,
            )
            parts_written = True
        if i % 100 == 0:
            logger.info("%d/%d doelen verwerkt.", i, len(goals))
    if line_batches:
        _write_lines(path, line_batches, append=lines_written)
        lines_written = True
        line_batches.clear()
    if areas or not areas_written:
        _write_area_batch(path, areas, crs, append=areas_written)
    for layer, records, fields in (
        (
            "doelen",
            goal_records,
            (
                "doel_id",
                "naam",
                "origineel_x",
                "origineel_y",
                "afstand_m",
                "afstand_waterloop_m",
                "langs_waterloop_m",
                "aanvoersegmenten",
                "bron_id",
                "kunstwerkcode",
            ),
        ),
        ("controle", controls, ("doel_id", "segment_id", "reden")),
    ):
        data = gpd.GeoDataFrame(
            records, columns=[*fields, "geometry"], geometry="geometry", crs=crs
        )
        pyogrio.write_dataframe(data, path, layer=layer, geometry_type="Point")
    if include_waterways and not lines_written:
        lines = run.network.lines({}, {}).assign(doel_id=pd.Series(dtype=str))
        pyogrio.write_dataframe(
            lines, path, layer="waterlopen", geometry_type="LineString"
        )
    if include_parts and not parts_written:
        parts = units.iloc[:0].assign(doel_id=pd.Series(dtype=str))
        pyogrio.write_dataframe(
            parts, path, layer="bijdragen", geometry_type="MultiPolygon"
        )


def _write_lines(path: Path, batches: list[gpd.GeoDataFrame], *, append: bool) -> None:
    pyogrio.write_dataframe(
        pd.concat(batches, ignore_index=True),
        path,
        layer="waterlopen",
        use_arrow=pyogrio.__gdal_version__ >= (3, 8, 0),
        append=append,
    )


def _write_area_batch(path: Path, areas: list[dict], crs: CRS, *, append: bool) -> None:
    data = gpd.GeoDataFrame(
        areas, columns=["doel_id", "status", "geometry"], geometry="geometry", crs=crs
    )
    pyogrio.write_dataframe(
        data, path, layer="afvoergebied", geometry_type="MultiPolygon", append=append
    )


def area_routing_identity(routing: ScenarioRouting) -> dict[str, object]:
    """Beschrijf bereikbaarheid en gebiedscontroles voor controle op hergebruik."""
    return {
        "doorgangen": [
            [int(target), sorted(map(int, sources))]
            for target, sources in sorted(routing.area_parents.items())
        ],
        "passages": _passage_records(routing),
        "scenarioregels": scenario_decisions(routing, include_discharge=False).to_json(
            drop_id=True
        ),
        "vispassages": routing.fish.to_json(drop_id=True),
    }


def _passage_records(routing: ScenarioRouting) -> list[dict]:
    """Geef de doorgangen met een regel en hun effect op bereikbaarheid."""
    external = routing.managed.external_supply if routing.managed is not None else {}
    explicit_zero = (
        routing.managed.explicit_zero_passages if routing.managed is not None else set()
    )
    affected = routing.blocked | routing.rules.keys() | external.keys() | explicit_zero
    records = []
    for edge in sorted(affected):
        source, target = edge
        rule = routing.rules.get(edge)
        records.append(
            {
                "van_segment": int(source),
                "naar_segment": int(target),
                "toestand": "open"
                if source in routing.area_parents.get(target, ())
                else "dicht",
                "regel": rule.kind if rule is not None else None,
                "waarde": 0.0 if edge in explicit_zero else None,
            }
        )
    return records
