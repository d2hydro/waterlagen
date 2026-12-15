import json
import sqlite3
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from shutil import copy2
from types import SimpleNamespace

import geopandas as gpd
import pytest
from afwateringseenheden import (
    prepare_watersysteem,
    read_hydroobjecten,
    read_puntobjecten,
    split_connected_secondary_hydroobjecten,
    split_hydroobjecten_at_points,
    split_hydroobjecten_by_length,
    workflow,
    write_watersysteem,
)
from afwateringseenheden.endpoint_gaps import repair_primary_endpoint_gaps
from afwateringseenheden.lines import (
    WatersysteemResult,
    create_hydroobject_verbindingen,
)
from afwateringseenheden.extra_goals import read_extra_goals, split_at_extra_goals
from afwateringseenheden.model import (
    CONNECTIONS_LAYER,
    SEGMENTS_LAYER,
    UNITS_LAYER,
    append_model_data,
    read_model,
)
from afwateringseenheden.specific_discharge import downstream
from afwateringseenheden.upstream_classes import lees_opgeslagen_classificaties
from afwateringseenheden.upstream_network import DrainageNetwork
from shapely.geometry import LineString, MultiLineString, Point, box
from waterlagen.settings import settings

CRS = settings.crs


def test_extra_goals_only_split_nearest_primary_and_report_unmatched(tmp_path):
    lines = gpd.GeoDataFrame(
        {"bron_id": ["a", "b"]},
        geometry=[LineString([(0, y), (1200, y)]) for y in (0, 3)],
        crs=CRS,
    )
    goals = gpd.GeoDataFrame(
        geometry=[
            Point(80, 1),
            Point(120, -2),
            Point(120, -2),
            Point(150, 0),
            Point(180, -2.01),
            Point(350, 1.5),
            Point(400, 0),
            Point(0, 0),
        ],
        crs=CRS,
    )
    no_works = goals.iloc[:0]
    original = prepare_watersysteem(lines, no_works)
    result = prepare_watersysteem(lines, no_works, extra_afwateringsdoelen=goals)
    segments = result.hydroobject_segmenten
    assert list(segments.loc[segments.bron_id == "a"].geometry.length) == [
        80,
        40,
        30,
        250,
        400,
        400,
    ]
    assert segments.loc[segments.bron_id == "b"].geometry.tolist() == (
        original.hydroobject_segmenten.query("bron_id == 'b'").geometry.tolist()
    )
    assert segments.geometry.length.between(0, 500, inclusive="right").all()
    links = result.hydroobject_verbinding
    assert len(links) == len(original.hydroobject_verbinding) + 3
    assert links.van_bron_id.eq(links.naar_bron_id).all()

    source = tmp_path / "doelen.gpkg"
    goals.to_file(source, layer="doelen")
    supplied = read_extra_goals(source)
    published = prepare_watersysteem(
        lines, no_works, extra_afwateringsdoelen=supplied.points
    )
    target = tmp_path / "watersysteem.gpkg"
    write_watersysteem(
        hydroobject_primair=lines,
        hydroobject_secundair=lines.iloc[:0],
        watersysteem=published,
        output_path=target,
    )
    controls = gpd.read_file(
        tmp_path / "controle.gpkg", layer="extra_afwateringsdoelen"
    )
    assert controls.bron_fid.tolist() == [5, 6]
    assert controls.reden.tolist() == [
        "geen_primaire_waterloop_binnen_2_m",
        "meerdere_even_nabije_waterlopen",
    ]
    assert controls.geometry.tolist() == goals.geometry.iloc[[4, 5]].tolist()


def test_extra_goal_at_existing_node_preserves_culvert_bounds():
    lines = gpd.GeoDataFrame(
        {"bron_id": ["a", "b"]},
        geometry=[
            LineString([(0, 0), (600, 0)]),
            LineString([(600, 0), (700, 0)]),
        ],
        crs=CRS,
    )
    culvert = gpd.GeoDataFrame(
        {"bron_id": ["duiker"]},
        geometry=[LineString([(20, 0), (30, 0)])],
        crs=CRS,
    )
    goals = gpd.GeoDataFrame(
        geometry=[Point(20.1, 0), Point(20, 0), Point(600, 0)], crs=CRS
    )
    result = prepare_watersysteem(
        lines, goals.iloc[:0], duikersifonhevel=culvert, extra_afwateringsdoelen=goals
    )
    assert result.extra_goal_controls.empty
    segments = result.hydroobject_segmenten
    culvert_parts = segments.loc[~segments.afwateringsdoel]
    assert culvert_parts.geometry.tolist() == [
        LineString([(20, 0), (20.1, 0)]),
        LineString([(20.1, 0), (30, 0)]),
    ]
    assert culvert_parts.duiker_knip_start.tolist() == [True, False]
    assert culvert_parts.duiker_knip_eind.tolist() == [False, True]
    assert not culvert_parts.brandgeschikt.any()
    assert segments.geometry.length.between(0, 500, inclusive="right").all()
    assert result.hydroobject_verbinding.query(
        "van_bron_id != naar_bron_id"
    ).geometry.tolist() == [Point(600, 0)]


def test_extra_goal_preserves_displaced_structure_and_unconnected_ends_in_model(
    tmp_path,
):
    lines = gpd.GeoDataFrame(
        {
            "segment_key": ["a", "b", "loose", "d", "e"],
            "bron_id": ["a", "b", "loose", "d", "e"],
            "afwateringsdoel": True,
            "brandgeschikt": True,
        },
        geometry=[
            LineString([(0, 0), (10, 0)]),
            LineString([(10, 1), (20, 1)]),
            LineString([(5, -1), (5, -0.0005)]),
            LineString([(9, -4), (9, 0.6)]),
            LineString([(9, 0.6), (9, 7)]),
        ],
        crs=CRS,
    )
    anchor = Point(9, 0.6)
    links = gpd.GeoDataFrame(
        {
            "van_segment_key": ["a", "d"],
            "naar_segment_key": ["b", "e"],
            "van_bron_id": ["a", "d"],
            "naar_bron_id": ["b", "e"],
            "objecttype": ["stuw", "stuw"],
            "punt_bron_id": ["stuw:1", "stuw:1"],
            "punt_code": ["S1", "S1"],
            "punt_naam": ["Stuw 1", "Stuw 1"],
            "waterbeheercode": ["38", "38"],
        },
        geometry=[anchor, anchor],
        crs=CRS,
    )
    goals = gpd.GeoDataFrame(geometry=[Point(5, 0), Point(9.9, 0)], crs=CRS)
    segments, connections, controls = split_at_extra_goals(lines, links, goals)
    path = write_watersysteem(
        hydroobject_primair=lines,
        hydroobject_secundair=lines.iloc[:0],
        watersysteem=WatersysteemResult(segments, connections),
        output_path=tmp_path / workflow.CALCULATION_NETWORK,
    )
    target = tmp_path / "afwateringseenheden.gpkg"
    coverage = box(-1, -6, 25, 8)
    gpd.GeoDataFrame(
        {"segment_id": [1], "segment_key": ["a.1"]}, geometry=[coverage], crs=CRS
    ).to_file(target, layer=UNITS_LAYER)
    append_model_data(
        target,
        path,
        coverage,
        {
            "area_name": "gebied",
            "run_id": "test",
            "scope": "gebied",
            "created": "2026-12-14T00:00:00Z",
            "software_version": "1.0.0",
            "inputs": {},
            "source_versions": {},
            "parameters": {"crs": CRS, "resolution_m": 2, "max_segment_length_m": 500},
        },
    )
    model = read_model(target)
    ids = model.segments.set_index("segment_key").segment_id
    network = DrainageNetwork(model.segments, model.connections)
    assert controls.empty
    assert network.parents[ids["a.2"]] == {ids["a.1"]}
    assert network.parents[ids["a.3"]] == {ids["a.2"]}
    assert network.parents[ids["b"]] == {ids["a.3"]}
    assert network.parents[ids["e"]] == {ids["d"]}
    assert [work.incoming_segments for work in model.linked_structures("stuw")] == [
        (ids["a.3"],),
        (ids["d"],),
    ]


def test_extra_goals_validate_package_layer_and_crs(tmp_path):
    path = tmp_path / "punten.gpkg"
    points = gpd.GeoDataFrame(geometry=[Point(4.9, 52.3)], crs=4326)
    points.to_file(path, layer="gemalen")
    original_bytes = path.read_bytes()
    selected = read_extra_goals(path)
    assert selected.layer == "gemalen"
    assert selected.points.crs.to_string() == CRS
    assert path.read_bytes() == original_bytes

    gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)], crs=CRS).to_file(path, layer="vlak")
    with pytest.raises(ValueError, match="kies een puntenlaag"):
        read_extra_goals(path)
    with pytest.raises(ValueError, match="geen puntenlaag"):
        read_extra_goals(path, "vlak")
    with pytest.warns(UserWarning, match="crs.*was not provided"):
        gpd.GeoDataFrame(geometry=[Point(1, 2)]).to_file(path, layer="geen_crs")
    with pytest.raises(ValueError, match="coördinatenstelsel ontbreekt"):
        read_extra_goals(path, "geen_crs")
    points.assign(geometry=[None]).to_file(path, layer="geen_punt")
    with pytest.raises(ValueError, match="geldig punt.*FID 1"):
        read_extra_goals(path, "geen_punt")


@pytest.mark.parametrize(
    ("lines", "column", "part"),
    [
        ([[(0, 0), (10, 0)], [(0, 0), (0, 10)]], "van_segment_key", "a:0001.1"),
        ([[(10, 0), (0, 0)], [(0, 10), (0, 0)]], "naar_segment_key", "a:0001.2"),
    ],
)
def test_extra_goal_keeps_original_side_of_one_way_junction(lines, column, part):
    watercourses = gpd.GeoDataFrame(
        {"bron_id": ["a", "b"]},
        geometry=[LineString(coords) for coords in lines],
        crs=CRS,
    )
    goals = gpd.GeoDataFrame(geometry=[Point(5, 0)], crs=CRS)
    result = prepare_watersysteem(
        watercourses, goals.iloc[:0], extra_afwateringsdoelen=goals
    )
    links = result.hydroobject_verbinding
    at_junction = links.loc[links.geometry == Point(0, 0)]
    assert at_junction[column].tolist() == [part]


def test_extra_goal_at_coincident_nodes_does_not_choose_a_separate_network():
    segments = gpd.GeoDataFrame(
        {"segment_key": ["a", "b", "c", "d"]},
        geometry=[
            LineString([(-8, 0), (0, 0)]),
            LineString([(0, 0), (8, 0)]),
            LineString([(0, -8), (0, 0)]),
            LineString([(0, 0), (0, 8)]),
        ],
        crs=CRS,
    )
    links = gpd.GeoDataFrame(
        {"van_segment_key": ["a", "c"], "naar_segment_key": ["b", "d"]},
        geometry=[Point(0, 0), Point(0, 0)],
        crs=CRS,
    )
    goals = gpd.GeoDataFrame(geometry=[Point(0, 0)], crs=CRS)
    result, edges, controls = split_at_extra_goals(segments, links, goals)
    assert result.equals(segments)
    assert edges.equals(links)
    assert controls.reden.tolist() == ["meerdere_even_nabije_waterlopen"]


def _write_hydamo(path: Path) -> Path:
    hydroobjecten = gpd.GeoDataFrame(
        {
            "code": ["h-primair", "h-secundair"],
            "globalid": ["hydro-primair", "hydro-secundair"],
            "naam": ["Primaire watergang", "Secundaire watergang"],
            "nen3610id": [
                "NL.WBHCODE.38.HydroObject.1",
                "NL.WBHCODE.59.HydroObject.2",
            ],
            "categorieoppwaterlichaam": ["primair", "secundair"],
        },
        geometry=[
            LineString([(0, 0, 3), (100, 0, 3)]),
            LineString([(0, 10, 4), (100, 10, 4)]),
        ],
        crs=CRS,
    )
    gemalen = gpd.GeoDataFrame(
        {
            "code": ["g-38", "g-59"],
            "globalid": ["gemaal-38", "gemaal-59"],
            "naam": ["Gemaal 38", "Gemaal 59"],
            "nen3610id": [
                "NL.WBHCODE.38.Gemaal.1",
                "NL.WBHCODE.59.Gemaal.2",
            ],
        },
        geometry=[Point(25, 1, 5), Point(25, 11, 5)],
        crs=CRS,
    )
    stuwen = gpd.GeoDataFrame(
        {
            "code": ["s-38", "s-59"],
            "globalid": ["stuw-38", "stuw-59"],
            "naam": ["Stuw 38", "Stuw 59"],
            "nen3610id": [
                "NL.WBHCODE.38.Stuw.1",
                "NL.WBHCODE.59.Stuw.2",
            ],
        },
        geometry=[Point(75, 0, 6), Point(75, 10, 6)],
        crs=CRS,
    )
    hydroobjecten.to_file(path, layer="hydroobject", driver="GPKG", index=False)
    gemalen.to_file(path, layer="gemaal", driver="GPKG", index=False, mode="a")
    stuwen.to_file(path, layer="stuw", driver="GPKG", index=False, mode="a")
    return path


@pytest.fixture
def hydamo_path(tmp_path) -> Path:
    return _write_hydamo(tmp_path / "hydamo.gpkg")


def _hydroobjecten() -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(
        {
            "code": ["h-a", "h-b"],
            "globalid": ["hydro-a", "hydro-b"],
            "categorieoppwaterlichaam": ["primair", "primair"],
        },
        geometry=[
            LineString([(0, 0), (100, 0)]),
            LineString([(50, -50), (50, 50)]),
        ],
        crs=CRS,
    )


def _puntobjecten(points: list[Point]) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(
        {
            "code": [f"s-{index}" for index in range(len(points))],
            "globalid": [f"stuw-{index}" for index in range(len(points))],
            "naam": ["Stuw" for _ in points],
            "objecttype": ["stuw" for _ in points],
            "waterbeheercode": ["38" for _ in points],
        },
        geometry=points,
        crs=CRS,
    )


def _segmenten(
    segment_keys: list[str],
    geometries: list[LineString],
) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(
        {
            "segment_key": segment_keys,
            "bron_id": [segment_key.split(":")[0] for segment_key in segment_keys],
        },
        geometry=geometries,
        crs=CRS,
    )


def _hydroobjecten_met_bron_ids(bron_ids: list[str]) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(
        {
            "bron_id": bron_ids,
            "code": [f"code-{bron_id}" for bron_id in bron_ids],
        },
        geometry=[
            LineString([(index * 10, 0), (index * 10 + 5, 0)])
            for index in range(len(bron_ids))
        ],
        crs=CRS,
    )


def _bron_verbindingen(
    bron_id_pairs: list[tuple[str, str]],
) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(
        {
            "van_bron_id": [pair[0] for pair in bron_id_pairs],
            "naar_bron_id": [pair[1] for pair in bron_id_pairs],
        },
        geometry=[Point(index, 0) for index in range(len(bron_id_pairs))],
        crs=CRS,
    )


def test_read_hydroobjecten_applies_spatial_code_and_primary_filter(hydamo_path):
    result = read_hydroobjecten(
        hydamo_path,
        spatial_selection=box(-1, -2, 101, 2),
        waterbeheercodes=[38],
        attribute_filters={"categorieoppervlaktewater": ["primair"]},
    )

    assert result["code"].tolist() == ["h-primair"]
    assert result["bron_id"].tolist() == ["hydro-primair"]
    assert result["waterbeheercode"].tolist() == ["38"]
    assert result.crs.to_epsg() == 28992
    assert not result.geometry.has_z.any()


def test_read_hydroobjecten_requires_known_attribute_filter_column(hydamo_path):
    with pytest.raises(ValueError, match="onbekend"):
        read_hydroobjecten(
            hydamo_path,
            attribute_filters={"onbekend": ["waarde"]},
        )


def test_read_hydroobjecten_supports_multiple_waterbeheercodes(hydamo_path):
    result = read_hydroobjecten(hydamo_path, waterbeheercodes=["38", 59.0])

    assert sorted(result["waterbeheercode"]) == ["38", "59"]


def test_read_puntobjecten_combines_configured_layers_and_keeps_objecttype(hydamo_path):
    result = read_puntobjecten(
        hydamo_path,
        layers=("gemaal", "stuw"),
        spatial_selection=box(-1, -2, 101, 2),
        waterbeheercodes=["38", 59.0],
    )

    assert sorted(result["objecttype"]) == ["gemaal", "stuw"]
    assert sorted(result["waterbeheercode"]) == ["38", "38"]
    assert result["bron_id"].tolist() == ["gemaal-38", "stuw-38"]
    assert not result.geometry.has_z.any()


def test_read_hydroobjecten_explodes_multilines_and_warns(tmp_path, caplog):
    path = tmp_path / "multiline.gpkg"
    gpd.GeoDataFrame(
        {
            "globalid": ["multi"],
            "nen3610id": ["NL.WBHCODE.38.HydroObject.1"],
        },
        geometry=[MultiLineString([[(0, 0), (10, 0)], [(10, 0), (20, 0)]])],
        crs=CRS,
    ).to_file(path, layer="hydroobject", driver="GPKG", index=False)

    result = read_hydroobjecten(path)

    assert len(result) == 2
    assert result["bron_id"].tolist() == ["multi:0001", "multi:0002"]
    assert "Exploding MultiLineString" in caplog.text


def test_prepare_watersysteem_accepts_geodataframes_and_transforms_crs():
    hydroobjecten = _hydroobjecten().to_crs("EPSG:4326")
    puntobjecten = _puntobjecten([Point(50, 0)]).to_crs("EPSG:4326")

    result = prepare_watersysteem(
        hydroobjecten,
        puntobjecten,
        tolerance=2,
        max_length=500,
    )

    assert result.hydroobject_segmenten.crs.to_epsg() == 28992
    assert result.hydroobject_verbinding.crs.to_epsg() == 28992


def test_point_within_tolerance_creates_directed_connection_tree_at_the_node():
    result = prepare_watersysteem(
        _hydroobjecten(),
        _puntobjecten([Point(50, 1)]),
        tolerance=2,
        max_length=500,
    )
    verbindingen = result.hydroobject_verbinding

    assert len(result.hydroobject_segmenten) == 4
    assert len(verbindingen) == 3
    assert {
        tuple(row)
        for row in verbindingen[["van_segment_key", "naar_segment_key"]].itertuples(
            index=False, name=None
        )
    } == {
        ("hydro-a:0001", "hydro-a:0002"),
        ("hydro-a:0001", "hydro-b:0002"),
        ("hydro-b:0001", "hydro-a:0002"),
    }
    assert set(verbindingen["objecttype"]) == {"stuw"}
    assert set(verbindingen["punt_bron_id"]) == {"stuw-0"}
    assert set(verbindingen["waterbeheercode"]) == {"38"}
    assert set(verbindingen.geom_type) == {"Point"}
    assert not verbindingen.geometry.has_z.any()


def test_prepare_watersysteem_drops_z_and_deduplicates_equal_connections():
    hydroobjecten = gpd.GeoDataFrame(
        {"globalid": ["hydro-a", "hydro-b"]},
        geometry=[
            LineString([(0, 0, 10), (100, 0, 10)]),
            LineString([(50, -50, 10), (50, 50, 10)]),
        ],
        crs=CRS,
    )
    puntobjecten = gpd.GeoDataFrame(
        {
            "globalid": ["stuw-a", "stuw-b"],
            "objecttype": ["stuw", "stuw"],
        },
        geometry=[Point(50, 0, 20), Point(50, 0, 30)],
        crs=CRS,
    )

    result = prepare_watersysteem(
        hydroobjecten,
        puntobjecten,
        tolerance=0,
        max_length=20,
    )

    assert not result.hydroobject_segmenten.geometry.has_z.any()
    assert set(result.hydroobject_verbinding.geom_type) == {"Point"}
    assert not result.hydroobject_verbinding.geometry.has_z.any()
    assert len(result.hydroobject_verbinding) == 11
    assert not result.hydroobject_verbinding.duplicated(
        ["van_segment_key", "naar_segment_key", "geometry"]
    ).any()


def test_length_segmentation_creates_connections_between_adjacent_segments():
    result = prepare_watersysteem(
        _hydroobjecten().iloc[[0]],
        _puntobjecten([]),
        max_length=30,
    )

    assert len(result.hydroobject_segmenten) == 4
    assert result.hydroobject_verbinding[
        ["van_segment_key", "naar_segment_key"]
    ].values.tolist() == [
        ["hydro-a:0001", "hydro-a:0002"],
        ["hydro-a:0002", "hydro-a:0003"],
        ["hydro-a:0003", "hydro-a:0004"],
    ]
    assert set(result.hydroobject_verbinding.geom_type) == {"Point"}


def test_one_incoming_and_two_outgoing_segments_create_two_directed_connections():
    segmenten = _segmenten(
        ["in:0001", "out-a:0001", "out-b:0001"],
        [
            LineString([(0, 0), (1, 0)]),
            LineString([(1, 0), (2, 1)]),
            LineString([(1, 0), (2, -1)]),
        ],
    )

    verbindingen = create_hydroobject_verbindingen(
        segmenten,
        _puntobjecten([]),
        tolerance=0,
    )

    assert {
        tuple(row)
        for row in verbindingen[["van_segment_key", "naar_segment_key"]].itertuples(
            index=False, name=None
        )
    } == {
        ("in:0001", "out-a:0001"),
        ("in:0001", "out-b:0001"),
    }


def test_two_incoming_and_one_outgoing_segments_create_two_directed_connections():
    segmenten = _segmenten(
        ["in-a:0001", "in-b:0001", "out:0001"],
        [
            LineString([(0, 1), (1, 0)]),
            LineString([(0, -1), (1, 0)]),
            LineString([(1, 0), (2, 0)]),
        ],
    )

    verbindingen = create_hydroobject_verbindingen(
        segmenten,
        _puntobjecten([]),
        tolerance=0,
    )

    assert {
        tuple(row)
        for row in verbindingen[["van_segment_key", "naar_segment_key"]].itertuples(
            index=False, name=None
        )
    } == {
        ("in-a:0001", "out:0001"),
        ("in-b:0001", "out:0001"),
    }


def test_three_outgoing_segments_create_a_tree_without_duplicate_connections():
    segmenten = _segmenten(
        ["out-a:0001", "out-b:0001", "out-c:0001"],
        [
            LineString([(1, 0), (2, 0)]),
            LineString([(1, 0), (2, 1)]),
            LineString([(1, 0), (2, -1)]),
        ],
    )

    verbindingen = create_hydroobject_verbindingen(
        segmenten,
        _puntobjecten([]),
        tolerance=0,
    )

    assert len(verbindingen) == 2
    assert {
        tuple(row)
        for row in verbindingen[["van_segment_key", "naar_segment_key"]].itertuples(
            index=False, name=None
        )
    } == {
        ("out-a:0001", "out-b:0001"),
        ("out-a:0001", "out-c:0001"),
    }
    assert not verbindingen.duplicated(
        ["van_segment_key", "naar_segment_key", "geometry"]
    ).any()
    assert not (
        verbindingen["van_segment_key"] == verbindingen["naar_segment_key"]
    ).any()


def test_ambiguous_junction_uses_deterministic_main_route_with_n_minus_one_edges():
    segmenten = _segmenten(
        ["in-a:0001", "in-b:0001", "out-a:0001", "out-b:0001"],
        [
            LineString([(0, 0), (1, 0)]),
            LineString([(0, 1), (1, 0)]),
            LineString([(1, 0), (2, 0)]),
            LineString([(1, 0), (2, 1)]),
        ],
    )

    verbindingen = create_hydroobject_verbindingen(
        segmenten,
        _puntobjecten([]),
        tolerance=0,
    )

    assert len(verbindingen) == 3
    assert {
        tuple(row)
        for row in verbindingen[["van_segment_key", "naar_segment_key"]].itertuples(
            index=False, name=None
        )
    } == {
        ("in-a:0001", "out-a:0001"),
        ("in-a:0001", "out-b:0001"),
        ("in-b:0001", "out-a:0001"),
    }


@pytest.mark.parametrize("legacy", [False, True])
def test_gemaal_bewaart_beide_aansluitingen_van_kort_segment(legacy, tmp_path):
    ids = [13016, 13058, 13050, 13064]
    a, b = (0, 0), (0.2, 0)
    segments = _segmenten(
        [str(i) for i in ids],
        [
            LineString(coords)
            for coords in [((-8, 0), a), (a, b), (b, (8, 2)), (b, (8, -2))]
        ],
    ).assign(segment_id=ids)
    if legacy:
        connections = gpd.GeoDataFrame(
            {
                "van_segment": [13058, 13058, 13016],
                "naar_segment": [13064, 13050, 13064],
                "objecttype": "gemaal",
                "kunstwerk_bron_id": "gemaal-1",
                "kunstwerk_code": "205BEU",
            },
            geometry=[Point(a)] * 3,
            crs=CRS,
        )
    else:
        points = _puntobjecten([Point(a)]).assign(objecttype="gemaal")
        connections = create_hydroobject_verbindingen(segments, points, tolerance=2)
        connections["van_segment"] = connections.van_segment_key.astype(int)
        connections["naar_segment"] = connections.naar_segment_key.astype(int)
        assert set(
            zip(connections.van_segment, connections.naar_segment, strict=True)
        ) == {
            (13016, 13058),
            (13058, 13050),
            (13058, 13064),
        }
    network = DrainageNetwork(segments, connections)
    assert network.parents[13058] == {13016}
    assert network.parents[13050] == network.parents[13064] == {13058}
    assert network.passages_at_end[0, 0, 13016] == {(13016, 13058)}
    assert set(network.select([13064], {(13016, 13058)})) == {13064, 13058}
    works = network.connections.loc[network.connections.objecttype.eq("gemaal")]
    assert list(zip(works.van_segment, works.naar_segment, strict=True)) == [
        (13016, 13058)
    ]
    if legacy:
        previous = frozenset({(13016, 13058), (13016, 13050), (13016, 13064)})
        assert network.old_structure_passages["205BEU", previous] == {(13016, 13058)}
        saved = tmp_path / "inlaten.gpkg"
        data = {
            "classificatie": ["Inlaat"],
            "kunstwerkcode": ["205BEU"],
            "bronrun": ["test"],
            "passages": [json.dumps(sorted(previous))],
            "koppelstatus": ["gekoppeld"],
        }
        gpd.GeoDataFrame(data, geometry=[Point(a)], crs=CRS).to_file(
            saved, layer="kunstwerkclassificaties", index=False
        )
        points, blocked = lees_opgeslagen_classificaties(
            SimpleNamespace(network=network, identity="test"), saved
        )
        assert blocked == {(13016, 13058)}
        assert json.loads(points.passages.iloc[0]) == [[13016, 13058]]


@pytest.mark.parametrize(
    "stuw_x, expected_node",
    [(0, 0), (0.10, 0), (0.345, None)],
    ids=["exact-op-knoop", "eenduidig-dichtstbij", "gelijke-afstand"],
)
def test_stuw_211mor_bewaart_exacte_aansluiting_naast_de_stuw(stuw_x, expected_node):
    # GKW Aa en Maas: twee knopen op 69 cm, met drie korte segmenten ertussen.
    ids = [21363, 21392, 21393, 21407, 21408, 21409]
    a, b = (0, 0), (0.69, 0)
    segments = _segmenten(
        [str(identifier) for identifier in ids],
        [
            LineString(coords)
            for coords in [
                (a, (0, -50)),
                (b, (1.15, 0)),
                ((1.15, 0), (30, 0)),
                (a, (0.07, 0)),
                ((0.07, 0), (0.44, 0)),
                ((0.44, 0), b),
            ]
        ],
    ).assign(
        segment_id=ids,
        bron_id=["1581", "6689", "6689", "6692", "6692", "6692"],
        duiker_knip_start=[False, False, True, False, True, True],
        duiker_knip_eind=[False, True, False, True, True, False],
    )
    stuw = _puntobjecten([Point(stuw_x, 0)]).assign(code="211MOR")

    exact = create_hydroobject_verbindingen(
        segments, stuw, tolerance=2, connect_legacy_gaps=False
    )
    connections, _controls = repair_primary_endpoint_gaps(
        segments, exact, stuw, distance_m=1, tolerance=2
    )
    assert not _controls.status.eq("verbonden").any()
    numbered = connections.assign(
        van_segment=connections.van_segment_key.astype(int),
        naar_segment=connections.naar_segment_key.astype(int),
    ).rename(
        columns={"punt_code": "kunstwerk_code", "punt_bron_id": "kunstwerk_bron_id"}
    )

    continuation = numbered.loc[
        numbered.van_segment.eq(21409) & numbered.naar_segment.eq(21392)
    ]
    assert continuation.geometry.tolist() == [Point(b)]
    assert continuation.kunstwerk_code.isna().all()
    tagged = numbered.loc[numbered.kunstwerk_code.eq("211MOR")]
    assert tagged.geometry.tolist() == (
        [] if expected_node is None else [Point(expected_node, 0)]
    )
    network = DrainageNetwork(segments, numbered, recover_legacy_gaps=False)
    assert network.parents[21392] == {21409}
    assert set(network.select([21392], set())) == {21407, 21408, 21409, 21392}


def test_adjacent_structures_tag_their_own_connection_once():
    a, b = (0, 0), (0.2, 0)
    segments = _segmenten(
        ["in", "middle", "out"],
        [LineString([(-9, 0), a]), LineString([a, b]), LineString([b, (9, 0)])],
    )
    connections = create_hydroobject_verbindingen(
        segments, _puntobjecten([Point(a), Point(b)]), tolerance=2
    )
    actual = list(
        zip(
            connections.van_segment_key,
            connections.naar_segment_key,
            connections.punt_code,
            strict=True,
        )
    )
    assert sorted(actual) == [("in", "middle", "s-0"), ("middle", "out", "s-1")]


def test_geometric_crossing_without_pointobject_does_not_create_connection():
    result = prepare_watersysteem(
        _hydroobjecten(),
        _puntobjecten([]),
        max_length=500,
    )

    assert result.hydroobject_verbinding.empty


def test_point_outside_tolerance_does_not_split_or_connect():
    result = prepare_watersysteem(
        _hydroobjecten().iloc[[0]],
        _puntobjecten([Point(25, 3)]),
        tolerance=2,
        max_length=500,
    )

    assert len(result.hydroobject_segmenten) == 1
    assert result.hydroobject_verbinding.empty


@pytest.mark.parametrize("source_index", [42, "waterloop-a"])
def test_empty_culverts_preserve_line_with_index_identifier(source_index):
    hydroobjecten = gpd.GeoDataFrame(
        geometry=[LineString([(0, 0), (20, 0)])],
        index=[source_index],
        crs=CRS,
    )
    empty = gpd.GeoDataFrame(geometry=[], crs=CRS)
    baseline = prepare_watersysteem(hydroobjecten, empty).hydroobject_segmenten

    result = prepare_watersysteem(
        hydroobjecten, empty, duikersifonhevel=empty
    ).hydroobject_segmenten

    assert len(result) == 1
    assert result.geometry.iloc[0].equals(hydroobjecten.geometry.iloc[0])
    assert result.geometry.iloc[0].equals(baseline.geometry.iloc[0])
    assert result.bron_id.tolist() == baseline.bron_id.tolist() == [str(source_index)]
    assert "bron_id" not in hydroobjecten.columns
    assert hydroobjecten.index.tolist() == [source_index]


@pytest.mark.parametrize("with_culvert", [False, True])
def test_culvert_target_selection_preserves_index_after_filtering_and_exploding(
    with_culvert,
):
    geometry = MultiLineString([[(0, 0), (10, 0)], [(20, 0), (30, 0)]])
    primary = gpd.GeoDataFrame(
        geometry=[None, geometry, LineString([(0, 10), (20, 10)])],
        index=[4, 42, 75],
        crs=CRS,
    )
    empty = gpd.GeoDataFrame(geometry=[], crs=CRS)
    culverts = gpd.GeoDataFrame(
        geometry=[LineString([(2, 0), (8, 0)])] if with_culvert else [],
        crs=CRS,
    )

    result = prepare_watersysteem(
        primary.loc[[42]],
        empty,
        hydroobject_primair=primary,
        duikersifonhevel=culverts,
    )
    segments = result.hydroobject_segmenten

    assert segments.geometry.union_all().equals(geometry)
    assert set(segments.bron_id) == {"42"}
    assert segments.segment_key.is_unique
    assert segments.loc[~segments.afwateringsdoel].length.sum() == (
        6 if with_culvert else 0
    )
    assert set(result.hydroobject_primair_bron.bron_id) == {"42", "75"}


def test_endpoint_and_duplicate_points_do_not_create_empty_segments():
    result = split_hydroobjecten_at_points(
        _hydroobjecten().iloc[[0]],
        _puntobjecten([Point(0, 0), Point(25, 0), Point(25, 0)]),
        tolerance=0,
    )

    assert len(result.hydroobject_segmenten) == 2
    assert (result.hydroobject_segmenten.geometry.length > 0).all()
    assert result.hydroobject_verbinding.empty


def test_split_hydroobjecten_by_length_keeps_stable_identifiers_and_lengths():
    result = split_hydroobjecten_by_length(
        _hydroobjecten().iloc[[0]],
        max_length=30,
    )

    assert result.geometry.length.tolist() == [25.0, 25.0, 25.0, 25.0]
    assert result["bron_id"].tolist() == ["hydro-a"] * 4
    assert result["segment_key"].tolist() == [
        "hydro-a:0001",
        "hydro-a:0002",
        "hydro-a:0003",
        "hydro-a:0004",
    ]


def test_split_hydroobjecten_by_length_divides_long_lines_equally():
    hydroobjecten = _hydroobjecten().iloc[[0]].copy()
    hydroobjecten.geometry = [LineString([(0, 0), (600, 0)])]

    result = split_hydroobjecten_by_length(hydroobjecten, max_length=500)

    assert result.geometry.length.tolist() == [300.0, 300.0]


def test_secondary_network_without_primary_is_classified_as_unconnected():
    primair = _hydroobjecten_met_bron_ids(["primair-1"])
    primair.geometry = [LineString([(100, 0), (110, 0)])]
    secundair = _hydroobjecten_met_bron_ids(
        [
            "{595D8BDA-728B-443A-A833-FC5CDE1F42AA}",
            "{50E3F09D-DEAA-4AAD-BF1A-E708D974B8F7}",
            "{499AAD47-4F5C-49D6-B0CF-425488D3FDA0}",
        ]
    )
    secundair.geometry = [
        LineString([(0, 0), (5, 0)]),
        LineString([(6, 0), (11, 0)]),
        LineString([(12, 0), (17, 0)]),
    ]

    verbonden, niet_verbonden = split_connected_secondary_hydroobjecten(
        secundair,
        primair,
        _bron_verbindingen([]),
    )

    assert verbonden.empty
    assert niet_verbonden["bron_id"].tolist() == secundair["bron_id"].tolist()
    assert niet_verbonden["code"].tolist() == secundair["code"].tolist()
    assert niet_verbonden.crs == secundair.crs
    assert len(verbonden) + len(niet_verbonden) == len(secundair)


def test_secondary_network_with_one_primary_connection_is_connected():
    primair = _hydroobjecten_met_bron_ids(["primair-1", "primair-los"])
    secundair = _hydroobjecten_met_bron_ids(["secundair-1", "secundair-2"])
    primair.geometry = [
        LineString([(0, 0), (10, 0)]),
        LineString([(100, 0), (110, 0)]),
    ]
    secundair.geometry = [
        LineString([(11, 0), (20, 0)]),
        LineString([(21, 0), (30, 0)]),
    ]

    verbonden, niet_verbonden = split_connected_secondary_hydroobjecten(
        secundair,
        primair,
        _bron_verbindingen([]),
    )

    assert verbonden["bron_id"].tolist() == ["secundair-1", "secundair-2"]
    assert niet_verbonden.empty


def test_unknown_connection_identifier_is_ignored_and_warned(caplog):
    primair = _hydroobjecten_met_bron_ids(["primair-1"])
    secundair = _hydroobjecten_met_bron_ids(["secundair-1"])
    secundair.geometry = [LineString([(100, 0), (110, 0)])]
    verbindingen = _bron_verbindingen([("secundair-1", "onbekend")])

    verbonden, niet_verbonden = split_connected_secondary_hydroobjecten(
        secundair,
        primair,
        verbindingen,
    )

    assert verbonden.empty
    assert niet_verbonden["bron_id"].tolist() == ["secundair-1"]
    assert "unknown bron_id" in caplog.text


def test_secondary_with_internal_line_crossing_is_connected_without_endpoint():
    primair = _hydroobjecten_met_bron_ids(["primair-1"])
    primair.geometry = [LineString([(0, 0), (20, 0)])]
    secundair = _hydroobjecten_met_bron_ids(["secundair-1"])
    secundair.geometry = [LineString([(10, -5), (10, 5)])]

    verbonden, niet_verbonden = split_connected_secondary_hydroobjecten(
        secundair,
        primair,
        _bron_verbindingen([]),
    )

    assert verbonden["bron_id"].tolist() == ["secundair-1"]
    assert niet_verbonden.empty


def test_secondary_connection_tolerance_is_configurable():
    primair = _hydroobjecten_met_bron_ids(["primair-1"])
    primair.geometry = [LineString([(0, 0), (10, 0)])]
    secundair = _hydroobjecten_met_bron_ids(["secundair-1"])
    secundair.geometry = [LineString([(13, 0), (20, 0)])]

    verbonden, _ = split_connected_secondary_hydroobjecten(
        secundair,
        primair,
        _bron_verbindingen([]),
    )
    verbonden_met_3m, niet_verbonden = split_connected_secondary_hydroobjecten(
        secundair,
        primair,
        _bron_verbindingen([]),
        tolerance=3,
    )

    assert verbonden.empty
    assert verbonden_met_3m["bron_id"].tolist() == ["secundair-1"]
    assert niet_verbonden.empty


@pytest.mark.parametrize(
    ("bron_ids", "match"),
    [
        (["secundair-1", None], "without a usable bron_id"),
        (["secundair-1", "secundair-1"], "duplicate bron_id"),
    ],
)
def test_invalid_secondary_bron_ids_are_rejected_with_warning(
    bron_ids,
    match,
    caplog,
):
    with pytest.raises(ValueError, match=match):
        split_connected_secondary_hydroobjecten(
            _hydroobjecten_met_bron_ids(bron_ids),
            _hydroobjecten_met_bron_ids(["primair-1"]),
            _bron_verbindingen([]),
        )

    assert "bron_id" in caplog.text


def test_empty_secondary_input_preserves_schema_and_crs():
    secundair = _hydroobjecten_met_bron_ids([])

    verbonden, niet_verbonden = split_connected_secondary_hydroobjecten(
        secundair,
        _hydroobjecten_met_bron_ids(["primair-1"]),
        _bron_verbindingen([]),
    )

    assert verbonden.empty
    assert niet_verbonden.empty
    assert verbonden.columns.tolist() == secundair.columns.tolist()
    assert niet_verbonden.crs == secundair.crs


def test_prepare_watersysteem_excludes_secondary_from_segment_connections():
    primair = _hydroobjecten_met_bron_ids(["primair-1"])
    primair.geometry = [LineString([(0, 0), (20, 0)])]
    secundair = _hydroobjecten_met_bron_ids(["secundair-1"])
    secundair.geometry = [LineString([(20, 0), (30, 0)])]

    watersysteem = prepare_watersysteem(
        primair,
        _puntobjecten([]),
        hydroobject_secundair=secundair,
        max_length=10,
    )

    assert watersysteem.hydroobject_segmenten["bron_id"].tolist() == [
        "primair-1",
        "primair-1",
    ]
    assert watersysteem.hydroobject_verbinding[
        ["van_segment_key", "naar_segment_key", "van_bron_id", "naar_bron_id"]
    ].values.tolist() == [
        ["primair-1:0001", "primair-1:0002", "primair-1", "primair-1"]
    ]


def test_write_watersysteem_writes_exact_required_layers(hydamo_path, tmp_path):
    hydroobjecten = read_hydroobjecten(hydamo_path)
    primair = hydroobjecten[
        hydroobjecten["categorieoppwaterlichaam"] == "primair"
    ].copy()
    secundair = hydroobjecten[
        hydroobjecten["categorieoppwaterlichaam"] == "secundair"
    ].copy()
    punten = read_puntobjecten(hydamo_path)
    watersysteem = prepare_watersysteem(primair, punten, tolerance=2, max_length=30)
    # In-memory indices are not GeoPackage FIDs.
    watersysteem.hydroobject_segmenten.index = range(
        100, 100 + len(watersysteem.hydroobject_segmenten)
    )
    output_path = tmp_path / "watersysteem.gpkg"

    result = write_watersysteem(
        hydroobject_primair=primair,
        hydroobject_secundair=secundair,
        watersysteem=watersysteem,
        output_path=output_path,
    )

    assert result.name == "watersysteem.gpkg"
    assert set(gpd.list_layers(result)["name"]) == {
        "hydroobject_primair",
        "hydroobject_secundair",
        "hydroobject_secundair_niet_verbonden",
        "hydroobject_segment",
        "hydroobject_verbinding",
        "layer_styles",
    }
    assert gpd.read_file(result, layer="hydroobject_primair").crs.to_epsg() == 28992
    assert gpd.read_file(result, layer="hydroobject_secundair").empty
    assert gpd.read_file(result, layer="hydroobject_secundair_niet_verbonden")[
        "categorieoppwaterlichaam"
    ].tolist() == ["secundair"]
    segments = gpd.read_file(result, layer="hydroobject_segment", fid_as_index=True)
    connections = gpd.read_file(result, layer="hydroobject_verbinding")
    assert not connections.empty
    assert segments.segment_id.tolist() == segments.index.tolist()
    assert connections.columns.tolist() == [
        "van_segment",
        "naar_segment",
        "objecttype",
        "kunstwerk_bron_id",
        "kunstwerk_code",
        "kunstwerk_naam",
        "kunstwerk_waterbeheercode",
        "van_eindzijde",
        "naar_eindzijde",
        "geometry",
    ]
    for direction in ("van", "naar"):
        linked = segments.loc[connections[f"{direction}_segment"], "segment_key"]
        assert (
            linked.tolist()
            == watersysteem.hydroobject_verbinding[f"{direction}_segment_key"].tolist()
        )
    assert connections.kunstwerk_waterbeheercode.tolist() == (
        watersysteem.hydroobject_verbinding.waterbeheercode.tolist()
    )
    assert connections.objecttype.notna().any()
    assert connections.objecttype.isna().any()
    assert (
        connections.loc[
            connections.objecttype.isna(),
            [
                "kunstwerk_bron_id",
                "kunstwerk_code",
                "kunstwerk_naam",
                "kunstwerk_waterbeheercode",
            ],
        ]
        .isna()
        .all()
        .all()
    )

    with closing(sqlite3.connect(result)) as connection:
        qml = connection.execute(
            "SELECT styleQML FROM layer_styles WHERE f_table_name='hydroobject_verbinding'"
        ).fetchone()[0]
        stored_fields = [
            row[1]
            for row in connection.execute("PRAGMA table_info(hydroobject_verbinding)")
            if row[1] != "geom"
        ]
    style = ET.fromstring(qml)
    for field in style.findall(".//attributeEditorField"):
        assert stored_fields[int(field.attrib["index"])] == field.attrib["name"]
    group = style.find(".//attributeEditorContainer")
    assert group.attrib["visibilityExpressionEnabled"] == "1"

    # An older output schema must be replaced, even with overwrite=False.
    with closing(sqlite3.connect(result)) as connection, connection:
        connection.execute(
            "ALTER TABLE hydroobject_verbinding ADD COLUMN van_bron_id TEXT"
        )
    write_watersysteem(
        hydroobject_primair=primair,
        hydroobject_secundair=secundair,
        watersysteem=watersysteem,
        output_path=output_path,
    )
    refreshed = gpd.read_file(result, layer="hydroobject_verbinding")
    assert refreshed.columns.tolist() == connections.columns.tolist()
    assert refreshed.van_segment.tolist() == connections.van_segment.tolist()


@pytest.mark.parametrize("invalid_id", [None, 99999])
def test_connection_validation_rejects_missing_segment(tmp_path, invalid_id):
    path = tmp_path / "invalid.gpkg"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.executescript(
            "CREATE TABLE hydroobject_segment "
            "(fid INTEGER, segment_id INTEGER, afwateringsdoel BOOLEAN, "
            "brandgeschikt BOOLEAN);"
            "INSERT INTO hydroobject_segment VALUES (1, 1, 1, 1);"
            "CREATE TABLE hydroobject_verbinding "
            "(van_segment INTEGER, naar_segment INTEGER, kunstwerk_waterbeheercode TEXT);"
        )
        connection.execute(
            "INSERT INTO hydroobject_verbinding VALUES (?, 1, NULL)", (invalid_id,)
        )
    with pytest.raises(ValueError, match="Invalid numeric van_segment link"):
        workflow._validate_segment_numbers(path)


@pytest.fixture
def standalone_model(tmp_path):
    """Write two independent connection groups at one coordinate."""
    segments = _segmenten(
        ["a", "b", "c", "d", "e"],
        [
            LineString([(-3, 0), (0, 0)]),
            LineString([(0, -3), (0, 0)]),
            LineString([(0, 0), (3, 0)]),
            LineString([(-3, -3), (0, 0)]),
            LineString([(0, 0), (3, 3)]),
        ],
    ).assign(afwateringsdoel=True, brandgeschikt=True)
    segments["code"] = segments.bron_id
    connections = gpd.GeoDataFrame(
        {
            # The intermediate branch joins via an ordinary directed edge.
            "van_segment_key": ["a", "b", "d"],
            "naar_segment_key": ["c", "c", "e"],
            "van_bron_id": ["a", "b", "d"],
            "naar_bron_id": ["c", "c", "e"],
            "objecttype": ["stuw", None, "stuw"],
            "punt_bron_id": ["stuw:38.1", None, "stuw:38.1"],
            "punt_code": ["S1", None, "S1"],
            "punt_naam": ["Stuw 1", None, "Stuw 1"],
            "waterbeheercode": ["38", None, "38"],
        },
        geometry=[Point(0, 0)] * 3,
        crs=CRS,
    )
    run = tmp_path / "run"
    network = write_watersysteem(
        hydroobject_primair=segments,
        hydroobject_secundair=segments.iloc[:0],
        watersysteem=WatersysteemResult(segments, connections),
        output_path=run / workflow.CALCULATION_NETWORK,
    )
    coverage = box(-4, -4, 4, 4)
    units = gpd.GeoDataFrame(
        {"segment_id": [1, 4], "segment_key": ["a", "d"]},
        geometry=[box(-3, -1, 0, 1), box(-3, -3, 0, -1)],
        crs=CRS,
    )
    path = run / "afwateringseenheden.gpkg"
    units.to_file(path, layer=UNITS_LAYER)
    append_model_data(
        path,
        network,
        coverage,
        {
            "area_name": "Testgebied",
            "run_id": "basis",
            "scope": "testgebied",
            "created": "2026-12-14T00:00:00Z",
            "software_version": "1.0.0",
            "inputs": {"ahn": {"path": "oorspronkelijke-bron/AHN.vrt"}},
            "source_versions": {"ahn": {"version": "AHN5"}},
            "parameters": {
                "crs": str(CRS),
                "resolution_m": 2,
                "max_segment_length_m": 500,
                "waterbeheercode": "38",
                "met_rijkswateren": False,
            },
        },
    )
    folder = tmp_path / "overdracht"
    folder.mkdir()
    return Path(copy2(path, folder / path.name))


def test_standalone_model_keeps_separate_networks_at_same_coordinates(standalone_model):
    from afwateringseenheden.upstream_scenario import select_weirs
    from tools.runscript_maken.drainage_design import _network

    model = read_model(standalone_model)
    assert list(standalone_model.parent.iterdir()) == [standalone_model]
    assert model.area_name == "Testgebied"
    assert model.identity == "testgebied|basis|2026-12-14T00:00:00Z"
    assert model.software_version == "1.0.0"
    assert model.source_versions["ahn"] == {"version": "AHN5"}
    assert model.culvert_codes == {}
    assert model.coverage.equals(box(-4, -4, 4, 4))
    assert model.segments.segment_id.tolist() == model.segments.index.tolist()
    with closing(sqlite3.connect(standalone_model)) as db:
        styles = dict(db.execute("SELECT f_table_name, styleQML FROM layer_styles"))
    assert {SEGMENTS_LAYER, CONNECTIONS_LAYER} <= styles.keys()
    stuwen = model.linked_structures("stuw")
    assert [stuw.code for stuw in stuwen] == ["S1", "S1"]
    assert [stuw.incoming_segments for stuw in stuwen] == [(1, 2), (4,)]
    run = SimpleNamespace(
        model=model,
        units_path=model.path,
        coverage=model.coverage,
        network=DrainageNetwork(model.segments, model.connections),
        identity=model.identity,
    )
    goals = select_weirs(run, blocked=set()).goals
    assert sorted(goals.groupby("doel_id").segment_id.apply(tuple)) == [(1, 2), (4,)]
    card = _network(standalone_model)
    assert card["name"] == "basis"
    assert len(card["lines"]["features"]) == 5
    assert [work[:2] for work in card["works"]] == [["S", "S1"], ["S", "S1"]]


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        ("missing_layer", "Ontbrekende.*hydroobject_verbinding"),
        ("version", "Onbekende formaatversie"),
        ("bad_key", "Ongeldige naar_segment-verwijzing"),
        ("bad_crs", "Afwijkend CRS voor hydroobject_verbinding"),
        ("invalid_codes", "Ongeldige duikercodes"),
        ("unlinked_code", "Duikercodes zonder segmentverwijzing"),
    ],
)
def test_read_model_reports_corruption(standalone_model, damage, message):
    if damage in {"bad_crs", "bad_key"}:
        rows = gpd.read_file(standalone_model, layer=CONNECTIONS_LAYER)
        if damage == "bad_crs":
            rows = rows.to_crs(3857)
        else:
            rows["naar_segment"] = 999
        rows.to_file(standalone_model, layer=CONNECTIONS_LAYER)
    else:
        with closing(sqlite3.connect(standalone_model)) as db, db:
            if damage == "missing_layer":
                db.execute(
                    "DELETE FROM gpkg_contents WHERE table_name = ?",
                    (CONNECTIONS_LAYER,),
                )
                db.execute(
                    "DELETE FROM gpkg_geometry_columns WHERE table_name = ?",
                    (CONNECTIONS_LAYER,),
                )
                db.execute(f"DROP TABLE {CONNECTIONS_LAYER}")
            elif damage == "version":
                db.execute("UPDATE metadata SET formaatversie = 999")
            elif damage in {"invalid_codes", "unlinked_code"}:
                db.execute("ALTER TABLE metadata ADD COLUMN duikercodes TEXT")
                code = 123 if damage == "invalid_codes" else "D-123"
                db.execute(
                    "UPDATE metadata SET duikercodes = ?",
                    (json.dumps({"duikersifonhevel:38.object": code}),),
                )
    with pytest.raises(ValueError, match=message):
        read_model(standalone_model)


def test_read_model_asks_for_new_basis_calculation_for_legacy_units(tmp_path):
    path = tmp_path / "afwateringseenheden.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)], crs=CRS).to_file(
        path, layer=UNITS_LAYER
    )
    with pytest.raises(ValueError, match="nieuwe basisberekening"):
        read_model(path)


def test_write_watersysteem_places_connected_secondary_in_connected_layer(tmp_path):
    primair = _hydroobjecten_met_bron_ids(["primair-1"])
    primair.geometry = [LineString([(0, 0), (10, 0)])]
    secundair = _hydroobjecten_met_bron_ids(["secundair-1", "secundair-los"])
    secundair.geometry = [
        LineString([(10, 0), (20, 0)]),
        LineString([(100, 0), (110, 0)]),
    ]
    watersysteem = prepare_watersysteem(
        primair,
        _puntobjecten([]),
        hydroobject_secundair=secundair,
        max_length=100,
    )
    output_path = tmp_path / "watersysteem.gpkg"

    write_watersysteem(
        hydroobject_primair=primair,
        hydroobject_secundair=secundair,
        watersysteem=watersysteem,
        output_path=output_path,
    )

    assert gpd.read_file(output_path, layer="hydroobject_secundair")[
        "bron_id"
    ].tolist() == ["secundair-1"]
    assert gpd.read_file(output_path, layer="hydroobject_secundair_niet_verbonden")[
        "bron_id"
    ].tolist() == ["secundair-los"]


def test_watersysteem_validation_requires_unconnected_secondary_layer(tmp_path):
    output_path = tmp_path / "onvolledig-watersysteem.gpkg"
    features = _hydroobjecten_met_bron_ids(["primair-1"])
    for index, layer_name in enumerate(
        (
            "hydroobject_primair",
            "hydroobject_secundair",
            "hydroobject_segment",
            "hydroobject_verbinding",
        )
    ):
        features.to_file(
            output_path,
            layer=layer_name,
            driver="GPKG",
            index=False,
            mode="w" if index == 0 else "a",
        )

    with pytest.raises(
        ValueError,
        match="hydroobject_secundair_niet_verbonden",
    ):
        workflow._validate_watersysteem_output(output_path)


def test_write_watersysteem_reuses_valid_existing_output(
    hydamo_path, tmp_path, monkeypatch
):
    hydroobjecten = read_hydroobjecten(hydamo_path)
    primair = hydroobjecten.iloc[[0]].copy()
    secundair = hydroobjecten.iloc[[1]].copy()
    watersysteem = prepare_watersysteem(primair, read_puntobjecten(hydamo_path))
    output_path = tmp_path / "watersysteem.gpkg"
    write_watersysteem(
        hydroobject_primair=primair,
        hydroobject_secundair=secundair,
        watersysteem=watersysteem,
        output_path=output_path,
    )
    monkeypatch.setattr(
        gpd.GeoDataFrame,
        "to_file",
        lambda *args, **kwargs: pytest.fail("valid output should be reused"),
    )

    result = write_watersysteem(
        hydroobject_primair=primair,
        hydroobject_secundair=secundair,
        watersysteem=watersysteem,
        output_path=output_path,
        overwrite=False,
    )

    assert result == output_path


def test_failed_write_cleans_temporary_file_and_preserves_existing_output(
    hydamo_path,
    tmp_path,
    monkeypatch,
):
    hydroobjecten = read_hydroobjecten(hydamo_path)
    primair = hydroobjecten.iloc[[0]].copy()
    secundair = hydroobjecten.iloc[[1]].copy()
    watersysteem = prepare_watersysteem(primair, read_puntobjecten(hydamo_path))
    output_path = tmp_path / "watersysteem.gpkg"
    write_watersysteem(
        hydroobject_primair=primair,
        hydroobject_secundair=secundair,
        watersysteem=watersysteem,
        output_path=output_path,
    )
    original = gpd.read_file(output_path, layer="hydroobject_segment")
    monkeypatch.setattr(
        workflow,
        "_validate_watersysteem_output",
        lambda path, **kwargs: (_ for _ in ()).throw(
            ValueError("temporary output is invalid")
        ),
    )

    with pytest.raises(ValueError, match="temporary output is invalid"):
        write_watersysteem(
            hydroobject_primair=primair,
            hydroobject_secundair=secundair,
            watersysteem=watersysteem,
            output_path=output_path,
            overwrite=True,
        )

    assert not list(tmp_path.glob(".watersysteem.gpkg.*.gpkg"))
    assert len(gpd.read_file(output_path, layer="hydroobject_segment")) == len(original)


@pytest.mark.parametrize(
    "gap, cut, expected",
    [(0.00014, False, True), (0.0011, False, False), (0.00014, True, False)],
)
def test_submillimetre_confluence(gap, cut, expected):
    segments = gpd.GeoDataFrame(
        {
            "segment_key": ["a", "b", "c"],
            "segment_id": [1, 2, 3],
            "bron_id": ["a", "b", "c"],
            "duiker_knip_eind": [cut, False, True],
        },
        geometry=[
            LineString([(0, 2), (1, gap)]),
            LineString([(0, -1), (1, 0)]),
            LineString([(1, 0), (2, 0)]),
        ],
        crs=CRS,
    )
    points = gpd.GeoDataFrame(geometry=[], crs=CRS)
    built = create_hydroobject_verbindingen(segments, points, tolerance=2)
    pairs = set(zip(built.van_segment_key, built.naar_segment_key, strict=True))
    assert pairs == ({("a", "c"), ("b", "c")} if expected else {("b", "c")})
    old = gpd.GeoDataFrame(
        {"van_segment": [2], "naar_segment": [3]},
        geometry=[Point(1, 0)],
        crs=CRS,
    )
    network = DrainageNetwork(segments, old)
    assert network.parents[3] == ({1, 2} if expected else {2})
    assert len(DrainageNetwork(segments, network.connections).connections) == len(pairs)


@pytest.mark.parametrize(
    "extra, expected",
    [
        ([(1, 0), (2, 0)], True),
        ([(2, 0), (1, 0)], False),
        ([(1, 0.00005), (1, 0)], False),
    ],
)
def test_connect_only_distinct_directed_endpoints(extra, expected):
    segments = gpd.GeoDataFrame(
        {"segment_key": ["a", "b"], "bron_id": ["a", "b"]},
        geometry=[LineString([(0, 0), (1, 0.0001)]), LineString(extra)],
        crs=CRS,
    )
    result = create_hydroobject_verbindingen(
        segments, gpd.GeoDataFrame(geometry=[], crs=CRS), tolerance=2
    )
    assert list(zip(result.van_segment_key, result.naar_segment_key, strict=True)) == (
        [("a", "b")] if expected else []
    )


@pytest.mark.parametrize("reason", ["ambiguous", "structure", "culvert_start"])
def test_near_endpoint_preserves_protected_passages(reason):
    lines = [LineString([(0, 1), (1, 0.0001)]), LineString([(1, 0), (2, 0)])]
    if reason == "ambiguous":
        lines.append(LineString([(1, -0.0001), (2, -1)]))
    if reason == "structure":
        lines.append(LineString([(0, -1), (1, 0)]))
    keys = list("abc"[: len(lines)])
    segments = gpd.GeoDataFrame(
        {
            "segment_key": keys,
            "bron_id": keys,
            "duiker_knip_start": [reason == "culvert_start" and k == "b" for k in keys],
        },
        geometry=lines,
        crs=CRS,
    )
    points = gpd.GeoDataFrame(geometry=[], crs=CRS)
    if reason == "structure":
        points = gpd.GeoDataFrame(
            {"bron_id": ["stuw:1"], "objecttype": ["stuw"]},
            geometry=[Point(1, 0)],
            crs=CRS,
        )
    result = create_hydroobject_verbindingen(segments, points, tolerance=0)
    assert ("a", "b") not in set(
        zip(result.van_segment_key, result.naar_segment_key, strict=True)
    )


def test_optional_hydamo_sluis_connects_both_channel_segments(hydamo_path):
    gates = gpd.GeoDataFrame(
        {
            "code": ["20301"],
            "naam": ["Sluis 9"],
            "nen3610id": ["NL.WBHCODE.38.Sluis.681"],
        },
        geometry=[Point(50, 0)],
        crs=CRS,
    )
    gates.to_file(hydamo_path, layer="sluis", driver="GPKG")
    works = read_puntobjecten(hydamo_path, waterbeheercodes=["38"])
    model = prepare_watersysteem(read_hydroobjecten(hydamo_path), works)
    rows = model.hydroobject_verbinding
    passage = rows.loc[rows.objecttype.eq("sluis")]
    assert passage.punt_code.tolist() == ["20301"]
    assert passage.geometry.iloc[0].equals(Point(50, 0))
    assert passage.iloc[0].van_segment_key != passage.iloc[0].naar_segment_key
    weirs = read_puntobjecten(hydamo_path, layers=("stuw",))
    assert set(weirs.objecttype) == {"stuw"}


@pytest.mark.parametrize(
    ("distance", "gap", "opens"),
    [
        (0, 0.0005, False),
        (1, 0.188, True),
        (1, 1, True),
        (1, 1.001, False),
        (2, 2, True),
    ],
)
def test_basisrun_slaat_waterloopaansluiting_en_controlepunt_op(
    tmp_path, distance, gap, opens
):
    segments = _segmenten(
        ["voor", "na"],
        [LineString([(-5, 0), (0, 0)]), LineString([(gap, 0), (gap + 0.1, 0)])],
    )
    points = _puntobjecten([])
    network = prepare_watersysteem(segments, points, waterloop_snapafstand=distance)
    path = write_watersysteem(
        hydroobject_primair=segments,
        hydroobject_secundair=segments.iloc[:0],
        watersysteem=network,
        output_path=tmp_path / "watersysteem.gpkg",
    )
    lines = gpd.read_file(path, layer="hydroobject_segment")
    connections = gpd.read_file(path, layer="hydroobject_verbinding")
    control_path = tmp_path / "controle.gpkg"
    assert lines.geometry.tolist() == segments.geometry.tolist()
    result = DrainageNetwork(lines, connections)
    assert downstream(result) == {1: {2} if opens else set(), 2: set()}
    assert result.select([2], set()) == ({1: 2, 2: None} if opens else {2: None})
    assert result.select([2], {(1, 2)}) == {2: None}
    if opens:
        controls = gpd.read_file(control_path, layer="primaire_aansluitingen")
        assert connections[["van_eindzijde", "naar_eindzijde"]].values.tolist() == [
            ["eind", "begin"]
        ]
        assert controls[["van_segment", "naar_segment", "status"]].values.tolist() == [
            [1, 2, "verbonden"]
        ]
        assert controls.afstand_m.iloc[0] == pytest.approx(gap)
        assert controls.geometry.tolist() == [Point(gap / 2, 0)]
    else:
        assert (
            not control_path.exists()
            or "primaire_aansluitingen"
            not in gpd.list_layers(control_path).name.tolist()
        )


@pytest.mark.parametrize("afstand", [-0.01, float("inf"), float("nan")])
def test_basisrun_weigert_ongeldige_waterloop_snapafstand(afstand):
    with pytest.raises(ValueError, match="snapafstand.*minimaal 0 m"):
        prepare_watersysteem(
            _segmenten([], []),
            _puntobjecten([]),
            waterloop_snapafstand=afstand,
        )


def test_legacy_aansluiting_uses_saved_direction_at_upstream_endpoint():
    segments = _segmenten(
        ["voor", "na"],
        [LineString([(-5, 0), (0, 0)]), LineString([(-1, 0), (-0.75, 0)])],
    ).assign(segment_id=[1, 2])
    stored = gpd.GeoDataFrame(
        {
            "van_segment": [1],
            "naar_segment": [2],
            "verbindingstype": ["waterloop_aansluiting"],
        },
        geometry=[Point(0, 0)],
        crs=CRS,
    )
    network = DrainageNetwork(segments, stored, recover_legacy_gaps=False)
    assert downstream(network) == {1: {2}, 2: set()}
    assert network.select([2], set()) == {1: 2, 2: None}
