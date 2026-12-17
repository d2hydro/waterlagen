"""Regression cases for closing and retaining directed intake bypasses."""

import json
import shutil
from contextlib import closing
from sqlite3 import connect

import geopandas as gpd
import pandas as pd
import pytest
import test_afwateringseenheden_upstream
from afwateringseenheden import tiles
from afwateringseenheden.brand_sources import _save_manifest, bgt_kunstwerkdeel_source
from afwateringseenheden.discharge_cli import (
    DischargeOptions,
    analyse_discharge,
    write_stationary_discharge,
)
from afwateringseenheden.management_input import create_management_input
from afwateringseenheden.model import (
    CONNECTIONS_LAYER,
    SEGMENTS_LAYER,
    VISPASSAGES_LAYER,
    read_model,
)
from afwateringseenheden.omweg_bronnen import OmwegBronnen
from afwateringseenheden.omwegen import (
    OMWEGEN_LAYER,
    assess_omwegen,
    find_routes,
    read_omwegen,
    write_omwegen,
)
from afwateringseenheden.scenario_routing import prepare_scenario
from afwateringseenheden.specific_discharge import Flow, route_discharge
from afwateringseenheden.upstream_network import CompletedRun, DrainageNetwork
from afwateringseenheden.upstream import analyze
from afwateringseenheden.upstream_scenario import write_control
from afwateringseenheden.vispassages import recognize_vispassages
from afwateringseenheden.water_distribution import Scenario
from shapely.geometry import LineString, Point, box
from test_management_input import _write_points

completed_run = test_afwateringseenheden_upstream.completed_run
DIRECT = {(20, 40), (20, 50)}
ENTRANCE = (10, 30)


def intake(run):
    return gpd.GeoDataFrame(
        {
            "punt_id": ["inlaat-1"],
            "kunstwerkcode": ["I1"],
            "classificatie": ["Inlaat"],
            "koppelstatus": ["gekoppeld"],
            "passages": [json.dumps(sorted(DIRECT))],
        },
        geometry=[Point(6.5, 2.5)],
        crs=run.network.crs,
    )


def test_omweg_is_een_tak_met_twee_benedenstroomse_doorgangen(completed_run):
    run = CompletedRun(completed_run)
    (route,) = find_routes(run, DIRECT, DIRECT)
    assert route.segments == (30,)
    assert route.entrances == {ENTRANCE}
    assert route.meetings == {40, 50}
    assert not find_routes(run, DIRECT, DIRECT | {ENTRANCE})
    assert not find_routes(run, {(50, 60)}, {(50, 60)})
    network = run.omweg_netwerk
    network.lengths[20] = network.lengths[30] = 250.0
    assert find_routes(run, DIRECT, DIRECT)
    network.lengths[30] += 0.01
    assert not find_routes(run, DIRECT, DIRECT)


def test_prullenbak_keuze_blijft_open_na_teruglezen(completed_run, tmp_path):
    run = CompletedRun(completed_run)
    bgt = tmp_path / "bgt_kunstwerkdeel.gpkg"
    gpd.GeoDataFrame(
        {"plus-type": ["vispassage", "duiker"], "lokaalID": ["vis1", "duiker1"]},
        geometry=[Point(4.5, 1.5).buffer(0.1), Point(4.5, 3.5).buffer(0.1)],
        crs=run.network.crs,
    ).to_file(bgt, layer="bgt_kunstwerkdeel")
    run.metadata["omweg_bronnen"] = {"bgt_kunstwerkdeel": {"path": str(bgt)}}
    run.omweg_bronnen = OmwegBronnen.from_run(run)
    assert run.omweg_bronnen.bgt.id.tolist() == ["vis1"]
    _, blocked, options = assess_omwegen(run, intake(run), DIRECT)
    assert blocked == DIRECT | {ENTRANCE}
    assert options.status.tolist() == ["dicht"]
    assert options.omweg_dicht.isna().all()
    control = tmp_path / "controle.gpkg"
    write_control(control, {"scenario": "proef"}, omwegen=options)
    checked = read_omwegen(control)
    assert checked.bgt_beschikbaar.tolist() == [True]
    assert checked.hydamo_beschikbaar.tolist() == [False]
    automatic = options.copy()

    package = tmp_path / "inlaten.gpkg"
    intake(run).to_file(package, layer="kunstwerkclassificaties")
    write_omwegen(package, automatic.assign(handmatig_beoordelen=True))
    _, blocked, options = assess_omwegen(
        run, intake(run), DIRECT, read_omwegen(package)
    )
    assert blocked == DIRECT
    assert options.status.tolist() == ["te beoordelen"]
    assert options.omweg_dicht.isna().all()

    write_omwegen(package, automatic.assign(omweg_dicht=False))
    saved = read_omwegen(package)
    _, blocked, options = assess_omwegen(run, intake(run), DIRECT, saved)
    assert blocked == DIRECT
    assert options.status.tolist() == ["open"]
    assert options.overgenomen.tolist() == [True]
    assert options.omweg_dicht.tolist() == [False]

    points = intake(run)
    outlet = points.assign(classificatie="Doorlaat", passages="[[10, 30]]")
    _, blocked, options = assess_omwegen(
        run, pd.concat([points, outlet], ignore_index=True), DIRECT, options
    )
    assert blocked == DIRECT
    write_omwegen(package, options)
    _, blocked, options = assess_omwegen(run, points, DIRECT, read_omwegen(package))
    assert blocked == DIRECT
    assert options.omweg_dicht.tolist() == [False]

    write_control(control, {"scenario": "proef"}, omwegen=options)
    assert read_omwegen(control).status.tolist() == ["open"]
    assert read_omwegen(package, OMWEGEN_LAYER, "").omweg_dicht.isna().all()


def test_explicit_open_and_conflicting_import_keep_the_entrance_open(completed_run):
    run = CompletedRun(completed_run)
    points = intake(run)
    _, _, options = assess_omwegen(run, points, DIRECT)
    assert options.status.tolist() == ["te beoordelen"]
    both = pd.concat(
        [options.assign(omweg_dicht=True), options.assign(omweg_dicht=False)],
        ignore_index=True,
    )
    _, blocked, routes = assess_omwegen(run, points, DIRECT, both)
    assert blocked == DIRECT
    assert routes.keuzeconflict.tolist() == [True]
    _, blocked, routes = assess_omwegen(run, points, DIRECT, routes)
    assert blocked == DIRECT
    assert routes.status.tolist() == ["te beoordelen"]

    outlet = points.assign(classificatie="Uitlaat", passages="[[10, 30]]")
    _, blocked, routes = assess_omwegen(
        run,
        pd.concat([points, outlet], ignore_index=True),
        DIRECT,
        options.assign(omweg_dicht=True),
    )
    assert blocked == DIRECT
    assert routes.status.tolist() == ["open"]


CRS = "EPSG:28992"
FISH_STUW = "stuw:38.stuw.V1"
FISH_EVIDENCE = {FISH_STUW: "HyDAMO-stuw V1: vispasseerbaarheid ondersteunen."}


def bgt_fish():
    bgt = gpd.GeoDataFrame(
        {"id": ["BGT.123"]}, geometry=[Point(6.5, -2).buffer(0.1)], crs=CRS
    )
    return OmwegBronnen(bgt, FISH_EVIDENCE, True)


def parallel_network(extra=None, *, visstuw_at="internal", ordinary_structure=True):
    """Make two directed routes with a structure inside each branch."""
    split, left, right, join = (2, 0), (5, 4), (5, -4), (8, 0)
    lines = [
        [(0, 0), split],
        [split, left],
        [left, join],
        [split, right],
        [right, join],
        [join, (10, 0)],
    ]
    links = [(1, 2), (1, 4), (2, 3), (4, 5), (3, 6), (5, 6)]
    sites = [split, split, left, right, join, join]
    ids = [
        None,
        None,
        "stuw:38.stuw.S1" if ordinary_structure else None,
        FISH_STUW if visstuw_at == "internal" else None,
        None,
        None,
    ]
    if visstuw_at == "na_splitsing":
        ids[1] = FISH_STUW
        lines[3] = [(3, -1), right]
        sites[1] = (3, -1)
        lines.append([split, (3, -1)])
        links[1] = (7, 4)
        links.append((1, 7))
        sites.append(split)
        ids.append(None)
    elif visstuw_at == "shared_boundary":
        # Production tags the whole compact set of rows at the structure node.
        ids[:2] = [FISH_STUW, FISH_STUW]
    if extra == "zijtak":
        lines.append([right, (7, -6)])
        links.append((4, 7))
        sites.append(right)
        ids.append(None)
    elif extra == "gedeelde_ingang":
        lines.append([right, (7, -6), join])
        links.extend([(4, 7), (7, 6)])
        sites.extend([right, join])
        ids.extend([None, None])
    elif extra == "teruglus":
        lines[4] = [right, (0, 0)]
        links[-1] = (5, 1)
        sites[-1] = (0, 0)
    segment_ids = list(range(1, len(lines) + 1))
    segments = gpd.GeoDataFrame(
        {
            "segment_id": segment_ids,
            "segment_key": [str(i) for i in segment_ids],
            "bron_id": [f"waterloop-{i}" for i in segment_ids],
        },
        geometry=[LineString(line) for line in lines],
        crs=CRS,
    )
    connections = gpd.GeoDataFrame(
        {
            "van_segment": [a for a, _ in links],
            "naar_segment": [b for _, b in links],
            "van_eindzijde": ["eind"] * len(links),
            "naar_eindzijde": ["begin"] * len(links),
            "kunstwerk_bron_id": ids,
            "objecttype": ["stuw" if key else None for key in ids],
            "kunstwerk_code": [key.rsplit(".", 1)[-1] if key else None for key in ids],
            "kunstwerk_naam": [None] * len(links),
            "kunstwerk_waterbeheercode": ["38" if key else None for key in ids],
        },
        geometry=[Point(xy) for xy in sites],
        crs=CRS,
    )
    return segments, connections


@pytest.mark.parametrize(
    ("extra", "expected_reason"),
    [
        (None, None),
        ("zijtak", "zelfstandige tak"),
        ("gedeelde_ingang", "geen eenduidig bewijs"),
        ("teruglus", "Geen eenduidige parallelle route"),
    ],
)
def test_basisherkenning_zonder_inlaat(extra, expected_reason):
    network = DrainageNetwork(*parallel_network(extra))
    selection = recognize_vispassages(network, bgt_fish())
    if expected_reason:
        assert selection.routes.empty
        assert selection.controls.reden.str.contains(expected_reason, case=False).any()
        return
    (route,) = selection.routes.itertuples()
    assert route.bron == "BGT"
    assert json.loads(route.ingangen) == [[1, 4]]
    assert json.loads(route.verbindingen) == [[1, 4], [4, 5], [5, 6]]
    assert "HyDAMO/GKW" in selection.controls.bron.values

    entrances = {tuple(edge) for edge in json.loads(route.ingangen)}
    assert set(network.select([5], entrances)) == {4, 5}
    assert set(network.select([6], entrances)) == {1, 2, 3, 4, 5, 6}
    assert network.select([6], entrances)[1] == 2


def test_onzekere_vispassage_houdt_zelfstandige_tak_open_in_beide_analyses():
    network = DrainageNetwork(*parallel_network(extra="zijtak"))
    recognized = recognize_vispassages(network, bgt_fish())
    routing = prepare_scenario(
        network,
        recognized.routes,
        Scenario("alles_open", "alles_open", "Alles open", 6, None, 100),
        None,
        1,
    )
    result = route_discharge(
        routing.graph, {1: Flow(4)}, routing.blocked, routing.rules, set(), set()
    )
    assert recognized.controls.reden.str.contains("zelfstandige tak").any()
    assert set(routing.select(network, [7])) == {1, 4, 7}
    assert result.passages[4, 7].known == 1


@pytest.mark.parametrize(
    ("visstuw_at", "ordinary_structure"),
    [
        ("internal", True),
        ("na_splitsing", True),
        ("shared_boundary", True),
        ("internal", False),
    ],
)
def test_nevenfunctie_zonder_bgt_is_alleen_een_controlepunt(
    visstuw_at, ordinary_structure
):
    network = DrainageNetwork(
        *parallel_network(visstuw_at=visstuw_at, ordinary_structure=ordinary_structure)
    )
    result = recognize_vispassages(network, OmwegBronnen(None, FISH_EVIDENCE, True))
    assert result.routes.empty
    assert result.controls.reden.str.contains("nevenfunctie").any()


def test_oude_vispassage_bij_stuw_blijft_open_zonder_bgt():
    network = DrainageNetwork(*parallel_network())
    legacy = recognize_vispassages(network, bgt_fish()).routes.assign(
        bron="HyDAMO/GKW", reden=FISH_EVIDENCE[FISH_STUW]
    )
    routing = prepare_scenario(
        network,
        legacy,
        Scenario("alles_open", "alles_open", "Alles open", 6, None, 100),
        None,
        1,
    )
    assert routing.fish.status.tolist() == ["open"]
    assert routing.fish.reden.str.contains("Geen BGT").all()
    assert not routing.blocked
    assert 1 in routing.area_parents[2] and 1 in routing.area_parents[4]
    flows = route_discharge(
        routing.graph, {1: Flow(4)}, routing.blocked, routing.rules, set(), set()
    )
    assert flows.passages[1, 2].known == flows.passages[1, 4].known == 2


def test_twee_referentiekunstwerken_leveren_een_vispassageroute():
    segments, connections = parallel_network()
    extra_site = (6.5, 2)
    segments.at[2, "geometry"] = LineString([(5, 4), extra_site])
    segments.loc[6] = [7, "7", "waterloop-7", LineString([extra_site, (8, 0)])]
    connections.loc[connections.van_segment.eq(3), "van_segment"] = 7
    connections.loc[6] = [
        3,
        7,
        "eind",
        "begin",
        "stuw:38.stuw.S2",
        "stuw",
        "S2",
        None,
        "38",
        Point(extra_site),
    ]
    result = recognize_vispassages(
        DrainageNetwork(segments.set_crs(CRS), connections.set_crs(CRS)),
        bgt_fish(),
    )
    assert result.routes.ingangen.tolist() == ["[[1, 4]]"]


@pytest.mark.parametrize("afwateringsdoel", [True, False])
def test_herkenning_gebruikt_ook_segmenten_die_geen_afwateringsdoel_zijn(
    afwateringsdoel,
):
    segments, connections = parallel_network()
    segments["afwateringsdoel"] = afwateringsdoel
    result = recognize_vispassages(DrainageNetwork(segments, connections), bgt_fish())
    assert result.routes.ingangen.tolist() == ["[[1, 4]]"]


def test_basisuitvoer_bewaart_bgt_bewijs_in_gekopieerd_model(tmp_path):
    segments, connections = parallel_network(visstuw_at=None)
    watersysteem = tmp_path / "net.gpkg"
    segments.to_file(watersysteem, layer=SEGMENTS_LAYER)
    connections.to_file(watersysteem, layer=CONNECTIONS_LAYER)
    raw = tmp_path / "bgt.gpkg"
    location = Point(6.5, -2)
    gpd.GeoDataFrame(
        {"plus-type": ["vispassage"], "lokaalID": ["BGT.123"]},
        geometry=[location.buffer(0.1)],
        crs=CRS,
    ).to_file(raw, layer="bgt_kunstwerkdeel")
    coverage = box(-1, -8, 12, 8)
    culverts = tmp_path / "region" / "bgt_duikers.gpkg"
    culverts.parent.mkdir()
    segments.iloc[:1].to_file(culverts, layer="bgt_duiker")
    _save_manifest(raw, "bgt_kunstwerkdeel", coverage.bounds)
    _save_manifest(culverts, "bgt_duiker", coverage.bounds, (raw,))
    bgt = bgt_kunstwerkdeel_source(culverts, coverage.bounds)
    assert bgt == raw
    units = gpd.GeoDataFrame(
        segments[["segment_id", "segment_key"]],
        geometry=[box(i, 0, i + 1, 1) for i in segments.segment_id],
        crs=CRS,
    )
    gaps = tiles._GapFillResult(units.iloc[:0], units.iloc[:0])
    metadata = {
        "area_name": "Testgebied",
        "run_id": "basis",
        "scope": "testgebied",
        "created": "2026-12-14T00:00:00Z",
        "software_version": "1.0.0",
        "parameters": {"crs": CRS, "resolution_m": 1, "max_segment_length_m": 500},
        "inputs": {"bgt_kunstwerkdeel": {"path": str(bgt)}},
        "source_versions": {},
    }
    original = tmp_path / "afwateringseenheden.gpkg"
    tiles._write_merged_outputs(original, units, gaps, watersysteem, coverage, metadata)

    standalone = tmp_path / "alleen-model"
    standalone.mkdir()
    copied = shutil.copyfile(original, standalone / original.name)
    bgt.unlink()
    (route,) = read_model(copied).vispassages.itertuples()
    assert json.loads(route.ingangen) == [[1, 4]]
    assert json.loads(route.verbindingen) == [[1, 4], [4, 5], [5, 6]]
    assert route.bron == "BGT"
    assert "BGT.123" in route.reden
    control = tmp_path / "controle.gpkg"
    assert gpd.read_file(control, layer=VISPASSAGES_LAYER).empty

    # A missing source keeps the same branch open on a second calculation.
    tiles._write_merged_outputs(original, units, gaps, watersysteem, coverage, metadata)
    assert read_model(original).vispassages.empty
    (record,) = gpd.read_file(control, layer=VISPASSAGES_LAYER).itertuples()
    assert list(record.geometry.coords) == [(2, 0)]
    assert "Bron niet beschikbaar: BGT-vispassages." in record.reden

    damaged = read_model(copied).vispassages.assign(ingangen="[[4, 1]]")
    damaged.to_file(copied, layer=VISPASSAGES_LAYER)
    with pytest.raises(ValueError, match="Ongeldige gerichte passages"):
        read_model(copied)


def test_gebied_en_afvoer_volgen_hetzelfde_scenario_uit_gekopieerd_model(tmp_path):
    from afwateringseenheden.area_sets import calculate_area_set

    segments, connections = parallel_network()
    network = tmp_path / "net.gpkg"
    segments.to_file(network, layer=SEGMENTS_LAYER)
    connections.to_file(network, layer=CONNECTIONS_LAYER)
    units = gpd.GeoDataFrame(
        segments[["segment_id", "segment_key"]],
        geometry=[box(i, 0, i + 1, 1) for i in segments.segment_id],
        crs=CRS,
    )
    metadata = {
        "area_name": "Testgebied",
        "run_id": "basis",
        "scope": "testgebied",
        "created": "2026-12-14T00:00:00Z",
        "software_version": "1.0.0",
        "parameters": {"crs": CRS, "resolution_m": 1, "max_segment_length_m": 500},
        "inputs": {},
        "source_versions": {},
    }
    original = tmp_path / "afwateringseenheden.gpkg"
    recognized = recognize_vispassages(
        DrainageNetwork(segments, connections), bgt_fish()
    )
    tiles._write_merged_subcatchments(
        original,
        units,
        watersysteem_path=network,
        coverage=box(-1, -8, 12, 8),
        model_metadata=metadata,
        vispassages=recognized.routes,
    )
    standalone = tmp_path / "alleen-model"
    standalone.mkdir()
    model = shutil.copyfile(original, standalone / original.name)
    assert list(standalone.iterdir()) == [model]
    assert read_model(model).vispassages.ingangen.tolist() == ["[[1, 4]]"]

    distribution = create_management_input(
        tmp_path / "beheer.gpkg",
        scenarios=(
            "winter",
            "zomer",
            "dicht",
            "controle",
            "fout",
            "limiet",
            "externnul",
        ),
    )
    inlet = {
        "code": "S1",
        "functie": "inlaten",
        "classificatie": "inlaat",
        "eenheid": "m³/s",
        "van_waterloop": "waterloop-2",
        "naar_waterloop": "waterloop-3",
        "geometry": Point(5, 4),
        "zomer": 0.0,
        "dicht_status": "dicht",
        "limiet": 0.0,
        "limiet_functie": "begrenzen",
        "externnul": 0.0,
        "externnul_functie": "externe aanvoer",
    }
    _write_points(distribution, [inlet])
    goals = tmp_path / "doel.gpkg"
    gpd.GeoDataFrame(
        {"segment_id": [6], "heel_segment": [True]}, geometry=[Point(10, 0)], crs=CRS
    ).to_file(goals, layer="doelen")

    def calculate(code, source, contributing, ordinary, fish_flow, fish_status):
        label = f"{code}-met-beheer" if source is not None else code
        area = analyze(
            model,
            goals,
            output=tmp_path / f"{label}.gpkg",
            selected=code,
            distribution=source,
            areas_only=True,
        )
        result = gpd.read_file(area, layer="afvoergebied").geometry.iloc[0]
        assert result.equals(
            units.loc[units.segment_id.isin(contributing)].geometry.union_all()
        )
        area_set = calculate_area_set(
            model, goals, code, label, distribution=source, include_waterways=True
        )
        assert (
            gpd.read_file(area_set, layer="afvoergebied")
            .geometry.iloc[0]
            .equals(result)
        )
        assert (
            set(gpd.read_file(area_set, layer="waterlopen").segment_id) == contributing
        )
        assert gpd.read_file(area_set, layer="vispassages").status.tolist() == [
            fish_status
        ]
        if code == "zomer":
            passages = gpd.read_file(area_set, layer="passages").set_index(
                ["van_segment", "naar_segment"]
            )
            assert passages.toestand.to_dict() == {(2, 3): "dicht", (4, 5): "dicht"}
            assert passages.at[(2, 3), "waarde"] == 0
            assert passages.at[(4, 5), "waarde"] == 0
        if source is None:
            passages = gpd.read_file(area_set, layer="passages")
            assert passages["waarde"].isna().all()
        if code == "dicht":
            passages = gpd.read_file(area_set, layer="passages").set_index(
                ["van_segment", "naar_segment"]
            )
            assert pd.isna(passages.at[(2, 3), "waarde"])
        if code == "winter":
            passages = gpd.read_file(area_set, layer="passages")
            percentages = passages.loc[passages.regel.eq("percentage"), "waarde"]
            assert not percentages.empty
            assert percentages.isna().all()
        analysis = analyse_discharge(
            DischargeOptions(
                model,
                constant=86_400_000,
                distribution=source,
                selected=code,
                prefer_loop_main_route=False,
                output=tmp_path / f"stationaire-{label}.gpkg",
            )
        )
        assert analysis.result.passages.get((2, 3), Flow()).known == ordinary
        assert analysis.result.passages.get((1, 4), Flow()).known == fish_flow
        assert analysis.scenario_routing.fish.status.tolist() == [fish_status]
        assert gpd.read_file(area, layer="vispassages").status.tolist() == [fish_status]
        assert analysis.scenario_routing.fish.reden.str.len().gt(0).all()
        edition = write_stationary_discharge(analysis, confirmed=True)
        saved = gpd.read_file(edition, layer="vispassages")
        assert saved.status.tolist() == [fish_status]
        assert saved.reden.tolist() == analysis.scenario_routing.fish.reden.tolist()

    calculate("alles_open", None, {1, 2, 3, 4, 5, 6}, 2, 0, "dicht")
    calculate("inlaten_dicht", distribution, {3, 4, 5, 6}, 0, 0, "dicht")
    with pytest.raises(ValueError, match="vereist minstens één inlaat"):
        analyse_discharge(DischargeOptions(model, selected="inlaten_dicht"))

    _write_points(
        distribution,
        [
            {
                "code": "VK",
                "functie": "verdelen",
                "classificatie": "doorlaat",
                "eenheid": "%",
                "van_waterloop": "waterloop-4",
                "naar_waterloop": "waterloop-5",
                "geometry": Point(5, -4),
                "winter": 100.0,
                "zomer": 0.0,
                "controle_status": "te beoordelen",
            }
        ],
    )
    with closing(connect(distribution)) as db, db:
        db.execute("ALTER TABLE inlaten_doorlaten DROP COLUMN fout")
        db.execute(
            "ALTER TABLE inlaten_doorlaten ADD COLUMN fout REAL DEFAULT 'ongeldig'"
        )
    calculate("winter", distribution, {1, 2, 3, 4, 5, 6}, 1, 1, "open")
    calculate("zomer", distribution, {3, 5, 6}, 0, 0.5, "dicht")
    inlaat_doel = tmp_path / "inlaat-doel.gpkg"
    gpd.GeoDataFrame(geometry=[Point(5, 4)], crs=CRS).to_file(inlaat_doel)
    tot_de_inlaat = calculate_area_set(
        model,
        inlaat_doel,
        "zomer",
        "tot-de-inlaat",
        distribution=distribution,
        include_waterways=True,
    )
    assert set(gpd.read_file(tot_de_inlaat, layer="waterlopen").segment_id) == {1, 2}
    calculate("dicht", distribution, {1, 4, 3, 5, 6}, 0, 1, "open")
    calculate("controle", distribution, {1, 2, 3, 4, 5, 6}, 1.5, 0.5, "open")
    calculate("alles_open", distribution, {1, 2, 3, 4, 5, 6}, 1.5, 0.5, "open")
    for code in ("limiet", "externnul"):
        result = calculate_area_set(model, goals, code, code, distribution=distribution)
        passages = gpd.read_file(result, layer="passages").set_index(
            ["van_segment", "naar_segment"]
        )
        value = passages.at[(2, 3), "waarde"]
        if code == "limiet":
            assert value == 0
        else:
            assert pd.isna(value)
    with pytest.raises(ValueError, match="numerieke waarde"):
        analyse_discharge(
            DischargeOptions(model, distribution=distribution, selected="fout")
        )
