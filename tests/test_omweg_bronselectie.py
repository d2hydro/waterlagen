"""Toets bronbewijs en hergebruik van een gerichte omweg na netwerkherziening."""

from types import SimpleNamespace

import geopandas as gpd
import pytest
from afwateringseenheden import omweg_bronnen
from afwateringseenheden.omweg_bronnen import OmwegBronnen
from afwateringseenheden.omwegen import assess_omwegen
from afwateringseenheden.upstream_network import CompletedRun
from shapely.geometry import Point
from test_afwateringseenheden_upstream import completed_run as completed_run
from test_inlaatomwegen import DIRECT, ENTRANCE, intake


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
    assert blocked == DIRECT | {ENTRANCE}
    assert options.bron.tolist() == ["HyDAMO/GKW"]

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
