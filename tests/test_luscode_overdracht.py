"""Toets of de duikercode uit de luscontrole behouden blijft bij modeloverdracht."""

import json

import geopandas as gpd
import pyogrio
import test_loop_routing
from afwateringseenheden.discharge_cli import (
    DischargeOptions,
    analyse_discharge,
    write_stationary_discharge,
)
from afwateringseenheden.model import (
    CONNECTIONS_LAYER,
    MODEL_FILENAME,
    SEGMENTS_LAYER,
)
from afwateringseenheden.tiles import _write_merged_subcatchments
from shapely.geometry import LineString, box
from waterlagen._production import _file_identity

CRS = test_loop_routing.CRS
completed_run = test_loop_routing.completed_run


def test_luscode_blijft_beschikbaar(completed_run, tmp_path):
    source = completed_run / "hydamo.gpkg"
    culvert = gpd.GeoDataFrame(
        {"nen3610id": ["NL.WBHCODE.regio.object"], "code": ["D-123"]},
        geometry=[LineString([(4, 3), (1, 0)])],
        crs=CRS,
    )
    pyogrio.write_dataframe(culvert, source, layer="duikersifonhevel")
    segments, connections = test_loop_routing._loop_data(
        "primair", "primair", "confirmed"
    )
    old_network = completed_run / "watersysteem.gpkg"
    pyogrio.write_dataframe(segments, old_network, layer=SEGMENTS_LAYER)
    pyogrio.write_dataframe(connections, old_network, layer=CONNECTIONS_LAYER)
    legacy = analyse_discharge(DischargeOptions(completed_run, constant=6))
    assert legacy.loop_route_checks[0]["kunstwerkcode"] == "D-123"

    new_basis = tmp_path / "nieuwe-basis"
    new_basis.mkdir()
    network = new_basis / "watersysteem.gpkg"
    identifiers = {old: new for new, old in enumerate(segments.segment_id, 1)}
    segments["segment_id"] = segments.segment_id.map(identifiers)
    segments["segment_key"] = segments.segment_id.astype(str)
    for field in ("van_segment", "naar_segment"):
        connections[field] = connections[field].map(identifiers)
    for field in (
        "objecttype",
        "kunstwerk_bron_id",
        "kunstwerk_code",
        "kunstwerk_naam",
        "kunstwerk_waterbeheercode",
    ):
        connections[field] = None
    pyogrio.write_dataframe(segments, network, layer=SEGMENTS_LAYER)
    pyogrio.write_dataframe(connections, network, layer=CONNECTIONS_LAYER)
    model = new_basis / MODEL_FILENAME
    units = gpd.GeoDataFrame(
        segments[["segment_id", "segment_key"]],
        geometry=[box(i, 0, i + 1, 1) for i in identifiers.values()],
        crs=CRS,
    )
    metadata = {
        "dataset": "afwateringseenheden",
        "status": "complete",
        "area_name": "Testgebied",
        "run_id": "basis",
        "scope": "testgebied",
        "created": "2026-12-14T00:00:00Z",
        "software_version": "1.0.0",
        "parameters": {"crs": CRS, "resolution_m": 1, "max_segment_length_m": 500},
        "inputs": {"hydamo": _file_identity(source)},
        "source_versions": {},
    }
    (new_basis / "run.json").write_text(json.dumps(metadata), encoding="utf-8")
    _write_merged_subcatchments(
        model,
        units,
        watersysteem_path=network,
        coverage=box(-1, -1, 9, 6),
        model_metadata=metadata,
    )
    isolated = tmp_path / "overdracht"
    isolated.mkdir()
    detached = isolated / MODEL_FILENAME
    detached.write_bytes(model.read_bytes())
    results = []
    for name, basis in (("volledige-run", new_basis), ("los-model", detached)):
        if basis == detached:
            source.rename(source.with_name("oorspronkelijke-bron.gpkg"))
        options = DischargeOptions(basis, constant=6, output=tmp_path / f"{name}.gpkg")
        analysis = analyse_discharge(options)
        path = write_stationary_discharge(analysis, confirmed=True)
        loop = pyogrio.read_dataframe(path, layer="lusafvoer").iloc[0]
        assert loop.koppelstatus == "toegepast"
        assert loop.kunstwerk_id == "duikersifonhevel:regio.object"
        results.append(loop.kunstwerkcode)
    assert results == ["D-123", "D-123"]
