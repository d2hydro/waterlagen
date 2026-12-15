from pathlib import Path

import geopandas as gpd
import pytest
from afwateringseenheden import SubcatchmentResult
from afwateringseenheden import tiles as tiles_module
from afwateringseenheden.model import (
    CONNECTIONS_LAYER,
    SEGMENTS_LAYER,
    VISPASSAGES_LAYER,
    read_model,
)
from shapely.geometry import LineString, Point, Polygon, box

from waterlagen.raster.tiles import Tile
from waterlagen.settings import settings


def test_fill_gap_ignores_linear_remnants() -> None:
    """Line remnants have no area and cannot be used as a GeoPandas clip mask."""
    additions, remaining = tiles_module._fill_gap(LineString([(0, 0), (1, 1)]), [])

    assert additions == []
    assert remaining.is_empty


@pytest.mark.parametrize("first_donor_width", [1, 2])
def test_fill_gap_removes_linear_remnants_between_donors(
    first_donor_width: int,
) -> None:
    # The spike survives subtraction as a line, alone or beside a polygon.
    gap = Polygon([(0, 0), (2, 0), (2, 2), (0, 2), (0, 0), (-1, 0), (0, 0)])
    donors = []
    for tile_id, polygon in [
        ("a", box(0, 0, first_donor_width, 2)),
        ("b", box(1, 0, 2, 2)),
    ]:
        subcatchments = gpd.GeoDataFrame(
            {"segment_id": [1], "segment_key": ["segment"]},
            geometry=[polygon],
            crs=settings.crs,
        )
        donors.append(tiles_module._GapDonor(tile_id, box(-2, -2, 4, 4), subcatchments))

    additions, remaining = tiles_module._fill_gap(gap, donors)

    assert remaining.is_empty
    assert len(additions) == 3 - first_donor_width
    assigned = gpd.GeoSeries(
        [frame.geometry.union_all() for frame in additions], crs=settings.crs
    )
    assert assigned.union_all().equals(box(0, 0, 2, 2))
    assert assigned.area.sum() == 4
    assert additions[0].bron_tegel.tolist() == ["a"]


@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.usefixtures("offline_drainage_datastore")
def test_gap_filling_uses_safe_neighbour_and_preserves_existing_assignment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    portable: bool,
) -> None:
    west = Tile("west", 0, 0, 0, 0, 10, 10)
    east = Tile("east", 1, 0, 10, 0, 20, 10)
    existing = box(10, 2, 10.25, 8)
    west_polygons = gpd.GeoDataFrame(
        {"segment_id": [1, 2], "segment_key": ["safe", "boundary"]},
        # Segment 1 is usable; segment 2 touches the west tile's outer edge.
        geometry=[box(8, 2, 12, 8), box(8, 8, 15, 9)],
        crs=settings.crs,
    )
    east_polygons = gpd.GeoDataFrame(
        {"segment_id": [3], "segment_key": ["existing"]},
        geometry=[existing],
        crs=settings.crs,
    )
    tile_results = []
    for tile, polygons in [(west, west_polygons), (east, east_polygons)]:
        usable, boundary_issue = tiles_module._usable_subcatchments_for_tile(
            polygons, tile=tile, tile_buffer_m=5, resolution_m=1
        )
        folder = tmp_path / tile.tile_id
        tile_results.append(
            tiles_module.AfwateringseenhedenTileResult(
                tile=tile,
                output_dir=folder,
                rasters=None,
                subcatchments=SubcatchmentResult(
                    folder / "ldd.tif",
                    folder / "subcatchments.tif",
                    folder / "afwateringseenheden.gpkg",
                    polygons,
                ),
                usable_subcatchments=usable,
                calculation_buffer_m=5,
                has_boundary_issue=boundary_issue,
            )
        )

    domain = box(0, 0, 20, 10)
    network = tmp_path / "network.gpkg"
    gpd.GeoDataFrame(
        {
            "segment_id": [1, 2, 3],
            "segment_key": ["safe", "boundary", "existing"],
            "bron_id": ["safe", "boundary", "existing"],
            "waterbeheercode": ["38", "80", "30"],
            "bronbestand": ["source.gpkg"] * 3,
            "bronlaag": ["hydroobject"] * 3,
            "bron_fid": [1, 2, 3],
        },
        geometry=[LineString([(0, 0), (1, 1)])] * 3,
        crs=settings.crs,
    ).to_file(network, layer=SEGMENTS_LAYER)
    model_metadata = None
    if portable:
        gpd.GeoDataFrame(
            {
                "van_segment": [1],
                "naar_segment": [3],
                "objecttype": [None],
                "kunstwerk_bron_id": [None],
                "kunstwerk_code": [None],
                "kunstwerk_naam": [None],
                "kunstwerk_waterbeheercode": [None],
            },
            geometry=[Point(0, 0)],
            crs=settings.crs,
        ).to_file(network, layer=CONNECTIONS_LAYER)
        model_metadata = {
            "area_name": "Testgebied",
            "run_id": "basis",
            "scope": "testgebied",
            "created": "2026-12-14T00:00:00Z",
            "software_version": "1.0.0",
            "inputs": {},
            "source_versions": {},
            "parameters": {
                "crs": str(settings.crs),
                "resolution_m": 1,
                "max_segment_length_m": 500,
            },
        }
    monkeypatch.setattr(
        tiles_module, "_calculate_tile_timed", lambda job: tile_results[job.tile.column]
    )
    result = tiles_module.calculate_afwateringseenheden_tiles(
        domain,
        burn_depth_m=1,
        output_dir=tmp_path / "tiles",
        merged_output_path=tmp_path / "merged.gpkg",
        model_metadata=model_metadata,
        watersysteem_path=network,
        tile_size_m=10,
        tile_buffer_m=5,
        resolution_m=1,
    )
    merged = result.merged_subcatchments.set_index("segment_key")

    assert result.merged_path.is_file()
    assert result.gap_additions.segment_key.tolist() == ["safe"]
    assert result.gap_additions.bron_tegel.tolist() == ["west"]
    assert result.gap_additions.geometry.union_all().equals(box(10.25, 2, 12, 8))
    assert merged.loc["existing"].geometry.equals(existing)
    assert merged.loc["safe"].geometry.equals(box(8, 2, 12, 8).difference(existing))
    assert "boundary" not in merged.index
    assert merged.geometry.union_all().intersection(box(10, 8, 12, 9)).area == 0
    assert merged.area.sum() == merged.geometry.union_all().area
    assert merged.loc["safe"].waterbeheercode == "38"
    assert merged.loc["existing"].bron_fid == 3
    layers = set(
        gpd.list_layers(result.merged_path).query("geometry_type.notna()")["name"]
    )
    if portable:
        assert layers - {VISPASSAGES_LAYER} == {
            "afvoergebiedaanvoergebied",
            SEGMENTS_LAYER,
            CONNECTIONS_LAYER,
            "modeldekking",
        }
        model = read_model(result.merged_path)
        assert model.vispassages.empty
        assert model.coverage.equals(domain)
        assert model.connections[["van_segment", "naar_segment"]].values.tolist() == [
            [1, 3]
        ]
        assert (
            model.segments.loc[merged.segment_id].segment_key.tolist()
            == merged.index.tolist()
        )
        original = result.merged_path.read_bytes()
        corrupted = result.merged_subcatchments.assign(segment_id=2)
        with pytest.raises(ValueError, match="Ongeldige segment_id"):
            tiles_module._write_merged_subcatchments(
                result.merged_path,
                corrupted,
                watersysteem_path=network,
                coverage=domain,
                model_metadata=model_metadata,
            )
        assert result.merged_path.read_bytes() == original
    else:
        assert layers == {"afvoergebiedaanvoergebied"}
    control_path = tmp_path / "controle.gpkg"
    additions = gpd.read_file(control_path, layer="aanvulling_buurtegels")
    remaining = gpd.read_file(control_path, layer="niet_toegewezen")
    assert additions.bron_tegel.tolist() == ["west"]
    assert remaining.area.sum() == pytest.approx(result.remaining_gaps.area.sum())


def test_merge_rejects_inconsistent_segment_keys() -> None:
    polygons = gpd.GeoDataFrame(
        {"segment_id": [1, 2], "segment_key": ["same", "same"]},
        geometry=[box(0, 0, 1, 1), box(1, 0, 2, 1)],
        crs=settings.crs,
    )
    with pytest.raises(ValueError, match="different segment_id"):
        tiles_module._merge_subcatchments([polygons], gebied=box(0, 0, 2, 1))


def test_gap_filling_rejects_overlapping_donor_polygons() -> None:
    polygons = gpd.GeoDataFrame(
        {"segment_id": [1, 2], "segment_key": ["first", "second"]},
        geometry=[box(0, 0, 2, 2), box(1, 0, 3, 2)],
        crs=settings.crs,
    )
    donor = tiles_module._GapDonor("donor", box(-1, -1, 4, 3), polygons)
    with pytest.raises(ValueError, match="Overlapping subcatchments"):
        tiles_module._fill_gap(box(0, 0, 3, 2), [donor])


def test_invalid_merged_output_preserves_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "merged.gpkg"
    target.write_bytes(b"previous result")
    lines = gpd.GeoDataFrame(
        {"segment_id": [1], "segment_key": ["first"]},
        geometry=[LineString([(0, 0), (1, 1)])],
        crs=settings.crs,
    )
    with pytest.raises(ValueError, match="Non-polygon geometry"):
        tiles_module._write_merged_subcatchments(target, lines)
    assert target.read_bytes() == b"previous result"
    assert list(tmp_path.iterdir()) == [target]
