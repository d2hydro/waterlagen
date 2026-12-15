import json
from dataclasses import replace
from shutil import copy2
from xml.etree import ElementTree as ET

import geopandas as gpd
from geopandas.testing import assert_geodataframe_equal
import numpy as np
import pytest
import rasterio
from rasterio.features import rasterize
from rasterio.transform import from_origin
from shapely.geometry import box
from osgeo import gdal

from waterlagen import _geopandas as wgpd
from waterlagen.ahn import interpolate
from waterlagen.ahn import productie as ahn
from waterlagen.ahn.gti import verify_snapshot
from waterlagen.ahn.migratie import migrate_vrt
from wswo_lagen.dem import DemConfig, bouw_dem_tiles
from wswo_lagen.dem import productie as dem
from wswo_lagen.dem.gebouwen import calculate_building_elevations
from wswo_lagen.dem.exports import nap_label_path
from wswo_lagen.dem.productie import _tile_paths
from wswo_lagen.functioneel_landgebruik import landgebruik_berekenen as landuse
from wswo_lagen.functioneel_landgebruik.gebouwen import (
    building_paths,
    ensure_building_index,
    write_buildings,
)
from wswo_lagen.functioneel_landgebruik.paths import source_path
from waterlagen.raster.config import RasterOutputConfig
from waterlagen.raster.gti import MosaicTile, create_gti_file
from waterlagen.raster.vrt import create_cog_file, create_vrt_file
from waterlagen.settings import settings


@pytest.fixture(autouse=True)
def default_dem_workers(monkeypatch):
    from waterlagen.settings import settings

    monkeypatch.setattr(settings, "dem_workers", 1)
    monkeypatch.setattr(settings, "dem_building_workers", 1)


def write_ahn(path, data, *, scale=1.0, offset=0.0, x=0, nodata=-9999):
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=data.shape[0],
        width=data.shape[1],
        count=1,
        dtype=data.dtype,
        nodata=nodata,
        crs=28992,
        transform=from_origin(x, data.shape[0], 1, 1),
    ) as dst:
        dst.write(data, 1)
        dst.scales, dst.offsets = (scale,), (offset,)
    return path


def read(path):
    with rasterio.open(path) as src:
        return src.read(1)


@pytest.fixture
def landuse_inputs(tmp_path, monkeypatch, request):
    # ID 1 crosses the four-tile junction; IDs 2 and 3 touch each other.
    buildings = gpd.GeoDataFrame(
        {
            "identificatie": [
                "0000000000000001",
                "9999999999999999",
                "9999999999999998",
            ],
            "code": [20, 20, 0],
            "source_code": [10, 10, 10],
        },
        geometry=[
            box(29.1, 29.1, 34.9, 34.9),
            box(8.1, 8.1, 11.9, 11.9),
            box(11.9, 8.1, 15.9, 11.9),
        ],
        crs=28992,
    )
    source = tmp_path / "bag.gpkg"
    buildings.to_file(source, layer="pand")
    index = ensure_building_index(source, tmp_path / "gebouw_index.sqlite")
    ground = gpd.GeoDataFrame(
        {"code": [78], "source_code": [2]}, geometry=[box(0, 0, 64, 64)], crs=28992
    )
    water = gpd.GeoDataFrame(
        {"code": [100], "source_code": [12]}, geometry=[box(30, 30, 31, 31)], crs=28992
    )
    monkeypatch.setattr(landuse, "_validate_sources_exist", lambda *args: None)
    monkeypatch.setattr(
        landuse, "_read_buitendijks_area", lambda *args: box(100, 100, 101, 101)
    )
    monkeypatch.setattr(
        landuse,
        "_prepare_priority_sources",
        lambda *args, **kwargs: [ground, buildings, water],
    )
    tiles = []
    for y in (0, 32):
        for x in (0, 32):
            tile = tmp_path / "landuse" / f"tile_{x}_{y}.tif"
            landuse.bouw_functioneel_landgebruik(
                tile,
                bounds=(x, y, x + 32, y + 32),
                resolution_m=getattr(request, "param", 1),
                gap_fill_distance_m=0,
                download_missing=False,
                building_index_path=index,
                output_config=RasterOutputConfig(block_size=16, overview_factors=(2,)),
            )
            tiles.append(tile)
    return tiles


def test_building_ids_exact_and_separate(landuse_inputs):
    all_ids = set()
    for tile in landuse_inputs:
        ids_path, footprints = building_paths(tile)
        ids = read(ids_path)
        np.testing.assert_array_equal(
            ids > 0, read(tile.parent / "bronnen" / tile.name) == 10
        )
        all_ids.update(np.unique(ids))
        table = wgpd.read_file(footprints)
        assert "9999999999999999" in set(table.identificatie)
        assert "9999999999999998" in set(table.identificatie)
    assert all_ids == {0, 1, 2, 3}


def test_dem_pipeline_provenance_precedence_cogs_and_resume(
    tmp_path, landuse_inputs, monkeypatch
):
    data = np.full((64, 64), 100, dtype="int16")
    data[:, 32:] = 200  # Different donors on either side of the crossing building.
    data[28:36, 28:36] = -9999  # Crossing building samples original surrounding AHN.
    data[45:64, 0:23] = -9999  # Both touching buildings unresolved at 5 m.
    data[4, 31:34] = -9999  # AHN hole crosses a tile edge.
    data[53:56, 9:15] = 100  # Original AHN under failed buildings must survive.
    ahn = write_ahn(tmp_path / "ahn.tif", data, scale=0.01, offset=2.0)
    config = DemConfig(
        interpolation_max_distance_m=32,
        output=RasterOutputConfig(block_size=16, overview_factors=(2,)),
    )
    calls = []
    actual = interpolate.interpolate_masked

    def spy(*args, **kwargs):
        calls.append(kwargs.get("method", "inverse_distance"))
        return actual(*args, **kwargs)

    monkeypatch.setattr(interpolate, "interpolate_masked", spy)
    result = bouw_dem_tiles(
        tmp_path / "dem", ahn_vrt_path=ahn, landuse_tiles=landuse_inputs, config=config
    )
    assert calls == ["inverse_distance"] * 4
    dem, provenance = read(result), read(result.parent / "dem_bron.tif")
    assert set(np.unique(provenance)) == {20, 30, 50}
    assert np.all(dem != -9999)
    np.testing.assert_array_equal(dem[provenance == 50], data[provenance == 50])
    assert np.all(dem[provenance == 30] == 205)
    assert np.all(dem[provenance == 0] == -9999)
    assert np.all(provenance[4, 31:34] == 20)
    for name in ("dem", "dem_bron"):
        np.testing.assert_array_equal(
            read(result.parent / f"{name}.gti.gpkg"),
            read(result.parent / f"{name}.tif"),
        )
    heights = wgpd.read_file(result.parent / "gebouwhoogten.gpkg")
    assert heights.loc[heights.gebouw_id == 1, "hoogte_m"].iloc[0] == pytest.approx(
        4.05
    )
    diagnostics = wgpd.read_file(result.parent / "nodata.gpkg", layer="nodata")
    unresolved = diagnostics[diagnostics.bron == "Gebouw"]
    assert unresolved.categorie.eq("Gebouw").all()
    assert set(unresolved.identificatie) == {"9999999999999999", "9999999999999998"}
    assert unresolved.zoekafstand_m.eq(5).all()
    assert unresolved.geometry.notna().all()
    # Failed buildings retain terrain provenance and are still diagnosed per tile.
    for tile in landuse_inputs:
        with rasterio.open(building_paths(tile)[0]) as source:
            ids = source.read(1)
            bounds = source.bounds
        terrain = data[
            64 - int(bounds.top) : 64 - int(bounds.bottom),
            int(bounds.left) : int(bounds.right),
        ]
        products = _tile_paths(result.parent, tile)
        failed = np.isin(ids, [2, 3])
        np.testing.assert_array_equal(
            read(products.provenance)[failed],
            np.where(terrain[failed] == -9999, 20, 50),
        )
        local = wgpd.read_file(products.diagnostics, layer="nodata")
        assert set(local.loc[local.bron == "Gebouw", "gebouw_id"]) == set(
            np.unique(ids[failed])
        )
    # Every piece of the crossing building receives the same stored value.
    for tile in landuse_inputs:
        ids = read(building_paths(tile)[0])
        assert np.all(read(_tile_paths(result.parent, tile).buildings)[ids == 1] == 205)
    before = (result.parent / "gebouwhoogten.gpkg").stat().st_mtime_ns
    calls.clear()
    bouw_dem_tiles(
        result.parent, ahn_vrt_path=ahn, landuse_tiles=landuse_inputs, config=config
    )
    assert calls == []
    assert (result.parent / "gebouwhoogten.gpkg").stat().st_mtime_ns == before
    _tile_paths(result.parent, landuse_inputs[0]).buildings.unlink()
    bouw_dem_tiles(
        result.parent, ahn_vrt_path=ahn, landuse_tiles=landuse_inputs, config=config
    )
    assert calls == ["inverse_distance"]
    for changed_config in (
        replace(config, building_percentile=80),
        replace(config, building_offset_m=0),
    ):
        with pytest.raises(ValueError, match="configuration changed"):
            bouw_dem_tiles(
                result.parent,
                ahn_vrt_path=ahn,
                landuse_tiles=landuse_inputs,
                config=changed_config,
            )

    manifest = result.parent / "dem_inputs.json"
    legacy_identity = json.loads(manifest.read_text(encoding="utf-8"))
    del legacy_identity["config"]["building_offset_m"]
    manifest.write_text(json.dumps(legacy_identity), encoding="utf-8")
    with pytest.raises(ValueError, match="configuration changed"):
        bouw_dem_tiles(
            result.parent, ahn_vrt_path=ahn, landuse_tiles=landuse_inputs, config=config
        )


@pytest.mark.parametrize("legacy", [False, True], ids=["fresh", "legacy"])
def test_dem_provenance_marks_interpolation_at_nodata_as_missing(
    tmp_path, landuse_inputs, monkeypatch, legacy
):
    from wswo_lagen.dem.workflow import _verify_products

    data = np.zeros((9, 9), dtype="int16")
    data[4, 3] = -1
    data[4, 5] = 1
    source = write_ahn(tmp_path / "external.tif", data, nodata=0)
    target = tmp_path / "dem"
    tile = landuse_inputs[0]
    options = dict(
        ahn_vrt_path=source,
        landuse_tiles=[tile],
        config=DemConfig(interpolation_max_distance_m=4),
    )
    output = bouw_dem_tiles(target, **options)
    if legacy:
        paths = _tile_paths(target, tile)
        with rasterio.open(paths.provenance) as current:
            profile = current.profile
            tags = current.tags()
            codes = current.read(1)
            row, column = current.index(4.5, 4.5)
        codes[codes == 50] = 1
        codes[codes == 30] = 2
        codes[codes == 20] = 3
        codes[row, column] = 3
        del tags["provenance_version"]
        with rasterio.open(
            paths.provenance.with_name("dem_bron.tif"), "w", **profile
        ) as old:
            old.write(codes, 1)
            old.update_tags(**tags)
        paths.provenance.unlink()
        stored_terrain = paths.terrain.read_bytes()

        def unexpected_interpolation(*args, **kwargs):
            pytest.fail("Hervatten moet het bestaande terrein hergebruiken")

        monkeypatch.setattr(interpolate, "interpolate_masked", unexpected_interpolation)
        assert bouw_dem_tiles(target, **options) == output
        assert paths.terrain.read_bytes() == stored_terrain

    with (
        rasterio.open(output) as height,
        rasterio.open(output.with_name("dem_bron.tif")) as provenance,
    ):
        row, column = height.index(4.5, 4.5)
        assert height.read(1)[row, column] == 0
        assert not height.read_masks(1)[row, column]
        assert provenance.read(1)[row, column] == 0
        np.testing.assert_array_equal(provenance.read_masks(1), height.read_masks(1))
    _verify_products(target, box(0, 0, 32, 32))


def test_dem_product_check_rejects_inconsistent_nodata_masks(tmp_path):
    from wswo_lagen.dem.workflow import _verify_products

    height = np.array([[0, 1], [1, 1]], dtype="int16")
    provenance = np.array([[20, 50], [50, 50]], dtype="uint8")
    for product, values in (("dem", height), ("dem_bron", provenance)):
        tile = write_ahn(tmp_path / f"{product}_tile.tif", values, nodata=0)
        index = create_gti_file(tmp_path / f"{product}.gti.gpkg", [MosaicTile(tile)])
        create_cog_file(index, tmp_path / f"{product}.tif")

    with pytest.raises(ValueError, match="NoData-maskers wijken af"):
        _verify_products(tmp_path, box(0, 0, 2, 2))


def test_dem_gti_provenance_and_legacy_export_upgrade(
    tmp_path, landuse_inputs, monkeypatch
):
    from waterlagen.raster import legenda

    data = np.full((64, 64), 100, dtype="int16")
    data[:, 28:48] = 200
    data[:, 48:] = 300
    data[45:, :23] = -9999
    data[53:56, 9:15] = 100
    data[4, 31:34] = -9999
    sheets = [
        write_ahn(tmp_path / "M_01AA1.tif", data[:, :28], scale=0.01),
        write_ahn(tmp_path / "AHN5_M_28_64.tif", data[:, 28:48], scale=0.01, x=28),
        write_ahn(tmp_path / "AHN6_2026_M_48_64.tif", data[:, 48:], scale=0.01, x=48),
    ]
    vrt = create_vrt_file(tmp_path / "terrain.vrt", files=sheets)
    index = migrate_vrt(
        vrt,
        tmp_path / "ahn.gti.gpkg",
        selection=None,
        generation=4,
        version_lut=ahn._version_lut,
    )
    config = DemConfig(interpolation_max_distance_m=3)
    target = tmp_path / "gti"
    args = dict(ahn_vrt_path=index, landuse_tiles=landuse_inputs, config=config)
    output = bouw_dem_tiles(target, **args)
    height, provenance = read(output), read(target / "dem_bron.tif")
    assert provenance[2, [27, 28, 47, 48]].tolist() == [4, 5, 5, 6]
    assert height[2, [27, 28, 47, 48]].tolist() == [100, 200, 200, 300]
    assert provenance[4, 32] == 20 and height[4, 32] == 200
    assert provenance[32, 32] == 30 and height[32, 32] == 205
    assert provenance[54, 10] == 4 and height[54, 10] == 100
    assert provenance[63, 2] == 0 and height[63, 2] == -9999
    assert not list(target.glob("ahn_bron.*"))
    assert not list(target.glob("ahn_versie.*"))
    with rasterio.open(target / "dem_bron.tif") as raster:
        assert raster.dtypes == ("uint8",)
        assert raster.compression == rasterio.enums.Compression.zstd
        assert raster.nodata == 0
        assert raster.tags(ns="IMAGE_STRUCTURE")["LAYOUT"] == "COG"
        assert raster.colormap(1)[0] == (0, 0, 0, 0)
        assert len({raster.colormap(1)[v] for v in (4, 5, 6, 20, 30, 40, 50)}) == 7
        np.testing.assert_array_equal(raster.read_masks(1) == 0, height == -9999)
    with gdal.config_option("GDAL_PAM_ENABLED", "NO"):
        dataset = gdal.Open(str(target / "dem_bron.tif"))
        embedded = dataset.GetRasterBand(1).GetDefaultRAT().Clone()
        dataset = None
    assert embedded.GetTableType() == gdal.GRTT_THEMATIC
    assert [embedded.GetValueAsInt(i, 0) for i in range(8)] == [
        0,
        4,
        5,
        6,
        20,
        30,
        40,
        50,
    ]
    sidecar_only = tmp_path / "pam.tif"
    dataset = gdal.GetDriverByName("GTiff").Create(str(sidecar_only), 1, 1, 1)
    dataset = None
    copy2(target / "dem_bron.tif.aux.xml", tmp_path / "pam.tif.aux.xml")
    from waterlagen.raster.vrt import validate_raster_attribute_table

    validate_raster_attribute_table(sidecar_only, embedded)
    np.testing.assert_array_equal(read(target / "dem_bron.gti.gpkg"), provenance)

    # Restore pre-upgrade provenance on otherwise valid tile and height checkpoints.
    legacy_tiles = []
    height_files = [target / "gebouwhoogten.gpkg"]
    for tile in landuse_inputs:
        products = _tile_paths(target, tile)
        legacy = products.provenance.with_name("dem_bron.tif")
        height_files += [products.terrain, products.buildings, products.diagnostics]
        with rasterio.open(products.provenance) as current:
            profile = current.profile
            tags = current.tags()
            old_codes = current.read(1)
        old_codes[np.isin(old_codes, (4, 5, 6))] = 1
        old_codes[old_codes == 30] = 2
        old_codes[old_codes == 20] = 3
        del tags["provenance_version"]
        with rasterio.open(legacy, "w", **profile) as raster:
            raster.write(old_codes, 1)
            raster.update_tags(**tags)
        products.provenance.unlink()
        legacy_tiles.append(legacy)
    old_vrt = create_vrt_file(target / "dem_bron.vrt", files=legacy_tiles)
    (target / "dem_bron.tif.aux.xml").unlink()
    create_cog_file(old_vrt, target / "dem_bron.tif", overwrite=True)
    old_provenance = read(old_vrt)
    obsolete = create_vrt_file(target / "ahn_bron.vrt", files=legacy_tiles)
    create_cog_file(obsolete, target / "ahn_bron.tif")
    ahn.export_ahn_versions(index, landuse_inputs, target)
    old_versions = read(target / "ahn_versie.vrt")
    identities = [path.stat().st_mtime_ns for path in height_files]

    def forbid_compute(*args, **kwargs):
        pytest.fail("Geldige hoogteberekeningen moeten herbruikbaar blijven")

    def fail_sidecar(*args, **kwargs):
        raise RuntimeError("onderbroken herkomstexport")

    monkeypatch.setattr(interpolate, "interpolate_masked", forbid_compute)
    monkeypatch.setattr(dem, "calculate_building_elevations", forbid_compute)
    with monkeypatch.context() as patch:
        patch.setattr(legenda, "write_rat_sidecar", fail_sidecar)
        with pytest.raises(RuntimeError, match="onderbroken herkomstexport"):
            bouw_dem_tiles(target, **args)
    np.testing.assert_array_equal(read(target / "dem_bron.vrt"), old_provenance)
    np.testing.assert_array_equal(read(target / "dem_bron.tif"), old_provenance)
    assert obsolete.exists()

    assert bouw_dem_tiles(target, **args) == output
    assert [path.stat().st_mtime_ns for path in height_files] == identities
    np.testing.assert_array_equal(read(output), height)
    np.testing.assert_array_equal(read(target / "dem_bron.tif"), provenance)
    assert not list(target.glob("ahn_bron.*"))
    assert not list(target.glob("ahn_versie.*"))
    archive = target / "input" / "legacy-dem-products"
    np.testing.assert_array_equal(read(archive / "ahn_bron.vrt"), old_provenance)
    np.testing.assert_array_equal(read(archive / "ahn_versie.vrt"), old_versions)


@pytest.mark.parametrize("offset_m", [0.05, 0.0, 0.2, -0.1])
def test_iterative_search_limit_percentile_and_neighbour_exclusion(tmp_path, offset_m):
    data = np.full((24, 24), -9999, dtype="float32")
    # Building at x/y 10..12; neighbouring building contains tempting false donors.
    data[12:14, 12:14] = 999
    data[12, 7] = 10  # x=7.5, y=11.5: first valid at radius 3.
    data[13, 7] = 30
    buildings = gpd.GeoDataFrame(
        {"gebouw_id": [1, 2], "identificatie": ["a", "b"]},
        geometry=[box(10, 10, 12, 12), box(12, 10, 14, 12)],
        crs=28992,
    )
    ahn = write_ahn(tmp_path / "sample.tif", data)
    with rasterio.open(ahn) as source:
        config = DemConfig(building_offset_m=offset_m)
        heights = calculate_building_elevations(buildings, {1}, source, config)
        assert heights.hoogte_m.iloc[0] == pytest.approx(25 + offset_m)
        assert heights.zoekafstand_m.iloc[0] == 3
        assert heights.donor_aantal.iloc[0] == 2
        limited = calculate_building_elevations(
            buildings, {1}, source, replace(config, building_max_search_distance_m=2)
        )
        assert limited.hoogte_m.isna().all()
        assert limited.zoekafstand_m.iloc[0] == 2
    data[:] = -9999
    data[12, 4] = 50  # 5.5 m away; default maximum is 5, not 6.
    write_ahn(ahn, data)
    with rasterio.open(ahn) as source:
        assert (
            calculate_building_elevations(buildings, {1}, source, DemConfig())
            .hoogte_m.isna()
            .all()
        )


def test_excludes_neighbour_touching_donor_pixel_outside_search_ring(tmp_path):
    data = np.full((24, 24), -9999, dtype="float32")
    data[12, 9] = 10
    data[11, 12] = 999
    building = box(10, 10, 12, 12)
    neighbour = box(12.9, 12.9, 13.1, 13.1)
    assert not neighbour.intersects(building.buffer(1))
    buildings = gpd.GeoDataFrame(
        {"gebouw_id": [1, 2], "identificatie": ["a", "b"]},
        geometry=[building, neighbour],
        crs=28992,
    )
    ahn = write_ahn(tmp_path / "corner.tif", data)
    with rasterio.open(ahn) as source:
        heights = calculate_building_elevations(buildings, {1}, source, DemConfig())
    # Its geometry misses the ring, but all_touched marks the candidate pixel.
    assert heights.hoogte_m.iloc[0] == pytest.approx(10.05)
    assert heights.donor_aantal.iloc[0] == 1


def test_shared_interpolation_keeps_masks_and_uses_metres():
    data = np.full((5, 9), -9999, dtype="float32")
    data[2, 0] = 10
    targets = data == -9999
    targets[:, 5:] = False
    result = interpolate.interpolate_masked(
        data,
        target_mask=targets,
        donor_mask=data != -9999,
        max_distance_m=2,
        pixel_width=0.5,
        pixel_height=0.5,
    )
    assert result.values[2, 4] == 10
    assert result.values[2, 5] == -9999
    assert not result.filled_mask[:, 5:].any()
    assert result.values[2, 0] == data[2, 0]


def test_dem_donor_only_in_neighbouring_tile(tmp_path, landuse_inputs):
    data = np.full((64, 64), 10, dtype="float32")
    data[:, :32] = -9999
    ahn = write_ahn(tmp_path / "edge.tif", data)
    config = DemConfig(interpolation_max_distance_m=2)
    output = tmp_path / "edge_dem"
    bouw_dem_tiles(
        output, ahn_vrt_path=ahn, landuse_tiles=landuse_inputs, config=config
    )
    assert (output / "dem.tif").exists()
    assert (output / "dem.gti.gpkg").exists()
    assert (output / "dem_complete.json").exists()
    assert (output / "nodata.gpkg").is_file()
    # Upper left core has no donor itself; the right neighbour supplies its edge.
    tile_paths = _tile_paths(output, landuse_inputs[2])
    values = read(tile_paths.terrain)
    provenance = read(tile_paths.provenance)
    assert values[5, 31] == 10
    assert provenance[5, 31] == 20
    assert provenance[5, 29] == 0  # Three metres exceeds the hard two-metre limit.
    whole = interpolate.interpolate_masked(
        data,
        target_mask=data == -9999,
        donor_mask=data != -9999,
        max_distance_m=2,
        pixel_width=1,
        pixel_height=1,
    )
    np.testing.assert_array_equal(values, whole.values[:32, :32])


def test_landuse_calls_same_helper(monkeypatch):
    from wswo_lagen.functioneel_landgebruik.aanvullen import _fill_gaps

    calls = []
    actual = interpolate.interpolate_masked

    def spy(*args, **kwargs):
        calls.append(kwargs["method"])
        return actual(*args, **kwargs)

    monkeypatch.setattr(interpolate, "interpolate_masked", spy)
    values = np.array([[78, 0, 0]], dtype="uint8")
    sources = np.array([[2, 0, 0]], dtype="uint8")
    assert (
        _fill_gaps(
            values,
            sources,
            np.array([[False, True, False]]),
            radius_m=2,
            pixel_width=1,
            pixel_height=1,
        )
        == 1
    )
    assert calls == ["nearest"]
    assert values.tolist() == [[78, 78, 0]]


def test_explicit_vrt_priority(tmp_path):
    base = write_ahn(tmp_path / "base.tif", np.full((8, 8), 10, dtype="int16"))
    data = np.full((8, 8), -9999, dtype="int16")
    data[3, 3] = 20
    buildings = write_ahn(tmp_path / "buildings.tif", data)
    vrt = create_vrt_file(tmp_path / "dem.vrt", files=[base, buildings])
    assert read(vrt)[3, 3] == 20
    assert read(vrt)[0, 0] == 10


def test_hydrodem_metadata_and_values(tmp_path, landuse_inputs, monkeypatch):
    from wswo_lagen.dem import productie

    data = np.full((64, 64), -123, dtype="int16")
    ahn = write_ahn(tmp_path / "ahn.tif", data, scale=0.01)
    output = tmp_path / "dem"
    bouw_dem_tiles(output, ahn_vrt_path=ahn, landuse_tiles=landuse_inputs)
    for name in ("dem.gti.gpkg", "dem.tif", "dem_float.tif"):
        with rasterio.open(output / name) as result:
            assert result.crs.to_epsg() == 7415
            assert result.units == ("m",)
            assert result.offsets == (0.0,)
            if name == "dem_float.tif":
                assert result.scales == (1.0,)
                assert result.read(1)[0, 0] == pytest.approx(-1.23)
            else:
                assert result.dtypes == ("int16",)
                assert result.scales == (0.01,)
                assert result.read(1)[0, 0] == -123
    with rasterio.open(ahn) as source:
        assert source.crs.to_epsg() == 28992
        np.testing.assert_array_equal(source.read(1), data)

    # An older metadata checkpoint must republish without recalculating tiles.
    checkpoint = output / "dem_complete.json"
    previous = json.loads(checkpoint.read_text())
    del previous["metadata_version"]
    checkpoint.write_text(json.dumps(previous))
    tile_times = {
        path: path.stat().st_mtime_ns
        for tile in landuse_inputs
        for path in _tile_paths(output, tile).rasters
    }

    def no_recalculation(*args, **kwargs):
        pytest.fail("Metadata upgrades must reuse computed heights and tiles")

    monkeypatch.setattr(productie, "calculate_building_elevations", no_recalculation)
    monkeypatch.setattr(interpolate, "interpolate_masked", no_recalculation)
    bouw_dem_tiles(output, ahn_vrt_path=ahn, landuse_tiles=landuse_inputs)
    assert all(path.stat().st_mtime_ns == time for path, time in tile_times.items())
    assert json.loads(checkpoint.read_text())["metadata_version"] == 1
    with rasterio.open(output / "dem.tif") as result:
        assert result.crs.to_epsg() == 7415
        assert result.units == ("m",)
        assert result.scales == (0.01,)
        assert result.read(1)[0, 0] == -123


def test_hydrodem_republishes_height_style_and_repairs_pam(
    tmp_path, landuse_inputs, monkeypatch
):
    from waterlagen.raster import legenda
    from waterlagen.raster.vrt import validate_raster_attribute_table

    monkeypatch.setattr(settings, "elevation_style_min_m", -2.0)
    monkeypatch.setattr(settings, "elevation_style_max_m", 50.0)
    data = np.full((64, 64), 2225, dtype="int16")
    data[0, :6] = [-475, -375, 2225, 4825, 4925, -32768]
    source = write_ahn(
        tmp_path / "ahn.tif", data, scale=0.01, offset=1.75, nodata=-32768
    )
    target = tmp_path / "dem"
    options = dict(
        ahn_vrt_path=source,
        landuse_tiles=[landuse_inputs[2]],
        config=DemConfig(interpolation_max_distance_m=0),
    )
    cog = bouw_dem_tiles(target, **options)
    sidecar = target / "dem.tif.aux.xml"
    before_pam = sidecar.read_bytes()
    before_pixels = read(cog)
    float_cog = target / "dem_float.tif"
    before_float_pixels = read(float_cog)
    with rasterio.open(float_cog) as raster:
        float_mask = raster.read_masks(1)
        float_overviews = raster.overviews(1)
    input_manifest = target / "dem_inputs.json"
    before_inputs = input_manifest.read_bytes()
    preserved = [
        target / "dem.gti.gpkg",
        target / "dem_bron.tif",
        target / "gebouwhoogten.gpkg",
        *_tile_paths(target, landuse_inputs[2]).rasters,
    ]
    before = {path: (path.stat().st_mtime_ns, path.read_bytes()) for path in preserved}
    with gdal.config_option("GDAL_PAM_ENABLED", "NO"), gdal.Open(str(cog)) as dataset:
        rat = dataset.GetRasterBand(1).GetDefaultRAT().Clone()
    assert rat.GetTableType() == gdal.GRTT_ATHEMATIC
    assert rat.GetValueAsString(1, 2) == "-2 m NAP"
    assert rat.GetValueAsString(6, 2) == "24 m NAP"
    assert rat.GetValueAsString(11, 2) == "50 m NAP"

    def must_not_rebuild(*args, **kwargs):
        pytest.fail("Gewijzigde legendagrenzen moeten berekeningen hergebruiken")

    monkeypatch.setattr(dem, "calculate_building_elevations", must_not_rebuild)
    monkeypatch.setattr(dem, "create_float_dem", must_not_rebuild)
    monkeypatch.setattr(interpolate, "interpolate_masked", must_not_rebuild)
    monkeypatch.setattr(settings, "elevation_style_min_m", 0.0)
    monkeypatch.setattr(settings, "elevation_style_max_m", 40.0)
    bouw_dem_tiles(target, **options)
    assert sidecar.read_bytes() != before_pam
    assert input_manifest.read_bytes() == before_inputs
    assert {
        path: (path.stat().st_mtime_ns, path.read_bytes()) for path in preserved
    } == before
    np.testing.assert_array_equal(read(cog), before_pixels)
    np.testing.assert_array_equal(read(float_cog), before_float_pixels)
    with rasterio.open(float_cog) as raster:
        np.testing.assert_array_equal(raster.read_masks(1), float_mask)
        assert raster.overviews(1) == float_overviews
        assert raster.scales == (1.0,)
        assert raster.offsets == (0.0,)
        assert raster.units == ("m",)
        assert raster.crs.to_epsg() == 7415
    with rasterio.open(cog) as raster:
        assert raster.scales == (0.01,)
        assert raster.offsets == (1.75,)
        assert raster.units == ("m",)
        assert raster.crs.to_epsg() == 7415
        assert raster.read_masks(1)[0, :6].tolist() == [255] * 5 + [0]
    with gdal.config_option("GDAL_PAM_ENABLED", "NO"), gdal.Open(str(cog)) as dataset:
        rat = dataset.GetRasterBand(1).GetDefaultRAT().Clone()
    assert rat.GetValueAsString(1, 2) == "0 m NAP"
    assert rat.GetValueAsString(11, 2) == "40 m NAP"
    validate_raster_attribute_table(float_cog, rat, embedded=True)
    validate_raster_attribute_table(float_cog, rat)
    sidecar_only = write_ahn(tmp_path / "pam.tif", np.zeros((1, 1), dtype="int16"))
    copy2(sidecar, sidecar_only.with_name("pam.tif.aux.xml"))
    validate_raster_attribute_table(sidecar_only, rat)

    for path in (cog.with_suffix(".qml"), float_cog.with_suffix(".qml")):
        root = ET.parse(path)
        legend = root.find(".//rampLegendSettings")
        assert legend is not None
        assert legend.attrib["minimumLabel"] == "0 m NAP"
        assert legend.attrib["maximumLabel"] == "40 m NAP"
        path.unlink()
    (target / "dem_bron.qml").write_text("stale", encoding="utf-8")
    current_pam = sidecar.read_bytes()
    sidecar.write_bytes(b"invalid PAM")
    float_cog.with_name(float_cog.name + ".aux.xml").write_text(
        "<ongeldige_pam/>", encoding="utf-8"
    )
    (target / "dem_bron.tif.aux.xml").unlink()
    outputs = [cog, float_cog, target / "dem_bron.tif"]
    identities = {
        path: (path.read_bytes(), path.stat().st_mtime_ns) for path in outputs
    }
    monkeypatch.setattr(legenda, "create_cog_file", must_not_rebuild)
    bouw_dem_tiles(target, **options)
    assert {
        path: (path.read_bytes(), path.stat().st_mtime_ns) for path in outputs
    } == identities
    assert sidecar.read_bytes() == current_pam
    assert cog.with_suffix(".qml").exists()
    assert (target / "dem_float.qml").exists()
    assert ET.parse(target / "dem_bron.qml").find(".//colorPalette") is not None
    assert all(path.with_name(path.name + ".aux.xml").is_file() for path in outputs)
    assert (
        ET.parse(float_cog.with_name(float_cog.name + ".aux.xml")).getroot().tag
        == "PAMDataset"
    )


def test_cog_preserves_nan_nodata_scale_and_offset(tmp_path):
    path = write_ahn(
        tmp_path / "float.tif",
        np.full((32, 32), 10, dtype="float32"),
        scale=0.01,
        offset=2.5,
    )
    with rasterio.open(path, "r+") as dst:
        dst.nodata = float("nan")
    vrt = create_vrt_file(tmp_path / "float.vrt", files=[path])
    cog = create_cog_file(
        vrt, tmp_path / "cog.tif", show_progress=False, overview_resampling="average"
    )
    with rasterio.open(cog) as src:
        assert np.isnan(src.nodata)
        assert src.scales == (0.01,)
        assert src.offsets == (2.5,)


def test_rejects_insufficient_prepared_building_context(tmp_path, landuse_inputs):
    ahn = write_ahn(tmp_path / "ahn.tif", np.ones((64, 64), dtype="float32"))
    with pytest.raises(ValueError, match="neighbour context"):
        bouw_dem_tiles(
            tmp_path / "context",
            ahn_vrt_path=ahn,
            landuse_tiles=landuse_inputs,
            config=DemConfig(building_max_search_distance_m=10),
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"building_max_search_distance_m": 0},
        {"building_buffer_step_m": 0},
        {"building_percentile": 101},
        {"building_offset_m": float("nan")},
        {"building_offset_m": float("inf")},
        {"building_offset_m": float("-inf")},
        {"interpolation_max_distance_m": float("nan")},
    ],
)
def test_dem_config_validation(kwargs):
    with pytest.raises(ValueError):
        DemConfig(**kwargs)


def test_parallel_tiles_match_sequential_and_resume_with_different_workers(
    tmp_path, landuse_inputs
):
    data = np.full((64, 64), 100, dtype="float32")
    data[3:7, 30:34] = -9999
    ahn = write_ahn(tmp_path / "parallel_ahn.tif", data)
    config = DemConfig(interpolation_max_distance_m=3)
    serial = bouw_dem_tiles(
        tmp_path / "serial",
        ahn_vrt_path=ahn,
        landuse_tiles=landuse_inputs,
        config=config,
        workers=1,
    )
    parallel = bouw_dem_tiles(
        tmp_path / "parallel",
        ahn_vrt_path=ahn,
        landuse_tiles=landuse_inputs,
        config=config,
        workers=2,
        building_workers=2,
    )
    for name in ("dem.tif", "dem_bron.tif"):
        np.testing.assert_array_equal(
            read(serial.parent / name), read(parallel.parent / name)
        )
    before = parallel.stat().st_mtime_ns
    bouw_dem_tiles(
        parallel.parent,
        ahn_vrt_path=ahn,
        landuse_tiles=landuse_inputs,
        config=config,
        workers=1,
    )
    assert parallel.stat().st_mtime_ns == before


def write_building_selection(tile, buildings):
    with rasterio.open(tile) as raster:
        profile = raster.profile.copy()
        metadata = raster.tags()
        ids = rasterize(
            zip(buildings.geometry, buildings.gebouw_id, strict=True),
            out_shape=raster.shape,
            transform=raster.transform,
            dtype="uint32",
        )
    source = source_path(tile)
    with rasterio.open(source, "r+") as raster:
        raster.write(np.where(ids, 10, 2).astype("uint8"), 1)
    write_buildings(tile, ids, buildings, profile, metadata, (2,))


@pytest.fixture
def height_batches(tmp_path, landuse_inputs):
    buildings = gpd.GeoDataFrame(
        {"gebouw_id": [1, 2, 3], "identificatie": ["a", "b", "c"]},
        geometry=[box(30, 30, 34, 34), box(8, 8, 10, 10), box(40, 8, 42, 10)],
        crs=28992,
    )
    for tile in landuse_inputs:
        write_building_selection(tile, buildings)
    values = np.indices((64, 64)).sum(axis=0).astype("float32")
    # The shared building needs multiple search-buffer iterations.
    values[28:36, 28:36] = -9999
    ahn = write_ahn(tmp_path / "batch_ahn.tif", values)
    return landuse_inputs, ahn


def test_height_batches_parallel_match_serial_and_assign_ids_once(
    tmp_path, height_batches
):
    import pandas as pd

    tiles, ahn = height_batches
    outputs = []
    for workers, building_workers in [(1, 1), (2, 2), (2, 1)]:
        folder = tmp_path / f"heights_{workers}_{building_workers}"
        folder.mkdir()
        target = folder / "gebouwhoogten.gpkg"
        bouw_dem_tiles(
            folder,
            ahn_vrt_path=ahn,
            landuse_tiles=tiles,
            workers=workers,
            building_workers=building_workers,
        )
        outputs.append(
            wgpd.read_file(target).sort_values("gebouw_id").reset_index(drop=True)
        )
        batches = [
            wgpd.read_file(p) for p in (folder / "gebouwhoogten_batches").glob("*.gpkg")
        ]
        assert len(batches) == 2
        ids = pd.concat(batches).gebouw_id
        assert ids.is_unique
        assert set(ids) == {1, 2, 3}
        status = json.loads((folder / "gebouwhoogten_status.json").read_text())
        assert status["workers"] == min(workers, building_workers)
    for parallel in outputs[1:]:
        pd.testing.assert_frame_equal(outputs[0], parallel)
        assert parallel.loc[parallel.gebouw_id == 1, "zoekafstand_m"].iloc[0] > 1


def test_height_batches_resume_after_merge_failure(
    tmp_path, height_batches, monkeypatch
):
    import json

    import wswo_lagen.dem.productie as production

    tiles, ahn = height_batches
    target = tmp_path / "gebouwhoogten.gpkg"
    original = production._append_heights
    calls = 0

    def fail_second_append(path, heights):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("interrupted merge")
        return original(path, heights)

    monkeypatch.setattr(production, "_append_heights", fail_second_append)
    with pytest.raises(OSError, match="interrupted merge"):
        bouw_dem_tiles(tmp_path, ahn_vrt_path=ahn, landuse_tiles=tiles)
    assert target.with_suffix(".tmp.gpkg").exists()
    assert not target.exists()
    monkeypatch.setattr(production, "_append_heights", original)

    def no_recalculation(*args, **kwargs):
        raise AssertionError("Completed batches must be reused")

    monkeypatch.setattr(production, "calculate_building_elevations", no_recalculation)
    monkeypatch.setattr(production._AhnWindow, "read", no_recalculation)
    bouw_dem_tiles(tmp_path, ahn_vrt_path=ahn, landuse_tiles=tiles)
    heights = wgpd.read_file(target)
    assert set(heights.gebouw_id) == {1, 2, 3}
    assert heights.gebouw_id.is_unique
    status = json.loads((tmp_path / "gebouwhoogten_status.json").read_text())
    assert status["stage"] == "complete"
    assert status["completed_tiles"] == status["total_tiles"] == 4
    assert status["completed_buildings"] == 3


def test_verified_tiles_resume_after_partial_publication(
    tmp_path, height_batches, monkeypatch
):
    tiles, source = height_batches
    output = tmp_path / "out"
    first = _tile_paths(output, tiles[0])
    replace = dem.replace_file

    def interrupt_publication(staged, target):
        if target == first.buildings:
            assert first.terrain.is_file()
            raise OSError("interrupted tile publication")
        return replace(staged, target)

    with monkeypatch.context() as patch:
        patch.setattr(dem, "replace_file", interrupt_publication)
        with pytest.raises(OSError, match="interrupted tile publication"):
            bouw_dem_tiles(output, ahn_vrt_path=source, landuse_tiles=tiles)
    assert not first.terrain.with_name("status.json").exists()
    assert len(list(output.glob(".t-*/verified.json"))) == 1
    terrain_mtime = first.terrain.stat().st_mtime_ns

    def already_read(*args, **kwargs):
        pytest.fail("Verified tile or floor levels were read from AHN again")

    monkeypatch.setattr(dem._AhnWindow, "read", already_read)
    assert bouw_dem_tiles(output, ahn_vrt_path=source, landuse_tiles=tiles).is_file()
    assert first.terrain.stat().st_mtime_ns == terrain_mtime
    assert not list(output.glob(".t-*/verified.json"))
    assert len(wgpd.read_file(output / "gebouwhoogten.gpkg")) == 3


def test_overwrite_replaces_verified_tiles_and_floor_levels(tmp_path, landuse_inputs):
    source = write_ahn(
        tmp_path / "ahn.tif", np.full((64, 64), 1000, dtype="int16"), scale=0.01
    )
    config = DemConfig(interpolation_max_distance_m=2)
    output = tmp_path / "out"
    options = dict(ahn_vrt_path=source, landuse_tiles=landuse_inputs, config=config)
    height_path = output / "gebouwhoogten.gpkg"
    before = bouw_dem_tiles(output, **options)
    terrain = _tile_paths(output, landuse_inputs[0]).terrain
    marker = terrain.with_name("status.json")
    pair = json.loads(marker.read_text())["output_pair"]
    values = read(before)
    heights = wgpd.read_file(height_path).set_index("gebouw_id").sort_index()

    after = bouw_dem_tiles(output, **options, overwrite=True)
    assert json.loads(marker.read_text())["output_pair"] != pair
    np.testing.assert_array_equal(read(after), values)
    assert_geodataframe_equal(
        wgpd.read_file(height_path).set_index("gebouw_id").sort_index(), heights
    )
    assert not list(output.glob(".h-*")) and not list(output.glob(".t-*"))


def test_shared_ahn_windows_cover_full_buildings_across_groups(
    tmp_path, landuse_inputs, monkeypatch
):
    buildings = gpd.GeoDataFrame(
        {"gebouw_id": [1, 2, 3, 4], "identificatie": ["a", "b", "c", "d"]},
        geometry=[
            box(29.1, 29.1, 33.9, 33.9),
            box(20.1, 15.1, 49.9, 17.9),
            box(50.1, 15.1, 51.9, 18.9),
            box(45.1, 45.1, 47.9, 47.9),
        ],
        crs=28992,
    )
    for tile in landuse_inputs:
        write_building_selection(tile, buildings)
    data = np.full((64, 64), -9999, dtype="int16")
    for x, y, value in [(30, 28, 1000), (34, 32, 1400), (49, 14, 2000), (50, 16, 9000)]:
        data[63 - y, x] = value
    source = write_ahn(tmp_path / "ahn.tif", data, scale=0.01)
    config = DemConfig(
        interpolation_max_distance_m=2,
        output=RasterOutputConfig(block_size=16, overview_factors=(2,)),
    )
    original = rasterio.io.DatasetReader.read
    windows = []

    def observe_read(dataset, *args, **kwargs):
        if dataset.name == str(source):
            window = kwargs["window"]
            windows.append((window.width, window.height))
        return original(dataset, *args, **kwargs)

    monkeypatch.setattr(rasterio.io.DatasetReader, "read", observe_read)
    monkeypatch.setattr(dem, "AHN_CHECK_GROUP_SIZE", 2)
    output = tmp_path / "out"
    bouw_dem_tiles(
        output, ahn_vrt_path=source, landuse_tiles=landuse_inputs, config=config
    )
    assert sorted(windows) == [(38, 38)] * 4 + [(40, 13)]
    heights = wgpd.read_file(output / "gebouwhoogten.gpkg").set_index("gebouw_id")
    assert heights.index.is_unique and set(heights.index) == {1, 2, 3, 4}
    fields = ["hoogte_m", "zoekafstand_m", "donor_aantal"]
    assert heights.loc[1, fields].tolist() == [13.05, 1.0, 2]
    assert heights.loc[2, fields].tolist() == [20.05, 1.0, 1]
    assert np.isnan(heights.loc[4, "hoogte_m"])
    assert heights.loc[4, fields[1:]].tolist() == [5.0, 0]
    for tile in landuse_inputs:
        ids = read(building_paths(tile)[0])
        crossing = read(_tile_paths(output, tile).buildings)[ids == 1]
        assert crossing.size and (crossing == 1305).all()
    windows.clear()
    bouw_dem_tiles(
        output, ahn_vrt_path=source, landuse_tiles=landuse_inputs, config=config
    )
    assert windows == []


def test_failed_owner_blocks_only_dependent_tiles(
    tmp_path, landuse_inputs, monkeypatch
):
    owner, dependent, independent = landuse_inputs[:3]
    buildings = gpd.GeoDataFrame(
        {"gebouw_id": [1], "identificatie": ["a"]},
        geometry=[box(29, 8, 35, 12)],
        crs=28992,
    )
    tiles = [owner, dependent, independent]
    for tile in tiles:
        write_building_selection(tile, buildings)
    source = write_ahn(tmp_path / "ahn.tif", np.ones((64, 64), dtype="float32"))
    output = tmp_path / "out"
    original = dem._build_tile_worker
    attempted = []
    monkeypatch.setattr(dem, "AHN_CHECK_GROUP_SIZE", 2)

    def fail_owner(job):
        attempted.append(job.tile)
        if job.tile == owner:
            raise RuntimeError("synthetic owner failure")
        return original(job)

    with monkeypatch.context() as patch:
        patch.setattr(dem, "_build_tile_worker", fail_owner)
        with pytest.raises(
            RuntimeError, match="synthetic owner failure.*ontbrekende eigenaarhoogten"
        ):
            bouw_dem_tiles(output, ahn_vrt_path=source, landuse_tiles=tiles)
    assert attempted == [owner, independent]
    independent_terrain = _tile_paths(output, independent).terrain
    before = independent_terrain.stat().st_mtime_ns
    bouw_dem_tiles(output, ahn_vrt_path=source, landuse_tiles=tiles)
    assert independent_terrain.stat().st_mtime_ns == before
    assert len(wgpd.read_file(output / "gebouwhoogten.gpkg")) == 1


@pytest.mark.parametrize("recovery", [False, True])
def test_height_batches_reuse_legacy_partial_table(
    tmp_path, height_batches, monkeypatch, recovery
):
    import wswo_lagen.dem.productie as production

    tiles, ahn = height_batches
    target = tmp_path / "gebouwhoogten.gpkg"
    buildings = production._building_footprints(tiles[0])
    with rasterio.open(ahn) as source:
        cached = calculate_building_elevations(buildings, {1, 2}, source, DemConfig())
    suffix = ".resume.gpkg" if recovery else ".tmp.gpkg"
    cached.to_file(target.with_suffix(suffix), layer="gebouwen")
    original = production.calculate_building_elevations
    sampled = []

    def track(buildings, ids, ahn, config, **kwargs):
        sampled.extend(ids)
        return original(buildings, ids, ahn, config, **kwargs)

    monkeypatch.setattr(production, "calculate_building_elevations", track)
    bouw_dem_tiles(tmp_path, ahn_vrt_path=ahn, landuse_tiles=tiles)
    assert sampled == [3]
    heights = wgpd.read_file(target).set_index("gebouw_id")
    np.testing.assert_array_equal(heights.loc[[1, 2], "hoogte_m"], cached.hoogte_m)


def _completed_landuse_run(tmp_path, landuse_inputs, nested):
    import hashlib
    import shutil

    run = tmp_path / "landuse_run"
    shutil.copytree(landuse_inputs[0].parent, run / "tiles")
    rows = []
    for tile in landuse_inputs:
        with rasterio.open(tile) as src:
            x, y, xmax, ymax = map(int, src.bounds)
            resolution = src.res[0]
        rows.append(
            {
                "tile_id": tile.stem,
                "column": x // 32,
                "row": y // 32,
                "xmin": x,
                "ymin": y,
                "xmax": xmax,
                "ymax": ymax,
                "geometry": box(x, y, xmax, ymax),
            }
        )
    gpd.GeoDataFrame(rows, crs=28992).to_file(run / "tiles.gpkg", layer="tiles")
    (run / "landgebruik_met_code.csv").write_bytes(b"test mapping")
    (run / "run.json").write_text(
        json.dumps(
            {
                "dataset": "functioneel_landgebruik",
                "created": "2026-01-01T00:00:00+00:00",
                "scope": "nederland",
                "status": "complete",
                "parameters": {
                    "resolution_m": resolution,
                    "csv_sha256": hashlib.sha256(b"test mapping").hexdigest(),
                },
            }
        )
    )
    if nested:
        from wswo_lagen.functioneel_landgebruik.paths import source_path

        for original in landuse_inputs:
            old = run / "tiles" / original.name
            new = run / "tiles" / original.stem / "functioneel_landgebruik.tif"
            new.parent.mkdir()
            for src, dst in zip(
                [source_path(old), *building_paths(old), old],
                [source_path(new), *building_paths(new), new],
                strict=True,
            ):
                src.rename(dst)
        metadata_path = run / "run.json"
        metadata = json.loads(metadata_path.read_text())
        metadata["parameters"]["tile_layout_version"] = 2
        metadata_path.write_text(json.dumps(metadata))
    gpd.GeoDataFrame(rows, crs=28992).to_file(run / "grid.gpkg", layer="tiles")
    return run


@pytest.mark.parametrize("nested", [False, True])
def test_landuse_run_validation_checks_real_companions(
    tmp_path, landuse_inputs, monkeypatch, nested
):
    from waterlagen.areas import Area
    from wswo_lagen.dem import inputs

    run = _completed_landuse_run(tmp_path, landuse_inputs, nested)
    monkeypatch.setattr(inputs, "tile_filename", lambda _, tile: f"{tile.tile_id}.tif")
    selected = inputs.validate_landuse_run(run, Area.nederland, 5)
    assert len(selected.paths) == 4
    # Exercise the default Nederland entry point and its pinned resume metadata
    # on small real rasters; no national data or network access is involved.
    from waterlagen.datastore import DataStore
    from wswo_lagen.dem import workflow as script

    boundary_dir = tmp_path / "boundaries"
    boundary_dir.mkdir()
    gpd.GeoDataFrame(geometry=[box(0, 0, 64, 64)], crs=28992).to_file(
        boundary_dir / "BestuurlijkeGebieden_2026.gpkg", layer="landgebied"
    )
    store = DataStore(
        _env_file=(),
        data_dir=tmp_path,
        processed_data_dir=tmp_path / "processed",
        administratieve_gebieden_data_dir=boundary_dir,
    )
    ahn = write_ahn(tmp_path / "entry_ahn.tif", np.ones((64, 64), dtype="float32"))
    result = script.main(
        data_store=store, landuse_run=run, ahn_vrt=ahn, workers=1, run_id="entry"
    )
    assert (
        result == store.processed_data_dir / "dem" / "nederland" / "entry" / "dem.tif"
    )
    modified = result.stat().st_mtime_ns
    script.main(
        data_store=store,
        landuse_run=run,
        ahn_vrt=ahn,
        workers=2,
        run_id="entry",
        resume=True,
    )
    assert result.stat().st_mtime_ns == modified
    metadata = json.loads((result.parent / "run.json").read_text())
    assert metadata["workers"] == 2
    assert metadata["landuse_dependency"]["path"] == str(run.resolve())
    assert (
        metadata["software_provenance"]["dependencies"]["functioneel_landgebruik"]
        is None
    )
    assert metadata["source_provenance"]["ahn"] == {
        "kind": "local",
        "origin": "unknown",
        "path": str(ahn.resolve()),
    }
    with pytest.raises(ValueError, match="neighbour context"):
        inputs.validate_landuse_run(run, Area.nederland, 6)
    with rasterio.open(building_paths(selected.paths[0])[0], "r+") as ids:
        values = ids.read(1)
        values[0, 0] = 42
        ids.write(values, 1)
    with pytest.raises(ValueError, match="source code 10"):
        inputs.validate_landuse_run(run, Area.nederland, 5)


@pytest.mark.parametrize("landuse_inputs", [0.5], indirect=True)
@pytest.mark.parametrize("changed_source", ["mask", "raster"])
@pytest.mark.parametrize("legacy", [False, True])
def test_dem_rejects_changed_original_ahn_with_existing_mosaics(
    tmp_path, landuse_inputs, monkeypatch, changed_source, legacy
):
    from test_ahn_tegelkeuze import publish_kilometers, write_kilometer

    from waterlagen._production import _file_identity
    from waterlagen.ahn import dekking
    from waterlagen.ahn import productie as ahn
    from waterlagen.areas import area_from_bounds
    from waterlagen.datastore import DataStore
    from wswo_lagen.dem import workflow

    store = DataStore(_env_file=(), data_dir=tmp_path)
    dependency = _completed_landuse_run(tmp_path, landuse_inputs, nested=True)
    boundary = store.administratieve_gebieden_dir / "BestuurlijkeGebieden_2026.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 64, 64)], crs=28992).to_file(
        boundary, layer="landgebied"
    )
    name = "AHN6_2026_M_0_0"
    publish_kilometers(
        monkeypatch, locations=("0_0",), names={dekking.Product.AHN6_KM: (name,)}
    )
    original = write_kilometer(store, 6, name, 600)
    with (
        rasterio.Env(GDAL_TIFF_INTERNAL_MASK=False),
        rasterio.open(original, "r+") as dataset,
    ):
        dataset.write_mask(np.full(dataset.shape, 255, dtype="uint8"))
    sidecar = original.with_suffix(".tif.msk")
    assert sidecar.is_file()
    options = dict(
        data_store=store,
        area=area_from_bounds((1, 1, 63, 63)),
        landuse_run=dependency,
        ahn_version=6,
        run_id="vast",
        offline=True,
    )
    result = workflow.main(**options)
    input_gti = result.parent / "input" / "ahn.gti.gpkg"
    version_vrt = result.parent / "dem_bron.gti.gpkg"
    assert input_gti.is_file() and version_vrt.is_file()
    if legacy:
        # Reproduce the input artifacts and checkpoint of the previous release.
        original_vrt = input_gti.with_name("ahn.vrt")
        rendered = gpd.read_file(input_gti, layer="bladen").iloc[0].source_path
        ahn._mosaic(original_vrt, {type(input_gti)(rendered): 6})
        legacy_vrts = (original_vrt, original_vrt.with_name("ahn_versie.vrt"))
        vrt_bytes = tuple(path.read_bytes() for path in legacy_vrts)
        run_json = result.parent / "run.json"
        old_metadata = json.loads(run_json.read_text(encoding="utf-8"))
        del old_metadata["source_files"], old_metadata["source_file_paths"]
        for publication in old_metadata["source_provenance"]["ahn"]["publications"]:
            for sheet in publication["sheets"]:
                del sheet["pam_identity"], sheet["overview_identity"]
        run_json.write_text(json.dumps(old_metadata), encoding="utf-8")
        rendered_manifest = type(input_gti)(rendered).with_suffix(".tif.inputs.json")
        rendered_inputs = json.loads(rendered_manifest.read_text(encoding="utf-8"))
        del rendered_inputs["pam"], rendered_inputs["overzicht"]
        rendered_manifest.write_text(json.dumps(rendered_inputs), encoding="utf-8")
        manifest = result.parent / "dem_inputs.json"
        previous = json.loads(manifest.read_text(encoding="utf-8"))
        previous["inputs"][0] = _file_identity(original_vrt)
        manifest.write_text(json.dumps(previous), encoding="utf-8")
        input_gti.unlink()
        input_gti.with_name(input_gti.name + ".inputs.json").unlink()
        original.with_suffix(".tif.aux.xml").write_text(
            '<PAMDataset><PAMRasterBand band="1"><Scale>0.01</Scale>'
            "<Offset>1</Offset></PAMRasterBand></PAMDataset>",
            encoding="utf-8",
        )
        with rasterio.open(original) as raw:
            assert raw.offsets == (1.0,)
        original_vrt.write_bytes(vrt_bytes[0] + b"\n")
        with pytest.raises(ValueError, match="historische AHN-VRT.*niet verifieerbaar"):
            workflow.main(**options, resume=True)
        assert not input_gti.exists()
        original_vrt.write_bytes(vrt_bytes[0])
        observed = []
        produce = workflow.bouw_dem_tiles

        def verify_terrain(*args, **kwargs):
            with rasterio.open(kwargs["ahn_vrt_path"]) as raster:
                assert raster.driver == "GTI"
                assert raster.offsets == (0.0,)
                assert raster.read(1, window=((0, 1), (0, 1)))[0, 0] == 600
            observed.append(kwargs["ahn_vrt_path"])
            return produce(*args, **kwargs)

        monkeypatch.setattr(workflow, "bouw_dem_tiles", verify_terrain)
        assert workflow.main(**options, resume=True) == result
        first_gti = _file_identity(input_gti)
        assert workflow.main(**options, resume=True) == result
        assert observed == [input_gti, input_gti]
        assert _file_identity(input_gti) == first_gti
        assert tuple(path.read_bytes() for path in legacy_vrts) == vrt_bytes
        assert json.loads(manifest.read_text(encoding="utf-8")) == previous
        input_gti.unlink()
        assert workflow.main(**options, resume=True) == result
        assert input_gti.is_file()
        changed = dict(
            options, config=replace(DemConfig(), interpolation_max_distance_m=10)
        )
        with pytest.raises(ValueError, match="andere instellingen"):
            workflow.main(**changed, resume=True)
    unchanged_mosaics = [_file_identity(path) for path in (input_gti, version_vrt)]
    original_identity = _file_identity(original)

    changed = sidecar if changed_source == "mask" else original
    before = _file_identity(changed)
    with rasterio.open(changed, "r+") as dataset:
        dataset.write(
            np.zeros((1, 1), dtype=dataset.dtypes[0]),
            1,
            window=rasterio.windows.Window(4, dataset.height - 4, 1, 1),
        )
    assert _file_identity(changed) != before
    if changed_source == "mask":
        assert _file_identity(original) == original_identity
    assert [
        _file_identity(path) for path in (input_gti, version_vrt)
    ] == unchanged_mosaics

    with pytest.raises(ValueError, match="AHN-bronbestand gewijzigd"):
        workflow.main(**options, resume=True)


@pytest.mark.parametrize("landuse_inputs", [0.5], indirect=True)
def test_runmaker_relocated_datastore_preserves_dem(
    tmp_path, landuse_inputs, monkeypatch
):
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    from waterlagen.datastore import DataStore

    project = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(project))
    from tools.runscript_maken.script import read_commands
    from tools.runscript_maken.waterlagen import RunSettings, _commands

    for key in DataStore.model_fields:
        monkeypatch.delenv(key.upper(), raising=False)
    monkeypatch.delenv("WATERLAGEN_DATASTORE", raising=False)
    run = Path("dem/nederland/proef")
    data_folder = "data"
    if sys.platform == "win32":
        # Keep the GeoPackage journal path regression reproducible on short temp roots.
        default_run_path = tmp_path / data_folder / "processed_data" / run
        data_folder += "x" * max(0, 167 - len(str(default_run_path)))
    (tmp_path / ".datastore").write_text(
        f"DATA_DIR=./{data_folder}\n", encoding="utf-8"
    )
    sources = tmp_path / data_folder / "source_data"
    standard_output = tmp_path / data_folder / "processed_data"
    if sys.platform == "win32":
        assert len(str(standard_output / run)) >= 167
    chosen_output = tmp_path / "gekozen resultaten"
    dependency = _completed_landuse_run(tmp_path, landuse_inputs, nested=True)
    boundary = sources / "administratieve_gebieden"
    boundary.mkdir(parents=True)
    extent = box(0, 0, 64, 64)
    gpd.GeoDataFrame(geometry=[extent], crs=28992).to_file(
        boundary / "BestuurlijkeGebieden_2026.gpkg", layer="landgebied"
    )

    from waterlagen.ahn import dekking
    from test_ahn_tegelkeuze import write_kilometer

    store = DataStore(_env_file=(), source_data_dir=sources)
    product = dekking.Product.AHN6_KM
    name = "AHN6_2025_M_0_0"
    write_kilometer(store, 6, name, 600)
    published = dekking.Publication(
        dekking.time.time(),
        "",
        product,
        {name: f"https://example.invalid/{name}.TIF"},
        {name: "0_0"},
    )
    dekking.write_publication(
        store.ahn_cache() / f"publicatie-{product}.json.gz", published
    )
    entrypoint = (
        "import geopandas as gpd, runpy, sys; "
        "from shapely.geometry import box; "
        "from waterlagen.ahn import dekking; "
        "dekking._grid = lambda _: gpd.GeoDataFrame("
        "{'tile_id': ['AHN6_2025_M_0_0']}, geometry=[box(0,0,1000,1000)], crs=28992); "
        "sys.argv.pop(0); sys.path.insert(0, str(__import__('pathlib').Path(sys.argv[0]).parent)); "
        "runpy.run_path(sys.argv[0], run_name='__main__')"
    )

    def produce(options):
        [command] = read_commands(_commands(options)[0])
        assert command[:4] == ["pixi", "run", "--locked", "dem"]
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                entrypoint,
                str(project / "scripts/dem.py"),
                *command[4:],
                "--landuse-run",
                str(dependency),
                "--building-workers",
                "1",
                "--offline",
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=120,
        )
        assert result.returncode == 0, result.stdout + result.stderr

    options = RunSettings(("dem",), ("--area", "nederland"), "proef", workers=1)
    produce(options)

    profiles = tmp_path / "profielen"
    profiles.mkdir()
    profile = profiles / "Team Water.datastore"
    profile.write_text(
        "DATA_DIR=./teamdata\nAHN_DATA_DIR=../hoogte archief\n"
        "ADMINISTRATIEVE_GEBIEDEN_DATA_DIR=../grenzen\n",
        encoding="utf-8",
    )
    boundary.rename(tmp_path / "grenzen")
    archive = tmp_path / "hoogte archief"
    archive.mkdir()
    ahn_cache = sources / "ahn"
    (ahn_cache / "ahn6/dtm_05").rename(archive / "AHN6")
    # Indexes stay with the datastore's own source folder, not the results.
    team_sources = profiles / "teamdata" / "source_data"
    team_sources.mkdir(parents=True)
    shutil.move(ahn_cache, team_sources / "ahn")
    produce(replace(options, datastore_file=profile, output_root=chosen_output))
    assert not (chosen_output / ".waterlagen-cache").exists()

    for name in ("dem", "dem_float", "dem_bron"):
        with (
            rasterio.open(standard_output / run / f"{name}.tif") as before,
            rasterio.open(chosen_output / run / f"{name}.tif") as after,
        ):
            np.testing.assert_equal(dict(before.profile), dict(after.profile))
            assert (before.scales, before.offsets, before.units) == (
                after.scales,
                after.offsets,
                after.units,
            )
            np.testing.assert_array_equal(before.read(), after.read())
            np.testing.assert_array_equal(before.read_masks(), after.read_masks())
    heights = read(chosen_output / run / "dem_float.tif")
    np.testing.assert_array_equal(heights[0, [0, 60, 100]], [6.0, 6.0, 6.0])
    versions = read(chosen_output / run / "dem_bron.tif")
    np.testing.assert_array_equal(versions[0, [0, 60, 100]], [6, 6, 6])
    metadata = json.loads((chosen_output / run / "run.json").read_text("utf-8"))
    assert metadata["ahn_herkomst"]["datastore"] == str(profile)
    assert not (profiles / "teamdata/processed_data" / run).exists()


def test_dem_only_requires_coverage_inside_selected_cores(tmp_path, landuse_inputs):
    ahn = write_ahn(tmp_path / "ahn.tif", np.ones((64, 64), dtype="float32"))
    selected = [landuse_inputs[0], landuse_inputs[3]]
    result = bouw_dem_tiles(
        tmp_path / "diagonal", ahn_vrt_path=ahn, landuse_tiles=selected
    )
    with rasterio.open(result) as source:
        missing = np.ma.getmaskarray(source.read(1, masked=True))
    assert missing[:32, :32].all()
    assert missing[32:, 32:].all()
    assert not missing[:32, 32:].any()
    assert not missing[32:, :32].any()
    for tile in selected:
        folder = _tile_paths(result.parent, tile).terrain.parent
        assert (folder / "workflow.log").is_file()
        assert (folder / "status.json").is_file()
        assert (folder / "nodata.gpkg").is_file()


def test_coverage_counts_water_outside_and_unknown_landuse(tmp_path):
    from wswo_lagen.dem.productie import DemTilePaths, _check_coverage

    missing = np.full((4, 4), -9999, dtype="float32")
    terrain = write_ahn(tmp_path / "terrain.tif", missing)
    overlay = missing.copy()
    overlay[0, 0] = 12
    buildings = write_ahn(tmp_path / "buildings.tif", overlay)
    classes = np.full((4, 4), 78, dtype="int16")
    classes[1, 0], classes[2, 0], classes[3, 0] = 100, 228, 0
    landuse = write_ahn(tmp_path / "landuse.tif", classes)
    boundary = tmp_path / "boundary.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 1.6, 4)], crs=28992).to_file(
        boundary, layer="landgebied"
    )
    paths = DemTilePaths(terrain, buildings, terrain, terrain)
    counts = _check_coverage([paths], [landuse], boundary)
    assert counts.outside_landgebied == 8
    assert counts.open_water == 2
    assert counts.inside_landgebied_nonwater == 5  # Includes the unknown class 0.
    counts = _check_coverage([paths], [landuse], None)
    assert counts.outside_landgebied == 0
    assert counts.inside_landgebied_nonwater == 13


def test_diagnostics_split_ahn_gaps_before_building_overlay(tmp_path, landuse_inputs):
    from rasterio.features import rasterize

    data = np.full((64, 64), 10, dtype="float32")
    data[:2, :3] = -9999
    data[32, 32] = -9999  # Valid building height will cover this AHN gap.
    ahn = write_ahn(tmp_path / "categories_ahn.tif", data)
    with rasterio.open(landuse_inputs[2], "r+") as landuse_raster:
        values = landuse_raster.read(1)
        values[:2, :3] = 78
        values[0, :3] = [100, 228, 0]
        landuse_raster.write(values, 1)
    result = bouw_dem_tiles(
        tmp_path / "categories",
        ahn_vrt_path=ahn,
        landuse_tiles=landuse_inputs,
        config=DemConfig(interpolation_max_distance_m=0),
    )
    diagnostics = wgpd.read_file(result.parent / "nodata.gpkg", layer="nodata")
    ahn_gaps = diagnostics[diagnostics.bron == "AHN"]
    assert ahn_gaps.groupby("categorie").geometry.apply(
        lambda s: s.area.sum()
    ).to_dict() == {
        "AHN_water": 2.0,
        "AHN_overig": 5.0,
    }
    with rasterio.open(result) as raster:
        categories = rasterize(
            [
                (row.geometry, 1 if row.categorie == "AHN_water" else 2)
                for row in ahn_gaps.itertuples()
            ],
            out_shape=raster.shape,
            transform=raster.transform,
        )
    assert categories[0, :3].tolist() == [1, 1, 2]
    assert categories[1, :3].tolist() == [2, 2, 2]
    assert categories[32, 32] == 2
    assert read(result)[32, 32] == pytest.approx(10.05)
    missing = read(result) == -9999
    assert missing.sum() == 6
    np.testing.assert_array_equal(
        missing, np.isnan(read(result.parent / "dem_float.tif"))
    )


def test_new_coverage_policy_reuses_unpublished_legacy_tiles(
    tmp_path, landuse_inputs, monkeypatch
):
    import json

    import wswo_lagen.dem.productie as production

    data = np.full((64, 64), 10, dtype="float32")
    data[:, :32] = -9999
    ahn = write_ahn(tmp_path / "coverage_ahn.tif", data)
    output = tmp_path / "coverage_dem"
    config = DemConfig(interpolation_max_distance_m=2)
    original_export = production.publish_cog_with_rat

    def fail_export(*args, **kwargs):
        raise RuntimeError("Interrupted before export")

    monkeypatch.setattr(production, "publish_cog_with_rat", fail_export)
    with pytest.raises(RuntimeError, match="Interrupted before export"):
        bouw_dem_tiles(
            output, ahn_vrt_path=ahn, landuse_tiles=landuse_inputs, config=config
        )
    monkeypatch.setattr(production, "publish_cog_with_rat", original_export)
    # Simulate the previous diagnostic schema without invalidating tile rasters.
    for tile in landuse_inputs:
        paths = _tile_paths(output, tile)
        legacy = wgpd.read_file(paths.diagnostics).drop(columns="categorie")
        legacy.to_file(paths.diagnostics, layer="nodata")
        paths.diagnostics.with_name("diagnostics.json").unlink()
    # A run made before the coverage-policy update has no validation manifest.
    (output / "dem_coverage_inputs.json").unlink()
    before = {
        _tile_paths(output, p).terrain: _tile_paths(output, p)
        .terrain.stat()
        .st_mtime_ns
        for p in landuse_inputs
    }
    height_time = (output / "gebouwhoogten.gpkg").stat().st_mtime_ns
    boundary = tmp_path / "boundary.gpkg"
    gpd.GeoDataFrame(geometry=[box(32, 0, 64, 64)], crs=28992).to_file(
        boundary, layer="landgebied"
    )

    def no_recalculation(*args, **kwargs):
        raise AssertionError("Existing tiles and heights must be reused")

    monkeypatch.setattr(production, "calculate_building_elevations", no_recalculation)
    monkeypatch.setattr(interpolate, "interpolate_masked", no_recalculation)
    result = bouw_dem_tiles(
        output,
        ahn_vrt_path=ahn,
        landuse_tiles=landuse_inputs,
        config=config,
        landgebied_path=boundary,
    )
    assert result.is_file()
    assert (output / "dem_float.tif").is_file()
    assert (output / "gebouwhoogten.gpkg").stat().st_mtime_ns == height_time
    assert all(p.stat().st_mtime_ns == modified for p, modified in before.items())
    counts = json.loads((output / "dem_coverage.json").read_text())
    assert counts["outside_landgebied"] > 0
    assert counts["inside_landgebied_nonwater"] == 0
    assert "categorie" in wgpd.read_file(output / "nodata.gpkg").columns
    for tile in landuse_inputs:
        assert (
            "categorie" in wgpd.read_file(_tile_paths(output, tile).diagnostics).columns
        )
    # The validation boundary is pinned independently from reusable tile inputs.
    with pytest.raises(ValueError, match="coverage inputs changed"):
        bouw_dem_tiles(
            output, ahn_vrt_path=ahn, landuse_tiles=landuse_inputs, config=config
        )


@pytest.mark.parametrize("distance", [1.0, 2.0, 2.5])
def test_interpolation_respects_radial_limit_without_chaining(distance):
    data = np.full((11, 11), -9999, dtype="float32")
    data[5, 5] = 10
    result = interpolate.interpolate_masked(
        data,
        target_mask=data == -9999,
        donor_mask=data != -9999,
        max_distance_m=distance,
        pixel_width=1,
        pixel_height=1,
    )
    yy, xx = np.indices(data.shape)
    outside = np.hypot(yy - 5, xx - 5) > distance
    assert not result.filled_mask[outside].any()
    assert (result.values[outside] == -9999).all()


def test_landuse_writes_new_tile_folder_companions(tmp_path, landuse_inputs):
    from wswo_lagen.functioneel_landgebruik.gebouwen import validate_buildings
    from wswo_lagen.functioneel_landgebruik.paths import source_path

    target = (
        tmp_path
        / "new_tiles"
        / "000000_000000_000032_000032"
        / "functioneel_landgebruik.tif"
    )
    landuse.bouw_functioneel_landgebruik(
        target,
        bounds=(0, 0, 32, 32),
        resolution_m=1,
        gap_fill_distance_m=0,
        download_missing=False,
        building_index_path=tmp_path / "gebouw_index.sqlite",
        output_config=RasterOutputConfig(block_size=16, overview_factors=(2,)),
    )
    validate_buildings(target, 5)
    assert source_path(target) == target.with_name(
        "functioneel_landgebruik_bronnen.tif"
    )
    assert building_paths(target) == (
        target.with_name("gebouw_ids.tif"),
        target.with_name("gebouwen.gpkg"),
    )
    for new, old in zip(
        [target, source_path(target), building_paths(target)[0]],
        [
            landuse_inputs[0],
            source_path(landuse_inputs[0]),
            building_paths(landuse_inputs[0])[0],
        ],
        strict=True,
    ):
        np.testing.assert_array_equal(read(new), read(old))


def test_missing_float_export_repairs_without_rebuilding_integer_dem(
    tmp_path, landuse_inputs, monkeypatch
):
    from wswo_lagen.dem import exports, productie

    validations = []
    validate = exports.validate_float_dem

    def record_validation(source, target):
        validate(source, target)
        validations.append(target)

    monkeypatch.setattr(exports, "validate_float_dem", record_validation)

    ahn = write_ahn(
        tmp_path / "float_ahn.tif",
        np.ones((64, 64), dtype="int16"),
        scale=0.01,
        offset=-3,
    )
    result = bouw_dem_tiles(
        tmp_path / "float_repair", ahn_vrt_path=ahn, landuse_tiles=landuse_inputs
    )
    float_path = result.with_name("dem_float.tif")
    assert len(validations) == 1
    before = result.read_bytes(), result.stat().st_mtime_ns
    float_path.unlink()
    create = productie.create_float_dem

    def fail_export(*args, **kwargs):
        raise RuntimeError("simulated export failure")

    monkeypatch.setattr(productie, "create_float_dem", fail_export)
    with pytest.raises(RuntimeError, match="simulated"):
        bouw_dem_tiles(result.parent, ahn_vrt_path=ahn, landuse_tiles=landuse_inputs)
    assert not result.with_name("dem_complete.json").exists()
    assert result.with_name("dem_base_complete.json").exists()

    def must_not_rebuild(*args, **kwargs):
        pytest.fail("Valid integer DEM and tiles must be reused")

    monkeypatch.setattr(productie, "create_float_dem", create)
    monkeypatch.setattr(productie, "calculate_building_elevations", must_not_rebuild)
    monkeypatch.setattr(interpolate, "interpolate_masked", must_not_rebuild)
    bouw_dem_tiles(result.parent, ahn_vrt_path=ahn, landuse_tiles=landuse_inputs)
    assert (result.read_bytes(), result.stat().st_mtime_ns) == before
    assert result.with_name("dem_complete.json").exists()
    assert len(validations) == 2
    bouw_dem_tiles(result.parent, ahn_vrt_path=ahn, landuse_tiles=landuse_inputs)
    assert len(validations) == 3
    assert validations[-1] == float_path


def test_tile_failure_finishes_other_dem_tiles_without_publication(
    tmp_path, landuse_inputs, monkeypatch
):
    from wswo_lagen.dem import productie

    ahn = write_ahn(tmp_path / "failure_ahn.tif", np.ones((64, 64), dtype="float32"))
    target = tmp_path / "failed_dem"
    original = productie._build_tile_worker
    attempted = []

    actual_interpolation = interpolate.interpolate_masked

    def fail_first_interpolation(*args, **kwargs):
        if attempted == [landuse_inputs[0]]:
            raise RuntimeError("synthetic failed tile")
        return actual_interpolation(*args, **kwargs)

    def build(job):
        attempted.append(job.tile)
        return original(job)

    monkeypatch.setattr(productie, "_build_tile_worker", build)
    monkeypatch.setattr(interpolate, "interpolate_masked", fail_first_interpolation)
    with pytest.raises(RuntimeError, match="synthetic failed tile"):
        bouw_dem_tiles(
            target, ahn_vrt_path=ahn, landuse_tiles=landuse_inputs, workers=1
        )
    assert attempted == landuse_inputs
    assert not (target / "dem.tif").exists()
    assert not (target / "dem_complete.json").exists()
    assert _tile_paths(target, landuse_inputs[-1]).terrain.is_file()
    assert not _tile_paths(target, landuse_inputs[0]).terrain.exists()
    assert all(
        _tile_paths(target, tile).terrain.is_file() for tile in landuse_inputs[1:]
    )


@pytest.mark.parametrize("landuse_inputs", [0.5], indirect=True)
def test_checked_fixed_script_can_be_resaved_after_a_new_buffer_gap(
    tmp_path, landuse_inputs, monkeypatch
):
    import sys
    from pathlib import Path

    project = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(project))
    from wswo_lagen.dem import cli as dem
    from tools.runscript_maken.browser_app import RunApplication
    from tools.runscript_maken.script import read_commands
    from tools.runscript_maken.waterlagen import _commands
    from tools.runscript_maken.waterlagen_runfile import read_runfile
    from waterlagen.ahn import dekking, download as ahn_download
    from waterlagen.ahn.dekkingsrapport import read_report
    from waterlagen.areas import area_from_bounds
    from waterlagen.datastore import DataStore
    from wswo_lagen.dem import workflow

    profile = tmp_path / "test.datastore"
    profile.write_text("DATA_DIR=./data\n", "utf-8")
    monkeypatch.setenv("WATERLAGEN_DATASTORE", str(profile))
    store = DataStore()
    area = area_from_bounds((1, 1, 63, 63))
    dependency = _completed_landuse_run(tmp_path, landuse_inputs, nested=True)
    boundary = store.administratieve_gebieden_dir / "BestuurlijkeGebieden_2026.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 64, 64)], crs=28992).to_file(
        boundary, layer="landgebied"
    )

    shapes = {
        "0_0_32_64": "M_01",
        "32_0_40_64": "M_02",
        "40_0_48_64": "M_03",
        "48_0_56_64": "M_04",
        "64_0_70_64": "M_05",
    }
    product = dekking.Product.AHN4_TOP

    def required(geometry, wanted):
        assert wanted == product
        return {
            key: name
            for key, name in shapes.items()
            if dekking.tile_geometry(product, key).intersection(geometry).area > 0
        }

    published = {"M_01": "0_0_32_64"}
    monkeypatch.setattr(dekking, "required", required)
    monkeypatch.setattr(
        dekking,
        "publication",
        lambda cache, selected: dekking.Publication(
            dekking.time.time(),
            "",
            selected,
            {name: f"https://example.invalid/{name}.TIF" for name in published},
            dict(published),
        ),
    )
    monkeypatch.setattr(
        ahn_download, "http_get", lambda *_, **__: pytest.fail("unexpected download")
    )

    def write_tile(name):
        store.ahn_tiles(4).mkdir(parents=True, exist_ok=True)
        left, bottom, right, top = dekking.tile_geometry(
            product, published[name]
        ).bounds
        with rasterio.open(
            store.ahn_tiles(4) / f"{name}.tif",
            "w",
            driver="GTiff",
            width=int((right - left) * 2),
            height=int((top - bottom) * 2),
            count=1,
            dtype="float32",
            nodata=-9999,
            crs=28992,
            transform=from_origin(left, top, 0.5, 0.5),
        ) as raster:
            raster.write(
                np.full((raster.height, raster.width), 4.0, dtype="float32"), 1
            )

    write_tile("M_01")

    class Dialogs:
        def save(self, *args):
            return tmp_path / "produceren.bat"

        def open(self, *args):
            return tmp_path / "produceren.bat"

    app = RunApplication(project, Dialogs())
    form = {
        "layers": ["dem"],
        "mode": "bounds",
        "bounds": [1, 1, 63, 63],
        "offline": True,
        "run_id": "vast",
        "run_mode": "resume",
        "extra_options": [
            {"layer": "dem", "flag": "ahn-version", "value": "4"},
            {"layer": "dem", "flag": "landuse-run", "value": str(dependency)},
        ],
    }
    initial = app.dispatch("ahn_coverage", form)
    assert (initial["available"], initial["total"], initial["missing"]) == (
        1,
        4,
        ["M_02", "M_03", "M_04"],
    )
    form["ahn_coverage_result"] = initial["result_id"]
    saved = app.dispatch("save", form)
    batch = Path(saved["path"])
    settings = read_runfile(batch, project)
    old_report = settings.ahn_coverage_report
    assert old_report is not None
    previous_bytes = old_report.read_bytes()
    old_script = batch.read_bytes()

    def run_cli(options):
        command = read_commands(_commands(options)[0])[0]
        monkeypatch.setattr(sys, "argv", ["dem.py", *command[4:]])
        dem.cli()

    kwargs = dict(
        area=area,
        data_store=store,
        ahn_version=4,
        landuse_run=dependency,
        offline=True,
        run_id="vast",
        ahn_coverage_report=old_report,
    )
    run = store.processed_data_dir / "dem" / area.value / "vast"
    with pytest.raises(SystemExit) as failed:
        run_cli(settings)
    assert failed.value.code == 1
    for mode in ({}, {"resume": True}):
        with pytest.raises(ValueError, match="M_05.*Controleer dekking opnieuw"):
            workflow.main(**kwargs, **mode)
        assert not (run / "input/ahn.vrt").exists()
        assert not (run / "input/ahn.gti.gpkg").exists()
        assert not (run / "input/ahn_versie.vrt").exists()
        assert old_report.read_bytes() == previous_bytes
    pending = json.loads((run / "run.json").read_text("utf-8"))["ahn_coverage_pending"]
    assert pending["required"] == shapes
    assert pending["accepted_digest"] == read_report(old_report).digest

    published["M_02"] = "32_0_40_64"
    write_tile("M_02")
    reopened = app.dispatch("run_load", {})
    assert reopened["ahn_coverage"]["missing"] == initial["missing"]
    revised = app.dispatch("ahn_coverage", reopened)
    assert revised["complete_area"] is True
    assert (revised["available"], revised["total"], revised["missing"]) == (
        2,
        5,
        ["M_03", "M_04", "M_05"],
    )
    reopened["ahn_coverage_result"] = revised["result_id"]
    with pytest.raises(ValueError, match="veranderd"):
        app.commands({**reopened, "run_id": "other"})
    assert "ahn-dekking-" in app.commands(reopened)[0]
    assert batch.read_bytes() == old_script

    app.dispatch("save", reopened)
    updated = read_runfile(batch, project)
    assert updated.resume and updated.ahn_coverage_report != old_report
    assert old_report.read_bytes() == previous_bytes
    run_cli(updated)
    assert (run / "dem.tif").is_file()
    index = run / "input/ahn.gti.gpkg"
    with rasterio.open(index) as raster:
        assert raster.driver == "GTI"
        row, column = raster.index(39.75, 63.75)
        edge = rasterio.windows.Window(column, row, 2, 1)
        assert raster.read_masks(1, window=edge, boundless=True).tolist() == [[255, 0]]
    assert set(gpd.read_file(index, layer="bladen").name) == {"M_01", "M_02"}
    with rasterio.open(run / "dem_bron.gti.gpkg") as raster:
        last_row, last_column = raster.index(39.75, 63.75)
        assert raster.read(1)[last_row, last_column : last_column + 2].tolist() == [
            4,
            20,
        ]
    assert "M_05" in (run / "productie.log").read_text("utf-8")
    with pytest.raises(ValueError, match="oorspronkelijke dekkingsrapport"):
        workflow.main(**kwargs, resume=True)
    assert json.loads((run / "run.json").read_text("utf-8"))["status"] == "complete"


def test_retry_after_rejected_hydrodem_build(tmp_path, landuse_inputs, monkeypatch):
    sheet = write_ahn(
        tmp_path / "M_01AA1.tif", np.full((64, 64), 1000, dtype="int16"), scale=0.01
    )
    vrt = create_vrt_file(tmp_path / "terrain.vrt", files=[sheet])
    index = migrate_vrt(
        vrt,
        tmp_path / "ahn.gti.gpkg",
        selection=None,
        generation=4,
        version_lut=ahn._version_lut,
    )
    assert verify_snapshot(index) == vrt
    options = dict(
        ahn_vrt_path=index,
        landuse_tiles=[landuse_inputs[0]],
        workers=1,
        building_workers=1,
    )

    def metres(path):
        with rasterio.open(path) as raster:
            return raster.read(1)[0, 0] * raster.scales[0] + raster.offsets[0]

    clean = dem.bouw_dem_tiles(tmp_path / "clean", **options)
    assert metres(clean) == 10
    original = tmp_path / "original.tif"
    prepare_heights = dem._prepare_heights

    def build_after_source_replacement(*args, **kwargs):
        sheet.replace(original)
        copy2(original, sheet)
        with rasterio.open(sheet, "r+") as changed:
            changed.write(changed.read(1) + 500, 1)
        return prepare_heights(*args, **kwargs)

    output = tmp_path / "retry"
    try:
        with monkeypatch.context() as patch:
            patch.setattr(dem, "_prepare_heights", build_after_source_replacement)
            with pytest.raises(ValueError, match=r"AHN-bronbestand gewijzigd: .*\.tif"):
                dem.bouw_dem_tiles(output, **options)
        product = output / "dem.tif"
        if product.exists():
            print(f"Na afwijzing staat {metres(product):g} m op schijf.")
        print(
            f"Voltooiing aanwezig na afwijzing: {(output / 'dem_complete.json').exists()}."
        )
    finally:
        if original.exists():
            original.replace(sheet)

    assert verify_snapshot(index) == vrt
    resumed = dem.bouw_dem_tiles(output, **options)
    print(f"Na terugzetten en opnieuw uitvoeren blijft {metres(resumed):g} m.")
    assert metres(resumed) == metres(clean)


@pytest.mark.parametrize(
    "phase,previous",
    [("height", True), ("tile", True), ("tile", False), ("legacy", True)],
)
def test_dem_source_rejection_keeps_only_verified_work(
    tmp_path, landuse_inputs, monkeypatch, phase, previous
):
    tile = landuse_inputs[0]
    sheet = write_ahn(
        tmp_path / "M_01AA1.tif", np.full((64, 64), 1000, dtype="int16"), scale=0.01
    )
    vrt = create_vrt_file(tmp_path / "terrain.vrt", files=[sheet])
    index = migrate_vrt(
        vrt,
        tmp_path / "ahn.gti.gpkg",
        selection=None,
        generation=4,
        version_lut=ahn._version_lut,
    )
    output = tmp_path / "output"
    options = dict(
        ahn_vrt_path=index, landuse_tiles=[tile], workers=1, building_workers=1
    )
    core = _tile_paths(output, tile)
    heights = output / "gebouwhoogten.gpkg"
    products = [
        *core.files,
        nap_label_path(core.terrain),
        nap_label_path(core.buildings),
        core.terrain.with_name("status.json"),
        core.terrain.with_name("diagnostics.json"),
        *(
            output / name
            for name in (
                "dem.gti.gpkg",
                "dem.tif",
                "dem_bron.gti.gpkg",
                "dem_bron.tif",
                "dem_bron.tif.aux.xml",
                "dem_float.tif",
                "dem_base_complete.json",
                "dem_complete.json",
                "nodata.gpkg",
            )
        ),
    ]
    if previous:
        bouw_dem_tiles(output, **options)
    if phase == "legacy":
        legacy = core.provenance.with_name("dem_bron.tif")
        with rasterio.open(core.provenance) as raster:
            profile, tags, codes = raster.profile, raster.tags(), raster.read(1)
        codes[codes == 4] = 1
        codes[codes == 30] = 2
        del tags["provenance_version"]
        with rasterio.open(legacy, "w", **profile) as raster:
            raster.write(codes, 1)
            raster.update_tags(**tags)
        core.provenance.unlink()
        products.append(legacy)
    if phase == "height":
        products.extend((heights, *(output / "gebouwhoogten_batches").glob("*.gpkg")))

    def snapshot_products():
        return {
            path: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in products
            if path.is_file()
        }

    expected = snapshot_products()
    original = tmp_path / "original.tif"

    def replace_sheet():
        sheet.replace(original)
        copy2(original, sheet)
        with rasterio.open(sheet, "r+") as raster:
            raster.write(raster.read(1) + 500, 1)

    tile_worker = dem._build_tile_worker
    original_interpolation = interpolate.interpolate_masked

    def change_after_owner_height(*args, **kwargs):
        replace_sheet()
        assert read(sheet)[0, 0] == 1500
        return original_interpolation(*args, **kwargs)

    def change_during_tile(job):
        if phase != "tile":
            replace_sheet()
        result = tile_worker(job)
        assert result.staged is not None
        if phase != "legacy":
            assert job.height_batch is not None
            values = wgpd.read_file(
                job.height_batch, layer="gebouwen"
            ).hoogte_m.dropna()
            # Compare both sides of the shared read, before or after substitution.
            terrain = 1500 if phase == "height" else 1000
            floor = 15.05 if phase == "height" else 10.05
            assert not values.empty and values.eq(floor).all()
            assert read(result.staged.terrain)[0, 0] == terrain
            assert (read(result.staged.buildings) == terrain + 5).any()
        return result

    try:
        with monkeypatch.context() as patch:
            patch.setattr(dem, "_build_tile_worker", change_during_tile)
            if phase == "tile":
                patch.setattr(
                    interpolate, "interpolate_masked", change_after_owner_height
                )
            with pytest.raises(ValueError, match=r"AHN-bronbestand gewijzigd: .*\.tif"):
                bouw_dem_tiles(
                    output, overwrite=previous and phase != "legacy", **options
                )
        assert snapshot_products() == expected
    finally:
        if original.exists():
            original.replace(sheet)

    if not previous:
        assert not heights.exists()
    assert verify_snapshot(index) == vrt
    result = bouw_dem_tiles(output, **options)
    floor_levels = wgpd.read_file(heights, layer="gebouwen").hoogte_m.dropna()
    assert not floor_levels.empty and floor_levels.eq(10.05).all()
    height, provenance = read(result), read(output / "dem_bron.tif")
    assert provenance[0, 0] == 4 and height[0, 0] == 1000
    assert (provenance == 30).any() and (height[provenance == 30] == 1005).all()
    assert (output / "dem_complete.json").exists()


def test_dem_checks_ahn_sources_for_completed_groups(
    tmp_path, landuse_inputs, monkeypatch
):
    sheet = write_ahn(
        tmp_path / "M_01AA1.tif", np.full((64, 64), 1000, dtype="int16"), scale=0.01
    )
    vrt = create_vrt_file(tmp_path / "terrain.vrt", files=[sheet])
    index = migrate_vrt(
        vrt,
        tmp_path / "ahn.gti.gpkg",
        selection=None,
        generation=4,
        version_lut=ahn._version_lut,
    )
    verify = dem.verify_snapshot
    produce = dem._build_tile_worker
    completed_batches = []
    completed_tiles = 0
    checks = []

    def record_check(path):
        checks.append((len(completed_batches), completed_tiles))
        return verify(path)

    def finish_tile(job):
        nonlocal completed_tiles
        result = produce(job)
        if job.owned_ids:
            assert job.height_batch.is_file()
            completed_batches.append(len(job.owned_ids))
        completed_tiles += 1
        return result

    monkeypatch.setattr(dem, "verify_snapshot", record_check)
    monkeypatch.setattr(dem, "_build_tile_worker", finish_tile)
    monkeypatch.setattr(dem, "AHN_CHECK_GROUP_SIZE", 2)
    assert bouw_dem_tiles(
        tmp_path / "output", ahn_vrt_path=index, landuse_tiles=landuse_inputs, workers=1
    ).exists()
    assert sum(completed_batches) == 3
    assert checks == [(0, 0), (1, 2), (1, 4), (1, 4), (1, 4)]


def test_f6_preserves_diagnostics_of_reused_tile(tmp_path, landuse_inputs, monkeypatch):
    sheet = write_ahn(
        tmp_path / "M_01AA1.tif", np.full((64, 64), 1000, dtype="int16"), scale=0.01
    )
    vrt = create_vrt_file(tmp_path / "terrain.vrt", files=[sheet])
    index = migrate_vrt(
        vrt,
        tmp_path / "ahn.gti.gpkg",
        selection=None,
        generation=4,
        version_lut=ahn._version_lut,
    )
    tile = landuse_inputs[0]
    output = tmp_path / "output"
    options = dict(
        ahn_vrt_path=index,
        landuse_tiles=[tile],
        config=DemConfig(interpolation_max_distance_m=2),
        workers=1,
        building_workers=1,
    )
    clean = dem.bouw_dem_tiles(output, **options)
    core = dem._tile_paths(output, tile)
    diagnostics = core.diagnostics
    marker = diagnostics.with_name("diagnostics.json")
    height_table = output / "gebouwhoogten.gpkg"

    # The supported recovery state has verified tile products and a legacy
    # partial height table. The diagnostics marker also needs repair.
    heights = wgpd.read_file(height_table, layer="gebouwen")
    assert len(heights) >= 2 and heights.hoogte_m.eq(10.05).all()
    assert wgpd.read_file(diagnostics, layer="nodata").empty
    heights.iloc[:1].to_file(height_table.with_suffix(".resume.gpkg"), layer="gebouwen")
    height_table.unlink()
    for batch in (output / "gebouwhoogten_batches").glob("*.gpkg"):
        batch.unlink()
    marker.unlink()
    expected = diagnostics.read_bytes(), diagnostics.stat().st_mtime_ns

    original = tmp_path / "original.tif"
    prepare = dem._prepare_heights

    def replace_before_calculation(*args, **kwargs):
        sheet.replace(original)
        copy2(original, sheet)
        with rasterio.open(sheet, "r+") as changed:
            changed.write(np.full((64, 64), -9999, dtype="int16"), 1)
        return prepare(*args, **kwargs)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(dem, "_prepare_heights", replace_before_calculation)
            with pytest.raises(ValueError, match=r"AHN-bronbestand gewijzigd: .*\.tif"):
                dem.bouw_dem_tiles(output, **options)
        rejected_snapshot = diagnostics.read_bytes(), diagnostics.stat().st_mtime_ns
        rejected_marker = marker.exists()
        rejected_records = len(wgpd.read_file(diagnostics, layer="nodata"))
    finally:
        if original.exists():
            original.replace(sheet)

    assert verify_snapshot(index) == vrt
    assert dem.bouw_dem_tiles(output, **options) == clean
    assert wgpd.read_file(height_table, layer="gebouwen").hoogte_m.eq(10.05).all()
    with rasterio.open(clean) as result:
        assert result.read(1)[0, 0] * result.scales[0] == 10
    resumed_records = len(wgpd.read_file(diagnostics, layer="nodata"))
    print(
        f"diagnostiek gewijzigd bij afwijzing: {rejected_snapshot != expected}; "
        f"marker gepubliceerd: {rejected_marker}; "
        f"diagnoserijen voor/afgewezen/hervat: 0/{rejected_records}/{resumed_records}"
    )
    assert (rejected_snapshot == expected, rejected_marker, resumed_records) == (
        True,
        False,
        0,
    )
