import json
import subprocess
import sys
from hashlib import file_digest
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
from afwateringseenheden.upstream import (
    analyze,
    read_analysis_classifications,
    resolve_goals,
)
from afwateringseenheden.upstream_classes import (
    assess,
    lees_opgeslagen_classificaties,
    structures,
)
from afwateringseenheden.upstream_network import (
    CompletedRun,
    DrainageNetwork,
)
from rasterio.transform import from_origin
from shapely import union_all
from shapely.geometry import LineString, Point, box

CRS = "EPSG:28992"


def _write(path, layer, rows, geometries):
    gpd.GeoDataFrame(rows, geometry=geometries, crs=CRS).to_file(
        path, layer=layer, index=False
    )


def _raster(path, data, xmin, nodata):
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=data.shape[0],
        width=data.shape[1],
        count=1,
        dtype=data.dtype,
        crs=CRS,
        transform=from_origin(xmin, 5, 1, 1),
        nodata=nodata,
    ) as dataset:
        dataset.write(data, 1)


@pytest.mark.parametrize("cut", [False, True])
def test_afwateringsgebied_gebruikt_180_meter_of_het_extra_knippunt(tmp_path, cut):
    from afwateringseenheden import workflow, write_watersysteem
    from afwateringseenheden.area_sets import calculate_area_set
    from afwateringseenheden.extra_goals import read_extra_goals, split_at_extra_goals
    from afwateringseenheden.lines import WatersysteemResult
    from afwateringseenheden.model import SEGMENTS_LAYER, UNITS_LAYER, append_model_data

    source = tmp_path / "uitstroompunten.gpkg"
    _write(
        source,
        "punten",
        {},
        [
            Point(320, -1),
            Point(500, -2),
            Point(500, -2.01),
            Point(100, 1.5),
            Point(0, 3),
        ],
    )
    points = read_extra_goals(source).points
    lines = gpd.GeoDataFrame(
        {
            "segment_key": ["a", "b", "c", "los"],
            "bron_id": ["a", "b", "c", "los"],
            "afwateringsdoel": True,
            "brandgeschikt": True,
        },
        geometry=[
            LineString([(0, 0), (500, 0)]),
            LineString([(300, 30), (500, 0)]),
            LineString([(500, 0), (700, 0)]),
            LineString([(0, 3), (250, 3)]),
        ],
        crs=CRS,
    )
    links = gpd.GeoDataFrame(
        {
            "van_segment_key": ["a", "b"],
            "naar_segment_key": ["c", "c"],
            "van_bron_id": ["a", "b"],
            "naar_bron_id": ["c", "c"],
            "objecttype": [None, None],
            "punt_bron_id": [None, None],
            "punt_code": [None, None],
            "punt_naam": [None, None],
            "waterbeheercode": [None, None],
        },
        geometry=[Point(500, 0)] * 2,
        crs=CRS,
    )
    segments, connections = lines, links
    if cut:
        segments, connections, findings = split_at_extra_goals(
            lines, links, points.iloc[:1]
        )
        assert findings.empty
    basis = tmp_path / "basis"
    network = write_watersysteem(
        hydroobject_primair=lines,
        hydroobject_secundair=lines.iloc[:0],
        watersysteem=WatersysteemResult(segments, connections),
        output_path=basis / workflow.CALCULATION_NETWORK,
    )
    numbered = gpd.read_file(network, layer=SEGMENTS_LAYER)
    geometry = {
        "a": box(0, -2, 500, -1),
        "a.1": box(0, -2, 320, -1),
        "a.2": box(320, -2, 500, -1),
        "b": box(300, 1, 500, 2),
        "c": box(500, -2, 700, -1),
        "los": box(0, 3, 250, 4),
    }
    model = basis / "afwateringseenheden.gpkg"
    _write(
        model,
        UNITS_LAYER,
        numbered[["segment_id", "segment_key", "bron_id"]],
        [geometry[key] for key in numbered.segment_key],
    )
    append_model_data(
        model,
        network,
        box(0, -10, 800, 40),
        {
            "area_name": "Gebied",
            "run_id": "test",
            "scope": "gebied",
            "created": "2026-12-14T00:00:00Z",
            "software_version": "1.0.0",
            "inputs": {},
            "source_versions": {},
            "parameters": {"crs": CRS, "resolution_m": 2, "max_segment_length_m": 500},
        },
    )
    portable = tmp_path / "overdracht" / model.name
    portable.parent.mkdir()
    portable.write_bytes(model.read_bytes())
    source_bytes = source.read_bytes()
    output = calculate_area_set(
        portable,
        source,
        "alles_open",
        "eigen-punten",
        include_parts=True,
        include_waterways=True,
    )
    from_original = basis / "andere naam.gpkg"
    command = [
        sys.executable,
        "-m",
        "afwateringseenheden.upstream_cli",
        "--bestaande-run",
        str(basis),
        "--waterdoelen",
        str(source),
        "--uitvoer",
        str(from_original),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert "Kies een nieuw uitvoer-GeoPackage" in result.stderr
    assert output == portable.parent / "afwateringsgebieden/eigen-punten.gpkg"
    assert source.read_bytes() == source_bytes

    goals = gpd.read_file(output, layer="doelen").set_index("doel_id")
    first = goals.loc["punt-1"]
    assert first.geometry.equals(Point(320 if cut else 500, 0))
    assert first.langs_waterloop_m == (0 if cut else 180)
    assert first.afstand_waterloop_m == 1
    assert first.afstand_m == pytest.approx((1 + (0 if cut else 180) ** 2) ** 0.5)
    assert (first.origineel_x, first.origineel_y) == (320, -1)
    assert goals.at["punt-2", "afstand_waterloop_m"] == 2
    assert goals.at["punt-3", "geometry"] is None
    controls = gpd.read_file(output, layer="controle")
    assert controls.query("doel_id == 'punt-3'").reden.tolist() == [
        "Geen waterloop binnen 2 m."
    ]
    assert "Beperkte modeldekking" in set(controls.reden)
    assert controls.query("doel_id == 'punt-4'").reden.tolist() == [
        "Meerdere even nabije waterlopen."
    ]
    assert controls.query("doel_id == 'punt-5'").reden.tolist() == [
        "geen bijdragende eenheden"
    ]

    areas = gpd.read_file(output, layer="afvoergebied").set_index("doel_id")
    expected = geometry["a"] | geometry["b"]
    assert areas.geometry["punt-1"].equals(geometry["a.1"] if cut else expected)
    assert areas.geometry["punt-2"].equals(expected)
    assert areas.geometry["punt-1"].intersection(areas.geometry["punt-2"]).area > 0
    assert gpd.read_file(from_original, layer="afvoergebied").equals(
        areas.reset_index()
    )
    parts = gpd.read_file(output, layer="bijdragen")
    rivers = gpd.read_file(output, layer="waterlopen")
    for frame in parts, rivers:
        assert not frame.duplicated(["doel_id", "segment_id"]).any()
        assert set(frame.query("doel_id == 'punt-2'").bron_id) == {"a", "b"}

    bulk = tmp_path / "veel-doelen.gpkg"
    _write(bulk, "punten", {}, [Point(500, 0)] * 33)
    batched_output = calculate_area_set(portable, bulk, "alles_open", "veel-doelen")
    batched_areas = gpd.read_file(batched_output, layer="afvoergebied")
    assert batched_areas.doel_id.tolist() == [f"punt-{i}" for i in range(1, 34)]
    assert batched_areas.geometry.geom_equals(expected).all()


@pytest.fixture
def completed_run(tmp_path):
    run = tmp_path / "basis"
    tiles = run / "berekening" / "tegels"
    tiles.mkdir(parents=True)
    (run / "run.json").write_text(
        json.dumps(
            {
                "dataset": "afwateringseenheden",
                "status": "complete",
                "scope": "test",
                "run_id": "basis",
                "created": "2026-01-01",
                "parameters": {"resolution_m": 1, "waterbeheercode": 38},
                "inputs": {"hydamo": {"path": str(run / "hydamo.gpkg")}},
            }
        ),
        encoding="utf-8",
    )

    split, merge = (2.5, 2.5), (6.5, 2.5)
    junction = (9.5, 2.5)
    coords = [
        [(0, 2.5), split],
        [split, (3.5, 3.5), (5.5, 3.5), merge],
        [split, (3.5, 1.5), (5.5, 1.5), merge],
        [merge, (6.5, 4.5)],
        [merge, junction],
        [junction, (10.5, 2.5)],
    ]
    segment_ids = [10, 20, 30, 40, 50, 60]
    watersysteem = run / "watersysteem.gpkg"
    _write(
        watersysteem,
        "hydroobject_segment",
        {
            "segment_id": segment_ids,
            "bron_id": [f"bron-{i}" for i in segment_ids],
            "afwateringsdoel": [True] * 6,
        },
        [LineString(line) for line in coords],
    )
    # Connection rows span each node; their arbitrary pair orientations should
    # never turn the two outgoing segments into each other's ancestors.
    _write(
        watersysteem,
        "hydroobject_verbinding",
        {
            "van_segment": [20, 20, 50, 40, 40, 60],
            "naar_segment": [10, 30, 20, 20, 30, 50],
            "kunstwerk_bron_id": [None] * 5 + ["stuw:38.Stuw.1"],
        },
        [Point(xy) for xy in [split, split, merge, merge, merge, junction]],
    )
    _write(
        run / "hydamo.gpkg",
        "stuw",
        {
            "nen3610id": ["NL.WBHCODE.38.Stuw.1"],
            "code": ["S1"],
        },
        [Point(junction)],
    )
    _write(
        run / "hydamo.gpkg",
        "gemaal",
        {
            "nen3610id": ["NL.WBHCODE.38.Gemaal.1"],
            "code": ["G1"],
        },
        [Point(1.5, 4.5)],
    )
    _write(
        tiles / "tiles.gpkg",
        "tiles",
        {"tile_id": ["west", "oost"]},
        [box(0, 0, 5, 5), box(5, 0, 11, 5)],
    )

    burned = np.zeros((5, 11), dtype="int32")
    burned[2, :3] = 1
    burned[1, 3:6] = 2
    burned[3, 3:6] = 3
    burned[0:2, 6] = 4
    burned[2, 6:10] = 5
    burned[2, 10] = 6
    catchments = burned.copy()
    # Two local contributions on opposite sides of the goal along segment 50.
    catchments[1, 7] = catchments[1, 9] = 5
    # Rasters store GeoPackage FIDs while the final units reference segment IDs.
    polygons = []
    for fid in range(1, 7):
        polygons.append(
            union_all(
                [
                    box(col, 4 - row, col + 1, 5 - row)
                    for row, col in np.argwhere(catchments == fid)
                ]
            )
        )
    _write(
        run / "afwateringseenheden.gpkg",
        "afvoergebiedaanvoergebied",
        {
            "segment_id": segment_ids,
            "segment_key": [str(i) for i in segment_ids],
            "bron_id": [f"bron-{i}" for i in segment_ids],
        },
        polygons,
    )

    ldd = np.full((5, 11), 5, dtype="uint8")
    ldd[1, 3:6] = 6
    ldd[1, 7] = ldd[1, 9] = 2
    ldd[2, 6:10] = 6
    for name, start, stop in [("west", 0, 5), ("oost", 5, 11)]:
        tile = tiles / name
        tile.mkdir()
        _raster(tile / "hydroobject_segment.tif", burned[:, start:stop], start, -9999)
        _raster(tile / "subcatchments.tif", catchments[:, start:stop], start, -9999)
        _raster(tile / "ldd.tif", ldd[:, start:stop], start, 255)
    return run


def test_selectie_volgt_richting_en_open_omweg(completed_run):
    network = CompletedRun(completed_run).network

    assert set(network.select([50], set())) == {10, 20, 30, 50}
    assert network.select([50], {(20, 50)}) == {10: 30, 30: 50, 50: None}
    assert network.select([50], {(20, 50), (30, 50)}) == {50: None}
    assert set(network.select([20], set())) == {10, 20}
    assert set(network.select([40, 50], set())) == {10, 20, 30, 40, 50}
    assert set(network.select([50], {(50, 20)})) == {10, 20, 30, 50}


@pytest.mark.parametrize(
    ("classification_flag", "layer", "field"),
    [
        (None, None, None),
        ("--inlaten", None, None),
        ("--kunstwerkclassificaties", None, None),
        ("--inlaten", "levering", None),
        ("--inlaten", None, "functie"),
        ("--inlaten", "levering", "functie"),
    ],
)
def test_cli_berekent_doelen_afzonderlijk_en_begrenst_lokaal_met_ldd(
    completed_run, tmp_path, classification_flag, layer, field
):
    with_classifications = classification_flag is not None
    goals = tmp_path / "doelen.gpkg"
    output = tmp_path / "resultaat.gpkg"
    _write(
        goals,
        "doelen",
        {
            "doel_id": ["punt", "segment", "begin"],
            "segment_id": [50, 50, 10],
            "heel_segment": [False, True, True],
        },
        [Point(7.6, 2.75), None, None],
    )
    script = Path(__file__).resolve().parents[1] / "scripts" / "afwateringseenheden.py"
    manifest = (completed_run / "run.json").read_bytes()
    args = [
        sys.executable,
        str(script),
        "--bestaande-run",
        str(completed_run),
        "--waterdoelen",
        str(goals),
        "--uitvoer",
        str(output),
    ]
    if classification_flag is not None:
        classes = tmp_path / "classificaties.gpkg"
        _write(
            classes,
            layer or "kunstwerkclassificaties",
            {
                field or "classificatie": [" iNLAAT "],
                "bevestigd": [True],
                "passages": ["[[20, 50]]"],
                "bronrun": [CompletedRun(completed_run).identity],
            },
            [Point(6.5, 2.5)],
        )
        args.extend([classification_flag, str(classes)])
        if layer:
            args.extend(["--classificatielaag", layer])
        if field:
            args.extend(["--classificatieveld", field.upper()])
    result = subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "inserted into layer" not in result.stderr
    assert "Bereid de doelcellen voor." in result.stderr
    assert "Analyse klaar. 3 doelen verwerkt in" in result.stderr
    if classification_flag is not None:
        assert f"Inlaten uit {classes}" in result.stderr
        if layer or field:
            assert (
                f"laag {layer or 'kunstwerkclassificaties'}, veld {field.upper() if field else 'classificatie'}"
                in result.stderr
            )
    assert (completed_run / "run.json").read_bytes() == manifest

    areas = gpd.read_file(output, layer="afvoergebied").set_index("doel_id").geometry
    assert set(areas.index) == {"punt", "segment", "begin"}
    assert areas.geom_type.eq("MultiPolygon").all()
    assert areas["begin"].area == pytest.approx(3)
    # Closing all incoming passages to segment 50 removes the three upstream catchments.
    closed_area = 9 if with_classifications else 0
    assert areas["punt"].area == pytest.approx(12 - closed_area)
    assert areas["segment"].area == pytest.approx(15 - closed_area)
    assert areas["segment"].covers(areas["punt"])
    assert areas["punt"].covers(Point(7.5, 3.5))
    assert not areas["punt"].covers(Point(9.5, 3.5))
    assert areas["segment"].covers(Point(9.5, 3.5))
    assert not areas["segment"].covers(Point(6.5, 4.5))

    lines = gpd.read_file(output, layer="waterlopen")
    expected_lines = {50} if with_classifications else {10, 20, 30, 50}
    assert set(lines.loc[lines.doel_id == "punt", "segment_id"]) == expected_lines
    target_line = lines.loc[
        (lines.doel_id == "punt") & (lines.segment_id == 50)
    ].geometry.iloc[0]
    assert target_line.coords[-1] == (7.5, 2.5)
    cells = gpd.read_file(output, layer="doelcellen").set_index("doel_id").geometry
    assert cells["punt"].centroid.equals(Point(7.5, 2.5))
    assert cells["segment"].centroid.equals(Point(9.5, 2.5))
    contributions = gpd.read_file(output, layer="bijdragen")
    assert contributions.geom_type.eq("MultiPolygon").all()
    for identifier, rows in contributions.groupby("doel_id"):
        assert rows.geometry.area.sum() == pytest.approx(areas[identifier].area)
    edges = gpd.read_file(output, layer="dekkingsgrens")
    expected_boundary_goals = (
        {"begin"} if with_classifications else {"punt", "segment", "begin"}
    )
    assert set(edges.doel_id) == expected_boundary_goals


def test_bovenstroomse_analyse_toont_een_schatting(
    completed_run, tmp_path, monkeypatch, caplog
):
    import logging
    from itertools import count

    from afwateringseenheden import upstream

    goals = tmp_path / "doelen.gpkg"
    _write(
        goals,
        "doelen",
        {"doel_id": list("abcdef"), "segment_id": [50] * 6},
        [None] * 6,
    )
    clock = count(step=5)
    monkeypatch.setattr(upstream, "monotonic", lambda: next(clock))

    with caplog.at_level(logging.INFO, logger=upstream.logger.name):
        upstream.analyze(completed_run, goals)

    assert (
        "3/6 doelen verwerkt. Verstreken 0:00:20. Resterende tijd volgt." in caplog.text
    )
    assert (
        "5/6 doelen verwerkt. Verstreken 0:00:30. Geschat resterend 0:00:05."
        in caplog.text
    )
    assert "Analyse klaar. 6 doelen verwerkt in 0:00:40." in caplog.text


def test_gebiedsberekening_hergebruikt_alleen_hele_bovenstroomse_gebieden(
    completed_run, tmp_path, monkeypatch, caplog
):
    import logging

    from afwateringseenheden import upstream

    goals = tmp_path / "doelen.gpkg"
    _write(
        goals,
        "doelen",
        {
            "doel_id": ["boven", "midden", "klik", "beneden"],
            "segment_id": [20, 50, 50, 60],
            "heel_segment": [True, True, False, True],
        },
        [None, None, Point(7.6, 2.75), None],
    )
    full = upstream.analyze(completed_run, goals, output=tmp_path / "volledig.gpkg")
    monkeypatch.setattr(upstream, "_MIN_REUSABLE_SEGMENTS", 1)
    with caplog.at_level(logging.DEBUG, logger=upstream.logger.name):
        bulk = upstream.analyze(
            completed_run, goals, output=tmp_path / "gebieden.gpkg", areas_only=True
        )

    full_areas = gpd.read_file(full, layer="afvoergebied").set_index("doel_id")
    bulk_areas = gpd.read_file(bulk, layer="afvoergebied").set_index("doel_id")
    assert full_areas.geometry.geom_equals(bulk_areas.geometry).all()
    assert full_areas.status.equals(bulk_areas.status)
    assert caplog.text.count("Hergebruik afvoergebied van") == 2


def test_inlaat_herberekent_alle_passages_ook_voor_eerdere_keuzes(completed_run):
    run = CompletedRun(completed_run)
    objects = structures(run)
    assert set(objects.kunstwerkcode) == {"S1", "G1"}
    points = gpd.GeoDataFrame(
        {
            "classificatie": ["Inlaat", "Inlaat", "Inlaat"],
            "nen3610id": ["NL.WBHCODE.38.Stuw.1", None, None],
            "bronklasse": ["Inlaat", "Inlaat", "Inlaat"],
            "bron_opmerking": [
                "DWA, tijdens pieken veel meer",
                "Handmatig gekozen passage",
                None,
            ],
            "bevestigd": [False, True, False],
            "passages": [None, "[[20, 50]]", None],
            "bronrun": [None, run.identity, None],
        },
        geometry=[Point(9.5, 2.5), Point(6.5, 2.5), Point(4.5, 2.5)],
        crs=CRS,
    )
    decisions, blocked = assess(run, points, objects)
    assert blocked == {(50, 60), (20, 40), (20, 50), (30, 40), (30, 50)}
    assert list(decisions.koppelstatus) == ["gekoppeld", "gekoppeld", "te beoordelen"]
    assert json.loads(decisions.loc[1, "passages"]) == [
        [20, 40],
        [20, 50],
        [30, 40],
        [30, 50],
    ]
    assert set(map(tuple, json.loads(decisions.loc[1, "kandidaten"]))) == {
        (20, 40),
        (20, 50),
        (30, 40),
        (30, 50),
    }
    assert run.network.select([50], blocked) == {50: None}
    assert run.network.select([60], blocked) == {60: None}

    decisions.loc[1, "classificatie"] = "Doorlaat"
    reviewed, blocked = assess(run, decisions, objects)
    assert blocked == {(50, 60)}
    assert set(run.network.select([50], blocked)) == {10, 20, 30, 50}
    assert reviewed.loc[1, "bronklasse"] == "Inlaat"
    assert reviewed.loc[1, "bron_opmerking"] == "Handmatig gekozen passage"

    points.loc[1, "bronrun"] = "andere run"
    reviewed, blocked = assess(run, points, objects)
    assert blocked == {(50, 60), (20, 40), (20, 50), (30, 40), (30, 50)}
    assert reviewed.loc[1, "koppelstatus"] == "gekoppeld"


def test_gekoppelde_inlaat_splitst_op_benedenstroomse_tak(
    completed_run,
):
    run = CompletedRun(completed_run)
    objects = structures(run)
    split = Point(2.5, 2.5)
    at_split = run.network.connections.geometry.eq(split)
    run.network.connections.loc[at_split, "kunstwerk_bron_id"] = "stuw:38.Stuw.1"
    stuw = objects.loc[objects.kunstwerkcode.eq("S1")].copy()
    stuw.geometry = [split]

    decisions, blocked = assess(run, stuw.assign(classificatie="Inlaat"), stuw)

    assert decisions.koppelstatus.tolist() == ["gekoppeld"]
    assert blocked == {(10, 20), (10, 30)}
    assert json.loads(decisions.passages.iloc[0]) == [[10, 20], [10, 30]]
    selected = decisions.assign(bevestigd=True, passages="[[10, 20]]")
    _, blocked = assess(run, selected, stuw)
    assert blocked == {(10, 20), (10, 30)}
    assert set(run.network.select([20], blocked)) == {20}
    assert set(run.network.select([30], blocked)) == {30}

    segments = run.network.segments.copy()
    segments.geometry = segments.geometry.reverse()
    run.network = DrainageNetwork(segments, run.network.connections)
    decisions, blocked = assess(run, stuw.assign(classificatie="Inlaat"), stuw)
    assert decisions.koppelstatus.tolist() == ["gekoppeld"]
    assert blocked == {(20, 10), (30, 10)}


@pytest.mark.parametrize("both_outgoing", [True, False])
def test_waterscheiding_volgt_uit_segmentrichting(completed_run, both_outgoing):
    run = CompletedRun(completed_run)
    segments = run.network.segments.copy()
    # Segment 50 ends at the weir, segment 60 starts there. Reverse one
    # to obtain either two outgoing or two incoming segments.
    segment = 50 if both_outgoing else 60
    line = segments.at[segment, "geometry"]
    segments.at[segment, "geometry"] = LineString(list(line.coords)[::-1])
    run.network = DrainageNetwork(segments, run.network.connections)
    stuw = structures(run).query("kunstwerkcode == 'S1'").assign(classificatie="Inlaat")

    decisions, blocked = assess(run, stuw)
    assert ("waterscheiding" in decisions.beoordelingsreden.iloc[0]) == both_outgoing
    assert not blocked


def test_inlaat_bij_gegroepeerde_eindpunten_volgt_de_fysieke_aansluiting(completed_run):
    run = CompletedRun(completed_run)
    stuw = structures(run).query("kunstwerkcode == 'S1'").copy()
    stuw.geometry = [Point(6.5, 2.5)]
    connections = run.network.connections.copy()
    connections.loc[
        connections.geometry.eq(stuw.geometry.iloc[0]), "kunstwerk_bron_id"
    ] = "stuw:38.Stuw.1"
    segments = run.network.segments.copy()
    segments.at[40, "geometry"] = LineString([(6.5, 3.7), (6.5, 4.5)])
    run.network = DrainageNetwork(segments, connections)

    decisions, blocked = assess(run, stuw.assign(classificatie="Inlaat"), stuw)
    assert decisions.koppelstatus.tolist() == ["gekoppeld"]
    assert json.loads(decisions.kandidaten.iloc[0]) == [[20, 50], [30, 50]]
    assert blocked == {(20, 50), (30, 50)}
    assert set(run.network.select([40], blocked)) == {10, 20, 30, 40}


def test_afzonderlijke_netwerken_op_hetzelfde_punt_blijven_gescheiden(completed_run):
    run = CompletedRun(completed_run)
    junction = Point(6.5, 2.5)
    connections = run.network.connections.copy()
    at_node = connections.geometry.eq(junction)
    # Two independent networks cross at the same XY. The structure belongs
    # only to the 20 -> 50 passage, and 30 -> 40 stays open.
    connections = connections.loc[
        ~(at_node & connections.van_segment.eq(40) & connections.naar_segment.eq(20))
    ].copy()
    connections.loc[connections.van_segment.eq(50), "kunstwerk_bron_id"] = (
        "stuw:38.Stuw.1"
    )
    run.network = DrainageNetwork(run.network.segments, connections)
    stuw = structures(run).query("kunstwerkcode == 'S1'").copy()
    stuw.geometry = [junction]
    _, blocked = assess(run, stuw.assign(classificatie="Inlaat"), stuw)
    assert blocked == {(20, 50)}
    unknown = stuw[["geometry"]].assign(classificatie="Inlaat")
    decision, blocked = assess(run, unknown, stuw.iloc[0:0])
    assert not blocked
    assert decision.koppelstatus.tolist() == ["te beoordelen"]


def test_classificatie_op_locatie_gebruikt_alleen_een_eenduidige_verbinding(
    completed_run,
):
    run = CompletedRun(completed_run)
    points = gpd.GeoDataFrame(
        {
            "classificatie": ["Inlaat", "Inlaat", "Inlaat"],
            "kunstwerkcode": [None, None, "Onbekend"],
        },
        geometry=[Point(9.5, 2.5), Point(6.5, 2.5), Point(9.5, 2.5)],
        crs=CRS,
    )
    decisions, blocked = assess(run, points)
    assert blocked == {(50, 60), (20, 40), (20, 50), (30, 40), (30, 50)}
    assert decisions.koppelstatus.tolist() == ["gekoppeld"] * 3
    assert decisions.loc[2, "bron_kunstwerkcode"] == "Onbekend"
    assert decisions.loc[2, "kunstwerkcode"] == "S1"
    assert decisions.loc[2, "nen3610id"] == "NL.WBHCODE.38.Stuw.1"
    reopened, blocked = assess(run, decisions)
    assert blocked == {(50, 60), (20, 40), (20, 50), (30, 40), (30, 50)}
    assert list(reopened.koppelstatus) == list(decisions.koppelstatus)


def test_punt_zonder_type_koppelt_aan_dichtstbijzijnde_hydamo_binnen_zoekafstand(
    completed_run,
):
    run = CompletedRun(completed_run)
    identifier = "NL.WBHCODE.38.Duikersifonhevel.41"
    _write(
        completed_run / "hydamo.gpkg",
        "duikersifonhevel",
        {"nen3610id": [identifier], "code": ["D1"]},
        [LineString([(6.5, 2.5), (8.5, 2.5)])],
    )
    points = gpd.GeoDataFrame(
        {
            "classificatie": ["Doorlaat"] * 4,
            "kunstwerktype": [None, "Punt", None, None],
            "bron_type": [None, None, "Regelmiddel", None],
            "kunstwerkcode": ["C1"] * 4,
            "hydamo_afstand_m": pd.array([None] * 4, dtype="string"),
            "bgt_afstand_m": pd.array([None] * 4, dtype="string"),
        },
        geometry=[
            Point(8.7, 2.5),
            Point(6.5, 2.5 + run.tolerance - 0.001),
            Point(6.5, 2.5),
            Point(6.5, 2.5 + run.tolerance + 0.001),
        ],
        crs=CRS,
    )
    rows, _ = assess(run, points)
    assert rows.koppelbron.iloc[:3].tolist() == ["HyDAMO"] * 3
    assert rows.hydamo_afstand_m.iloc[0] == pytest.approx(0.2)
    assert rows.nen3610id.iloc[:3].tolist() == [identifier] * 3
    assert rows.kunstwerktype.iloc[:3].tolist() == ["duiker/sifon/hevel"] * 3
    assert rows.bron_kunstwerkcode.iloc[:3].tolist() == ["C1"] * 3
    assert rows.bronmelding.iloc[:3].eq("").all()
    assert (
        rows.loc[3, "bronmelding"]
        == "Geen HyDAMO-kunstwerk binnen 1,41 m gevonden. BGT niet volledig gecontroleerd."
    )
    assert rows.loc[3, "beoordelingsreden"] == ""
    assert rows.classificatie.eq("Doorlaat").all()
    assert rows.nen3610id.isna().iloc[3]


def test_even_verre_kunstwerken_vereisen_eenduidige_broncode(completed_run):
    run = CompletedRun(completed_run)
    _write(
        completed_run / "hydamo.gpkg",
        "afsluitmiddel",
        {"nen3610id": ["A1"], "code": ["K1"]},
        [Point(9.5, 2.5)],
    )
    points = gpd.GeoDataFrame(
        {"classificatie": ["Inlaat", "Inlaat"], "kunstwerkcode": [None, "K1"]},
        geometry=[Point(9.5, 2.5)] * 2,
        crs=CRS,
    )
    rows, _ = assess(run, points)
    assert rows.nen3610id.isna().iloc[0]
    assert rows.loc[0, "passages"] == "[]"
    assert "even dicht" in rows.loc[0, "beoordelingsreden"]
    assert rows.loc[1, "nen3610id"] == "A1"


def test_getypeerde_inlaat_koppelt_aan_de_dichtstbijzijnde_stuw(completed_run):
    run = CompletedRun(completed_run)
    objects = structures(run)
    stuw = objects.loc[objects.kunstwerktype.eq("stuw")].copy()
    other = stuw.copy()
    other["nen3610id"] = "NL.WBHCODE.38.Stuw.2"
    other["kunstwerkcode"] = "S2"
    other.geometry = [Point(10.3, 2.5)]
    objects = pd.concat([objects, other], ignore_index=True)
    points = gpd.GeoDataFrame(
        {
            "classificatie": ["Inlaat", "Inlaat", "Inlaat"],
            "kunstwerktype": ["stuw", "stuw", "stuw"],
            "nen3610id": [None, None, "NL.WBHCODE.38.Stuw.2"],
        },
        geometry=[Point(9.6, 2.5), Point(9.9, 2.5), Point(9.6, 2.5)],
        crs=CRS,
    )
    decisions, blocked = assess(run, points, objects)
    assert blocked == {(50, 60)}
    assert decisions.loc[0, "nen3610id"] == "NL.WBHCODE.38.Stuw.1"
    assert decisions.loc[0, "koppelstatus"] == "gekoppeld"
    assert decisions.loc[1, "koppelstatus"] == "te beoordelen"
    assert "even dicht" in decisions.loc[1, "beoordelingsreden"]
    assert decisions.loc[2, "nen3610id"] == "NL.WBHCODE.38.Stuw.2"


def test_kunstwerk_op_afstand_wordt_verklaard_en_id_blijft_leidend(completed_run):
    run = CompletedRun(completed_run)
    points = gpd.GeoDataFrame(
        {
            "classificatie": ["Inlaat"] * 3,
            "kunstwerktype": ["stuw"] * 3,
            "kunstwerkcode": ["S1", "S1", "andere broncode"],
            "nen3610id": [None, "onbekend-id", None],
        },
        geometry=[Point(0.25, 2.5), Point(9.5, 2.5), Point(10, 2.5)],
        crs=CRS,
    )
    decisions, blocked = assess(run, points)
    assert decisions.koppelstatus.tolist() == [
        "te beoordelen",
        "te beoordelen",
        "gekoppeld",
    ]
    assert decisions.loc[0, "bronmelding"] == (
        "Geen HyDAMO-kunstwerk binnen 1,41 m gevonden. BGT niet volledig gecontroleerd."
    )
    assert decisions.loc[0, "beoordelingsreden"] == "Stuw S1 ligt 9 m verderop."
    assert (
        decisions.loc[1, "beoordelingsreden"]
        == "Geen HyDAMO-stuw met dit HyDAMO-ID binnen 1,41 m."
    )
    assert decisions.loc[2, "nen3610id"] == "NL.WBHCODE.38.Stuw.1"
    assert blocked == {(50, 60)}


@pytest.mark.parametrize(("point_x", "expected"), [(9.5, {(50, 60)}), (8.0, set())])
def test_inlaat_bij_duiker_gebruikt_het_dichtstbijzijnde_knooppunt(
    completed_run, point_x, expected
):
    run = CompletedRun(completed_run)
    run.tolerance = 4
    identifier = "NL.WBHCODE.38.Duikersifonhevel.41"
    _write(
        completed_run / "hydamo.gpkg",
        "duikersifonhevel",
        {"nen3610id": [identifier], "code": ["D41"]},
        [LineString([(6.5, 2.502), (9.5, 2.502)])],
    )
    points = gpd.GeoDataFrame(
        {"classificatie": ["Inlaat"], "kunstwerktype": ["Punt"]},
        geometry=[Point(point_x, 2.502)],
        crs=CRS,
    )

    decisions, blocked = assess(run, points)

    assert decisions.loc[0, "nen3610id"] == identifier
    assert blocked == expected
    if not expected:
        assert (
            "2 verschillende netwerkknooppunten"
            in decisions.loc[0, "beoordelingsreden"]
        )


def test_broncontrole_toont_nabije_ids_zonder_de_stuw_te_koppelen(completed_run):
    run = CompletedRun(completed_run)
    bgt = completed_run / "berekening" / "signaalkaart" / "bgt_duikers.gpkg"
    bgt.parent.mkdir()
    _write(
        bgt,
        "bgt_duiker",
        {"namespace": ["NL.IMGeo"], "lokaalID": ["G.1"]},
        [LineString([(2, 1), (2, 2)])],
    )
    _write(
        completed_run / "hydamo.gpkg",
        "duikersifonhevel",
        {"nen3610id": ["NL.WBHCODE.38.Duikersifonhevel.41"]},
        [LineString([(2.2, 1), (2.2, 2)])],
    )
    points = gpd.GeoDataFrame(
        {"classificatie": ["Inlaat"] * 3, "kunstwerktype": ["stuw"] * 3},
        geometry=[Point(2, 1.5), Point(0.1, 4.7), Point(4, 0.15)],
        crs=CRS,
    )
    rows, blocked = assess(run, points)
    assert not blocked
    assert rows.loc[0, "bgt_id_nabij"] == "NL.IMGeo.G.1"
    assert rows.loc[0, "hydamo_id_nabij"] == "NL.WBHCODE.38.Duikersifonhevel.41"
    assert rows.loc[0, "bronmelding"] == ""
    assert rows.loc[1, "hydamo_id_nabij"] == "NL.WBHCODE.38.Gemaal.1"
    assert (
        rows.loc[2, "bronmelding"]
        == "Geen kunstwerk binnen 1,41 m gevonden in HyDAMO of BGT."
    )


@pytest.mark.parametrize("klasse", ["Inlaat", "Doorlaat"])
def test_klasseveld_bepaalt_passage_ongeacht_broncommentaar(completed_run, klasse):
    run = CompletedRun(completed_run)
    points = gpd.GeoDataFrame(
        {
            "classificatie": [klasse],
            "nen3610id": ["NL.WBHCODE.38.Stuw.1"],
            "bron_opmerking": ["Inlaat is gok"],
            "bronvoorbehoud": ["De leverancier twijfelt aan de bronklasse."],
        },
        geometry=[Point(9.5, 2.5)],
        crs=CRS,
    )

    decisions, blocked = assess(run, points)
    assert blocked == ({(50, 60)} if klasse == "Inlaat" else set())
    assert json.loads(decisions.loc[0, "passages"]) == [[50, 60]]
    assert decisions.loc[0, "beoordelingsreden"] == ""
    assert decisions.loc[0, "bron_opmerking"] == "Inlaat is gok"

    ambiguous = points.copy()
    ambiguous.geometry = [Point(6.5, 2.5)]
    decisions, blocked = assess(run, ambiguous.assign(classificatie="Doorlaat"))
    assert not blocked
    assert decisions.loc[0, "koppelstatus"] == "ongekoppeld"


def test_ontbrekend_tegelraster_heeft_gerichte_melding(completed_run):
    missing = completed_run / "berekening" / "tegels" / "oost" / "ldd.tif"
    missing.unlink()
    with pytest.raises(ValueError, match=r"oost.*ldd\.tif"):
        CompletedRun(completed_run)


def test_ldd_volgt_d8_over_interne_tegelgrens(completed_run, tmp_path):
    goals = tmp_path / "doelen.gpkg"
    _write(
        goals,
        "doelen",
        {
            "doel_id": ["tegelgrens"],
            "segment_id": [20],
        },
        [Point(5.5, 3.5)],
    )
    output = analyze(completed_run, goals)
    area = gpd.read_file(output, layer="afvoergebied").geometry.iloc[0]

    assert area.area == pytest.approx(6)
    assert area.covers(Point(4.5, 3.5))
    assert area.covers(Point(5.5, 3.5))
    assert not area.covers(Point(4.5, 1.5))


def test_doel_ver_buiten_segment_meldt_ontbrekende_doelcel(completed_run):
    run = CompletedRun(completed_run)
    goals = gpd.GeoDataFrame(
        {"doel_id": ["afgelegen"], "segment_id": [50]},
        geometry=[Point(1, 4)],
        crs=CRS,
    )
    with pytest.raises(ValueError, match="Geen geschikte doelcel voor segment 50"):
        resolve_goals(run, goals)


@pytest.mark.parametrize("open_class", ["Doorlaat", "Uitlaat"])
@pytest.mark.parametrize("reverse", [False, True])
def test_tegenstrijdige_klassen_voor_dezelfde_passage(
    completed_run, open_class, reverse
):
    run = CompletedRun(completed_run)
    points = gpd.GeoDataFrame(
        {
            "classificatie": ["Inlaat", open_class],
            "naam": ["Aangeleverde inlaat", "Tweede levering"],
            "bevestigd": [True, True],
            "passages": ["[[20, 50]]", "[[20, 50]]"],
            "bronrun": [run.identity, run.identity],
        },
        geometry=[Point(6.5, 2.5)] * 2,
        crs=CRS,
    )

    if reverse:
        points = points.iloc[::-1]
    result, blocked = assess(run, points)
    assert not blocked
    assert result.koppelstatus.tolist() == ["te beoordelen"] * 2
    assert result.beoordelingsreden.str.contains("Aangeleverde inlaat").all()
    assert result.beoordelingsreden.str.contains("Tweede levering").all()
    assert not result.passages.eq("[]").any()


@pytest.mark.parametrize("open_class", ["Doorlaat", "Uitlaat"])
@pytest.mark.parametrize("grouped", [False, True])
def test_tegenstrijdige_klassen_bij_stuw_met_meerdere_takken(
    completed_run, tmp_path, open_class, grouped
):
    run = CompletedRun(completed_run)
    split = Point(2.5, 2.5)
    stuw = structures(run).query("kunstwerkcode == 'S1'").set_geometry([split])
    at_split = run.network.connections.geometry.eq(split)
    run.network.connections.loc[at_split, "kunstwerk_bron_id"] = (
        "stuw:38.Stuw.2" if grouped else "stuw:38.Stuw.1"
    )
    points = gpd.GeoDataFrame(
        {
            "classificatie": ["Inlaat", open_class],
            "kunstwerktype": ["stuw", "stuw"],
            "nen3610id": ["NL.WBHCODE.38.Stuw.1"] * 2,
        },
        geometry=[split, split],
        crs=CRS,
    )

    assessed, blocked = assess(run, points, stuw)
    assert assessed.koppelstatus.tolist() == ["te beoordelen"] * 2
    assert assessed.beoordelingsreden.str.contains("Tegenstrijdige klassen").all()
    assert assessed.passages.tolist() == ["[[10, 20], [10, 30]]", "[]"]
    assert not blocked
    assert set(run.network.select([20], blocked)) == {10, 20}
    assert set(run.network.select([30], blocked)) == {10, 30}

    snapshot = tmp_path / "ouder.gpkg"
    assessed.assign(koppelstatus=["gekoppeld", "ongekoppeld"]).to_file(
        snapshot, layer="kunstwerkclassificaties", index=False
    )
    reopened, blocked = lees_opgeslagen_classificaties(run, snapshot, stuw)
    assert reopened.koppelstatus.tolist() == ["te beoordelen"] * 2
    assert not blocked


@pytest.mark.parametrize("open_class", ["Doorlaat", "Uitlaat"])
@pytest.mark.parametrize(
    "open_link",
    [
        "zelfde",
        "naast_stuw",
        "weerszijden",
        "gelijke_afstand",
        "onbekend",
        "handmatig",
        "andere_locatie",
    ],
)
def test_beoordeling_herkent_fysieke_splitsing_bij_nabij_knooppunt(
    completed_run, tmp_path, open_class, open_link
):
    run = CompletedRun(completed_run)
    run.tolerance = 2 * 2**0.5
    split = Point(2.5, 2.5)
    old_merge, nearby_merge = (6.5, 2.5), (5.0, 2.5)
    segments = run.network.segments.copy()
    segments.geometry = [
        LineString([nearby_merge if xy == old_merge else xy for xy in line.coords])
        for line in segments.geometry
    ]
    connections = run.network.connections.copy()
    connections.geometry = connections.geometry.where(
        ~connections.geometry.eq(Point(old_merge)), Point(nearby_merge)
    )
    connections.loc[connections.geometry.eq(split), "kunstwerk_bron_id"] = (
        "stuw:38.Stuw.2"
    )
    run.network = DrainageNetwork(segments, connections)

    stuw_id = "NL.WBHCODE.38.Stuw.1"
    unknown_id = "NL.WBHCODE.38.Stuw.999"
    inlet_id = unknown_id if open_link == "handmatig" else stuw_id
    open_id = unknown_id if open_link in {"onbekend", "handmatig"} else stuw_id
    inlet_location, open_location = {
        "naast_stuw": (Point(2.25, 2.5), Point(2.25, 2.5)),
        "weerszijden": (Point(2.4, 2.5), Point(2.6, 2.5)),
        "gelijke_afstand": (split, Point(3.75, 2.5)),
        "andere_locatie": (split, Point(3.0, 2.5)),
    }.get(open_link, (split, split))
    stuw = structures(run).query("kunstwerkcode == 'S1'").set_geometry([split])
    if open_link == "andere_locatie":
        stuw = pd.concat([stuw, stuw.set_geometry([open_location])], ignore_index=True)
    rows = gpd.GeoDataFrame(
        {
            "classificatie": ["Inlaat", open_class],
            "kunstwerktype": ["stuw", "stuw"],
            "nen3610id": [inlet_id, open_id],
        },
        geometry=[inlet_location, open_location],
        crs=CRS,
    )
    if open_link == "handmatig":
        rows["bevestigd"] = [True, False]
        rows["bronrun"] = run.identity
        rows["passages"] = ["[[10, 20], [10, 30]]", "[]"]
    assessed, live_blocked = assess(run, rows, stuw)
    active_edges = {(10, 20), (10, 30)}
    separate_statuses = ["gekoppeld", "ongekoppeld"]
    conflict = open_link in {"zelfde", "naast_stuw", "weerszijden", "gelijke_afstand"}
    expected_statuses = ["te beoordelen"] * 2 if conflict else separate_statuses
    assert assessed.koppelstatus.tolist() == expected_statuses
    assert live_blocked == (set() if conflict else active_edges)
    assert active_edges <= set(map(tuple, json.loads(assessed.kandidaten.iloc[1])))

    # Oudere beoordelingen lieten de inlaat beide takken afsluiten.
    assessed["koppelstatus"] = separate_statuses
    assessed.loc[0, "beoordelingsreden"] = ""
    if conflict:
        assessed.loc[1, "beoordelingsreden"] = (
            "Bij dit punt liggen 2 verschillende netwerkknooppunten."
        )
    snapshot = tmp_path / "ouder.gpkg"
    assessed.to_file(snapshot, layer="kunstwerkclassificaties", index=False)

    reopened, blocked = lees_opgeslagen_classificaties(run, snapshot, stuw)
    assert reopened.koppelstatus.tolist() == expected_statuses
    assert reopened.passages.tolist() == assessed.passages.tolist()
    assert blocked == live_blocked

    (completed_run / "hydamo.gpkg").unlink()
    reopened, blocked = lees_opgeslagen_classificaties(run, snapshot)
    assert reopened.passages.tolist() == assessed.passages.tolist()
    if open_link == "gelijke_afstand":
        assert reopened.koppelstatus.tolist() == separate_statuses
        assert blocked == active_edges
    else:
        assert reopened.koppelstatus.tolist() == expected_statuses
        assert blocked == live_blocked


@pytest.mark.parametrize("open_class", ["Doorlaat", "Uitlaat"])
@pytest.mark.parametrize(("open_x", "conflict"), [(2.5, True), (4.5, False)])
def test_beoordeling_herkent_conflict_op_eenduidige_locatie(
    completed_run, tmp_path, open_class, open_x, conflict
):
    manifest = completed_run / "run.json"
    metadata = json.loads(manifest.read_text(encoding="utf-8"))
    metadata["parameters"]["resolution_m"] = 1.5
    manifest.write_text(json.dumps(metadata), encoding="utf-8")
    run = CompletedRun(completed_run)
    rows = gpd.GeoDataFrame(
        {"classificatie": ["Inlaat", open_class]},
        geometry=[Point(2.5, 2.5), Point(open_x, 2.5)],
        crs=CRS,
    )
    live, live_blocked = assess(run, rows)
    inlet_edges = {(10, 20), (10, 30)}
    separate_statuses = ["gekoppeld", "ongekoppeld"]
    expected_statuses = ["te beoordelen"] * 2 if conflict else separate_statuses
    assert live.koppelstatus.tolist() == expected_statuses
    assert live_blocked == (set() if conflict else inlet_edges)
    assert inlet_edges <= set(map(tuple, json.loads(live.kandidaten.iloc[1])))
    assert live.bronmelding.iloc[1]

    live["koppelstatus"] = separate_statuses
    live.loc[0, "beoordelingsreden"] = ""
    if conflict:
        live.loc[1, "beoordelingsreden"] = ""
    snapshot = tmp_path / "ouder.gpkg"
    live.to_file(snapshot, layer="kunstwerkclassificaties", index=False)

    reopened, blocked = lees_opgeslagen_classificaties(run, snapshot)
    assert reopened.koppelstatus.tolist() == expected_statuses
    assert reopened.passages.tolist() == live.passages.tolist()
    assert blocked == live_blocked
    assert sorted(run.network.select([20], blocked)) == ([10, 20] if conflict else [20])
    assert sorted(run.network.select([30], blocked)) == ([10, 30] if conflict else [30])


@pytest.mark.parametrize(
    ("location", "types", "ids", "target", "edges"),
    [
        (
            Point(9.5, 2.5),
            ["stuw", "stuw"],
            ["NL.WBHCODE.38.Stuw.1", "NL.WBHCODE.38.Stuw.999"],
            60,
            {(50, 60)},
        ),
        (
            Point(2.5, 2.5),
            [None, "punt"],
            [None, "NL.WBHCODE.38.Stuw.999"],
            20,
            {(10, 20), (10, 30)},
        ),
    ],
)
def test_actuele_basisclassificaties_werken_zonder_oorspronkelijke_hydamo(
    completed_run, tmp_path, location, types, ids, target, edges
):
    rows = gpd.GeoDataFrame(
        {
            "classificatie": ["Inlaat", "Doorlaat"],
            "kunstwerktype": types,
            "nen3610id": ids,
        },
        geometry=[location] * 2,
        crs=CRS,
    )
    saved, blocked = assess(CompletedRun(completed_run), rows)
    assert saved.koppelstatus.tolist() == ["gekoppeld", "ongekoppeld"]
    assert set(map(tuple, json.loads(saved.kandidaten.iloc[1]))) == edges
    assert blocked == edges
    saved.to_file(
        completed_run / "inlaten-en-doorlaten.gpkg",
        layer="kunstwerkclassificaties",
        index=False,
    )
    _register_classifications(completed_run)
    goals = tmp_path / "doelen.gpkg"
    _write(goals, "doelen", {"doel_id": ["beneden"], "segment_id": [target]}, [None])

    (completed_run / "hydamo.gpkg").unlink()
    output = analyze(completed_run, goals)

    decisions = gpd.read_file(output, layer="kunstwerkclassificaties")
    assert decisions.koppelstatus.tolist() == ["gekoppeld", "ongekoppeld"]
    assert decisions.passages.tolist() == saved.passages.tolist()
    assert list(gpd.read_file(output, layer="waterlopen").segment_id) == [target]


@pytest.mark.parametrize("target", [0, 10])
def test_oude_run_slaat_alleen_werkelijk_lege_tegel_over(completed_run, target):
    tiles = completed_run / "berekening" / "tegels"
    _write(
        tiles / "tiles.gpkg",
        "tiles",
        {"tile_id": ["west", "oost", "extra"]},
        [box(0, 0, 5, 5), box(5, 0, 11, 5), box(11, 0, 16, 5)],
    )
    extra = tiles / "extra"
    extra.mkdir()
    _raster(
        extra / "hydroobject_segment.tif", np.full((5, 5), target, dtype="int32"), 11, 0
    )
    if target:
        with pytest.raises(ValueError, match="Ontbrekend tegelraster: .*ldd.tif"):
            CompletedRun(completed_run)
    else:
        assert CompletedRun(completed_run).tiles.index.tolist() == ["west", "oost"]


def test_extra_bovenstrooms_doelsegment_verkleint_het_gebied_niet(
    completed_run, tmp_path
):
    outputs = {}
    for name, ids, geometries in (
        ("beneden", [60], [None]),
        ("samen", [50, 60], [Point(7.6, 2.75), None]),
    ):
        goals = tmp_path / f"{name}-doelen.gpkg"
        _write(
            goals,
            "doelen",
            {"doel_id": ["beek"] * len(ids), "segment_id": ids},
            geometries,
        )
        outputs[name] = analyze(completed_run, goals)

    areas = {
        name: gpd.read_file(path, layer="afvoergebied").geometry.iloc[0]
        for name, path in outputs.items()
    }
    assert areas["beneden"].equals(areas["samen"])
    lines = gpd.read_file(outputs["samen"], layer="waterlopen").set_index("segment_id")
    assert lines.at[50, "geometry"].coords[-1] == (9.5, 2.5)

    # A closed transition isolates the first target; its own goal-cell still bounds it.
    classes = tmp_path / "inlaat.gpkg"
    _write(
        classes,
        "kunstwerkclassificaties",
        {"classificatie": ["Inlaat"], "kunstwerkcode": ["S1"]},
        [Point(9.5, 2.5)],
    )
    separated = analyze(completed_run, tmp_path / "samen-doelen.gpkg", classes)
    lines = gpd.read_file(separated, layer="waterlopen").set_index("segment_id")
    assert lines.at[50, "geometry"].coords[-1] == (7.5, 2.5)


@pytest.mark.parametrize("old_policy", [None, "directe-passages-v1"])
@pytest.mark.parametrize("saved_conflict", [False, True])
def test_basisrun_bewaart_oude_beslissingen_tot_expliciete_herbeoordeling(
    completed_run, tmp_path, old_policy, saved_conflict
):
    source = tmp_path / "levering.gpkg"
    _write(source, "punten", {"functie": ["Inlaat"]}, [Point(2.5, 2.5)])
    run = CompletedRun(completed_run)
    saved, blocked = read_analysis_classifications(
        run, source, layer="punten", field="functie"
    )
    assert blocked == {(10, 20), (10, 30)}
    assert saved.koppelstatus.tolist() == ["gekoppeld"]
    if saved_conflict:
        saved.loc[0, "koppelstatus"] = "te beoordelen"
        saved.loc[0, "beoordelingsreden"] = "Eerder vastgesteld conflict."
    else:
        saved.loc[0, "passages"] = "[[10, 20]]"
    snapshot = completed_run / "inlaten-en-doorlaten.gpkg"
    saved.to_file(snapshot, layer="kunstwerkclassificaties", index=False)
    _register_classifications(completed_run, old_policy=old_policy)
    run = CompletedRun(completed_run)
    moved_source = source.rename(tmp_path / "origineel.gpkg")

    inherited, blocked = read_analysis_classifications(run, None)
    assert inherited.koppelstatus.tolist() == saved.koppelstatus.tolist()
    assert inherited.beoordelingsreden.tolist() == saved.beoordelingsreden.tolist()
    assert inherited.passages.tolist() == saved.passages.tolist()
    assert blocked == (set() if saved_conflict else {(10, 20)})

    reviewed, blocked = read_analysis_classifications(
        run, moved_source, layer="punten", field="functie"
    )
    assert reviewed.koppelstatus.tolist() == ["gekoppeld"]
    assert blocked == {(10, 20), (10, 30)}


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("bronrun", "andere-run", "andere basisrun"),
        ("koppelstatus", "onbekende status", "Ongeldige koppelstatus"),
        ("passages", "geen JSON", "Ongeldige opgeslagen passages"),
        ("passages", "[[20, 10]]", "Ongeldige opgeslagen passages"),
    ],
)
def test_basisrun_stopt_bij_ongeldige_opgeslagen_inlaatbeoordeling(
    completed_run, field, value, message
):
    snapshot = completed_run / "inlaten-en-doorlaten.gpkg"
    data = {
        "classificatie": ["Inlaat"],
        "bronrun": [CompletedRun(completed_run).identity],
        "koppelstatus": ["gekoppeld"],
        "passages": ["[[10, 20]]"],
    }
    data[field] = [value]
    _write(snapshot, "kunstwerkclassificaties", data, [Point(2.5, 2.5)])
    _register_classifications(completed_run)

    with pytest.raises(ValueError, match=message):
        read_analysis_classifications(CompletedRun(completed_run), None)


def _register_classifications(run, *, old_policy=None):
    manifest = run / "run.json"
    metadata = json.loads(manifest.read_text(encoding="utf-8"))
    with (run / "inlaten-en-doorlaten.gpkg").open("rb") as stream:
        checksum = file_digest(stream, "sha256").hexdigest()
    info = {
        "bestand": "inlaten-en-doorlaten.gpkg",
        "laag": "kunstwerkclassificaties",
        "sha256": checksum,
    }
    if old_policy is not None:
        info["koppelbeleid"] = old_policy
    metadata["kunstwerkclassificaties"] = info
    manifest.write_text(json.dumps(metadata), encoding="utf-8")


def test_model_in_runmap_combineert_historische_inlaat_en_vispassage(
    completed_run, tmp_path
):
    from afwateringseenheden.area_sets import calculate_area_set
    from afwateringseenheden.model import (
        CONNECTIONS_LAYER,
        MODEL_FILENAME,
        SEGMENTS_LAYER,
        append_model_data,
    )

    model = completed_run / MODEL_FILENAME
    network = completed_run / "watersysteem.gpkg"
    segments = gpd.read_file(network, layer=SEGMENTS_LAYER)
    segments.assign(
        fid=segments.segment_id, segment_key=segments.segment_id.astype(str)
    ).to_file(network, layer=SEGMENTS_LAYER, index=False)
    connections = gpd.read_file(network, layer=CONNECTIONS_LAYER)
    connections.assign(
        objecttype=None,
        kunstwerk_code=None,
        kunstwerk_naam=None,
        kunstwerk_waterbeheercode=None,
    ).to_file(network, layer=CONNECTIONS_LAYER, index=False)
    run = CompletedRun(completed_run)
    fish = gpd.GeoDataFrame(
        {
            "ingangen": ["[[10, 30]]"],
            "verbindingen": ["[[10, 30], [30, 50]]"],
            "bron": ["BGT"],
            "reden": ["BGT-vispassage op de omweg."],
        },
        geometry=[segments.loc[segments.segment_id.eq(30), "geometry"].iloc[0]],
        crs=CRS,
    )
    append_model_data(
        model,
        network,
        run.coverage,
        run.metadata
        | {
            "area_name": "Test",
            "software_version": "1.0.0",
            "source_versions": {},
            "parameters": run.metadata["parameters"]
            | {"crs": CRS, "max_segment_length_m": 500},
        },
        vispassages=fish,
    )
    # In het zelfstandige model komen de laag-FID's overeen met de segment-ID's.
    for tile in run.tiles.index:
        for name in ("hydroobject_segment.tif", "subcatchments.tif"):
            with rasterio.open(run.tile_dir / tile / name, "r+") as raster:
                values = raster.read(1)
                raster.write(np.where(values > 0, values * 10, values), 1)
    snapshot = completed_run / "inlaten-en-doorlaten.gpkg"
    _write(
        snapshot,
        "kunstwerkclassificaties",
        {
            "classificatie": ["Inlaat"],
            "bronrun": [run.identity],
            "koppelstatus": ["gekoppeld"],
            "passages": ["[[20, 50]]"],
        },
        [Point(6.5, 2.5)],
    )
    goals = tmp_path / "doelen.gpkg"
    _write(
        goals,
        "doelen",
        {"doel_id": ["beneden"], "segment_id": [50], "heel_segment": [True]},
        [Point(9, 2.5)],
    )

    for registered in (False, True):
        if registered:
            _register_classifications(completed_run)
        result = analyze(completed_run, goals)
        assert set(gpd.read_file(result, layer="waterlopen").segment_id) == {30, 50}
        points = gpd.read_file(result, layer="kunstwerkclassificaties")
        assert points.passages.tolist() == ["[[20, 50]]"]
        fish_result = gpd.read_file(result, layer="vispassages")
        assert fish_result.status.tolist() == ["dicht"]
        assert fish_result.herkenning.tolist() == fish.reden.tolist()
        assert fish_result.reden.str.contains("Ingang standaard gesloten").all()

    manifest = completed_run / "run.json"
    metadata = json.loads(manifest.read_text(encoding="utf-8"))
    metadata["kunstwerkclassificaties"]["sha256"] = "0" * 64
    manifest.write_text(json.dumps(metadata), encoding="utf-8")
    with pytest.raises(
        ValueError, match="inlaten en doorlaten van de basisrun zijn gewijzigd"
    ):
        analyze(completed_run, goals)

    alternative = tmp_path / "doorlaat.gpkg"
    _write(
        alternative,
        "kunstwerkclassificaties",
        {"classificatie": ["Doorlaat"]},
        [Point(6.5, 2.5)],
    )
    for result in (
        analyze(completed_run, goals, inherit_classifications=False),
        analyze(completed_run, goals, alternative),
        analyze(completed_run, goals, selected="alles_open"),
        calculate_area_set(
            completed_run, goals, "alles_open", "model", include_waterways=True
        ),
    ):
        assert set(gpd.read_file(result, layer="waterlopen").segment_id) == {
            10,
            20,
            30,
            50,
        }
        assert gpd.read_file(result, layer="vispassages").status.tolist() == ["dicht"]


@pytest.mark.parametrize(
    ("present", "registered", "skip_flag"),
    [
        (False, False, None),
        (True, False, None),
        (True, True, None),
        (True, True, "--zonder-inlaten"),
        (True, True, "--zonder-basisclassificaties"),
    ],
)
def test_cli_erft_classificaties_uit_basisrun(
    completed_run, tmp_path, present, registered, skip_flag
):
    classes = completed_run / "inlaten-en-doorlaten.gpkg"
    if present:
        _write(
            classes,
            "kunstwerkclassificaties",
            {"classificatie": [" iNLAAT ", " uItLaAt "]},
            [Point(6.5, 2.5), Point(9.5, 2.5)],
        )
    goals = tmp_path / "doelen.gpkg"
    _write(
        goals,
        "doelen",
        {"doel_id": ["beneden"], "segment_id": [60]},
        [None],
    )
    output = tmp_path / "resultaat.gpkg"
    script = Path(__file__).resolve().parents[1] / "scripts" / "afwateringseenheden.py"
    if registered:
        _register_classifications(completed_run)
    source_contents = classes.read_bytes() if present else None
    skip_options = [skip_flag] if skip_flag is not None else []

    result = subprocess.run(
        [
            sys.executable,
            str(script),
            "--bestaande-run",
            str(completed_run),
            "--bovenstrooms-gebied",
            str(goals),
            "--analyse-uitvoer",
            str(output),
            *skip_options,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    lines = set(gpd.read_file(output, layer="waterlopen").segment_id)
    if present and skip_flag is None:
        assert "Inlaten uit de basisrun. Afgesloten passages:" in result.stderr
        assert lines == {50, 60}
        assert gpd.read_file(
            output, layer="kunstwerkclassificaties"
        ).classificatie.tolist() == ["Inlaat", "Uitlaat"]
    else:
        if skip_flag is not None:
            assert "Inlaten uit de basisrun overgeslagen." in result.stderr
        else:
            assert "Geen inlaten opgeslagen in de basisrun." in result.stderr
        assert lines == {10, 20, 30, 50, 60}
        assert "kunstwerkclassificaties" not in gpd.list_layers(output)["name"].tolist()
    assert (classes.read_bytes() if classes.exists() else None) == source_contents


def test_classificatiebron_bewaart_ongeldige_regels_als_signaal(
    completed_run, tmp_path
):
    from afwateringseenheden.classificatiebron import lees_classificaties

    source = tmp_path / "classificaties.gpkg"
    _write(
        source,
        "invoer",
        {"functie": [" iNLAAT ", "doORLAat", " uItLaat ", "Onbekend", None]},
        [
            Point(6.5, 2.5),
            Point(4.5, 3.5),
            Point(9.5, 2.5),
            Point(2.5, 2.5),
            Point(9.5, 2.5),
        ],
    )

    classes = lees_classificaties(source, "invoer", "functie")

    assert classes.classificatie.tolist() == ["Inlaat", "Doorlaat", "Uitlaat", "", ""]
    assert classes.klasse_opmerking.iloc[3:].tolist() == [
        "Onbekende klasse: Onbekend.",
        "Klasse ontbreekt.",
    ]
    assessed, blocked = assess(CompletedRun(completed_run), classes)
    assert assessed.koppelstatus.iloc[3:].tolist() == ["overgeslagen", "overgeslagen"]
    assert blocked == {(20, 40), (20, 50), (30, 40), (30, 50)}


def test_classificatiebron_stopt_als_geen_waarde_geldig_is(tmp_path):
    source = tmp_path / "classificaties.gpkg"
    _write(
        source,
        "invoer",
        {"functie": ["Onbekend", None]},
        [Point(0, 0), Point(1, 0)],
    )

    from afwateringseenheden.classificatiebron import lees_classificaties

    with pytest.raises(ValueError, match="Inlaat, Doorlaat of Uitlaat"):
        lees_classificaties(source, "invoer", "functie")
