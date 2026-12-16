"""Publish and open a self-contained afwateringseenheden model."""

import json
import sqlite3
from collections import defaultdict
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

import geopandas as gpd
import pandas as pd
import pyogrio
from pyproj import CRS
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry
from waterlagen._crs import format_crs, read_layer_crs_info, same_crs
from waterlagen._geopackage import write_geopackage_layer
from waterlagen._geopandas import read_file
from waterlagen.settings import settings

from .duikers import _decode_culvert_ids, _read_hydamo_culvert_codes
from .lines import connection_end_sides

if TYPE_CHECKING:
    from .upstream_network import DrainageNetwork

MODEL_FILENAME = "afwateringseenheden.gpkg"
MODEL_VERSION = 1
UNITS_LAYER = "afvoergebiedaanvoergebied"
SEGMENTS_LAYER = "hydroobject_segment"
CONNECTIONS_LAYER = "hydroobject_verbinding"
COVERAGE_LAYER = "modeldekking"
VISPASSAGES_LAYER = "vispassages"
NETWORK_LAYERS = (SEGMENTS_LAYER, CONNECTIONS_LAYER)
_SPATIAL_LAYERS = (UNITS_LAYER, *NETWORK_LAYERS, COVERAGE_LAYER)
_NodeMember = TypeVar("_NodeMember")


def model_coverage(path: Path) -> BaseGeometry:
    """Read only the coverage of the selected drainage model in the project CRS."""
    model = path / MODEL_FILENAME if path.is_dir() else path
    frame = read_file(model, layer=COVERAGE_LAYER, columns=[])
    if not same_crs(frame.crs, settings.crs):
        frame = frame.to_crs(settings.crs)
    return frame.geometry.union_all()


def run_network_path(run_dir: Path) -> Path:
    """Locate a full run's network, including before the portable model format."""
    model_path = run_dir / MODEL_FILENAME
    legacy_path = run_dir / "watersysteem.gpkg"
    if model_path.is_file():
        if not legacy_path.is_file():
            return model_path
        layers = {name for name, _ in pyogrio.list_layers(model_path)}
        if layers.intersection((*NETWORK_LAYERS, "metadata")):
            return model_path
    return legacy_path


def connected_segment_groups(
    edges: list[tuple[_NodeMember, _NodeMember]],
) -> list[set[_NodeMember]]:
    """Keep disconnected groups of segments at a shared coordinate separate."""
    groups: list[set[_NodeMember]] = []
    for edge in edges:
        group = set(edge)
        for other in groups[:]:
            if group & other:
                group.update(other)
                groups.remove(other)
        groups.append(group)
    return groups


@dataclass(frozen=True)
class CoupledStructure:
    """One structure node, with all its connected incoming branches."""

    source_id: str | None
    object_type: str
    code: str | None
    name: str | None
    authority: str | None
    point: Point
    incoming_segments: tuple[int, ...]
    source_segments: tuple[int, ...] = ()


@dataclass(frozen=True)
class DrainageModel:
    """The validated contents of one portable afwateringseenheden GeoPackage."""

    path: Path
    area_name: str
    run_id: str
    scope: str
    created: str
    software_version: str
    parameters: dict
    sources: dict
    source_versions: dict
    coverage: BaseGeometry
    segments: gpd.GeoDataFrame
    connections: gpd.GeoDataFrame
    vispassages: gpd.GeoDataFrame | None = None
    culvert_codes: dict[str, str] = field(default_factory=dict)

    @property
    def identity(self) -> str:
        """Return the identity retained when the model file is copied."""
        return "|".join((self.scope, self.run_id, self.created))

    def linked_structures(
        self, object_type: str | None = None
    ) -> list[CoupledStructure]:
        """Group structure links by identity and connected node, including at shared XY."""
        # A compact connection tree can place the structure attributes on only
        # part of a node. Use every incident branch of that connected component.
        directions: dict[tuple[float, float], list[tuple[int, int]]] = defaultdict(list)
        recorded_incoming: dict[tuple[float, float], set[int]] = defaultdict(set)
        has_end_sides = "van_eindzijde" in self.connections
        structures = defaultdict(list)
        for row in self.connections.itertuples():
            xy = row.geometry.x, row.geometry.y
            edge = int(row.van_segment), int(row.naar_segment)
            directions[xy].append(edge)
            if has_end_sides:
                for identifier, side in zip(
                    edge, (row.van_eindzijde, row.naar_eindzijde), strict=True
                ):
                    if side in ("eind", "beide"):
                        recorded_incoming[xy].add(identifier)
            if not row.objecttype or (
                object_type is not None and row.objecttype != object_type
            ):
                continue
            identity = (
                row.kunstwerk_bron_id,
                row.objecttype,
                row.kunstwerk_code,
                row.kunstwerk_naam,
                row.kunstwerk_waterbeheercode,
            )
            structures[xy, identity].append(edge)

        result = []
        groups_by_node = {
            xy: connected_segment_groups(edges) for xy, edges in directions.items()
        }
        for (xy, identity), edges in structures.items():
            point = Point(xy)
            for group in groups_by_node[xy]:
                if not any(a in group for a, _ in edges):
                    continue
                if has_end_sides:
                    incoming = sorted(group & recorded_incoming[xy])
                else:
                    incoming = [
                        identifier
                        for identifier in sorted(group)
                        if "eind"
                        in connection_end_sides(
                            self.segments.geometry.loc[identifier], point
                        )
                    ]
                result.append(
                    CoupledStructure(
                        *identity,
                        point,
                        tuple(incoming),
                        tuple(sorted(group)) if not incoming else (),
                    )
                )
        return result


def _validate_references(database: sqlite3.Connection) -> None:
    """Check the integer references actually stored in the GeoPackage."""
    end_sides = {"van_eindzijde", "naar_eindzijde"}
    for layer, fields in (
        (SEGMENTS_LAYER, {"fid", "segment_id", "segment_key", "bron_id"}),
        (UNITS_LAYER, {"segment_id", "segment_key"}),
        (
            CONNECTIONS_LAYER,
            {
                "van_segment",
                "naar_segment",
                "objecttype",
                "kunstwerk_bron_id",
                "kunstwerk_code",
                "kunstwerk_naam",
                "kunstwerk_waterbeheercode",
            },
        ),
    ):
        columns = {row[1] for row in database.execute(f'PRAGMA table_info("{layer}")')}
        if missing := fields - columns:
            raise ValueError(f"{layer} mist velden {', '.join(sorted(missing))}.")
        if layer != CONNECTIONS_LAYER or not end_sides & columns:
            continue
        if (
            end_sides - columns
            or database.execute(f"""
            SELECT 1 FROM {CONNECTIONS_LAYER}
            WHERE van_eindzijde IS NULL OR naar_eindzijde IS NULL
               OR van_eindzijde NOT IN ('begin', 'eind', 'beide')
               OR naar_eindzijde NOT IN ('begin', 'eind', 'beide')
            LIMIT 1
        """).fetchone()
        ):
            raise ValueError(f"Ongeldige eindzijden in {CONNECTIONS_LAYER}.")

    if database.execute(f"""
        SELECT 1 FROM {SEGMENTS_LAYER}
        WHERE typeof(segment_id) != 'integer' OR segment_id != fid
           OR segment_id <= 0 OR segment_key IS NULL OR segment_key = ''
        UNION ALL
        SELECT 1 FROM {SEGMENTS_LAYER} GROUP BY segment_key HAVING count(*) > 1
        LIMIT 1
    """).fetchone():
        raise ValueError(
            f"Ongeldige segment_id, FID of segment_key in {SEGMENTS_LAYER}."
        )

    if database.execute(f"""
        SELECT 1 FROM {UNITS_LAYER} AS u
        LEFT JOIN {SEGMENTS_LAYER} AS s ON s.fid = u.segment_id
        WHERE s.fid IS NULL OR typeof(u.segment_id) != 'integer'
           OR u.segment_key IS NULL OR u.segment_key != s.segment_key
        UNION ALL
        SELECT 1 FROM {UNITS_LAYER} GROUP BY segment_id HAVING count(*) > 1
        LIMIT 1
    """).fetchone():
        raise ValueError(f"Ongeldige segment_id of segment_key in {UNITS_LAYER}.")

    for column in ("van_segment", "naar_segment"):
        if database.execute(f"""
            SELECT 1 FROM {CONNECTIONS_LAYER} AS v
            LEFT JOIN {SEGMENTS_LAYER} AS s ON s.fid = v.{column}
            WHERE s.fid IS NULL OR typeof(v.{column}) != 'integer'
            LIMIT 1
        """).fetchone():
            raise ValueError(f"Ongeldige {column}-verwijzing in {CONNECTIONS_LAYER}.")


def _segment_culvert_ids(segments: gpd.GeoDataFrame) -> set[str]:
    """Find culverts referenced directly or adjacent to the model segments."""
    identifiers: set[str] = set()
    for column in ("duiker_ids", "aansluit_duiker_ids"):
        if column in segments:
            for value in segments[column].dropna().unique():
                if isinstance(value, str) and value:
                    identifiers.update(_decode_culvert_ids(value))
    return identifiers


def _read_model_culvert_codes(
    encoded: str, segments: gpd.GeoDataFrame
) -> dict[str, str]:
    try:
        codes = json.loads(encoded)
        if not isinstance(codes, dict) or any(
            not isinstance(code, str) or not code.strip() for code in codes.values()
        ):
            raise ValueError
    except (TypeError, ValueError) as error:
        raise ValueError("Ongeldige duikercodes in modelmetadata.") from error
    if codes and (codes.keys() - _segment_culvert_ids(segments)):
        raise ValueError("Duikercodes zonder segmentverwijzing in modelmetadata.")
    return codes


def read_model(path: Path) -> DrainageModel:
    """Validate a portable model and load its network, metadata and coverage.

    Parameters
    ----------
    path : pathlib.Path
        GeoPackage containing the model.

    Returns
    -------
    DrainageModel
        Network, metadata and known culvert codes. Unit geometries remain in the
        GeoPackage.

    Raises
    ------
    ValueError
        The file is missing, outdated or invalid.
    """
    return _load_model(path, keep_endpoint_nodes=None)[0]


def read_model_network(
    path: Path, *, keep_endpoint_nodes: bool
) -> tuple[DrainageModel, "DrainageNetwork"]:
    """Herbruik het gecontroleerde netwerk bij het openen van een zelfstandig model."""
    model, network = _load_model(path, keep_endpoint_nodes=keep_endpoint_nodes)
    assert network is not None
    return model, network


def _load_model(
    path: Path, *, keep_endpoint_nodes: bool | None
) -> tuple[DrainageModel, "DrainageNetwork | None"]:
    from .upstream_network import DrainageNetwork

    path = Path(path)
    if not path.is_file():
        raise ValueError(f"Afwateringseenhedenmodel ontbreekt: {path}")
    try:
        layers = {info.layer: info for info in read_layer_crs_info(path)}
        if UNITS_LAYER in layers and not layers.keys() & {*NETWORK_LAYERS, "metadata"}:
            raise ValueError(
                "Dit vlakbestand mist het netwerk. Voer een nieuwe basisberekening uit "
                "voor een zelfstandig afwateringseenhedenmodel."
            )
        if missing := {*_SPATIAL_LAYERS, "metadata"} - layers.keys():
            raise ValueError(
                f"Ontbrekende modellagen of tabellen: {', '.join(sorted(missing))}."
            )

        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        ) as database:
            database.row_factory = sqlite3.Row
            rows = database.execute("SELECT * FROM metadata LIMIT 2").fetchall()
            if len(rows) != 1:
                raise ValueError("De tabel metadata moet één modelrecord bevatten.")
            metadata = dict(rows[0])
            if metadata.get("formaatversie") != MODEL_VERSION:
                raise ValueError(
                    f"Onbekende formaatversie: {metadata.get('formaatversie')}."
                )
            parameters = json.loads(metadata["rekeninstellingen"])
            sources = json.loads(metadata["bronnen"])
            source_versions = json.loads(metadata["bronversies"])
            expected_crs = parameters["crs"]
            if not CRS.from_user_input(expected_crs).is_projected:
                raise ValueError(
                    f"Het model vereist een geprojecteerd CRS: {expected_crs}."
                )
            spatial_layers = list(_SPATIAL_LAYERS)
            if VISPASSAGES_LAYER in layers:
                spatial_layers.append(VISPASSAGES_LAYER)
            for name in spatial_layers:
                layer = layers[name]
                if layer.crs is None or not same_crs(layer.crs, expected_crs):
                    raise ValueError(
                        f"Afwijkend CRS voor {name}: {layer.crs}. Verwacht {expected_crs}."
                    )
            _validate_references(database)

        segments = read_file(path, layer=SEGMENTS_LAYER, fid_as_index=True)
        culvert_codes = _read_model_culvert_codes(
            metadata.get("duikercodes", "{}"), segments
        )
        connections = read_file(path, layer=CONNECTIONS_LAYER).astype(
            {
                "kunstwerk_bron_id": "object",
                "objecttype": "object",
                "kunstwerk_code": "object",
                "kunstwerk_naam": "object",
                "kunstwerk_waterbeheercode": "object",
            }
        )
        connections = connections.where(connections.notna(), None)
        coverage = read_file(path, layer=COVERAGE_LAYER).geometry.union_all()
        if (
            coverage.is_empty
            or not coverage.is_valid
            or coverage.geom_type not in {"Polygon", "MultiPolygon"}
        ):
            raise ValueError(f"Ongeldige dekking in {COVERAGE_LAYER}.")
        for frame, name, geometry_type in (
            (segments, SEGMENTS_LAYER, "LineString"),
            (connections, CONNECTIONS_LAYER, "Point"),
        ):
            if (
                not frame.geom_type.eq(geometry_type).all()
                or frame.geometry.is_empty.any()
            ):
                raise ValueError(f"Ongeldige geometrie in {name}.")
        vispassages = None
        if VISPASSAGES_LAYER in layers:
            vispassages = read_file(path, layer=VISPASSAGES_LAYER)
        network = None
        if keep_endpoint_nodes is not None:
            network = DrainageNetwork(
                segments,
                connections,
                recover_legacy_gaps="waterloop_snapafstand" not in parameters,
                keep_endpoint_nodes=keep_endpoint_nodes,
            )
        if vispassages is not None:
            _validate_vispassages(vispassages, segments, connections, network=network)
        model = DrainageModel(
            path,
            metadata["gebiedsnaam"],
            metadata["run_id"],
            metadata["scope"],
            metadata["aanmaakdatum"],
            metadata["softwareversie"],
            parameters,
            sources,
            source_versions,
            coverage,
            segments,
            connections,
            vispassages,
            culvert_codes,
        )
        return model, network
    except (OSError, RuntimeError, sqlite3.Error, KeyError, TypeError) as error:
        raise ValueError(
            f"Kan afwateringseenhedenmodel niet lezen: {path}. {error}"
        ) from error


def append_model_data(
    path: Path,
    network_path: Path,
    coverage: BaseGeometry,
    metadata: dict,
    *,
    vispassages: gpd.GeoDataFrame | None = None,
    culvert_codes: Mapping[str, str] | None = None,
) -> None:
    """Add the network, coverage and provenance to a temporary unit GeoPackage."""
    segments = read_file(
        network_path, layer=SEGMENTS_LAYER, fid_as_index=True
    ).reset_index()
    connections = read_file(
        network_path, layer=CONNECTIONS_LAYER, fid_as_index=True
    ).reset_index()
    write_geopackage_layer(segments, path, layer_name=SEGMENTS_LAYER, mode="a")
    write_geopackage_layer(connections, path, layer_name=CONNECTIONS_LAYER, mode="a")
    write_geopackage_layer(
        gpd.GeoDataFrame(geometry=[coverage], crs=settings.crs),
        path,
        layer_name=COVERAGE_LAYER,
        mode="a",
    )
    if vispassages is not None:
        write_geopackage_layer(
            vispassages, path, layer_name=VISPASSAGES_LAYER, mode="a"
        )
    params = metadata["parameters"]
    authorities = segments.get("waterbeheercode", pd.Series(dtype=str))
    selected_authorities = sorted(authorities.dropna().astype(str).unique())
    record = {
        "gebiedsnaam": metadata["area_name"],
        "run_id": metadata["run_id"],
        "scope": metadata["scope"],
        "aanmaakdatum": metadata["created"],
        "softwareversie": metadata["software_version"],
        "formaatversie": MODEL_VERSION,
        "bronnen": json.dumps(metadata["inputs"], ensure_ascii=False),
        "bronversies": json.dumps(metadata["source_versions"], ensure_ascii=False),
        "netwerkselectie": json.dumps(
            {
                key: params.get(key)
                for key in (
                    "waterbeheercode",
                    "overige_waterschappen",
                    "met_rijkswateren",
                    "eigen_hydamo",
                )
            },
            ensure_ascii=False,
        ),
        "waterbeheerders_in_netwerk": json.dumps(selected_authorities),
        "rasterresolutie_m": params["resolution_m"],
        "maximale_segmentlengte_m": params["max_segment_length_m"],
        "crs": format_crs(settings.crs),
        "rekeninstellingen": json.dumps(params, ensure_ascii=False),
    }
    identifiers = _segment_culvert_ids(segments)
    if culvert_codes is None:
        # A caller publishing a prepared HyDAMO-only network may have supplied
        # the file identity instead of the selected culvert codes.
        inputs = metadata["inputs"]
        culvert_codes = {}
        hydamo = inputs.get("hydamo")
        if isinstance(hydamo, dict) and not (
            inputs.get("eigen_hydamo")
            or params.get("eigen_hydamo")
            or inputs.get("rijkswateren")
        ):
            culvert_codes = _read_hydamo_culvert_codes(
                network_path.parent,
                hydamo,
                {
                    key
                    for key in identifiers
                    if not key.startswith("duikersifonhevel:80.")
                },
                require_identity=True,
            )
    known_codes = {
        key: culvert_codes[key] for key in identifiers if key in culvert_codes
    }
    if known_codes:
        record["duikercodes"] = json.dumps(
            known_codes, ensure_ascii=False, sort_keys=True
        )
    pyogrio.write_dataframe(pd.DataFrame([record]), path, layer="metadata", append=True)


def _validate_vispassages(
    routes: gpd.GeoDataFrame,
    segments: gpd.GeoDataFrame,
    connections: gpd.GeoDataFrame,
    *,
    network: "DrainageNetwork | None" = None,
) -> None:
    """Check that proven entrances refer to directed passages in this model."""
    required = {"ingangen", "verbindingen", "bron", "reden"}
    if missing := required - set(routes.columns):
        raise ValueError(
            f"{VISPASSAGES_LAYER} mist velden {', '.join(sorted(missing))}."
        )
    if routes.empty:
        return
    if (
        not routes.geom_type.isin({"LineString", "MultiLineString"}).all()
        or routes.geometry.is_empty.any()
    ):
        raise ValueError(f"Ongeldige geometrie in {VISPASSAGES_LAYER}.")

    from .upstream_network import DrainageNetwork

    if network is None:
        network = DrainageNetwork(segments, connections)
    for row in routes.itertuples(index=False):
        entrances = _read_directed_pairs(row.ingangen)
        passages = _read_directed_pairs(row.verbindingen)
        if (
            not entrances
            or not entrances <= passages
            or not row.bron
            or not row.reden
            or any(a not in network.parents.get(b, ()) for a, b in passages)
        ):
            raise ValueError(
                f"Ongeldige gerichte passages of bronbewijs in {VISPASSAGES_LAYER}."
            )


def _read_directed_pairs(value: str) -> set[tuple[int, int]]:
    try:
        pairs = json.loads(value)
        if not isinstance(pairs, list) or any(
            not isinstance(pair, list)
            or len(pair) != 2
            or any(type(segment) is not int for segment in pair)
            for pair in pairs
        ):
            raise ValueError
    except (TypeError, ValueError) as error:
        raise ValueError(f"Ongeldige segmentparen in {VISPASSAGES_LAYER}.") from error
    return {(a, b) for a, b in pairs}
