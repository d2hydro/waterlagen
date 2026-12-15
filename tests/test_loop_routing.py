"""Toets de fysieke luskeuze en de herleidbare afvoer in GeoPackage en QGIS."""

import json
import sys
from contextlib import closing
from sqlite3 import connect
from xml.etree import ElementTree
from zipfile import ZipFile

import geopandas as gpd
import pandas as pd
import pyogrio
import pytest
import test_afwateringseenheden_upstream
from afwateringseenheden.loop_routing import prefer_main_routes
from afwateringseenheden.specific_discharge import (
    Flow,
    Rule,
    downstream,
    route_discharge,
)
from afwateringseenheden.upstream_network import DrainageNetwork
from afwateringseenheden.water_distribution import create_water_distribution
from shapely.geometry import LineString, Point
from test_discharge import (
    CRS,
    DischargeOptions,
    analyse_discharge,
    discharge_cli,
    read_discharge_scenario,
    write_discharge_scenario,
)
from test_water_distribution import _append

completed_run = test_afwateringseenheden_upstream.completed_run


def _loop_data(main_class, side_class, evidence):
    coordinates = {
        10: ((1, 0), (3, 0)),
        20: ((3, 0), (5, 0)),
        30: ((5, 0), (4, 3)),
        40: ((4, 3), (1, 0)),
        50: ((5, 0), (8, 0)),
        60: ((0, 0), (1, 0)),
        70: ((4, 5), (4, 3)),
    }
    edges = [(10, 20), (20, 50), (20, 30), (30, 40), (40, 10), (60, 10), (70, 40)]
    segments = gpd.GeoDataFrame(
        {
            "segment_id": list(coordinates),
            "bron_id": [
                "waterloop-a",
                "waterloop-b",
                "retour",
                "retour",
                "waterloop-c",
                "toevoer",
                "zijaanvoer",
            ],
            "afwateringsdoel": [True] * 7,
            "code": ["H", "S", "R", "", "H2", "", ""],
            "categorieoppwaterlichaam": [
                "primair",
                "primair",
                side_class,
                side_class,
                main_class,
                "",
                "",
            ],
            "duiker_ids": [
                "[]",
                "[]",
                "[]",
                '["duikersifonhevel:regio.object"]'
                if evidence in {"confirmed", "both"}
                else "[]",
                '["bgt:regio.andere"]' if evidence == "both" else "[]",
                "[]",
                "[]",
            ],
            "aansluit_duiker_ids": [
                "[]",
                "[]",
                '["duikersifonhevel:regio.object"]' if evidence else "[]",
                "[]",
                "[]",
                "[]",
                "[]",
            ],
        },
        geometry=[LineString(points) for points in coordinates.values()],
        crs=CRS,
    )
    connections = gpd.GeoDataFrame(
        {"van_segment": [a for a, _ in edges], "naar_segment": [b for _, b in edges]},
        geometry=[Point(coordinates[a][-1]) for a, _ in edges],
        crs=CRS,
    )
    return segments, connections


def _reconstruct(main_class, side_class, evidence, *, explicit=False, no_loop=False):
    segments, connections = _loop_data(main_class, side_class, evidence)
    if no_loop:
        connections = connections.loc[~connections.van_segment.eq(40)]
    network = DrainageNetwork(segments, connections)
    graph = downstream(network)
    rules = {(20, 50): Rule("debiet", 0.7)} if explicit else {}
    closed, checks = prefer_main_routes(
        network, graph, set(), rules, set(), set(), set(), set(), tolerance=2
    )
    return network, graph, closed, checks


def test_duikertak_voert_eigen_bijdragen_en_overige_instroom_af():
    network, graph, closed, checks = _reconstruct("primair", "primair", "confirmed")
    assert closed == {(20, 30)}
    assert len(checks) == 1
    assert checks[0]["koppelstatus"] == "toegepast"
    assert checks[0]["kunstwerk_id"] == "duikersifonhevel:regio.object"
    assert checks[0]["bron"] == "HyDAMO"
    assert checks[0]["hoofdrichting"] == "10 → 20 → 50"
    assert checks[0]["duiker_segment_id"] == 40
    local = {
        10: Flow(0.1),
        20: Flow(0.2),
        30: Flow(0.3),
        40: Flow(0.4),
        50: Flow(0.5),
        60: Flow(10),
        70: Flow(2),
    }
    explicit_inside = {(40, 10): Rule("debiet", 9.0)}
    routed = route_discharge(graph, local, closed, explicit_inside, set(), set())
    assert (20, 30) not in routed.passages
    assert routed.flows[30].known == pytest.approx(0.3)
    assert routed.passages[40, 10].known == pytest.approx(2.7)
    assert routed.flows[10].known == pytest.approx(12.8)
    assert routed.flows[50].known == pytest.approx(13.5)
    assert sum(row["q_bekend_m3s"] for row in routed.balance_rows) == pytest.approx(
        sum(flow.known for flow in local.values())
    )
    assert prefer_main_routes(
        network, graph, closed, {}, set(), set(), set(), set(), tolerance=2
    ) == (set(), [])


@pytest.mark.parametrize(
    ("main_class", "side_class", "evidence", "reason"),
    [
        ("primair", "primair", None, "onvoldoende"),
        ("", "", None, "onvoldoende"),
        ("primair", "primair", "suspected", "niet eenduidig worden bevestigd"),
        ("primair", "primair", "both", "niet eenduidig"),
        ("secundair", "primair", "confirmed", "niet eenduidig"),
    ],
)
def test_luskeuze_blijft_ter_beoordeling_bij_onvoldoende_of_strijdig_bewijs(
    main_class,
    side_class,
    evidence,
    reason,
):
    _, _, closed, checks = _reconstruct(main_class, side_class, evidence)
    assert not closed
    assert checks[0]["koppelstatus"] == "te beoordelen"
    assert reason in checks[0]["reden"]


def test_primair_en_lagere_retourklasse_is_eenduidig_zonder_duiker():
    _, _, closed, checks = _reconstruct("primair", "secundair", None)
    assert closed == {(20, 30)}
    assert checks[0]["retour_categorie"] == "secundair"
    assert checks[0]["kunstwerk_id"] is None
    assert "lagere categorie" in checks[0]["reden"]


@pytest.mark.parametrize("endpoint", [(5, 0), (4, -1)])
def test_primaire_lusuitgang_zonder_richtingbewijs_blijft_ter_beoordeling(endpoint):
    network, graph, _, _ = _reconstruct("primair", "secundair", None)
    network.segments.at[50, "geometry"] = LineString([(5, 0), endpoint])
    closed, checks = prefer_main_routes(
        network,
        graph,
        set(),
        {},
        set(),
        set(),
        set(),
        set(),
        tolerance=2,
    )
    assert not closed
    assert checks[0]["koppelstatus"] == "te beoordelen"


def test_lusaanname_vervangt_geen_expliciete_regel_of_splitsing_buiten_lus():
    _, _, closed, checks = _reconstruct(
        "primair", "secundair", "confirmed", explicit=True
    )
    assert not closed
    assert checks[0]["koppelstatus"] == "te beoordelen"
    assert "opgegeven verdeelregel" in checks[0]["reden"]
    _, _, closed, checks = _reconstruct(
        "primair", "secundair", "confirmed", no_loop=True
    )
    assert not closed
    assert not checks


def test_luskeuze_staat_in_zelfstandige_afvoerkaart_en_qgis(tmp_path, completed_run):
    segments, connections = _loop_data("primair", "primair", "confirmed")
    hydamo = completed_run / "hydamo.gpkg"
    culverts = gpd.GeoDataFrame(
        {"nen3610id": ["NL.WBHCODE.regio.object"], "code": ["D-123"]},
        geometry=[LineString([(4, 3), (1, 0)])],
        crs=CRS,
    )
    pyogrio.write_dataframe(culverts, hydamo, layer="duikersifonhevel")
    system = completed_run / "watersysteem.gpkg"
    pyogrio.write_dataframe(segments, system, layer="hydroobject_segment")
    pyogrio.write_dataframe(connections, system, layer="hydroobject_verbinding")
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run,
            constant=86_400_000,
            root=tmp_path / "edities",
        )
    )
    assert (20, 30) in analysis.blocked
    edition = write_discharge_scenario(analysis, tmp_path, confirmed=True)
    control = edition / "controle.gpkg"
    check = pyogrio.read_dataframe(control, layer="lusafvoer").iloc[0]
    assert check.hoofdtak_broncode == "H2"
    assert check.retour_broncode == "R"
    assert check.hoofdtak_categorie == check.retour_categorie == "primair"
    assert check.kunstwerk_id == "duikersifonhevel:regio.object"
    assert check.kunstwerkcode == "D-123"
    archived = read_discharge_scenario(edition)
    assert archived.loop_culvert_codes == {"duikersifonhevel:regio.object": "D-123"}
    culverts.assign(code="D-456").to_file(hydamo, layer="duikersifonhevel")
    replay = analyse_discharge(archived)
    assert replay.loop_route_checks[0]["kunstwerkcode"] == "D-123"
    assert replay.blocked == analysis.blocked
    assert replay.result == analysis.result
    assert check.q_retourtak_m3s == check.q_lokaal_retour_m3s
    assert pyogrio.read_dataframe(control, layer="waterbalans").iloc[
        0
    ].balansverschil_m3s == pytest.approx(0)
    assert pyogrio.read_dataframe(control, layer="lussen").empty
    assert read_discharge_scenario(edition).prefer_loop_main_route
    path = edition / "scenario.json"
    old = json.loads(path.read_text(encoding="utf-8"))
    del old["doorgaande_lusroute"]
    path.write_text(json.dumps(old), encoding="utf-8")
    assert not read_discharge_scenario(edition).prefer_loop_main_route

    if sys.platform == "win32":
        try:
            project = discharge_cli.create_discharge_project(
                edition / "afvoerkaart.gpkg"
            )
        except RuntimeError as error:
            if "Geen QGIS-installatie" in str(error):
                pytest.skip(str(error))
            raise
        with ZipFile(project) as archive:
            definition = next(
                name for name in archive.namelist() if name.endswith(".qgs")
            )
            root = ElementTree.fromstring(archive.read(definition))
        layer = root.find(
            "./projectlayers/maplayer[layername='Lussen · doorgaande tak onzeker']"
        )
        assert layer is None
        assert (
            root.find("./projectlayers/maplayer[layername='Totale afvoer (m³/s)']")
            is not None
        )
        with closing(connect(control)) as db:
            edges = set(
                db.execute("SELECT van_segment, naar_segment FROM actieve_passages")
            )
        assert (20, 30) not in edges


def test_gesloten_beheerpassage_beschermt_hele_keuzeknoop(tmp_path, completed_run):
    segments, connections = _loop_data("primair", "primair", "confirmed")
    segments = gpd.GeoDataFrame(
        pd.concat(
            [
                segments,
                segments.loc[[0]].assign(
                    segment_id=80,
                    bron_id="derde-uitgang",
                    geometry=[LineString([(5, 0), (5, -4)])],
                ),
            ],
            ignore_index=True,
        ),
        geometry="geometry",
        crs=segments.crs,
    )
    connections = gpd.GeoDataFrame(
        pd.concat(
            [
                connections,
                connections.loc[[0]].assign(
                    van_segment=20,
                    naar_segment=80,
                    geometry=[Point(5, 0)],
                ),
            ],
            ignore_index=True,
        ),
        geometry="geometry",
        crs=connections.crs,
    )
    network = DrainageNetwork(segments, connections)
    graph = downstream(network)
    assert graph[20] == {30, 50, 80}
    closures, _ = prefer_main_routes(
        network,
        graph,
        {(20, 80)},
        {},
        set(),
        set(),
        set(),
        set(),
        tolerance=2,
    )
    assert closures == {(20, 30)}

    system = completed_run / "watersysteem.gpkg"
    pyogrio.write_dataframe(segments, system, layer="hydroobject_segment")
    pyogrio.write_dataframe(connections, system, layer="hydroobject_verbinding")
    package = create_water_distribution(tmp_path / "afspraken.gpkg")
    _append(
        package,
        "verdeelpunt",
        [
            {
                "verdeelpuntid": "p80",
                "code": "D80",
                "soortverdeelpunt": "stuw",
                "aansluiting": "passage",
                "segment_id": 20,
                "naar_segment": 80,
            }
        ],
        [Point(5, 0)],
    )
    with closing(connect(package)) as db, db:
        db.execute(
            "INSERT INTO scenario(scenarioid, code, belastingtype, mm_per_dag) "
            "VALUES ('s', 's', 'constant', 1)"
        )
        db.execute(
            "INSERT INTO verdeelregel(verdeelregelid, scenarioid, verdeelpuntid, toestand) "
            "VALUES ('r', 's', 'p80', 'dicht')"
        )
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run,
            distribution=package,
            selected="s",
            root=tmp_path / "edities",
        )
    )
    assert analysis.managed is not None and 20 in analysis.managed.controlled
    assert (20, 80) in analysis.blocked
    assert (20, 30) not in analysis.blocked
    assert "opgegeven verdeelregel" in analysis.loop_route_checks[0]["reden"]
    edition = write_discharge_scenario(analysis, tmp_path, confirmed=True)
    blocked = pyogrio.read_dataframe(
        edition / "controle.gpkg", layer="geblokkeerde_passages"
    )
    assert set(zip(blocked.van_segment, blocked.naar_segment, strict=True)) == {
        (20, 80)
    }


@pytest.mark.parametrize(
    ("main_coords", "applied"),
    [
        ([(5, 0), (4, -0.75), (2, -2)], False),
        ([(5, 0), (5, 0)], False),
        ([(5, 0), (6, -1.5)], True),
    ],
)
def test_dezelfde_bronwaterloop_vereist_ook_voorwaartse_richting(main_coords, applied):
    network, graph, _, _ = _reconstruct("primair", "primair", "confirmed")
    network.segments.at[50, "bron_id"] = network.segments.at[20, "bron_id"]
    network.segments.at[50, "geometry"] = LineString(main_coords)
    closures, checks = prefer_main_routes(
        network,
        graph,
        set(),
        {},
        set(),
        set(),
        set(),
        set(),
        tolerance=2,
    )
    assert closures == ({(20, 30)} if applied else set())
    assert checks[0]["koppelstatus"] == ("toegepast" if applied else "te beoordelen")


def test_lus_7043_voert_alle_aanvoer_via_open_uitgang_af():
    # Vereenvoudigde topologie van Aa en Maas: de retourtak voert terug naar 7065.
    segments = gpd.GeoDataFrame(
        {"segment_id": [7065, 7049, 5796], "bron_id": ["aanloop", "retour", "uitgang"]},
        geometry=[
            LineString([(0, 0), (1, 0)]),
            LineString([(1, 0), (1, 2), (0, 0)]),
            LineString([(1, 0), (3, 0)]),
        ],
        crs=CRS,
    )
    edges = [(7065, 7049), (7065, 5796), (7049, 7065)]
    connections = gpd.GeoDataFrame(
        {"van_segment": [a for a, _ in edges], "naar_segment": [b for _, b in edges]},
        geometry=[Point(1, 0), Point(1, 0), Point(0, 0)],
        crs=CRS,
    )
    network = DrainageNetwork(segments, connections)
    graph = downstream(network)
    closed, checks = prefer_main_routes(
        network,
        graph,
        set(),
        {},
        set(),
        set(),
        set(),
        set(),
        tolerance=2,
        prefer_shortest=True,
    )
    assert closed == {(7065, 7049)}
    assert checks[0]["koppelstatus"] == "toegepast"
    result = route_discharge(
        graph, {7065: Flow(2), 7049: Flow(0.1)}, closed, {}, set(), set()
    )
    assert result.flows[5796].value == pytest.approx(2.1)
    assert sum(row["q_bekend_m3s"] for row in result.balance_rows) == pytest.approx(2.1)


def test_kortste_lusroute_respecteert_regel_en_gesloten_uitgang():
    network, graph, _, _ = _reconstruct("", "", None)
    for blocked, rules in [
        (set(), {(40, 10): Rule("debiet", 0.7)}),
        ({(20, 50)}, {}),
    ]:
        closed, _ = prefer_main_routes(
            network,
            graph,
            blocked,
            rules,
            set(),
            set(),
            set(),
            set(),
            tolerance=2,
            prefer_shortest=True,
        )
        assert not closed


@pytest.mark.parametrize("protected_spur", [False, True])
def test_gestuurde_retour_204grw_met_ongeregelde_zijlus(protected_spur):
    # De GKW-lus heeft één uitgang en een korte zijlus die naar 13085 terugkeert.
    graph = {
        13085: {12960, 13125},
        12960: {13085},
        13125: {13084, 12959},
        12959: {13109},
        13109: {13110},
        13110: {13111},
        13111: {13085},
        13084: set(),
    }
    segments = gpd.GeoDataFrame(
        {"segment_id": list(graph), "bron_id": [str(i) for i in graph]},
        geometry=[LineString([(0, 0), (1, 0)]) for _ in graph],
        crs=CRS,
    )
    edges = [(s, t) for s, targets in graph.items() for t in targets]
    connections = gpd.GeoDataFrame(
        {"van_segment": [s for s, _ in edges], "naar_segment": [t for _, t in edges]},
        geometry=[Point(1, 0)] * len(edges),
        crs=CRS,
    )
    rules = {(13125, 12959): Rule("debiet", 0.49), (12959, 13109): Rule("debiet", 0.5)}
    managed = {13125, 12959}
    if protected_spur:
        managed.add(12960)
    closed, checks = prefer_main_routes(
        DrainageNetwork(segments, connections),
        graph,
        set(),
        rules,
        set(),
        set(),
        set(),
        set(),
        tolerance=2,
        managed_controls=managed,
        prefer_shortest=True,
    )
    if protected_spur:
        assert not closed
        return
    assert closed == {(13085, 12960)}
    assert any(
        row["retour_segment_id"] == 12960 and row["koppelstatus"] == "toegepast"
        for row in checks
    )
    local = {13085: Flow(1), 12960: Flow(0.06), 12959: Flow(0.01)}
    result = route_discharge(graph, local, closed, rules, set(), set(), managed=managed)
    assert result.passages[12959, 13109].value == pytest.approx(0.5)
    assert result.passages[12960, 13085].value == pytest.approx(0.06)
    assert result.passages[13125, 13084].value == pytest.approx(1.07)
    assert sum(row["q_bekend_m3s"] for row in result.balance_rows) == pytest.approx(
        1.07
    )


@pytest.mark.parametrize("terminal", [set(), {8}])
def test_meerdere_lusuitgangen_met_samenkomst_en_doodlopende_tak(terminal):
    # 3 en 4 voeren naar dezelfde waterloop, 5 heeft een tweede bestemming.
    graph = {
        1: {2, 3, 4, 8},
        2: {1, 5},
        3: {6},
        4: {6},
        5: {9, 10},
        6: {11, 12},
        8: set(),
        9: set(),
        10: set(),
        11: set(),
        12: set(),
    }
    lengths = dict.fromkeys(graph, 1.0) | {4: 2.0}
    r = route_discharge(
        graph,
        {1: Flow(6), 2: Flow(3), 8: Flow(0.1)},
        set(),
        {},
        set(),
        set(),
        terminal,
        loop_lengths=lengths,
    )
    expected = 3 if terminal else 4.5
    assert r.flows[5].value == pytest.approx(expected)
    assert r.flows[6].value == pytest.approx(expected)
    assert r.flows[4].value == 0
    assert r.flows[8].value == pytest.approx((3 if terminal else 0) + 0.1)
    assert (1, 4) in r.unused_loop_passages
    assert ((1, 8) in r.unused_loop_passages) == (not terminal)
    assert any(n.segment == 8 and "Lustak eindigt" in n.reason for n in r.notices) == (
        not terminal
    )
    assert sum(row["q_bekend_m3s"] for row in r.balance_rows) == pytest.approx(9.1)


def test_lus_meerdere_routes_met_gelijke_padlengte_en_onbekende_aanvoer():
    graph = {1: {2, 3, 4}, 2: {1, 5}, 3: {6}, 4: {6}, 5: set(), 6: set()}
    r = route_discharge(
        graph,
        {1: Flow(8, unknown=True)},
        set(),
        {},
        set(),
        set(),
        {5, 6},
        loop_lengths=dict.fromkeys(graph, 1),
    )
    assert r.flows[6].known == pytest.approx(4)
    assert r.flows[3].known == r.flows[4].known == pytest.approx(2)
    assert r.flows[5].unknown and r.flows[6].unknown
    assert sum(row["q_bekend_m3s"] for row in r.balance_rows) == pytest.approx(8)


def test_lus_meerdere_uitgangen_geen_bekende_route_of_geregelde_tak():
    graph = {1: {2, 3}, 2: {1, 4}, 3: set(), 4: set()}
    lengths = dict.fromkeys(graph, 1)
    for rules, outlets in [({}, set()), ({(1, 3): Rule("debiet", 0.5)}, {3, 4})]:
        r = route_discharge(
            graph,
            {1: Flow(2)},
            set(),
            rules,
            set(),
            set(),
            outlets,
            loop_lengths=lengths,
        )
        assert not r.resolved_multi_loops and not r.unused_loop_passages
        assert sum(row["q_bekend_m3s"] for row in r.balance_rows) == pytest.approx(2)


def test_meerdere_lusuitgangen_respecteren_opgegeven_grensafgifte_en_sluiting():
    graph = {1: {2, 3, 4}, 2: {1, 5, 6}, 3: set(), 4: set(), 5: set(), 6: set()}
    r = route_discharge(
        graph,
        {1: Flow(8)},
        {(2, 6)},
        {},
        set(),
        set(),
        {5, 6},
        boundaries={(1, 3): "afgifte_rws"},
        loop_lengths=dict.fromkeys(graph, 1),
    )
    assert r.flows[5].value == 4
    assert r.flows[4].value == r.flows[6].value == 0
    assert (
        sum(
            row["q_bekend_m3s"]
            for row in r.balance_rows
            if row["bestemming"] == "afgifte_rws"
        )
        == 4
    )
    assert sum(row["q_bekend_m3s"] for row in r.balance_rows) == 8
