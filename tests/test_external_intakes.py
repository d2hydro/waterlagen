"""Toets externe inlaten aan de bronlijnen van de basisrun."""

from types import SimpleNamespace

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Point

from afwateringseenheden.external_intakes import external_intake_targets
from afwateringseenheden.specific_discharge import Flow, Rule, route_discharge


@pytest.mark.parametrize(
    ("names", "managers", "branched", "role", "category", "detected", "review"),
    [
        (["Kanaal", "Kanaal"], ["80", "80"], False, "inname", "inlaat", True, False),
        (["Kanaal", "Beek"], ["60", "60"], False, "inname", "inlaat", True, False),
        (["Kanaal", "Beek"], ["80", "60"], False, "inname", "inlaat", False, True),
        (["Kanaal"], ["80"], False, "verdeling", "doorlaat", True, False),
        (["Kanaal"], ["80"], False, "verdeling", "uitlaat", False, False),
        (["Kanaal"], ["80"], True, "inname", "inlaat", False, False),
        ([], [], False, "inname", "inlaat", False, False),
    ],
)
def test_traceer_vrij_aanvoeruiteinde(
    tmp_path, names, managers, branched, role, category, detected, review
):
    gpkg = tmp_path / "watersysteem.gpkg"

    def layer(table, records, geom):
        frame = gpd.GeoDataFrame(records, geometry=geom, crs=28992)
        frame.to_file(gpkg, layer=table, driver="GPKG")
        return frame

    lines = [LineString([(x + 10, 0), (x, 0)]) for x in (0, 10, 20)]
    segments = layer(
        "hydroobject_segment",
        {"segment_id": [1, 2, 3], "waterbeheercode": ["38"] * 3},
        lines,
    ).set_index("segment_id")
    sources = ["Eigen tak", *names, "Te ver weg"]
    layer(
        "hydroobject_primair",
        {"naam": sources, "waterbeheercode": ["38", *managers, "80"]},
        [LineString([(0, -2), (0, 2)])] * (len(sources) - 1)
        + [LineString([(-5, -2), (-5, 2)])],
    )
    pairs = [(1, 2), (2, 3)] + ([(1, 3)] if branched else [])
    layer(
        "hydroobject_verbinding",
        {"van_segment": [a for a, _ in pairs], "naar_segment": [b for _, b in pairs]},
        [Point(10, 0)] * len(pairs),
    )
    run = SimpleNamespace(
        path=tmp_path,
        network=SimpleNamespace(segments=segments, crs=28992),
        tolerance=2.83,
    )
    edge = (2, 3)
    link = {
        "bronrol": role,
        "soortverdeelpunt": category,
        "aansluiting": "passage",
        "segment_id": 2,
        "naar_segment": 3,
    }
    args = (run, [link], {2: {3}}, set(), {edge: Rule("debiet", 0.4)})
    assert external_intake_targets(*args) == ({edge: 0.4} if detected else {})
    assert (link.get("koppelstatus") == "te beoordelen") == review
    assert ("bronaanname" in link) == detected
    if detected:
        assert all(name in link["bronaanname"] for name in set(names))
    assert (
        external_intake_targets(
            run, [link], {2: {3}}, {edge}, {edge: Rule("debiet", 0.4)}
        )
        == {}
    )
    for rule in (Rule("percentage", 75), Rule("maximum", 0.4), Rule("debiet", 0)):
        assert external_intake_targets(run, [link], {2: {3}}, set(), {edge: rule}) == {}


@pytest.mark.parametrize(("local", "addition"), [(0, 0.4), (0.1, 0.3), (0.5, 0)])
def test_vul_alleen_tekort_aan(local, addition):
    edge = (1, 2)
    result = route_discharge(
        {1: {2}, 2: set()},
        {1: Flow(local)},
        set(),
        {edge: Rule("debiet", 0.4)},
        set(),
        set(),
        managed={1},
        external_targets={edge: 0.4},
    )
    assert result.passages[edge].known == pytest.approx(0.4)
    assert result.flows[2].known == pytest.approx(0.4)
    assert result.external_topups[edge] == pytest.approx(addition)
    assert sum(r["q_bekend_m3s"] for r in result.balance_rows) == pytest.approx(
        local + addition
    )
