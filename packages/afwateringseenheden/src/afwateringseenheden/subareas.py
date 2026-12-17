"""Bepaal voor elk volledig segment de eerstvolgende afwateringspunten."""

import json
import os
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import geopandas as gpd
import pandas as pd
import pyogrio
from shapely import get_parts, union_all
from shapely.geometry import MultiLineString, MultiPolygon
from shapely.geometry.base import BaseGeometry
from waterlagen._geopandas import read_file
from waterlagen.logger import get_logger

from .area_sets import _Goal, _point_goal, weir_goals
from .extra_goals import ExtraGoals, read_extra_goals
from .lines import POSITION_TOLERANCE
from .management_input import text
from .model import MODEL_FILENAME, UNITS_LAYER
from .scenario_routing import model_vispassages
from .specific_discharge import _groups, downstream
from .upstream_network import CompletedRun, DrainageNetwork
from .upstream_scenario import ALL_WEIRS

logger = get_logger(__name__)
SUBAREAS = "afwateringsdeelgebieden"
SUBAREA_FILE = f"{SUBAREAS}.gpkg"
POINTS = "afwateringspunten"
WATERWAY_MEMBERSHIP = "deelgebied_waterlopen"
CONTROL_FILE = "controle.gpkg"
CONTROL_LAYERS = {
    "gesloten_lussen": "MultiLineString",
    "gedeelde_deelgebieden": "MultiPolygon",
    "ongekoppelde_punten": "Point",
    "verschoven_punten": "Point",
    "dubbele_punten": "Point",
    "overlappende_deelgebieden": "MultiPolygon",
}


def calculate_subareas(
    basis: Path,
    source: str | Path = ALL_WEIRS,
    *,
    layer: str | None = None,
    output: Path | None = None,
) -> Path:
    """Bundel afwateringseenheden met dezelfde eerstvolgende afwateringspunten.

    Parameters
    ----------
    basis : pathlib.Path
        Zelfstandig model of de map waarin het staat.
    source : str or pathlib.Path
        Alle gekoppelde stuwen ('alle-stuwen') of een GeoPackage met punten.
    layer : str, optional
        Puntenlaag bij meerdere lagen in het GeoPackage.
    output : pathlib.Path, optional
        Nieuw resultaatbestand. Schrijf controle.gpkg in dezelfde map.

    Returns
    -------
    pathlib.Path
        GeoPackage met deelgebieden, punten en gekoppelde waterloopsegmenten.

    Raises
    ------
    ValueError
        Bij ongeldige invoer of een bestaand uitvoerbestand.
    """
    model = basis / MODEL_FILENAME if basis.is_dir() else basis
    output = output or model.parent / SUBAREAS / SUBAREA_FILE
    control = output.with_name(CONTROL_FILE)
    if output.suffix.lower() != ".gpkg" or output.name.casefold() == CONTROL_FILE:
        raise ValueError(f"Kies een nieuw uitvoer-GeoPackage: {output}")
    for path in (output, control):
        if path.exists() or path.is_symlink():
            raise ValueError(f"Kies een nieuw uitvoer-GeoPackage: {path}")
    if source == ALL_WEIRS and layer is not None:
        raise ValueError("Gebruik --puntenlaag alleen bij een eigen puntenbestand.")

    run = CompletedRun(model, vector_only=True, keep_endpoint_nodes=source != ALL_WEIRS)
    assert run.model is not None
    if source == ALL_WEIRS:
        points = [
            _Point(
                goal,
                goal.structure_code or goal.identifier,
                "stuw",
                goal.source_id or ALL_WEIRS,
            )
            for goal in weir_goals(run.model)
        ]
    else:
        points = link_points(
            run.network, read_points(Path(source), layer, area=run.model.coverage)
        )

    # Volg de fysieke doorgangen van Alles open, zonder een scenario aan te maken.
    graph = downstream(run.network)
    blocked, _ = model_vispassages(run.model.vispassages, set(), run.network.crs)
    for start, end in blocked:
        graph[start].discard(end)
    logger.info("Bereken deelgebieden voor %d afwateringspunten.", len(points))
    findings: dict[str, list[dict]] = defaultdict(list)
    stops = _point_stops(points, findings)
    receivers, upper, loops = _first_points(graph, stops)
    # Een beginknoop heeft geen aanvoersegment dat als stop kan dienen.
    # Hij begrenst wél het eerstvolgende deelgebied op iedere uitgaande tak.
    for point in points:
        for segment in point.goal.source_segments:
            upper[receivers[segment]].add(point.identifier)
    for loop in loops:
        findings["gesloten_lussen"].append(
            {
                "melding": "Vanuit deze lus is geen afwateringspunt bereikbaar.",
                "geometry": MultiLineString(
                    run.network.segments.loc[loop].geometry.tolist()
                ),
            }
        )

    units = read_file(run.units_path, layer=UNITS_LAYER, columns=["segment_id"])
    areas, locations, waterways = _layers(units, points, receivers, upper, findings)
    output.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        staged = Path(temp) / output.name
        checks = Path(temp) / CONTROL_FILE
        _write_layers(staged, checks, areas, locations, waterways, findings)
        # Publiceer alleen gesloten bestanden. Bescherm ook nieuw verschenen uitvoer.
        _publish_new(checks, control)
        try:
            _publish_new(staged, output)
        except OSError:
            control.unlink()
            raise
    logger.info("%d afwateringsdeelgebieden opgeslagen in %s.", len(areas), output)
    return output


def _publish_new(staged: Path, target: Path) -> None:
    if os.name == "nt":
        staged.rename(target)
    else:
        target.hardlink_to(staged)


@dataclass
class _Point:
    goal: _Goal
    code: str
    kind: str
    source: str
    identifier: str = ""

    def warning(self) -> str | None:
        """Geef dezelfde koppelmelding op de kaart en in de Runmaker."""
        if self.goal.finding:
            return f"Punt {self.code}: {self.goal.finding}"
        if (
            self.goal.node is not None
            and self.goal.original.distance(self.goal.node) > POSITION_TOLERANCE
        ):
            distance = self.goal.along_line or 0
            if distance <= POSITION_TOLERANCE:
                offset = self.goal.original.distance(self.goal.node)
                return f"Punt {self.code} ligt {offset:g} m naast de knoop. Verschuiving langs de waterloop: 0 m."
            return f"Punt {self.code} is {distance:g} m langs de waterloop verschoven."
        return None


def read_points(
    source: Path, layer: str | None, *, area: BaseGeometry | None = None
) -> ExtraGoals:
    """Lees ook de kenmerken die de afwateringspunten op de kaart benoemen."""
    return read_extra_goals(
        source,
        layer,
        layer_option="--puntenlaag",
        attributes=("code", "punt_id", "type", "objecttype"),
        area=area,
    )


def link_points(network: DrainageNetwork, source: ExtraGoals) -> list[_Point]:
    """Koppel eigen punten op dezelfde manier als voor volledige gebieden."""
    points = []
    for fid, row in source.points.to_crs(network.crs).iterrows():
        goal = _point_goal(network, int(fid), row.geometry)
        code = text(row.get("code")) or text(row.get("punt_id")) or goal.identifier
        kind = text(row.get("type")) or text(row.get("objecttype")) or "punt"
        points.append(_Point(goal, code, kind, "puntenbestand"))
    return points


def _point_stops(
    points: list[_Point], findings: dict[str, list[dict]]
) -> dict[int, set[str]]:
    # Een niet-unieke code moet op de kaart toch één punt identificeren.
    identifiers = set()
    nodes = defaultdict(list)
    stops = defaultdict(set)
    for point in points:
        goal = point.goal
        identifier = (
            point.code if point.code and "," not in point.code else goal.identifier
        )
        if identifier in identifiers:
            identifier = goal.identifier
        while identifier in identifiers:
            identifier += "-2"
        identifiers.add(identifier)
        point.identifier = identifier
        message = point.warning()
        if message:
            layer = "ongekoppelde_punten" if goal.finding else "verschoven_punten"
            findings[layer].append(
                {
                    "punt_id": identifier,
                    "melding": message,
                    "afstand_waterloop_m": goal.line_distance,
                    "langs_waterloop_m": goal.along_line,
                    "gekozen_x": goal.node.x if goal.node else None,
                    "gekozen_y": goal.node.y if goal.node else None,
                    "geometry": goal.original,
                }
            )
        if goal.node is None:
            continue
        nodes[goal.node, goal.segments, goal.source_segments].append(identifier)
        for segment in goal.segments:
            stops[segment].add(identifier)
    for (node, _, _), names in nodes.items():
        if len(names) > 1:
            findings["dubbele_punten"].append(
                {
                    "melding": f"Punten {', '.join(names)} liggen op dezelfde netwerkknoop.",
                    "geometry": node,
                }
            )
    return stops


def _first_points(
    graph: dict[int, set[int]], stops: dict[int, set[str]]
) -> tuple[
    dict[int, tuple[str, ...]], dict[tuple[str, ...], set[str]], list[list[int]]
]:
    """Geef elke tak alle bereikbare eerste punten, ongeacht debiet of routelengte."""
    # Knip de doorgang ná het doel. Kosaraju levert de lussen en losse segmenten
    # in stroomafwaartse volgorde. Bij teruglopen zijn alle uitgangen al bekend.
    cut = {
        segment: set() if segment in stops else targets
        for segment, targets in graph.items()
    }
    receivers: dict[int, tuple[str, ...]] = {}
    loops = []
    for group in reversed(_groups(cut)):
        first: set[str] = set()
        for segment in group:
            first.update(stops.get(segment, ()))
            for target in cut[segment]:
                first.update(receivers.get(target, ()))
        names = tuple(sorted(first))
        if not names and (len(group) > 1 or group[0] in cut[group[0]]):
            loops.append(group)
        for segment in group:
            receivers[segment] = names

    upper: dict[tuple[str, ...], set[str]] = defaultdict(set)
    for segment, names_at_node in stops.items():
        for target in graph[segment]:
            upper[receivers[target]].update(names_at_node)
    return receivers, upper, loops


def _layers(
    units: gpd.GeoDataFrame,
    points: list[_Point],
    receivers: dict[int, tuple[str, ...]],
    upper: dict[tuple[str, ...], set[str]],
    findings: dict[str, list[dict]],
) -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame, pd.DataFrame]:
    # Bundel de eenheden slechts één keer, ook wanneer meerdere punten ze delen.
    groups = defaultdict(list)
    for row in units.itertuples():
        if names := receivers[row.segment_id]:
            groups[names].append(row.geometry)

    memberships = defaultdict(list)
    areas = []
    group_ids = {names: index for index, names in enumerate(sorted(groups), start=1)}
    for names, index in group_ids.items():
        polygon = MultiPolygon(get_parts(union_all(groups[names])))
        hectares = polygon.area / 10_000
        areas.append(
            (
                index,
                hectares,
                ", ".join(sorted(upper[names])) or None,
                ", ".join(names),
                polygon,
            )
        )
        for name in names:
            memberships[name].append((index, hectares))
        if len(names) > 1:
            findings["gedeelde_deelgebieden"].append(
                {
                    "deelgebied_id": index,
                    "melding": f"Dit gebied watert af via {', '.join(names)}.",
                    "geometry": polygon,
                }
            )

    locations = []
    for point in points:
        if point.goal.node is None:
            continue
        parts = memberships[point.identifier]
        locations.append(
            (
                point.identifier,
                point.code,
                point.kind,
                point.source,
                ", ".join(str(number) for number, _ in parts),
                sum((size for _, size in parts), 0.0),
                json.dumps(list(map(int, point.goal.segments))),
                point.goal.node,
            )
        )
    polygons = gpd.GeoDataFrame(
        areas,
        columns=[
            "deelgebied_id",
            "oppervlakte_ha",
            "bovenstroomse_punten",
            "benedenstroomse_punten",
            "geometry",
        ],
        geometry="geometry",
        crs=units.crs,
    ).astype({"deelgebied_id": "int64", "oppervlakte_ha": "float64"})
    nodes = gpd.GeoDataFrame(
        locations,
        columns=[
            "punt_id",
            "code",
            "type",
            "bron",
            "deelgebied_ids",
            "oppervlakte_ha",
            "aanvoersegmenten",
            "geometry",
        ],
        geometry="geometry",
        crs=units.crs,
    ).astype({"oppervlakte_ha": "float64"})
    # Ook segmenten zonder afwateringseenheid kunnen water door een deelgebied voeren.
    waterways = pd.DataFrame(
        (
            (segment, group_ids[names])
            for segment, names in sorted(receivers.items())
            if names in group_ids
        ),
        columns=["segment_id", "deelgebied_id"],
        dtype="int64",
    )
    return polygons, nodes, waterways


def _overlaps(areas: gpd.GeoDataFrame) -> list[dict]:
    findings = []
    left, right = areas.sindex.query(areas.geometry, predicate="intersects")
    for a, b in zip(left, right, strict=True):
        if a >= b:
            continue
        # Een gedeelde grens telt niet mee. Bereken alleen echte overlapvlakken.
        first, second = areas.geometry.iat[a], areas.geometry.iat[b]
        if not first.relate_pattern(second, "T********"):
            continue
        intersection = first.intersection(second)
        if intersection.area > 0:
            size = intersection.area / 10_000
            message = (
                f"Deelgebieden {areas.deelgebied_id.iat[a]} en {areas.deelgebied_id.iat[b]} "
                f"overlappen elkaar met {size:g} ha."
            )
            logger.error("Rekenfout: %s", message)
            polygons = [
                part for part in get_parts(intersection) if part.geom_type == "Polygon"
            ]
            findings.append({"melding": message, "geometry": MultiPolygon(polygons)})
    return findings


def _write_layers(
    path: Path,
    control: Path,
    areas: gpd.GeoDataFrame,
    locations: gpd.GeoDataFrame,
    waterways: pd.DataFrame,
    findings: dict[str, list[dict]],
) -> None:
    pyogrio.write_dataframe(areas, path, layer=SUBAREAS, geometry_type="MultiPolygon")
    pyogrio.write_dataframe(locations, path, layer=POINTS, geometry_type="Point")
    pyogrio.write_dataframe(waterways, path, layer=WATERWAY_MEMBERSHIP)
    findings["overlappende_deelgebieden"] = _overlaps(areas)
    for layer, kind in CONTROL_LAYERS.items():
        rows = findings[layer]
        fields = ["melding", "geometry"]
        if layer in {"ongekoppelde_punten", "verschoven_punten"}:
            fields += [
                "punt_id",
                "afstand_waterloop_m",
                "langs_waterloop_m",
                "gekozen_x",
                "gekozen_y",
            ]
        if layer == "gedeelde_deelgebieden":
            fields.append("deelgebied_id")
        frame = gpd.GeoDataFrame(
            rows, columns=fields, geometry="geometry", crs=areas.crs
        )
        pyogrio.write_dataframe(frame, control, layer=layer, geometry_type=kind)
        if rows:
            logger.info("Controle %s: %d.", layer, len(rows))
