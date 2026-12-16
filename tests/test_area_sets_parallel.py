"""Voorkom dat hergebruik over de grenzen van een stuw of scenario gaat."""

import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import geopandas as gpd
import pytest
import shapely
from shapely.geometry import LineString, Point, box

from afwateringseenheden import area_sets as areas


def test_hele_gebieden_hergebruiken_zonder_overlap_of_dubbele_eenheden(monkeypatch):
    shapes = {i: [box(i, 0, i + 1, 1)] for i in range(60)}
    shapes[0].append(box(0, 3, 1, 4))
    shared = frozenset(range(20))
    other = frozenset(range(20, 40))
    combined = shared | other | {50}
    overlap = frozenset(range(10, 30))
    keys = [combined, shared, overlap, other, shared]
    original = areas.union_all
    lengths = []

    def count(items):
        lengths.append(len(items))
        return original(items)

    monkeypatch.setattr(areas, "union_all", count)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = areas._plan_unions(pool, shapes, keys)
        for key in keys:
            expected = shapely.union_all([geom for sid in key for geom in shapes[sid]])
            assert jobs[key].result().equals(expected)
    # De twee delen van 20 worden voor de combinatie niet opnieuw opgelost.
    assert sorted(lengths) == [1, 20, 20, 21]


@pytest.mark.parametrize("workers,limit", [(1, 2), (4, 100)])
def test_behoud_volgorde_geometrie_dekking_en_lagen(
    tmp_path, monkeypatch, workers, limit
):
    crs = "EPSG:28992"
    units = gpd.GeoDataFrame(
        {"segment_id": [1, 2, 3]},
        geometry=[box(i, 0, i + 1, 1) for i in range(3)],
        crs=crs,
    )
    lines = gpd.GeoDataFrame(
        {"segment_id": [1, 2, 3], "bron_id": ["a", "b", "c"]},
        geometry=[LineString([(i, 0.5), (i + 1, 0.5)]) for i in range(3)],
        crs=crs,
    ).set_index("segment_id", drop=False)
    monkeypatch.setattr(areas, "read_file", lambda *args, **kwargs: units)
    monkeypatch.setattr(
        areas, "_area_limits", lambda: areas._AreaLimits(workers, limit, limit, limit)
    )
    network = SimpleNamespace(
        crs=crs, segments=lines, lines=lambda ids, limits: lines.loc[list(ids)]
    )
    run = SimpleNamespace(
        network=network, units_path=None, coverage=box(-1, -1, 2.5, 2)
    )
    routing = SimpleNamespace(select=lambda net, selected: dict.fromkeys(selected))
    goals = [
        areas._Goal(f"s{i}", "Stuw", Point(1, 0), Point(1, 0), ids)
        for i, ids in enumerate([(3, 2, 1), (1,), (), (3, 2, 1), (2, 1)])
    ]
    target = tmp_path / "resultaat.gpkg"
    areas._write_areas(run, routing, goals, target, True, True)
    result = gpd.read_file(target, layer="afvoergebied")
    assert result.doel_id.tolist() == [g.identifier for g in goals]
    assert result.status.tolist() == [
        "mogelijk onvolledig",
        "volledig",
        "geen bijdragende eenheden",
        "mogelijk onvolledig",
        "volledig",
    ]
    assert result.geometry[0].equals(box(0, 0, 3, 1))
    assert result.geometry[2] is None
    assert result.geometry[4].equals(box(0, 0, 2, 1))
    assert gpd.read_file(target, layer="controle").doel_id.tolist() == [
        "s0",
        "s0",
        "s2",
        "s3",
        "s3",
    ]
    for layer in ("waterlopen", "bijdragen"):
        rows = gpd.read_file(target, layer=layer)
        assert rows.doel_id.tolist() == [
            g.identifier for g in goals for _ in g.segments
        ]
        assert rows.segment_id.tolist()[:3] == (
            [3, 2, 1] if layer == "waterlopen" else [1, 2, 3]
        )


@pytest.mark.parametrize(
    "free_gib,workers,batch", [(None, 4, 128), (3, 4, 128), (8, 8, 2048)]
)
def test_geheugen_kiest_automatisch_het_aantal_gebieden(
    monkeypatch, free_gib, workers, batch
):
    monkeypatch.setattr(areas.os, "cpu_count", lambda: 16)
    module = None
    if free_gib is not None:
        module = SimpleNamespace(
            virtual_memory=lambda: SimpleNamespace(available=free_gib * 1024**3)
        )
    monkeypatch.setitem(sys.modules, "psutil", module)
    limits = areas._area_limits()
    assert limits.workers == workers
    assert limits.areas == batch
    monkeypatch.setattr(areas.os, "cpu_count", lambda: 2)
    assert areas._area_limits().workers == 2


@pytest.mark.parametrize(
    ("free", "cores", "sets", "threads", "raster"),
    [
        (6, 4, 1, 4, 3),
        (6, 8, 1, 8, 5),
        (12, 4, 1, 4, 3),
        (12, 8, 2, 4, 7),
        (24, 4, 1, 4, 3),
        (24, 8, 2, 4, 7),
        (24, 32, 4, 8, 8),
        (2, 1, 1, 2, 1),
    ],
)
def test_parallelisme_op_laptops(monkeypatch, free, cores, sets, threads, raster):
    from afwateringseenheden import analysis_resources as limits

    monkeypatch.setattr(limits.os, "cpu_count", lambda: cores)
    monkeypatch.setattr(limits, "_available_memory", lambda: free * 1024**3)
    assert limits.area_workers(4) == (sets, threads)
    assert limits.raster_workers() == raster
    assert limits.area_workers(1)[0] == 1
    monkeypatch.setenv("WATERLAGEN_AREA_THREADS", str(threads))
    assert areas._area_limits().workers <= min(threads, cores)
