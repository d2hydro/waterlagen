from pathlib import Path
from shutil import copyfile

import geopandas as gpd
import pytest
from afwateringseenheden import prepare_watersysteem, write_watersysteem
from afwateringseenheden.discharge_cli import DischargeOptions, analyse_discharge
from afwateringseenheden.management_input import create_management_input
from afwateringseenheden.model import (
    CONNECTIONS_LAYER,
    SEGMENTS_LAYER,
    UNITS_LAYER,
    append_model_data,
)
from afwateringseenheden.scenario_routing import area_scenario
from afwateringseenheden.specific_discharge import Flow
from afwateringseenheden.upstream import goal_paths
from afwateringseenheden.upstream_network import CompletedRun, DrainageNetwork
from shapely.geometry import LineString, Point, box
from waterlagen.settings import settings

CRS = settings.crs


def _lines(*coordinates):
    return gpd.GeoDataFrame(
        {"bron_id": list("abcde"[: len(coordinates)])},
        geometry=[LineString(points) for points in coordinates],
        crs=CRS,
    )


def _no_works():
    return gpd.GeoDataFrame(geometry=[], crs=CRS)


@pytest.mark.parametrize(
    "gap, reversed_flow, expected",
    [
        (0.188, False, [("a", "b")]),
        (0.001000002, False, [("a", "b")]),
        (2.0, False, [("a", "b")]),
        (2.000001, False, []),
        (0.188, True, []),
    ],
)
def test_basis_repairs_only_directed_gaps_up_to_two_metres(
    gap, reversed_flow, expected
):
    downstream = [(gap, 0), (10, 0)]
    if reversed_flow:
        downstream.reverse()
    lines = _lines([(-10, 0), (0, 0)], downstream)
    result = prepare_watersysteem(lines, _no_works())

    links = result.hydroobject_verbinding
    assert list(zip(links.van_bron_id, links.naar_bron_id, strict=True)) == expected
    assert links.van_eindzijde.tolist() == ["eind"] * len(expected)
    assert links.naar_eindzijde.tolist() == ["begin"] * len(expected)
    assert result.endpoint_gap_controls.status.tolist() == ["verbonden"] * len(expected)


@pytest.mark.parametrize("converging", [False, True])
def test_competing_gaps_are_reported_on_both_sides(tmp_path, converging):
    coordinates = [
        [(-10, 0), (0, 0)],
        [(0.001, 0), (10, 0)],
        [(0, 1), (10, 1)],
    ]
    expected = {(1, 2), (1, 3)}
    if converging:
        coordinates = [[(-x, y) for x, y in reversed(line)] for line in coordinates]
        expected = {(2, 1), (3, 1)}
    lines = _lines(*coordinates)
    result = prepare_watersysteem(lines, _no_works())
    target = tmp_path / "watersysteem.gpkg"
    write_watersysteem(
        hydroobject_primair=lines,
        hydroobject_secundair=lines.iloc[:0],
        watersysteem=result,
        output_path=target,
    )

    links = gpd.read_file(target, layer=CONNECTIONS_LAYER)
    assert links.empty
    controls = gpd.read_file(tmp_path / "controle.gpkg", layer="primaire_aansluitingen")
    assert (
        set(zip(controls.van_segment, controls.naar_segment, strict=True)) == expected
    )
    assert controls.afstand_m.tolist() == pytest.approx([0.001, 1.0])
    assert set(controls.reden) == {"meerdere_passende_aansluitingen"}
    assert controls.geom_type.tolist() == ["Point", "Point"]

    # Resetting the input without an ambiguous gap clears the old inspection rows.
    lines = lines.iloc[:2]
    write_watersysteem(
        hydroobject_primair=lines,
        hydroobject_secundair=lines.iloc[:0],
        watersysteem=prepare_watersysteem(lines, _no_works()),
        output_path=target,
    )
    assert len(gpd.read_file(target, layer=CONNECTIONS_LAYER)) == 1
    controls = gpd.read_file(tmp_path / "controle.gpkg", layer="primaire_aansluitingen")
    source, target = (2, 1) if converging else (1, 2)
    assert controls[["van_segment", "naar_segment", "status"]].values.tolist() == [
        [source, target, "verbonden"]
    ]
    assert controls.reden.isna().all()


@pytest.mark.parametrize("with_structure", [False, True])
def test_gap_preserves_existing_node_and_reports_possible_structure(with_structure):
    lines = _lines(
        [(-10, 0), (0, 0)],
        [(1, 0), (10, 0)],
        [(1, -10), (1, 0)],
    )
    points = _no_works()
    if with_structure:
        points = gpd.GeoDataFrame(
            {"bron_id": ["stuw:1"], "objecttype": ["stuw"]},
            geometry=[Point(1, 0)],
            crs=CRS,
        )
    result = prepare_watersysteem(lines, points, tolerance=0.1)

    links = result.hydroobject_verbinding
    assert list(zip(links.van_bron_id, links.naar_bron_id, strict=True)) == [("c", "b")]
    assert links.punt_bron_id.tolist() == (["stuw:1"] if with_structure else [None])
    controls = result.endpoint_gap_controls
    assert controls.reden.tolist() == (
        ["mogelijke_kunstwerkpassage"] if with_structure else []
    )
    if with_structure:
        assert controls.afstand_m.tolist() == [1.0]
        assert controls.van_segment_key.tolist() == ["a:0001"]
        assert controls.naar_segment_key.tolist() == ["b:0001"]


@pytest.mark.parametrize(
    ("kind", "gap", "point_x", "tolerance", "snap_distance"),
    [("stuw", 1, 0, 0.1, 2), ("stuw", 6, 3, 2, 7), ("duiker", 1, None, 0.1, 2)],
)
def test_unlinked_structure_prevents_automatic_gap(
    kind, gap, point_x, tolerance, snap_distance
):
    lines = _lines([(-10, 0), (0, 0)], [(gap, 0), (10, 0)])
    points = _no_works()
    culverts = None
    if kind == "stuw":
        points = gpd.GeoDataFrame(
            {"bron_id": ["stuw:1"], "objecttype": ["stuw"]},
            geometry=[Point(point_x, 0)],
            crs=CRS,
        )
    else:
        culverts = gpd.GeoDataFrame(
            {"bron_id": ["duiker:1"]},
            geometry=[LineString([(0, 0), (1, 0)])],
            crs=CRS,
        )
    result = prepare_watersysteem(
        lines,
        points,
        tolerance=tolerance,
        duikersifonhevel=culverts,
        waterloop_snapafstand=snap_distance,
    )

    assert result.hydroobject_verbinding.empty
    assert result.endpoint_gap_controls.status.tolist() == ["te beoordelen"]
    assert result.endpoint_gap_controls.reden.tolist() == ["mogelijke_kunstwerkpassage"]


@pytest.mark.parametrize(
    "gap, competing", [(0.00014, False), (0.0011, False), (0.00014, True)]
)
def test_basis_preserves_unambiguous_submillimetre_confluence(gap, competing):
    coordinates = [
        [(-10, 1), (0, gap)],
        [(0, 0), (10, 0)],
        [(0, -10), (0, 0)],
    ]
    if competing:
        coordinates.append([(0, 1), (10, 1)])
    result = prepare_watersysteem(_lines(*coordinates), _no_works())

    links = result.hydroobject_verbinding
    expected = [("c", "b")]
    if gap < 0.001 and not competing:
        expected.append(("a", "b"))
    assert list(zip(links.van_bron_id, links.naar_bron_id, strict=True)) == expected
    assert links.geometry.tolist() == [Point(0, 0)] * len(expected)
    controls = result.endpoint_gap_controls
    disputed = controls.loc[controls.status.eq("te beoordelen")]
    assert disputed.reden.tolist() == (
        ["meerdere_passende_aansluitingen"] * 2 if competing else []
    )
    assert controls.status.eq("verbonden").sum() == len(expected) - 1


def test_basis_adds_one_link_from_existing_node_with_two_connected_ends(tmp_path):
    lines = _lines(
        [(-10, 0), (0, 0)],
        [(0, -10), (0, 0)],
        [(0.00014, 0), (10, 0)],
    )
    result = prepare_watersysteem(lines, _no_works())
    target = write_watersysteem(
        hydroobject_primair=lines,
        hydroobject_secundair=lines.iloc[:0],
        watersysteem=result,
        output_path=tmp_path / "watersysteem.gpkg",
    )
    links = gpd.read_file(target, layer=CONNECTIONS_LAYER)
    network = DrainageNetwork(gpd.read_file(target, layer=SEGMENTS_LAYER), links)
    assert network.parents[3] == {1, 2}
    assert links.geometry.tolist() == [Point(0, 0)] * 2
    assert result.endpoint_gap_controls.status.tolist() == ["verbonden"]


def test_discharge_and_upstream_use_saved_gap_and_respect_closure(
    tmp_path, monkeypatch
):
    from test_management_input import _write_points

    lines = _lines([(-10, 0), (0, 0)], [(-1, 0), (-0.75, 0)], [(-0.75, 0), (10, 0)])
    # The short receiving segment turns back towards the upstream endpoint.
    # Its nearest end to the gap midpoint is the wrong end.
    result = prepare_watersysteem(lines, _no_works())
    path = write_watersysteem(
        hydroobject_primair=lines,
        hydroobject_secundair=lines.iloc[:0],
        watersysteem=result,
        output_path=tmp_path / "watersysteem.gpkg",
    )
    segments = gpd.read_file(path, layer=SEGMENTS_LAYER)
    segments_by_source = segments.set_index("bron_id").segment_id
    source, receiver, goal = segments_by_source.loc[["a", "b", "c"]]
    links = gpd.read_file(path, layer=CONNECTIONS_LAYER)
    assert set(zip(links.van_segment, links.naar_segment, strict=True)) == {
        (source, receiver),
        (receiver, goal),
    }

    model = tmp_path / "afwateringseenheden.gpkg"
    units = (
        segments[["segment_id", "segment_key", "geometry"]]
        .iloc[[0]]
        .set_geometry([box(-10, -1, 0, 1)])
    )
    units.to_file(model, layer=UNITS_LAYER)
    append_model_data(
        model,
        path,
        box(-10, -1, 10, 1),
        {
            "area_name": "Testgebied",
            "run_id": "basis",
            "scope": "testgebied",
            "created": "2026-12-14T00:00:00Z",
            "software_version": "1.0.0",
            "inputs": {},
            "source_versions": {},
            "parameters": {
                "crs": str(CRS),
                "resolution_m": 2,
                "max_segment_length_m": 500,
            },
        },
    )
    run = CompletedRun(model, vector_only=True)
    analysis = analyse_discharge(DischargeOptions(basisrun=model, constant=8.64))
    assert analysis.result.passages[source, receiver].known == pytest.approx(0.000002)
    assert all(row["segment_id"] != source for row in analysis.result.balance_rows)
    assert sum(
        row["q_bekend_m3s"] for row in analysis.result.balance_rows
    ) == pytest.approx(0.000002)
    targets = gpd.GeoDataFrame({"segment_id": [goal], "heel_segment": [True]})
    assert goal_paths(run.network, targets, set())[0] == {
        goal: None,
        receiver: goal,
        source: receiver,
    }

    # Create the scenario fixture on filesystems where hard links are disabled.
    with monkeypatch.context() as setup:
        setup.setattr(Path, "hardlink_to", lambda path, source: copyfile(source, path))
        distribution = create_management_input(tmp_path / "waterverdeling.gpkg")
    _write_points(
        distribution,
        [
            {
                "code": "sluiting",
                "classificatie": "inlaat",
                "van_waterloop": "a",
                "naar_waterloop": "b",
                "geometry": Point(-0.5, 0),
            }
        ],
    )
    closed = analyse_discharge(
        DischargeOptions(
            basisrun=model,
            constant=8.64,
            distribution=distribution,
            selected="inlaten_dicht",
        )
    )
    assert closed.blocked == {(source, receiver)}
    assert (source, receiver) not in closed.result.passages
    assert closed.result.flows[receiver] == Flow()
    routing = area_scenario(
        run.network, None, "inlaten_dicht", distribution, run.tolerance
    )
    assert goal_paths(run.network, targets, routing.blocked, routing)[0] == {
        goal: None,
        receiver: goal,
    }
