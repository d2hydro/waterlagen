"""Regression cases for closing and retaining directed intake bypasses."""

import json

import geopandas as gpd
import pandas as pd
import test_afwateringseenheden_upstream
from shapely.geometry import Point

from waterlagen.afwateringseenheden.omweg_bronnen import OmwegBronnen
from waterlagen.afwateringseenheden.omwegen import (
    OMWEGEN_LAYER,
    assess_omwegen,
    find_routes,
    read_omwegen,
    write_omwegen,
)
from waterlagen.afwateringseenheden.upstream_network import CompletedRun
from waterlagen.afwateringseenheden.upstream_scenario import write_control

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
