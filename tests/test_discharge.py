"""Toets waterbalans, netwerkpassages en herhaalbare stationaire afvoerkaarten."""

import importlib
import json
import sys
from math import fsum
from pathlib import Path
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import pytest
import rasterio
import test_afwateringseenheden_upstream
from afwateringseenheden import discharge_cli
from afwateringseenheden.discharge_rules import (
    prepare_rules,
    read_rule_source,
    read_season_value,
)
from afwateringseenheden.discharge_supply import measure_supply
from afwateringseenheden.specific_discharge import (
    Flow,
    Rule,
    downstream,
    route_discharge,
)
from afwateringseenheden.upstream_network import DrainageNetwork
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point, box
from test_runscript_maken import generator
from test_afwateringseenheden_watersysteem import standalone_model as standalone_model

completed_run = test_afwateringseenheden_upstream.completed_run
CRS = test_afwateringseenheden_upstream.CRS
DischargeWorkspace = importlib.import_module(
    f"{generator.__package__}.discharge_workspace"
).DischargeWorkspace
DischargeOptions = discharge_cli.DischargeOptions
analyse_discharge = discharge_cli.analyse_discharge
read_discharge_scenario = discharge_cli.read_discharge_scenario
write_discharge_scenario = discharge_cli.write_discharge_scenario


def _raster(path, values):
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=2,
        height=2,
        count=1,
        dtype="float64",
        crs=CRS,
        transform=from_origin(0, 1000, 500, 500),
        nodata=-9999,
    ) as dataset:
        dataset.write(np.asarray(values, dtype="float64"), 1)
    return path


def test_constante_uniform_raster_en_lokale_overlap(tmp_path):
    units = gpd.GeoDataFrame(
        {"segment_id": [10, 10]},
        geometry=[box(0, 0, 600, 1000), box(400, 0, 1000, 1000)],
        crs=CRS,
    )
    constant = measure_supply(units, 8.64, None)
    uniform = measure_supply(
        units, None, _raster(tmp_path / "uniform.tif", [[8.64] * 2] * 2)
    )
    assert constant.flows[10].value == pytest.approx(0.1)
    assert uniform.flows == constant.flows
    summer = measure_supply(units, None, tmp_path / "uniform.tif", raster_percentage=5)
    assert summer.flows[10].value == pytest.approx(0.005)
    assert summer.area == uniform.area
    with pytest.raises(ValueError, match="rasterpercentage"):
        measure_supply(units, None, tmp_path / "uniform.tif", raster_percentage=-5)
    uneven = measure_supply(
        units, None, _raster(tmp_path / "verschil.tif", [[2, 4], [6, 8]])
    )
    assert uneven.flows[10].value == pytest.approx(5e6 / 86_400_000)
    gap = measure_supply(
        units, None, _raster(tmp_path / "gat.tif", [[8.64, -9999], [8.64, 8.64]])
    )
    assert gap.flows[10].value is None
    assert gap.flows[10].known == pytest.approx(0.075)
    assert gap.missing_area[10] == pytest.approx(250_000)
    # Een segment buiten de footprint telt volledig als ontbrekende bronterm.
    partial = units.iloc[:1].set_geometry([box(-500, 0, 500, 1000)], crs=CRS)
    assert (
        measure_supply(partial, None, tmp_path / "uniform.tif").missing_area[10]
        == 500_000
    )


def test_zelfstandig_model_levert_dezelfde_afvoer_als_runmap(
    request, tmp_path, monkeypatch
):
    from afwateringseenheden.management_input import create_management_input
    from afwateringseenheden.model import COVERAGE_LAYER, UNITS_LAYER
    from test_management_input import _write_points

    model = request.getfixturevalue("standalone_model")
    units = gpd.GeoDataFrame(
        {"segment_id": [1], "segment_key": ["a"]},
        geometry=[box(0, 0, 1000, 1000)],
        crs=CRS,
    )
    pyogrio.write_dataframe(units, model, layer=UNITS_LAYER)
    coverage = gpd.GeoDataFrame(geometry=[box(-10, -10, 1010, 1010)], crs=CRS)
    pyogrio.write_dataframe(coverage, model, layer=COVERAGE_LAYER)
    run = model.parent
    distribution = create_management_input(tmp_path / "beheer.gpkg")
    _write_points(
        distribution,
        [
            {
                "code": "S1",
                "classificatie": "inlaat",
                "functie": "externe aanvoer",
                "eenheid": "m3/s",
                "winter": 0.2,
                "van_waterloop": "a",
                "naar_waterloop": "c",
                "geometry": Point(0, 0),
            }
        ],
    )
    model_bytes = model.read_bytes()
    raster = _raster(tmp_path / "raster.tif", [[8.64] * 2] * 2)

    def cli(basis, *arguments):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "afvoerkaart",
                "--bestaande-run",
                str(basis),
                "--accepteer-waarschuwingen",
                *map(str, arguments),
            ],
        )
        discharge_cli.main()

    folder = run / "stationaire_afvoer"
    cli(model, "--mm-per-dag", 8.64)
    opened = folder / "alles_open.gpkg"
    flows = pyogrio.read_dataframe(opened, layer="debieten").set_index("segment_id")
    assert flows.at[1, "q_lokaal_m3s"] == pytest.approx(0.1)
    assert flows.at[1, "oppervlak_ha"] == 100
    assert flows.at[3, "q_m3s"] == pytest.approx(0.1)

    args = (
        "--kies-scenario",
        "winter",
        "--waterverdeling",
        distribution,
        "--afvoerraster",
        raster,
        "--rasterpercentage",
        50,
    )
    cli(model, *args)
    winter = folder / "winter.gpkg"
    layers = {name for name, _ in pyogrio.list_layers(winter)}
    assert {
        "debieten",
        "scenario",
        "waterbalans",
        "balansposten",
        "verdeelpunten",
        "verdeeltakken",
        "meldingen",
        "lussen",
    } <= layers
    flows = pyogrio.read_dataframe(winter, layer="debieten").set_index("segment_id")
    assert flows.at[1, "q_lokaal_m3s"] == pytest.approx(0.05)
    assert flows.at[3, "q_m3s"] == pytest.approx(0.25)
    balance = pyogrio.read_dataframe(winter, layer="waterbalans").iloc[0]
    assert balance.q_lokaal_bekend_m3s == pytest.approx(0.05)
    assert balance.q_aanvoer_extern_m3s == pytest.approx(0.2)
    info = pyogrio.read_dataframe(winter, layer="scenario").iloc[0]
    assert info.scenario == "winter"
    assert info.status == "compleet"
    assert info.rasterpercentage == 50
    assert info.afvoerraster == str(raster)
    assert info.bronrun == "testgebied|basis|2026-12-14T00:00:00Z"

    # Dezelfde invoer via de map. Onleesbare oude buurfiles mogen geen rol spelen.
    ignored = (
        "run.json",
        "watersysteem.gpkg",
        "inlaten-en-doorlaten.gpkg",
        "controle.gpkg",
    )
    for name in ignored:
        (run / name).write_bytes(b"bestaande bestanden")
    other = tmp_path / "herhaling.gpkg"
    cli(run, *args, "--uitvoer", other)
    for layer in ("debieten", "waterbalans", "balansposten"):
        pd.testing.assert_frame_equal(
            pyogrio.read_dataframe(winter, layer=layer),
            pyogrio.read_dataframe(other, layer=layer),
        )
    assert model.read_bytes() == model_bytes
    assert all((run / name).read_bytes() == b"bestaande bestanden" for name in ignored)
    with pytest.raises(SystemExit) as exists:
        cli(run, *args)
    assert exists.value.code == 2
    assert set(folder.iterdir()) == {opened, winter}
    changed = tmp_path / "herhaling-25.gpkg"
    cli(run, *args[:-1], 25, "--uitvoer", changed)
    changed_balance = pyogrio.read_dataframe(changed, layer="waterbalans").iloc[0]
    changed_info = pyogrio.read_dataframe(changed, layer="scenario").iloc[0]
    assert changed_balance.q_lokaal_bekend_m3s == pytest.approx(0.025)
    assert changed_balance.q_aanvoer_extern_m3s == pytest.approx(0.2)
    assert changed_info.rasterpercentage == 25

    gap = _raster(tmp_path / "gat.tif", [[8.64, -9999], [8.64, 8.64]])
    cli(
        run, "--kies-scenario", "eigen", "--afvoerraster", gap, "--rasterpercentage", 50
    )
    own = folder / "eigen.gpkg"
    flows = pyogrio.read_dataframe(own, layer="debieten").set_index("segment_id")
    assert np.isnan(flows.at[1, "q_lokaal_m3s"])
    assert flows.at[1, "status"] == "ondergrens"
    assert flows.at[1, "zonder_bronterm_ha"] == 25
    assert flows.at[3, "q_m3s"] == pytest.approx(0.0375)


def test_modelmanifest_weigert_openstaande_wal(request):
    from contextlib import closing
    from sqlite3 import connect

    from afwateringseenheden.distribution_archive import basis_manifest

    model = request.getfixturevalue("standalone_model")
    with closing(connect(model)) as database:
        database.execute("PRAGMA journal_mode=WAL")
        database.execute("UPDATE metadata SET scope = 'gewijzigd'")
        database.commit()
        with pytest.raises(ValueError, match="SQLite-WAL"):
            basis_manifest(model)
    assert set(basis_manifest(model)) == {model.name}


def test_verdeling_per_inkomende_tak():
    result = route_discharge(
        {1: {3, 4}, 2: {4}, 3: set(), 4: set()},
        {1: Flow(10), 2: Flow(5)},
        set(),
        {(1, 3): Rule("percentage", 80), (1, 4): Rule("percentage", 20)},
        set(),
        set(),
    )
    assert result.flows[3].value == 8
    assert result.flows[4].value == 7


@pytest.mark.parametrize(
    ("rules", "blocked", "expected", "unallocated"),
    [
        ({}, set(), (5, 5), 0),
        (
            {(1, 2): Rule("percentage", 0), (1, 3): Rule("percentage", 0)},
            set(),
            (5, 5),
            0,
        ),
        ({(1, 2): Rule("debiet", 0), (1, 3): Rule("debiet", 0)}, set(), (0, 0), 10),
        ({}, {(1, 2)}, (0, 10), 0),
        ({}, {(1, 2), (1, 3)}, (0, 0), 10),
        (
            {(1, 2): Rule("maximum", 5), (1, 3): Rule("percentage", 50)},
            set(),
            (5, 5),
            0,
        ),
        (
            {(1, 2): Rule("maximum", 2), (1, 3): Rule("percentage", 50)},
            set(),
            (2, 8),
            0,
        ),
        ({(1, 2): Rule("debiet", 12), (1, 3): Rule("debiet", 8)}, set(), (6, 4), 0),
        ({(1, 2): Rule("maximum", 12), (1, 3): Rule("maximum", 8)}, set(), (6, 4), 0),
        (
            {(1, 2): Rule("percentage", 95), (1, 3): Rule("maximum", 2)},
            set(),
            (9.5, 0.5),
            0,
        ),
    ],
)
def test_open_dicht_maxima_en_tekort(rules, blocked, expected, unallocated):
    result = route_discharge(
        {1: {2, 3}, 2: set(), 3: set()}, {1: Flow(10)}, blocked, rules, set(), set()
    )
    assert [result.flows[target].value for target in (2, 3)] == list(expected)
    assert (
        sum(
            row["q_bekend_m3s"]
            for row in result.balance_rows
            if row["bestemming"] == "onverdeeld"
        )
        == unallocated
    )


@pytest.mark.parametrize("open_count", [3, 4, 5, 9])
def test_gelijke_verdeling_over_alle_open_takken(open_count):
    targets = set(range(1, open_count + 2))
    closed = max(targets)
    result = route_discharge(
        {0: targets, **{i: set() for i in targets}},
        {0: Flow(7)},
        {(0, closed)},
        {},
        set(),
        set(),
    )
    for target in targets - {closed}:
        assert result.flows[target].value == pytest.approx(7 / open_count)
        assert result.flows[target].assumed
    assert result.flows[closed] == Flow()
    assert f"1/{open_count}" in result.notices[0].reason
    assert sum(row["q_bekend_m3s"] for row in result.balance_rows) == pytest.approx(7)


def test_restverdeling_behoudt_het_expliciete_aandeel():
    graph = {1: {2, 3, 4}, 2: set(), 3: set(), 4: set(), 5: set()}
    result = route_discharge(
        graph,
        {1: Flow(10), 5: Flow(2)},
        set(),
        {(1, 2): Rule("percentage", 90)},
        set(),
        set(),
    )
    assert [result.flows[i].value for i in [2, 3, 4, 5]] == [9, 0.5, 0.5, 2]
    assert not result.flows[2].assumed
    assert result.flows[3].assumed and result.flows[4].assumed
    assert sum(b["q_bekend_m3s"] for b in result.balance_rows) == pytest.approx(12)
    conflict = route_discharge(
        graph,
        {1: Flow(10)},
        set(),
        {(1, 2): Rule("percentage", 90), (1, 3): Rule("percentage", 30)},
        set(),
        set(),
    )
    assert all(conflict.flows[i].value is None for i in (2, 3, 4))
    assert "meer dan 100%" in conflict.notices[0].reason
    with pytest.raises(ValueError, match="Ongeldige bronwaarde"):
        read_season_value("-1")


@pytest.mark.parametrize("targets", [set(), {4}, {4, 5}])
@pytest.mark.parametrize("unknown", [False, True])
def test_lus_boekt_haar_nettobijdrage_exact_een_keer(targets, unknown):
    graph = {1: {2}, 2: {3}, 3: {2} | targets, 4: set(), 5: set(), 6: {7}, 7: set()}
    result = route_discharge(
        graph, {1: Flow(2, unknown), 3: Flow(0.3), 6: Flow(1)}, set(), {}, set(), set()
    )
    assert result.loops == [[2, 3]]
    assert result.flows[2].value is None
    assert result.flows[3].value is None
    assert result.flows[7].value == 1
    assert sum(b["q_bekend_m3s"] for b in result.balance_rows) == pytest.approx(3.3)
    if targets == {4}:
        assert result.flows[4].value == (None if unknown else 2.3)
        row = next(b for b in result.balance_rows if b["segment_id"] == 4)
        assert row["bestemming"] == "bestemming_onbekend"
        assert row["q_bekend_m3s"] == pytest.approx(2.3)
    elif len(targets) > 1:
        assert result.flows[4] == result.flows[5] == Flow(1.15, unknown, assumed=True)
        assert not any(
            b["bestemming"] == "lusverdeling_onzeker" for b in result.balance_rows
        )


def test_samenvloeiing_behoudt_bijdrage_van_de_bekende_tak():
    graph = {1: {2, 3}, 2: {1, 4}, 3: {6}, 4: set(), 5: {6}, 6: {7}, 7: set()}
    result = route_discharge(
        graph,
        {1: Flow(0, unknown=True), 5: Flow(4), 7: Flow(0.1)},
        set(),
        {},
        set(),
        set(),
    )
    assert result.flows[3].map_value is None
    assert result.flows[6].map_value == 4
    assert result.flows[7].map_value == pytest.approx(4.1)
    assert result.flows[6].unknown and result.flows[7].unknown
    assert Flow().map_value == 0
    assert sum(row["q_bekend_m3s"] for row in result.balance_rows) == pytest.approx(4.1)


def test_lus_verdeelt_per_open_uitgaande_waterloop():
    graph = {1: {2, 3}, 2: {1, 3, 4, 5}, 3: {6}, 4: {6}, 5: set(), 6: set()}
    result = route_discharge(graph, {1: Flow(6)}, {(2, 5)}, {}, set(), set())

    assert result.flows[3] == result.flows[4] == Flow(3, assumed=True)
    assert result.flows[5] == Flow()
    assert result.flows[6] == Flow(6, assumed=True)
    assert sum(row["q_bekend_m3s"] for row in result.balance_rows) == 6
    assert result.notices[0].targets == (3, 4)


def test_lus_met_interne_debietregel_verzint_geen_verdeling():
    graph = {1: {2, 3}, 2: {1, 4}, 3: set(), 4: set()}
    result = route_discharge(
        graph, {1: Flow(6)}, set(), {(1, 2): Rule("debiet", 0.5)}, set(), set()
    )
    assert result.flows[3].value is None and result.flows[4].value is None
    assert sum(row["q_bekend_m3s"] for row in result.balance_rows) == 6


def _seasons_run(offset=0):
    ids = list(range(1 + offset, 6 + offset))
    geometries = [
        [(0, 0), (1, 0)],
        [(1, 0), (2, 0)],
        [(1, 0), (1, 1)],
        [(2, 0), (3, 0)],
        [(3, 0), (4, 0)],
    ]
    segments = gpd.GeoDataFrame(
        {
            "segment_id": ids,
            "bron_id": ["stroomop", "hoofd", "zijtak", "aanloop", "na-stuw"],
        },
        geometry=[LineString(line) for line in geometries],
        crs=CRS,
    )
    connections = gpd.GeoDataFrame(
        {
            "van_segment": [ids[0], ids[0], ids[1], ids[3]],
            "naar_segment": [ids[1], ids[2], ids[3], ids[4]],
        },
        geometry=[Point(1, 0), Point(1, 0), Point(2, 0), Point(3, 0)],
        crs=CRS,
    )
    return SimpleNamespace(
        network=DrainageNetwork(segments, connections), tolerance=0.1
    )


def _class_points(rows):
    return gpd.GeoDataFrame(rows, geometry=[Point(3, 0)] * len(rows), crs=CRS)


@pytest.mark.parametrize("offset", [0, 100])
def test_108tde_behoudt_koppeling_en_verdeelt_90_10_bij_hernummering(offset):
    run = _seasons_run(offset)
    points = _class_points(
        [
            {
                "punt_id": "108TDE",
                "kunstwerkcode": "108TDE",
                "kunstwerktype": "stuw",
                "classificatie": "Inlaat",
                "koppelstatus": "gekoppeld",
                "FUNCTIE": "Verdelen",
                "WINTER": "90%",
                "passages": json.dumps([[4 + offset, 5 + offset]]),
            }
        ]
    )
    graph = downstream(run.network)
    blocked = {(4 + offset, 5 + offset)}
    rules = prepare_rules(run, points, None, "winter", graph, blocked)
    result = route_discharge(
        graph,
        {1 + offset: Flow(10)},
        blocked - rules.open_intakes,
        rules.rules,
        rules.uncertain,
        rules.outlets,
    )
    assert result.flows[2 + offset].value == 9
    assert result.flows[3 + offset].value == pytest.approx(1)
    assert result.flows[5 + offset].value == 9
    assert [branch["herkomst"] for branch in rules.branches] == [
        "bronpercentage",
        "berekend restant",
    ]
    assert rules.points[0]["bronwaarde"] == "90%"
    assert rules.points[0]["afstand_m"] == 2
    assert rules.points[0]["koppelstatus"] == "toegepast"
    assert not rules.warnings

    points.loc[0, "WINTER"] = "0"
    rules = prepare_rules(run, points, None, "winter", graph, blocked)
    allocation = route_discharge(
        graph,
        {1 + offset: Flow(10)},
        blocked,
        rules.rules,
        rules.uncertain,
        rules.outlets,
    )
    assert allocation.flows[2 + offset].value == 0
    assert allocation.flows[3 + offset].value == 10
    assert rules.points[0]["koppelstatus"] == "toegepast"
    assert not rules.points[0]["melding"]
    assert rules.points[0]["bronwaarde"] == "0"
    assert rules.points[0]["winterinname_m3s"] is None
    points.loc[0, "WINTER"] = "0,15"
    local = {1 + offset: Flow(1), 2 + offset: Flow(0.02)}
    graph[1 + offset].add(6 + offset)
    graph[6 + offset] = set()
    rules = prepare_rules(
        run, points, None, "winter", graph, blocked, local_flows=local
    )
    result = route_discharge(
        graph,
        local,
        blocked - rules.open_intakes,
        rules.rules,
        rules.uncertain,
        rules.outlets,
    )
    assert result.passages[4 + offset, 5 + offset].value == pytest.approx(0.15)
    assert result.flows[3 + offset].value == pytest.approx(0.435)
    assert result.flows[6 + offset].value == pytest.approx(0.435)
    assert rules.points[0]["koppelstatus"] == "toegepast"
    assert not rules.warnings

    points.loc[0, "WINTER"] = "90%"
    rules = prepare_rules(run, points, None, "winter", graph, blocked)
    result = route_discharge(
        graph,
        {1 + offset: Flow(10)},
        blocked - rules.open_intakes,
        rules.rules,
        rules.uncertain,
        rules.outlets,
    )
    assert result.passages[4 + offset, 5 + offset].value == 9
    assert result.flows[3 + offset].value == 0.5
    assert result.flows[6 + offset].value == 0.5
    assert rules.points[0]["koppelstatus"] == "toegepast"


@pytest.mark.parametrize(
    ("season", "winter", "value", "remainder"),
    [
        ("zomer", None, 0.2, 1.8),
        ("droge-zomer", None, 0.1, 1.9),
        ("winter", None, 2, 0),
        ("winter", "0", 0, 2),
    ],
)
def test_doorlaat_met_seizoensdebiet_en_lege_of_nul_winterwaarde(
    season, winter, value, remainder
):
    run = _seasons_run()
    points = _class_points(
        [
            {
                "punt_id": "114P18",
                "kunstwerkcode": "114P18",
                "classificatie": "Doorlaat",
                "koppelstatus": "gekoppeld",
                "FUNCTIE": "Overige",
                "passages": "[[4,5]]",
                "ZOMER": "0,2",
                "ZOMER_DROOG": "0,1",
                "WINTER": winter,
            }
        ]
    )
    graph = downstream(run.network)
    with pytest.raises(ValueError, match="Kies --seizoen"):
        prepare_rules(run, points, None, None, graph, set())
    rules = prepare_rules(run, points, None, season, graph, set())
    result = route_discharge(
        graph, {4: Flow(2)}, set(), rules.rules, rules.uncertain, rules.outlets
    )
    assert result.flows[5].value == pytest.approx(value)
    assert sum(
        b["q_bekend_m3s"]
        for b in result.balance_rows
        if b["bestemming"] == "onverdeeld"
    ) == pytest.approx(remainder)


@pytest.mark.parametrize(
    "raw, expected, origin",
    [("0,34", 0.34, "bron"), ("0", 0, "bron"), (None, 0, "standaard")],
)
def test_echte_winterinlaat_en_expliciete_uitlaat(raw, expected, origin):
    run = _seasons_run()
    points = _class_points(
        [
            {
                "punt_id": "108JCD",
                "kunstwerkcode": "108JCD",
                "classificatie": "Inlaat",
                "koppelstatus": "gekoppeld",
                "FUNCTIE": "Inlaten",
                "passages": "[[4,5]]",
                "WINTER": raw,
            }
        ]
    )
    graph = downstream(run.network)
    rules = prepare_rules(run, points, None, "winter", graph, {(4, 5)})
    assert rules.points[0]["winterinname_m3s"] == expected
    assert rules.points[0]["inname_herkomst"] == origin
    assert rules.points[0]["bronwaarde"] == raw
    assert not rules.outlets
    assert rules.open_intakes == ({(4, 5)} if expected > 0 else set())
    result = route_discharge(
        graph,
        {4: Flow(1)},
        {(4, 5)} - rules.open_intakes,
        rules.rules,
        rules.uncertain,
        rules.outlets,
    )
    assert result.flows[5].value == pytest.approx(expected)
    points.loc[0, "classificatie"] = "Uitlaat"
    rules = prepare_rules(run, points, None, "droge-zomer", graph, set())
    result = route_discharge(
        graph, {4: Flow(0.05)}, set(), rules.rules, rules.uncertain, rules.outlets
    )
    assert result.flows[5].value == 0
    assert sum(
        b["q_bekend_m3s"] for b in result.balance_rows if b["bestemming"] == "uitlaat"
    ) == pytest.approx(0.05)


@pytest.mark.parametrize(
    "supply, through, remaining", [(14.085, 0.5, 13.585), (0.25, 0.25, 0)]
)
def test_201k_seizoensdebiet_op_enige_doorgang(supply, through, remaining):
    run = _seasons_run()
    graph = downstream(run.network)
    graph[1].remove(3)
    edge = (4, 5)
    points = _class_points(
        [
            {
                "punt_id": "201K",
                "kunstwerkcode": "201K",
                "classificatie": "Inlaat",
                "koppelstatus": "gekoppeld",
                "FUNCTIE": "Inlaten",
                "ZOMER": "0,5",
                "passages": "[[4,5]]",
            }
        ]
    )
    rules = prepare_rules(run, points, None, "zomer", graph, {edge})
    result = route_discharge(
        graph,
        {4: Flow(supply)},
        {edge} - rules.open_intakes,
        rules.rules,
        rules.uncertain,
        rules.outlets,
        intake_remainders=rules.intake_remainders,
    )
    assert rules.intake_passages == {"201K": edge}
    assert rules.intake_without_split == {4}
    assert result.passages[edge].value == through
    assert _balance(result, "restant_inlaat") == pytest.approx(remaining)
    assert _balance(result, "onverdeeld") == 0


def _intake(value, **fields):
    """Inlaat 114MAS op passage 4 → 5; segment 1 splitst naar 2 (aanloop) en 3."""
    return _class_points(
        [
            {
                "punt_id": "114MAS",
                "kunstwerkcode": "114MAS",
                "classificatie": "Inlaat",
                "koppelstatus": "gekoppeld",
                "FUNCTIE": "Inlaten",
                "ZOMER": value,
                "passages": "[[4,5]]",
                **fields,
            }
        ]
    )


def _route_intake(graph, local, rules, edge=(4, 5)):
    flows = dict(local)
    for (_, target), value in rules.external_supply.items():
        flows[target] = flows.get(target, Flow()) + Flow(value)
    return route_discharge(
        graph,
        flows,
        {edge} - rules.open_intakes,
        rules.rules,
        rules.uncertain,
        rules.outlets,
        intake_remainders=rules.intake_remainders,
    )


def _balance(result, category):
    return fsum(
        row["q_bekend_m3s"]
        for row in result.balance_rows
        if row["bestemming"] == category
    )


def test_dichte_inlaat_stuurt_afvoer_bij_splitsing_naar_andere_tak():
    run = _seasons_run()
    graph = downstream(run.network)
    rules = prepare_rules(run, _intake("0"), None, "zomer", graph, {(4, 5)})
    result = _route_intake(graph, {1: Flow(1.0), 2: Flow(0.02)}, rules)
    assert rules.points[0]["puntlocatie"] == "splitsing"
    assert result.passages[1, 2].value == 0
    assert result.passages[1, 3].value == pytest.approx(1.0)
    assert result.flows[5].value == 0
    # Lokale afvoer op de aanloop kan niet terug en blijft zichtbaar.
    assert _balance(result, "restant_inlaat") == pytest.approx(0.02)
    assert _balance(result, "onverdeeld") == 0


@pytest.mark.parametrize(
    ("aanloop", "naar_inlaat", "andere_tak", "restant"),
    [(0.05, 0.15, 0.85, 0.0), (0.3, 0.0, 1.0, 0.1)],
)
def test_begrensde_inlaat_telt_aanloop_mee(aanloop, naar_inlaat, andere_tak, restant):
    run = _seasons_run()
    graph = downstream(run.network)
    local = {1: Flow(1.0), 2: Flow(aanloop)}
    rules = prepare_rules(
        run, _intake("0,2"), None, "zomer", graph, {(4, 5)}, local_flows=local
    )
    result = _route_intake(graph, local, rules)
    assert result.passages[1, 2].value == pytest.approx(naar_inlaat)
    assert result.passages[1, 3].value == pytest.approx(andere_tak)
    assert result.passages[4, 5].value == pytest.approx(0.2)
    assert _balance(result, "restant_inlaat") == pytest.approx(restant)


def test_debietregel_volgt_zijtak_zonder_splitsing():
    run = _seasons_run()
    graph = downstream(run.network)
    graph[10] = {4}
    rules = prepare_rules(
        run,
        _intake("0,5"),
        None,
        "zomer",
        graph,
        {(4, 5)},
        local_flows={1: Flow(2.0), 10: Flow(0.3)},
    )
    assert rules.points[0]["puntlocatie"] == "splitsing"
    result = _route_intake(graph, {1: Flow(2.0), 10: Flow(0.3)}, rules)
    # De zijtak levert 0,3; de splitsing vult aan tot 0,5.
    assert result.passages[1, 2].value == pytest.approx(0.2)
    assert result.passages[4, 5].value == pytest.approx(0.5)
    assert _balance(result, "restant_inlaat") == 0


def _run_met_zijsplitsing():
    """Netwerk van _seasons_run plus een zijtak met splitsing 20 → 10 (naar 4) of 21."""
    base = _seasons_run().network
    extra = gpd.GeoDataFrame(
        {"segment_id": [20, 10, 21], "bron_id": ["zijbron", "zijtak-in", "zijtak-uit"]},
        geometry=[
            LineString([(2, 2), (2, 1)]),
            LineString([(2, 1), (2, 0)]),
            LineString([(2, 1), (1, 2)]),
        ],
        crs=CRS,
    )
    links = gpd.GeoDataFrame(
        {"van_segment": [20, 20, 10], "naar_segment": [10, 21, 4]},
        geometry=[Point(2, 1), Point(2, 1), Point(2, 0)],
        crs=CRS,
    )
    segments = base.segments.reset_index(drop=True)[
        ["segment_id", "bron_id", "geometry"]
    ]
    return SimpleNamespace(
        network=DrainageNetwork(
            pd.concat([segments, extra], ignore_index=True),
            pd.concat([base.connections, links], ignore_index=True),
        ),
        tolerance=0.1,
    )


@pytest.mark.parametrize(
    ("category", "role"), [("Inlaat", "Inlaten"), ("Doorlaat", "Verdelen")]
)
def test_dichte_passage_sluit_elke_splitsing_op_de_zijtakken(category, role):
    run = _run_met_zijsplitsing()
    graph = downstream(run.network)
    local = {1: Flow(1.0), 20: Flow(0.5), 2: Flow(0.01)}
    points = _intake("0", classificatie=category, FUNCTIE=role)
    rules = prepare_rules(run, points, None, "zomer", graph, set(), local_flows=local)
    if category == "Doorlaat":
        assert rules.closed_distributors == {(4, 5)}
    assert rules.points[0]["puntlocatie"] == "splitsing"
    assert {(1, 2), (20, 10)} <= set(rules.rules)
    result = _route_intake(graph, local, rules)
    assert result.passages[1, 3].value == pytest.approx(1.0)
    assert result.passages[20, 21].value == pytest.approx(0.5)
    assert _balance(result, "restant_inlaat") == pytest.approx(0.01)
    assert _balance(result, "onverdeeld") == 0


def test_splitsing_waarvan_alle_takken_samenkomen_is_aanvoer():
    run = _run_met_zijsplitsing()
    graph = downstream(run.network)
    graph[21] = {4}  # beide takken van 20 komen weer samen bij 4
    local = {1: Flow(1.0), 20: Flow(0.5), 2: Flow(0.01)}
    rules = prepare_rules(
        run, _intake("0"), None, "zomer", graph, {(4, 5)}, local_flows=local
    )
    assert rules.points[0]["puntlocatie"] == "splitsing"
    assert set(rules.rules) == {(1, 2)}
    result = _route_intake(graph, local, rules)
    assert result.passages[1, 3].value == pytest.approx(1.0)
    # Water van 20 kan niet om en blijft als restant zichtbaar.
    assert _balance(result, "restant_inlaat") == pytest.approx(0.51)


def test_splitsing_blijft_vrij_als_inlaten_alle_takken_zouden_sluiten():
    run = _seasons_run()
    graph = downstream(run.network)
    graph[3], graph[6] = {6}, set()  # tweede dichte inlaat op de zijtak
    points = pd.concat(
        [
            _intake("0"),
            _intake("0", punt_id="114ZIJ", kunstwerkcode="114ZIJ", passages="[[3,6]]"),
        ],
        ignore_index=True,
    )
    rules = prepare_rules(run, points, None, "zomer", graph, {(4, 5), (3, 6)})
    assert not {(1, 2), (1, 3)} & set(rules.rules)
    assert all("blijft vrij" in point["reden"] for point in rules.points)
    result = route_discharge(
        graph,
        {1: Flow(1.0)},
        {(4, 5), (3, 6)},
        rules.rules,
        rules.uncertain,
        rules.outlets,
        intake_remainders=rules.intake_remainders,
    )
    assert result.flows[5].value == result.flows[6].value == 0
    # Het water blijft als restant voor beide inlaten zichtbaar.
    assert _balance(result, "restant_inlaat") == pytest.approx(1.0)


def test_splitsing_blijft_vrij_bij_percentages_boven_100():
    run = _seasons_run()
    graph = downstream(run.network)
    graph[3], graph[6] = {6}, set()
    points = pd.concat(
        [
            _intake("80%", FUNCTIE="Verdelen"),
            _intake(
                "50%",
                FUNCTIE="Verdelen",
                punt_id="114ZIJ",
                kunstwerkcode="114ZIJ",
                passages="[[3,6]]",
            ),
        ],
        ignore_index=True,
    )
    rules = prepare_rules(run, points, None, "zomer", graph, {(4, 5), (3, 6)})
    assert not {(1, 2), (1, 3)} & set(rules.rules)
    result = _route_intake(graph, {1: Flow(1.0)}, rules)
    assert not result.flows[5].unknown
    assert result.flows[5].value + result.flows[6].value == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("percentage_zijtak", "status"), [("100%", "te beoordelen"), ("10%", "toegepast")]
)
def test_inlaatstatus_bij_vrijgegeven_splitsingen(percentage_zijtak, status):
    run = _run_met_zijsplitsing()
    graph = downstream(run.network)
    graph.update({3: {6}, 6: set(), 21: {22}, 22: set()})
    points = pd.concat(
        [
            _intake(
                "",
                punt_id=code,
                kunstwerkcode=code,
                FUNCTIE="Verdelen",
                WINTER=percentage,
                passages=passages,
            )
            for code, percentage, passages in [
                ("211MI", "80%", "[[4,5]]"),
                ("211MP", "50%", "[[3,6]]"),
                ("211LQ", percentage_zijtak, "[[21,22]]"),
            ]
        ],
        ignore_index=True,
    )
    rules = prepare_rules(
        run, points, None, "winter", graph, {(4, 5), (3, 6), (21, 22)}
    )
    point = next(row for row in rules.points if row["punt_id"] == "211MI")
    warnings = [message for message in rules.warnings if "211MI" in message]

    assert point["koppelstatus"] == status
    assert (1, 2) not in rules.rules
    if status == "te beoordelen":
        assert (20, 10) not in rules.rules
        assert "1, 20" in point["reden"]
        assert "toegepast" not in point["reden"]
        assert point["melding"] == point["reden"]
        assert len(warnings) == 1
        assert point["reden"] in warnings[0]
    else:
        assert rules.rules[20, 10] == Rule("percentage", 80)
        assert not warnings


@pytest.mark.parametrize("functie", ["RWZI", "Externe aanvoer"])
def test_rwzi_of_pomp_voegt_debiet_toe_en_laat_waterloop_open(functie):
    run = _seasons_run()
    graph = downstream(run.network)
    point = _intake("0,11", FUNCTIE=functie)
    rules = prepare_rules(run, point, None, "zomer", graph, {(4, 5)})
    assert rules.external_supply == {(4, 5): 0.11}
    assert rules.points[0]["koppelstatus"] == "toegepast"
    result = _route_intake(graph, {1: Flow(1.0), 2: Flow(0.2)}, rules)
    # De waterloop blijft open: afwatering en effluent gaan samen verder.
    assert result.flows[5].value == pytest.approx(0.5 + 0.2 + 0.11)
    assert _balance(result, "onverdeeld") == 0


def test_inlaat_met_onvoldoende_voeding_krijgt_geen_aanvulling():
    run = _seasons_run()
    graph = downstream(run.network)
    local = {1: Flow(0.01), 2: Flow(0.02)}
    rules = prepare_rules(
        run,
        _intake("0,5"),
        None,
        "zomer",
        graph,
        {(4, 5)},
        local_flows=local,
    )
    result = _route_intake(graph, local, rules)
    assert not rules.external_supply
    assert result.flows[5].value == pytest.approx(0.03)


@pytest.mark.parametrize(
    "source_value, expected", [("0,7", 0.6), ("0", 0.0), ("70%", None)]
)
def test_verdeelkunstwerk_na_samenkomst(source_value, expected):
    run = _seasons_run()
    graph = downstream(run.network)
    graph[3].add(4)
    point = _class_points(
        [
            {
                "punt_id": "211VEL",
                "classificatie": "Inlaat",
                "koppelstatus": "gekoppeld",
                "FUNCTIE": "Verdelen",
                "ZOMER": source_value,
                "passages": "[[4,5]]",
            }
        ]
    )
    edge = (4, 5)
    rules = prepare_rules(run, point, None, "zomer", graph, {edge})
    if expected is None:
        assert rules.points[0]["koppelstatus"] == "te beoordelen"
        assert not rules.open_intakes
        return
    result = route_discharge(
        graph,
        {2: Flow(0.4), 3: Flow(0.2)},
        {edge} - rules.open_intakes,
        rules.rules,
        rules.uncertain,
        rules.outlets,
    )
    assert rules.points[0]["puntlocatie"] == "kunstwerk"
    assert result.flows[5].value == pytest.approx(expected)


def test_handmatige_takregels_koppelen_op_stabiele_bronwaterlopen(tmp_path):
    template = tmp_path / "invoer.gpkg"
    points = gpd.GeoDataFrame(
        {
            "punt_id": ["splitsing"],
            "Code": [""],
            "Type kunstwerk": [""],
            "Functie": ["Doorlaat"],
        },
        geometry=[Point(1, 0)],
        crs=CRS,
    )
    points.to_file(template, layer="verdeelpunten", index=False)
    branches = pd.DataFrame(
        {
            "punt_id": ["splitsing", "splitsing"],
            "in_waterloop": ["stroomop", "stroomop"],
            "uit_waterloop": ["hoofd", "zijtak"],
            "soort_waarde": ["Percentage van de aanvoer (%)", "Maximumdebiet (m³/s)"],
            "winter": ["90", "2"],
        }
    )
    pyogrio.write_dataframe(branches, template, layer="verdeelregels", driver="GPKG")
    overrides = read_rule_source(template)
    # Test de koppeling los van het vinden van een eerder geclassificeerd object.
    base = _class_points(
        [{"punt_id": "basis", "kunstwerkcode": "Code", "passages": "[]"}]
    )
    for offset in (0, 100):
        run = _seasons_run(offset)
        run.identity = "basis"
        run.coverage = box(-1, -1, 10, 10)
        run.metadata = {"parameters": {}}
        run.structure_references = {}, []
        graph = downstream(run.network)
        prepared = prepare_rules(run, base, overrides, "winter", graph, set())
        assert prepared.rules == {
            (1 + offset, 2 + offset): Rule("percentage", 90),
            (1 + offset, 3 + offset): Rule("maximum", 2),
        }
        assert [branch["eenheid"] for branch in prepared.branches] == ["%", "m³/s"]


def test_kaart_toont_ondergrens_en_noemt_onzekere_zijtak(completed_run, tmp_path):
    raster = tmp_path / "met-gat.tif"
    raster_data = np.full((5, 11), 8.64)
    raster_data[1, 4] = -9999  # Een van de drie cellen van zijtak 20.
    test_afwateringseenheden_upstream._raster(raster, raster_data, 0, -9999)
    options = DischargeOptions(completed_run, raster=raster, root=tmp_path / "kaarten")
    analysis = analyse_discharge(options)
    target = write_discharge_scenario(analysis, tmp_path, confirmed=True)
    lines = pyogrio.read_dataframe(
        target / "afvoerkaart.gpkg", layer="debieten"
    ).set_index("segment_id")
    notices = pyogrio.read_dataframe(target / "controle.gpkg", layer="meldingen")
    for segment in (40, 50):
        assert lines.at[segment, "status"] == "ondergrens"
        assert lines.at[segment, "q_m3s"] > 0
        assert lines.at[segment, "q_m3s"] == analysis.result.flows[segment].known
        assert (
            notices.loc[notices.segment_id.eq(segment), "melding"]
            .str.contains("via 20")
            .any()
        )


def test_scenario_annuleren_en_herhalen_zonder_overschrijven(
    completed_run, tmp_path, monkeypatch
):
    options = DischargeOptions(
        completed_run, constant=8.64, root=tmp_path / "scenario", name="Winter"
    )
    analysis = analyse_discharge(options)
    assert any("50/50" in warning for warning in analysis.warnings)
    with pytest.raises(ValueError, match="Bevestig de meldingen"):
        write_discharge_scenario(analysis, tmp_path, confirmed=False)
    assert not options.root.exists()
    first = write_discharge_scenario(analysis, tmp_path, confirmed=True)
    monkeypatch.setattr(
        sys,
        "argv",
        ["afvoerkaart", "--opnieuw", str(first), "--accepteer-waarschuwingen"],
    )
    discharge_cli.main()
    second = first.with_name("winter-2")
    assert (first.name, second.name) == ("winter", "winter-2")
    a = pyogrio.read_dataframe(first / "afvoerkaart.gpkg", layer="debieten")
    b = pyogrio.read_dataframe(second / "afvoerkaart.gpkg", layer="debieten")
    pd.testing.assert_frame_equal(a, b)
    control = first / "controle.gpkg"
    stops = pyogrio.read_dataframe(control, layer="onverdeelde_afvoer")
    ledger = pyogrio.read_dataframe(control, layer="balansposten")
    remainder = ledger.loc[ledger.bestemming.eq("onverdeeld"), "q_bekend_m3s"].sum()
    assert stops.q_onverdeeld_m3s.sum() == pytest.approx(remainder)
    log = (first / "analyse.log").read_text(encoding="utf-8")
    assert "Bereken stationaire afvoerkaart" in log
    assert "50/50" in log
    assert "Meldingen bevestigd: ja" in log
    run = pyogrio.read_dataframe(control, layer="scenario")
    assert run.iloc[0].meldingen_bevestigd
    assert (
        pyogrio.read_dataframe(control, layer="meldingen")
        .melding.str.contains("50/50")
        .any()
    )
    assert pyogrio.read_dataframe(control, layer="waterbalans").iloc[
        0
    ].balansverschil_m3s == pytest.approx(0)
    assert {
        "afvoerkaart.gpkg",
        "controle.gpkg",
        "scenario.json",
        "run.bat",
        "analyse.log",
    } <= {p.name for p in first.iterdir()}


def test_bevestigingsvraag_is_zichtbaar_voordat_de_runmaker_wacht(
    completed_run, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "afvoerkaart",
            "--bestaande-run",
            str(completed_run),
            "--mm-per-dag",
            "8.64",
            "--scenariomap",
            str(tmp_path / "resultaten"),
        ],
    )
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))

    def decline():
        output = capsys.readouterr()
        assert "Waarschuwing:" in output.err
        assert output.out.endswith("Typ j en druk op Enter [j/N].\n")
        return "n"

    monkeypatch.setattr("builtins.input", decline)
    with pytest.raises(SystemExit) as stopped:
        discharge_cli.main()
    assert stopped.value.code == 1
    assert not (tmp_path / "resultaten").exists()


def test_onbemande_terminal_vraagt_explicitiete_bevestiging(
    completed_run, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "afvoerkaart",
            "--bestaande-run",
            str(completed_run),
            "--mm-per-dag",
            "8.64",
            "--scenariomap",
            str(tmp_path / "resultaten"),
        ],
    )
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    with pytest.raises(SystemExit) as stopped:
        discharge_cli.main()
    assert stopped.value.code == 2
    assert "Waarschuwing:" in capsys.readouterr().err
    assert not (tmp_path / "resultaten").exists()


def test_runmaker_gebruikt_eenzelfde_bevestigde_berekening(completed_run):
    workspace = DischargeWorkspace(None)
    values = {"basis": str(completed_run), "constant": "8,64"}
    preview = workspace.dispatch("prepare", values)
    assert preview["warnings"]
    workspace.dispatch("cancel", {"token": preview["token"]})
    assert not (completed_run / "stationaire_afvoer").exists()
    preview = workspace.dispatch("prepare", values)
    result = workspace.dispatch("save", {"token": preview["token"], "confirmed": True})
    assert (
        Path(result["output"]) == completed_run / "stationaire_afvoer/alles_open.gpkg"
    )
    assert Path(result["output"]).is_file()


def test_afvoerkaart_gebruikt_positief_onderbouwde_inlaatomweg(completed_run, tmp_path):
    from afwateringseenheden.omwegen import write_omwegen
    from afwateringseenheden.upstream_network import CompletedRun
    from test_inlaatomwegen import DIRECT, ENTRANCE, intake

    run = CompletedRun(completed_run)
    bgt = tmp_path / "bgt_kunstwerkdeel.gpkg"
    gpd.GeoDataFrame(
        {"plus-type": ["vispassage"], "lokaalID": ["vis1"]},
        geometry=[Point(4.5, 1.5).buffer(0.1)],
        crs=run.network.crs,
    ).to_file(bgt, layer="bgt_kunstwerkdeel")
    run.metadata["omweg_bronnen"] = {"bgt_kunstwerkdeel": {"path": str(bgt)}}
    (run.path / "run.json").write_text(json.dumps(run.metadata), encoding="utf-8")
    classes = tmp_path / "inlaten.gpkg"
    intake(run).assign(bronrun=run.identity).to_file(
        classes, layer="kunstwerkclassificaties"
    )
    opts = {
        "basisrun": completed_run,
        "constant": 8.64,
        "classifications": classes,
        "root": tmp_path / "afvoerkaart",
    }
    baseline = analyse_discharge(DischargeOptions(**opts, apply_bypasses=False))
    assessed = analyse_discharge(DischargeOptions(**opts))
    assert baseline.blocked == DIRECT
    assert assessed.blocked == DIRECT | {ENTRANCE}
    assert assessed.bypasses.status.tolist() == ["dicht"]
    assert assessed.bypasses.bron.tolist() == ["BGT"]
    assert assessed.result.flows[30].known == assessed.local.flows[30].known
    assert baseline.result.flows[30].known > assessed.result.flows[30].known
    directory = write_discharge_scenario(assessed, tmp_path, confirmed=True)
    control = directory / "controle.gpkg"
    assert pyogrio.read_dataframe(control, layer="omwegen").status.tolist() == ["dicht"]
    extra = pyogrio.read_dataframe(control, layer="geblokkeerde_passages")
    assert set(
        zip(
            extra.loc[~extra.in_basis, "van_segment"],
            extra.loc[~extra.in_basis, "naar_segment"],
            strict=True,
        )
    ) == {ENTRANCE}

    write_omwegen(classes, assessed.bypasses.assign(omweg_dicht=False))
    reopened = analyse_discharge(DischargeOptions(**opts))
    assert reopened.blocked == DIRECT
    assert reopened.bypasses.status.tolist() == ["open"]
    assert reopened.result.flows[30] == baseline.result.flows[30]


@pytest.mark.parametrize("aantal", [1, 4, 1100])
def test_percentage_met_zijtakken(aantal):
    run = _seasons_run()
    graph = downstream(run.network)
    # Elke extra bron mondt uit in dezelfde aanloop naar het kunstwerk.
    feeders = list(range(10, 10 + aantal))
    graph.update({i: {4} for i in feeders})
    point = _class_points(
        [
            {
                "punt_id": "248J",
                "classificatie": "Inlaat",
                "koppelstatus": "gekoppeld",
                "FUNCTIE": "Verdelen",
                "WINTER": "30%",
                "passages": "[[4,5]]",
            }
        ]
    )
    rules = prepare_rules(run, point, None, "winter", graph, {(4, 5)})
    assert rules.points[0]["koppelstatus"] == "toegepast"
    assert rules.points[0]["afstand_m"] == 2
    assert (1, 2) in rules.rules
    local = {1: Flow(10), feeders[-1]: Flow(2)}
    result = route_discharge(
        graph,
        local,
        {(4, 5)} - rules.open_intakes,
        rules.rules,
        rules.uncertain,
        rules.outlets,
    )
    assert result.passages[1, 2].value == pytest.approx(3)
    assert result.passages[1, 3].value == pytest.approx(7)
    assert result.passages[4, 5].value == pytest.approx(5)
    # Ook een tweede samenkomst op de hoofdroute houdt zijn eigen zijtoevoer.
    graph[3000] = {2}
    local[3000] = Flow(1)
    rules = prepare_rules(run, point, None, "winter", graph, {(4, 5)})
    result = route_discharge(
        graph,
        local,
        {(4, 5)} - rules.open_intakes,
        rules.rules,
        rules.uncertain,
        rules.outlets,
    )
    assert result.passages[4, 5].value == pytest.approx(6)
    assert result.passages[1, 3].value == pytest.approx(7)
    # Een tweede onafhankelijke splitsing krijgt hetzelfde percentage.
    graph[feeders[-1]].add(2000)
    graph[2000] = set()
    rules = prepare_rules(run, point, None, "winter", graph, {(4, 5)})
    assert rules.points[0]["koppelstatus"] == "toegepast"
    assert rules.rules[1, 2] == rules.rules[feeders[-1], 4] == Rule("percentage", 30)
    result = route_discharge(
        graph,
        local,
        {(4, 5)} - rules.open_intakes,
        rules.rules,
        rules.uncertain,
        rules.outlets,
    )
    # 30% van 10 en van 2, plus 1 uit de zijtak zonder splitsing.
    assert result.passages[4, 5].value == pytest.approx(3 + 0.6 + 1)
    assert result.passages[feeders[-1], 2000].value == pytest.approx(1.4)
