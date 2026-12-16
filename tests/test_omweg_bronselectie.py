"""Toets bronbewijs en hergebruik van een gerichte omweg na netwerkherziening."""

from types import SimpleNamespace

import geopandas as gpd
import pytest
from afwateringseenheden import omweg_bronnen
from afwateringseenheden.model import CONNECTIONS_LAYER, SEGMENTS_LAYER
from afwateringseenheden.omweg_bronnen import OmwegBronnen
from afwateringseenheden.omwegen import assess_omwegen
from afwateringseenheden.scenario_routing import model_vispassages
from afwateringseenheden.upstream_network import CompletedRun, DrainageNetwork
from afwateringseenheden.vispassages import (
    recognize_model_vispassages,
    recognize_vispassages,
)
from shapely.geometry import Point
from test_afwateringseenheden_upstream import completed_run as completed_run
from test_inlaatomwegen import (
    CRS,
    DIRECT,
    ENTRANCE,
    FISH_EVIDENCE,
    bgt_fish,
    intake,
    parallel_network,
)


def test_eigen_stuw_hergebruikt_alleen_eenduidig_lokaal_gkw_bewijs(
    tmp_path, request, monkeypatch
):
    run = CompletedRun(request.getfixturevalue("completed_run"))
    own, gkw = tmp_path / "eigen.gpkg", tmp_path / "gkw.gpkg"
    codes = ["MATCH", "DUBBEL", "VER", "ANDER", "GEEN"]
    own_ids = [f"NL.WBHCODE.38.stuw.{code}" for code in codes]
    frame = gpd.GeoDataFrame(
        {"code": codes, "nen3610id": own_ids, "globalid": codes},
        geometry=[Point(4.5, 1.5)] * len(codes),
        crs=run.network.crs,
    )
    frame.to_file(own, layer="stuw")
    choices = [
        ("MATCH", "38", "ander", 4.5),
        ("MATCH", "38", "MATCH", 4.5),
        ("DUBBEL", "38", "a", 4.5),
        ("DUBBEL", "38", "b", 4.5),
        ("VER", "38", "VER", 8.5),
        ("ANDER", "99", "ANDER", 4.5),
    ]
    national = gpd.GeoDataFrame(
        {
            "code": [row[0] for row in choices],
            "waterbeheercode": [row[1] for row in choices],
            "globalid": [row[2] for row in choices],
            "nevenfunctiestuw": ["vispasseerbaarheid ondersteunen"] * len(choices),
        },
        geometry=[Point(row[3], 1.5) for row in choices],
        crs=run.network.crs,
    )
    national.to_file(gkw, layer="stuw")
    run.metadata["parameters"].update(eigen_hydamo=str(own), waterbeheercode="38")
    run.metadata["inputs"] = {"hydamo": {"path": str(gkw)}}
    monkeypatch.setattr(
        omweg_bronnen,
        "DataStore",
        lambda: SimpleNamespace(source_folder=lambda _: tmp_path),
    )
    sources = OmwegBronnen.from_run(run)
    assert sources.hydamo_available
    key = "stuw:38.stuw.MATCH"
    assert sources.visstuwen == {
        key: "GKW-stuw MATCH: vispasseerbaarheid ondersteunen."
    }
    run.omweg_netwerk.structures[key] = {ENTRANCE}
    run.omweg_bronnen = sources
    _, blocked, options = assess_omwegen(run, intake(run), DIRECT)
    assert blocked == DIRECT
    assert options.status.tolist() == ["te beoordelen"]

    # De eigen bron met een ingevulde kolom is leidend, ook bij een andere functie.
    frame.assign(
        nevenfunctiestuw=["geen"] * 4 + ["vispasseerbaarheid ondersteunen"]
    ).to_file(own, layer="stuw")
    assert set(OmwegBronnen.from_run(run).visstuwen) == {"stuw:38.stuw.GEEN"}


@pytest.mark.parametrize("direction", ["voorwaarts", "omgekeerd", "onbekend"])
def test_oude_omwegkeuze_vereist_dezelfde_richting(request, direction):
    run = CompletedRun(request.getfixturevalue("completed_run"))
    _, _, original = assess_omwegen(run, intake(run), DIRECT)
    saved = original.assign(omweg_id="archief-id", omweg_dicht=True)
    if direction == "omgekeerd":
        saved["afsluit_x"], saved["samenkomst_x"] = (
            original.samenkomst_x,
            original.afsluit_x,
        )
        saved["afsluit_y"], saved["samenkomst_y"] = (
            original.samenkomst_y,
            original.afsluit_y,
        )
    elif direction == "onbekend":
        saved["afsluit_x"] = None
    _, blocked, result = assess_omwegen(run, intake(run), DIRECT, saved)
    if direction == "voorwaarts":
        assert blocked == DIRECT | {ENTRANCE}
        assert result.overgenomen.tolist() == [True]
    else:
        assert blocked == DIRECT
        assert list(result.status) == ["te beoordelen", "te beoordelen"]
        assert not result.overgenomen.any()
        assert "niet eenduidig gekoppeld" in result.iloc[-1].reden


@pytest.mark.parametrize(
    ("extra", "location", "expected_reason"),
    [
        (None, Point(6.5, -2), None),
        (None, Point(2, 0), "geen eenduidig bewijs"),
        ("gedeelde_ingang", Point(6.5, -2), "ingang wordt ook gebruikt"),
    ],
)
def test_bgt_bewijs_is_takspecifiek_zonder_beheerinvoer(
    extra, location, expected_reason
):
    bgt = gpd.GeoDataFrame({"id": ["vis1"]}, geometry=[location.buffer(0.1)], crs=CRS)
    network = DrainageNetwork(*parallel_network(extra, visstuw_at=None))
    result = recognize_vispassages(network, OmwegBronnen(bgt, {}, False))
    if expected_reason:
        assert result.routes.empty
        assert result.controls.reden.str.contains(expected_reason, case=False).any()
    else:
        assert result.routes.bron.tolist() == ["BGT"]
        assert "vis1" in result.routes.reden.iloc[0]


def test_bgt_ligt_op_de_andere_tak_dan_de_stuw_met_nevenfunctie():
    bgt = gpd.GeoDataFrame(
        {"id": ["nabij-gewone-stuw"]},
        geometry=[Point(6.5, 2).buffer(0.1)],
        crs=CRS,
    )
    network = DrainageNetwork(*parallel_network())
    result = recognize_vispassages(network, OmwegBronnen(bgt, FISH_EVIDENCE, True))
    assert result.routes.bron.tolist() == ["BGT"]
    assert result.routes.ingangen.tolist() == ["[[1, 2]]"]
    without_hint = recognize_vispassages(network, OmwegBronnen(bgt, {}, True))
    assert result.routes.equals(without_hint.routes)
    assert result.controls.reden.str.contains("nevenfunctie").any()


def test_omgekeerd_opgeslagen_referentie_behoudt_gerichte_herkenning():
    segments, connections = parallel_network()
    order = ["naar_segment", "van_segment", "naar_eindzijde", "van_eindzijde"]
    connections[order] = connections[order].iloc[:, [1, 0, 3, 2]].to_numpy()
    result = recognize_vispassages(DrainageNetwork(segments, connections), bgt_fish())
    assert result.routes.ingangen.tolist() == ["[[1, 4]]"]


def test_eigen_hydamo_met_overige_waterschappen_gebruikt_ook_gkw(tmp_path):
    own = tmp_path / "own.gpkg"
    gkw = tmp_path / "gkw.gpkg"
    frame = gpd.GeoDataFrame(
        {
            "nen3610id": ["NL.WBHCODE.38.stuw.E1", "NL.WBHCODE.39.stuw.G1"],
            "code": ["E1", "G1"],
            "nevenfunctiestuw": ["vispasseerbaarheid ondersteunen"] * 2,
        },
        geometry=[Point(1, 0), Point(5, -4)],
        crs=CRS,
    )
    frame.iloc[[0]].assign(nevenfunctiestuw="geen").to_file(own, layer="stuw")
    frame.to_file(gkw, layer="stuw")
    segments, connections = parallel_network()
    connections["kunstwerk_bron_id"] = connections.kunstwerk_bron_id.replace(
        "stuw:38.stuw.V1", "stuw:39.stuw.G1"
    )
    network = DrainageNetwork(segments, connections)
    metadata = {
        "parameters": {
            "eigen_hydamo": str(own),
            "waterbeheercode": "38",
            "overige_waterschappen": True,
        },
        "inputs": {"hydamo": {"path": str(gkw)}},
    }
    sources = OmwegBronnen.from_sources(
        metadata, segments.geometry.union_all().envelope, network.crs, 1
    )
    assert sources.visstuwen == {
        "stuw:39.stuw.G1": "GKW-stuw G1: vispasseerbaarheid ondersteunen."
    }
    result = recognize_vispassages(network, sources)
    assert result.routes.empty
    assert result.controls.reden.str.contains("GKW-stuw G1").any()


def test_gkw_visstuw_net_buiten_waterloopbereik_blijft_herkenbaar(tmp_path):
    segments, connections = parallel_network()
    network = tmp_path / "net.gpkg"
    segments.to_file(network, layer=SEGMENTS_LAYER)
    connections.to_file(network, layer=CONNECTIONS_LAYER)
    stuwen = tmp_path / "gkw.gpkg"
    gpd.GeoDataFrame(
        {
            "nen3610id": ["NL.WBHCODE.38.stuw.V1"],
            "code": ["V1"],
            "nevenfunctiestuw": ["vispasseerbaarheid ondersteunen"],
        },
        geometry=[Point(5, -4.5)],
        crs=CRS,
    ).to_file(stuwen, layer="stuw")
    metadata = {"parameters": {}, "inputs": {"hydamo": {"path": str(stuwen)}}}
    result = recognize_model_vispassages(network, metadata, tolerance=1)
    assert result.routes.empty
    assert result.controls.reden.str.contains("GKW-stuw V1").any()


@pytest.mark.parametrize("with_nevenfunctie", [False, True])
def test_bgt_vindt_eigen_tak_ook_zonder_gewone_referentiestuw(with_nevenfunctie):
    network = DrainageNetwork(
        *parallel_network(visstuw_at=None, ordinary_structure=with_nevenfunctie)
    )
    stuwen = (
        {"stuw:38.stuw.S1": "vispasseerbaarheid ondersteunen"}
        if with_nevenfunctie
        else {}
    )
    bgt = gpd.GeoDataFrame(
        {"id": ["vis1", "vis2"]},
        geometry=[Point(6.5, -2).buffer(0.1), Point(3.5, -2).buffer(0.1)],
        crs=CRS,
    )
    result = recognize_vispassages(network, OmwegBronnen(bgt, stuwen, True))
    assert result.routes.ingangen.tolist() == ["[[1, 4]]"]
    assert result.routes.verbindingen.tolist() == ["[[1, 4], [4, 5], [5, 6]]"]
    assert all(code in result.routes.reden.iloc[0] for code in bgt.id)
    assert model_vispassages(result.routes, set(), CRS)[0] == {(1, 4)}
    assert not model_vispassages(result.routes, {(4, 5)}, CRS)[0]


@pytest.mark.parametrize("extra", ["zijtak", "gedeelde_ingang", "teruglus"])
def test_bgt_zonder_referentiestuw_sluit_geen_onzekere_tak(extra):
    network = DrainageNetwork(
        *parallel_network(extra, visstuw_at=None, ordinary_structure=False)
    )
    bgt = gpd.GeoDataFrame(
        {"id": ["vis"]}, geometry=[Point(3.5, -2).buffer(0.1)], crs=CRS
    )
    result = recognize_vispassages(network, OmwegBronnen(bgt, {}, True))
    assert result.routes.empty
    assert len(result.controls) == 1
    assert "vis" in result.controls.reden.iloc[0]


@pytest.mark.parametrize(
    "locations",
    [
        [Point(2, 0)],
        [Point(6.5, -2), Point(6.5, 2)],
        [Point(100, 100)],
    ],
)
def test_bgt_bij_beide_takken_of_buiten_bereik_blijft_open(locations):
    network = DrainageNetwork(
        *parallel_network(visstuw_at=None, ordinary_structure=False)
    )
    bgt = gpd.GeoDataFrame(
        {"id": [f"vis{i}" for i in range(len(locations))]},
        geometry=[p.buffer(0.1) for p in locations],
        crs=CRS,
    )
    result = recognize_vispassages(network, OmwegBronnen(bgt, {}, True))
    assert result.routes.empty
    assert len(result.controls) == len(locations)


@pytest.mark.parametrize("factor,closed", [(25, True), (26, False)])
def test_bgt_bewaakt_maximale_routelengte(factor, closed):
    from shapely.affinity import scale

    segments, connections = parallel_network(visstuw_at=None, ordinary_structure=False)
    for frame in (segments, connections):
        frame.geometry = frame.geometry.map(
            lambda geom: scale(geom, xfact=factor, yfact=factor, origin=(0, 0))
        )
    network = DrainageNetwork(segments, connections)
    bgt = gpd.GeoDataFrame(
        {"id": ["vis"]},
        geometry=[Point(6.5 * factor, -2 * factor).buffer(0.1)],
        crs=CRS,
    )
    result = recognize_vispassages(network, OmwegBronnen(bgt, {}, True))
    assert (not result.routes.empty) == closed


def test_bgt_op_beide_parallelle_stuwtakken_laat_een_doorgaande_route_vrij():
    network = DrainageNetwork(*parallel_network())
    bgt = gpd.GeoDataFrame(
        {"id": ["links", "rechts"]},
        geometry=[Point(6.5, -2).buffer(0.1), Point(6.5, 2).buffer(0.1)],
        crs=CRS,
    )
    result = recognize_vispassages(network, OmwegBronnen(bgt, FISH_EVIDENCE, True))
    assert result.routes.empty
    assert result.controls.reden.str.contains("Geen open tak").any()
