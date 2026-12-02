"""Calculate potential upstream drainage areas on an existing production."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import geopandas as gpd
import pandas as pd
from shapely import get_parts, union_all
from shapely.geometry import MultiPolygon, Point

from waterlagen._geopandas import read_file
from waterlagen.logger import get_logger

from .classificatiebron import CLASS_LAYER
from .upstream_classes import assess, basisclassificaties, incoming_segments, structures
from .upstream_network import CompletedRun, DrainageNetwork
from .upstream_raster import NoTargetCell, RunGrid

logger = get_logger(__name__)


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
            whole = str(row.get("heel_segment", "")).lower() in {"true", "1", "1.0"}
            if pd.notna(segment):
                ids = [int(segment)]
                if click is None or click.is_empty:
                    whole = True
            elif pd.notna(row.get("nen3610id")):
                if objects is None:
                    objects = structures(run)
                matches = objects[objects.nen3610id.eq(row.nen3610id)]
                if len(matches) != 1:
                    raise ValueError(f"{goal}: geen eenduidig HyDAMO-object.")
                obj = matches.iloc[0]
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
                    obj = objects.loc[objects.nen3610id.eq(row.nen3610id)]
                    if len(obj) != 1 or identifier not in incoming_segments(
                        run, obj.iloc[0]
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
    if result.duplicated(["doel_id", "segment_id"]).any():
        raise ValueError("Dubbel doelsegment binnen dezelfde doel_id.")
    return result


def goal_paths(
    network: DrainageNetwork,
    group: gpd.GeoDataFrame,
    blocked: set[tuple[int, int]],
) -> tuple[dict[int, int | None], dict[int, Point]]:
    """Select the union of open routes and keep only effective target-cell limits."""
    targets = group.segment_id.tolist()
    selected = network.select(targets, blocked)
    limits = {}
    for row in group.itertuples():
        if row.heel_segment:
            continue
        others = [target for target in targets if target != row.segment_id]
        if others and row.segment_id in network.select(others, blocked):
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


def _result(
    run: CompletedRun, grid: RunGrid, group: gpd.GeoDataFrame, blocked: set
) -> dict:
    goal = group.doel_id.iloc[0]
    selected, limits = goal_paths(run.network, group, blocked)
    lines = run.network.lines(selected, limits)
    parts = _units(run, selected)
    for identifier, cell in limits.items():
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

    parts.geometry = parts.geometry.map(polygons)
    boundary = run.coverage.boundary
    crossing = lines.loc[lines.intersects(boundary) | ~lines.within(run.coverage)]
    edge_parts = parts.loc[parts.intersects(boundary)]
    locations = []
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
    status = "mogelijk onvolledig" if locations or len(crossing) else "volledig"
    outline = MultiPolygon(get_parts(parts.geometry.union_all()))
    area = gpd.GeoDataFrame(
        {"status": [status]}, geometry=[outline], crs=run.network.crs
    )
    cells = group.dropna(subset=["cel_x", "cel_y"]).copy()
    cells = cells.set_geometry(
        gpd.points_from_xy(cells.cel_x, cells.cel_y, crs=group.crs)
    )
    frames = {
        "afvoergebied": area,
        "waterlopen": lines,
        "bijdragen": parts,
        "doelcellen": cells,
    }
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
) -> Path:
    """Write all selected goals and reproducible analysis inputs to a new GeoPackage."""
    run = CompletedRun(run_path)
    output = output or goals_path.with_name(f"bovenstrooms-{uuid4().hex[:12]}.gpkg")
    if output.suffix.lower() != ".gpkg" or output.exists():
        raise ValueError(f"Kies een nieuw uitvoer-GeoPackage: {output}")
    goals = resolve_goals(run, read_file(goals_path, layer="doelen"))
    blocked: set[tuple[int, int]] = set()
    points = None
    if classifications is not None:
        points, blocked = assess(run, read_file(classifications, layer=CLASS_LAYER))
    elif inherit_classifications:
        points, blocked = basisclassificaties(run)
    if points is not None and not points.empty:
        count = int(points.koppelstatus.isin(["te beoordelen", "overgeslagen"]).sum())
        if count:
            logger.warning(
                "%d classificatiepunten niet toegepast. Zie beoordelingsreden in de resultaatlaag.",
                count,
            )
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp, RunGrid(run) as grid:
        target = Path(temp) / "analyse.gpkg"
        # Save the original clicks, resolved network choices and effective classifications.
        goals.to_file(target, layer="doelen", index=False)
        if points is not None:
            points.to_file(target, layer="kunstwerkclassificaties", index=False)
        created = set()
        for goal, group in goals.groupby("doel_id", sort=False):
            logger.info("Bepaal potentieel bovenstrooms afvoergebied voor %s", goal)
            for name, frame in _result(run, grid, group, blocked).items():
                frame.to_file(
                    target,
                    layer=name,
                    index=False,
                    mode="a" if name in created else "w",
                )
                created.add(name)
        # A concurrent run must never overwrite an existing analysis.
        if os.name == "nt":
            target.rename(output)
        else:
            os.link(target, output)
    return output
