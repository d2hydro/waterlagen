"""HydroDEM mosaics as GTI with NAP labels (#176, criteria 02-A to 02-D)."""

import json
import os
import shutil
from pathlib import Path

import geopandas as gpd
import numpy as np
import pyogrio
import pytest
import rasterio
from osgeo import gdal
from pyproj import CRS
from rasterio.transform import from_origin
from shapely.geometry import box

from test_dem import default_dem_workers, landuse_inputs, read, write_ahn  # noqa: F401
from waterlagen._production import _file_identity
from waterlagen.ahn import interpolate
from waterlagen.ahn import productie as ahn
from waterlagen.ahn.migratie import migrate_vrt
from waterlagen.raster import legenda
from waterlagen.raster.gti import MosaicTile, create_gti_file
from waterlagen.raster.hoogtestijl import (
    build_elevation_rat,
    configured_elevation_style,
)
from waterlagen.raster.legenda import build_palette_rat
from waterlagen.raster.vrt import (
    create_cog_file,
    create_vrt_file,
    validate_raster_attribute_table,
)
from wswo_lagen.dem import DemConfig, bouw_dem_tiles, exports, herkomst
from wswo_lagen.dem import productie as dem
from wswo_lagen.dem.exports import nap_label_path
from wswo_lagen.dem.productie import _tile_paths
from wswo_lagen.dem.workflow import _verify_products


def _tiles(run: Path, landuse_tiles: list[Path]) -> list[dem.DemTilePaths]:
    return [_tile_paths(run, tile) for tile in landuse_tiles]


def _vrt_reference(
    run: Path,
    folder: Path,
    landuse_tiles: list[Path],
    height_files: list[Path] | None = None,
) -> dict:
    """Rebuild both mosaics as before #176: BuildVRT, then RD + NAP and unit m."""
    paths = _tiles(run, landuse_tiles)
    folder.mkdir(parents=True, exist_ok=True)
    if height_files is None:
        height_files = [p.terrain for p in paths] + [p.buildings for p in paths]
    height = create_vrt_file(folder / "dem.vrt", files=height_files)
    with gdal.Open(str(height), gdal.GA_Update) as dataset:
        horizontal = CRS.from_wkt(dataset.GetProjection())
        dataset.SetProjection(exports._nap_height_crs(horizontal).to_wkt())
        dataset.GetRasterBand(1).SetUnitType("m")
    provenance = create_vrt_file(
        folder / "dem_bron.vrt", files=[p.provenance for p in paths]
    )
    return {"dem": height, "dem_bron": provenance}


def _metadata(dataset) -> tuple:
    return (
        dataset.shape,
        dataset.transform,
        CRS.from_wkt(dataset.crs.to_wkt()),
        dataset.dtypes,
        dataset.scales,
        dataset.offsets,
        dataset.units,
        dataset.descriptions,
    )


def _assert_same_mosaic(actual: Path, expected: Path) -> None:
    with rasterio.open(actual) as left, rasterio.open(expected) as right:
        assert _metadata(left) == _metadata(right)
        np.testing.assert_equal(left.nodata, right.nodata)
        np.testing.assert_array_equal(left.read(1), right.read(1))
        np.testing.assert_array_equal(left.read_masks(1), right.read_masks(1))


def _identities(paths) -> dict[Path, tuple[bytes, int]]:
    return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}


def _forbid_recalculation(monkeypatch) -> None:
    def forbid(*args, **kwargs):
        pytest.fail("Geldige tegels moeten worden hergebruikt")

    monkeypatch.setattr(interpolate, "interpolate_masked", forbid)
    monkeypatch.setattr(dem, "calculate_building_elevations", forbid)


@pytest.fixture
def floor_below_terrain(tmp_path, landuse_inputs):  # noqa: F811
    """A run where the floor level (1.95 m) lies below the terrain (2.10 m)."""
    data = np.full((64, 64), 190, dtype="int16")
    data[29:35, 29:35] = 210  # Terrain under the crossing building 1.
    data[31, 31] = -9999  # No terrain under part of that building.
    data[4, 31:34] = -9999  # Gap across a tile edge, filled by interpolation.
    data[40:64, 40:64] = -9999  # Beyond the interpolation distance: no height.
    data[45:64, 0:23] = -9999  # No donors: buildings 2 and 3 get no floor level.
    data[53:56, 9:15] = 100  # Original terrain under those buildings.
    source = write_ahn(tmp_path / "ahn.tif", data, scale=0.01)
    options = dict(
        ahn_vrt_path=source,
        landuse_tiles=landuse_inputs,
        config=DemConfig(interpolation_max_distance_m=3, building_offset_m=0.05),
    )
    run = tmp_path / "dem"
    bouw_dem_tiles(run, **options)
    return run, options


def test_02a_valid_floor_level_wins_even_when_lower(floor_below_terrain, tmp_path):
    """02-A: SORT_FIELD puts valid floor levels over terrain; NoData keeps the terrain."""
    run, options = floor_below_terrain
    height = read(run / "dem.gti.gpkg")
    code = read(run / "dem_bron.gti.gpkg")
    # Row/column of the 64 x 64 test grid -> (height in cm, provenance code).
    expected = {
        (30, 30): (195, herkomst.BUILDING),  # 2,10 m terrain, 1,95 m floor level.
        (31, 31): (195, herkomst.BUILDING),  # Floor level over missing terrain.
        (33, 30): (210, herkomst.EXTERNAL),  # Water inside the footprint: terrain.
        (4, 32): (190, herkomst.INTERPOLATED),  # Interpolated, no building.
        (50, 50): (-9999, 0),  # Missing in both layers.
        (54, 10): (100, herkomst.EXTERNAL),  # No floor level: terrain stays.
        (52, 10): (100, herkomst.INTERPOLATED),  # No floor level: interpolation.
    }
    actual = {cell: (int(height[cell]), int(code[cell])) for cell in expected}
    assert actual == expected
    # Same cells as the VRT route, where the later building tiles won.
    reference = _vrt_reference(run, tmp_path / "referentie", options["landuse_tiles"])
    for name in ("dem", "dem_bron"):
        _assert_same_mosaic(run / f"{name}.gti.gpkg", reference[name])
    for name in ("dem", "dem_bron"):
        np.testing.assert_array_equal(read(run / f"{name}.tif"), read(reference[name]))
    with rasterio.open(run / "dem.gti.gpkg") as mosaic:
        priorities = pyogrio.read_dataframe(run / "dem.gti.gpkg", read_geometry=False)
        labels = dict(zip(priorities.location, priorities.priority, strict=True))
        assert mosaic.driver == "GTI"
    assert {
        location.rsplit("/", 1)[-1]: priority for location, priority in labels.items()
    } == {"ahn_aangevuld.nap.vrt": 0, "gebouwhoogten.nap.vrt": 1}


@pytest.fixture
def mixed_ahn_run(tmp_path, landuse_inputs):  # noqa: F811
    """A production-like run on AHN4/5/6 sheets with the default output config."""
    data = np.full((64, 64), 100, dtype="int16")
    data[:, 28:48] = 200
    data[:, 48:] = 300
    data[4, 31:34] = -9999
    data[45:, :23] = -9999
    sheets = [
        write_ahn(tmp_path / "M_01AA1.tif", data[:, :28], scale=0.01),
        write_ahn(tmp_path / "AHN5_M_28_64.tif", data[:, 28:48], scale=0.01, x=28),
        write_ahn(tmp_path / "AHN6_2026_M_48_64.tif", data[:, 48:], scale=0.01, x=48),
    ]
    index = migrate_vrt(
        create_vrt_file(tmp_path / "terrain.vrt", files=sheets),
        tmp_path / "ahn.gti.gpkg",
        selection=None,
        generation=4,
        version_lut=ahn._version_lut,
    )
    options = dict(
        ahn_vrt_path=index,
        landuse_tiles=landuse_inputs,
        config=DemConfig(interpolation_max_distance_m=3),
    )
    run = tmp_path / "dem"
    bouw_dem_tiles(run, **options)
    return run, options


def test_02b_gti_and_cogs_equal_vrt_route_with_ahn5_ahn6_provenance(
    mixed_ahn_run, tmp_path
):
    """02-B: both GTIs and COGs equal the VRT route, incl. codes, colours, RAT, QML."""
    run, options = mixed_ahn_run
    reference = _vrt_reference(run, tmp_path / "referentie", options["landuse_tiles"])
    for name in ("dem", "dem_bron"):
        _assert_same_mosaic(run / f"{name}.gti.gpkg", reference[name])
    codes = read(run / "dem_bron.gti.gpkg")
    assert codes[2, [27, 28, 47, 48]].tolist() == [4, 5, 5, 6]

    # COGs as the VRT route made them, with the same RATs.
    style = configured_elevation_style()
    height_rat = build_elevation_rat(
        style, exports.elevation_bounds_m(reference["dem"])
    )
    expected = {
        "dem": create_cog_file(
            reference["dem"],
            tmp_path / "referentie" / "dem.tif",
            show_progress=False,
            overview_resampling="average",
            raster_attribute_table=height_rat,
        ),
        "dem_bron": create_cog_file(
            reference["dem_bron"],
            tmp_path / "referentie" / "dem_bron.tif",
            show_progress=False,
            raster_attribute_table=build_palette_rat(herkomst.PALETTE),
        ),
    }
    for name, wanted in expected.items():
        cog = run / f"{name}.tif"
        _assert_same_mosaic(cog, wanted)
        with gdal.Open(str(cog)) as actual, gdal.Open(str(wanted)) as reference_cog:
            band, wanted_band = actual.GetRasterBand(1), reference_cog.GetRasterBand(1)
            assert band.GetOverviewCount() == wanted_band.GetOverviewCount()
            for level in range(wanted_band.GetOverviewCount()):
                np.testing.assert_array_equal(
                    band.GetOverview(level).ReadAsArray(),
                    wanted_band.GetOverview(level).ReadAsArray(),
                )
    validate_raster_attribute_table(run / "dem.tif", height_rat, embedded=True)
    rat = build_palette_rat(herkomst.PALETTE)
    validate_raster_attribute_table(run / "dem_bron.tif", rat, embedded=True)
    validate_raster_attribute_table(run / "dem_bron.tif", rat)
    with rasterio.open(run / "dem_bron.tif") as provenance:
        assert {
            code: provenance.colormap(1)[code] for code in herkomst.COLORMAP
        } == herkomst.COLORMAP
    with rasterio.open(run / "dem_bron.gti.gpkg") as mosaic:
        assert {
            code: mosaic.colormap(1)[code] for code in herkomst.COLORMAP
        } == herkomst.COLORMAP
    assert (run / "dem.qml").is_file() and (run / "dem_float.qml").is_file()


@pytest.mark.parametrize(
    ("dtype", "scale", "offset", "nodata"),
    [("int16", 0.01, 1.75, -32768), ("float32", 1.0, 0.0, float("nan"))],
    ids=["int16-standaard", "float32-eigen-model"],
)
def test_02c_rd_nap_for_heights_rd_for_provenance_and_tiles_unchanged(
    tmp_path,
    landuse_inputs,  # noqa: F811
    dtype,
    scale,
    offset,
    nodata,
):
    """02-C: EPSG:7415 for dem.*, EPSG:28992 for dem_bron.* and the tiles."""
    data = np.full((64, 64), 210, dtype=dtype)
    data[0, 0] = nodata
    source = write_ahn(
        tmp_path / "eigen_dtm.tif", data, scale=scale, offset=offset, nodata=nodata
    )
    run = tmp_path / "dem"
    # Without interpolation the missing cell stays NoData in every product.
    bouw_dem_tiles(
        run,
        ahn_vrt_path=source,
        landuse_tiles=landuse_inputs,
        config=DemConfig(interpolation_max_distance_m=0),
    )

    for name in ("dem.gti.gpkg", "dem.tif", "dem_float.tif"):
        with rasterio.open(run / name) as raster:
            assert raster.crs.to_epsg() == 7415, name
            assert raster.units == ("m",)
    for name in ("dem.gti.gpkg", "dem.tif"):
        with rasterio.open(run / name) as raster:
            assert raster.dtypes == (dtype,)
            assert (raster.scales, raster.offsets) == ((scale,), (offset,))
            np.testing.assert_equal(raster.nodata, nodata)
            assert raster.read(1)[0, 1] == 210
            assert not raster.read_masks(1)[0, 0]
    with rasterio.open(run / "dem_float.tif") as raster:
        assert raster.dtypes == ("float32",)
        assert raster.read(1)[0, 1] == pytest.approx(210 * scale + offset)
    for name in ("dem_bron.gti.gpkg", "dem_bron.tif"):
        with rasterio.open(run / name) as raster:
            assert raster.crs.to_epsg() == 28992, name
    for paths in _tiles(run, landuse_inputs):
        for tile in paths.rasters:
            with rasterio.open(tile) as raster:
                assert raster.crs.to_epsg() == 28992
        for tile in (paths.terrain, paths.buildings):
            with rasterio.open(nap_label_path(tile)) as label:
                assert label.crs.to_epsg() == 7415
                assert label.units == ("m",)


def test_02c_dem_gti_assigns_rd_nap_without_warping(floor_below_terrain, tmp_path):
    """02-C: reading dem.gti.gpkg never warps; a GTI in RD + NAP on RD tiles does."""
    run, options = floor_below_terrain
    paths = _tiles(run, options["landuse_tiles"])

    def debug_messages(path: Path) -> tuple[list[str], np.ndarray]:
        messages: list[str] = []

        def collect(level, number, message):
            messages.append(message)

        gdal.PushErrorHandler(collect)
        try:
            with gdal.config_option("CPL_DEBUG", "ON"), gdal.Open(str(path)) as dataset:
                values = dataset.ReadAsArray()
        finally:
            gdal.PopErrorHandler()
        return messages, values

    messages, values = debug_messages(run / "dem.gti.gpkg")
    assert messages, "CPL_DEBUG levert geen meldingen; de controle zou niets zeggen"
    assert not [text for text in messages if "warp" in text.lower()]
    reference = _vrt_reference(run, tmp_path / "referentie", options["landuse_tiles"])
    np.testing.assert_array_equal(values, read(reference["dem"]))

    # Control: the same tiles in a GTI declared as RD + NAP are warped by GDAL.
    warped = tmp_path / "warp" / "dem.gti.gpkg"
    warped.parent.mkdir()
    create_gti_file(warped, [MosaicTile(p.terrain) for p in paths])
    layer = pyogrio.read_dataframe(warped)
    metadata = pyogrio.read_info(warped)["layer_metadata"]
    warped.unlink()
    pyogrio.write_dataframe(
        layer.set_crs(7415, allow_override=True),
        warped,
        layer="tegels",
        layer_metadata=metadata,
    )
    messages, _ = debug_messages(warped)
    assert [text for text in messages if "warp" in text.lower()]


def test_02d_moved_run_reads_identically_with_relative_labels(
    floor_below_terrain, tmp_path, monkeypatch
):
    """02-D / GTI-A: both GTIs read identically after the run folder moved."""
    run, options = floor_below_terrain
    before = {name: read(run / f"{name}.gti.gpkg") for name in ("dem", "dem_bron")}
    for paths in _tiles(run, options["landuse_tiles"]):
        for tile in (paths.terrain, paths.buildings):
            text = nap_label_path(tile).read_text(encoding="utf-8")
            assert f'relativeToVRT="1">{tile.name}</SourceFilename>' in text
            assert str(tile.parent) not in text and tile.parent.as_posix() not in text
    for name in ("dem", "dem_bron"):
        locations = pyogrio.read_dataframe(
            run / f"{name}.gti.gpkg", read_geometry=False
        ).location
        assert all(location.startswith("tiles/") for location in locations)

    copy = tmp_path / "verplaatst" / "dem"
    shutil.copytree(run, copy)
    run.rename(tmp_path / "onbereikbaar")
    elsewhere = tmp_path / "elders"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    for name, values in before.items():
        np.testing.assert_array_equal(read(copy / f"{name}.gti.gpkg"), values)
    _verify_products(copy, box(0, 0, 64, 64))


def _make_legacy_vrt_run(run: Path, landuse_tiles: list[Path], height_files=None):
    """Turn a run into its pre-#176 state: VRT mosaics and a VRT checkpoint."""
    paths = _tiles(run, landuse_tiles)
    for name in ("dem.gti.gpkg", "dem_bron.gti.gpkg"):
        (run / name).unlink()
    for p in paths:
        for tile in (p.terrain, p.buildings):
            nap_label_path(tile).unlink()
    # With height_files, the historic mosaic deviates as if GTI and VRT disagreed.
    reference = _vrt_reference(run, run, landuse_tiles, height_files)
    legacy = [
        run / name
        for name in (
            "dem.vrt",
            "dem_bron.vrt",
            "dem_bron.tif",
            "dem_bron.tif.aux.xml",
            "nodata.gpkg",
        )
    ]
    checkpoint = run / "dem_complete.json"
    previous = json.loads(checkpoint.read_text(encoding="utf-8"))
    previous["products"] = [_file_identity(path) for path in legacy]
    checkpoint.write_text(json.dumps(previous), encoding="utf-8")
    return reference


def test_02d_resume_of_vrt_run_adds_gti_and_reuses_tiles_and_cogs(
    floor_below_terrain, monkeypatch
):
    """02-D / GTI-B: resume keeps VRTs, reuses tiles and COGs, then reuses all."""
    run, options = floor_below_terrain
    reference = _make_legacy_vrt_run(run, options["landuse_tiles"])
    tiles = [path for p in _tiles(run, options["landuse_tiles"]) for path in p.files]
    reused = [
        *tiles,
        reference["dem"],
        reference["dem_bron"],
        *(
            run / name
            for name in (
                "dem.tif",
                "dem.tif.aux.xml",
                "dem_bron.tif",
                "dem_bron.tif.aux.xml",
                "dem_float.tif",
                "gebouwhoogten.gpkg",
                "nodata.gpkg",
            )
        ),
    ]
    before = _identities(reused)

    # Only opening and checking the run writes nothing.
    everything = [path for path in run.rglob("*") if path.is_file()]
    opened = _identities(everything)
    for name in ("dem.vrt", "dem_bron.vrt", "dem.tif", "dem_bron.tif"):
        read(run / name)
    assert _identities(everything) == opened

    _forbid_recalculation(monkeypatch)
    for module in (legenda, exports):
        monkeypatch.setattr(module, "create_cog_file", _forbid_cog)
    bouw_dem_tiles(run, **options)

    assert _identities(reused) == before
    for name in ("dem", "dem_bron"):
        _assert_same_mosaic(run / f"{name}.gti.gpkg", reference[name])
    _verify_products(run, box(0, 0, 64, 64))
    checkpoint = json.loads((run / "dem_complete.json").read_text(encoding="utf-8"))
    recorded = {Path(product["path"]).name for product in checkpoint["products"]}
    assert {"dem.gti.gpkg", "dem_bron.gti.gpkg", "ahn_aangevuld.nap.vrt"} <= recorded
    assert not list(run.glob(".*.gti.gpkg"))
    assert not list(run.glob("*.publish.*"))

    # A second, unchanged run reuses everything, including the new mosaics.
    products = [
        *dem._published_products(run, _tiles(run, options["landuse_tiles"])),
        *tiles,
        *(
            run / name
            for name in (
                "dem.tif",
                "dem.tif.aux.xml",
                "dem.qml",
                "dem_float.tif",
                "dem_float.qml",
                "gebouwhoogten.gpkg",
                "dem_complete.json",
            )
        ),
    ]
    after_resume = _identities(products)
    bouw_dem_tiles(run, **options)
    assert _identities(products) == after_resume


def _forbid_cog(*args, **kwargs):
    pytest.fail("Geldige COG's moeten worden hergebruikt")


def test_02d_resume_refuses_gti_that_differs_from_the_vrt(floor_below_terrain):
    """02-D: a GTI that differs from the historic VRT is reported, not published."""
    run, options = floor_below_terrain
    terrain_only = [p.terrain for p in _tiles(run, options["landuse_tiles"])]
    reference = _make_legacy_vrt_run(run, options["landuse_tiles"], terrain_only)
    kept_paths = [reference["dem"], reference["dem_bron"], run / "dem.tif"]
    kept = _identities(kept_paths)

    with pytest.raises(ValueError, match=r"dem\.gti\.gpkg wijkt af van de bestaande"):
        bouw_dem_tiles(run, **options)

    assert _identities(kept_paths) == kept
    assert not (run / "dem.gti.gpkg").exists()
    assert not list(run.glob("*.publish.gti.gpkg"))
    assert not list(run.glob(".*.gti.gpkg"))


def test_02d_missing_tile_at_publication_is_named_and_keeps_publication(
    floor_below_terrain, monkeypatch
):
    """02-D / GTI-C: a tile lost before publication is named; nothing is replaced."""
    run, options = floor_below_terrain
    paths = _tiles(run, options["landuse_tiles"])
    values = read(run / "dem.gti.gpkg")
    published = [run / "dem.gti.gpkg", run / "dem.tif", run / "dem_bron.gti.gpkg"]
    published += [nap_label_path(p.terrain) for p in paths]
    before = _identities(published)
    lost = paths[1].buildings
    create = dem._create_dem_gti

    def lose_tile(*args, **kwargs):
        lost.unlink()
        return create(*args, **kwargs)

    # Force a new publication by removing one NAP label.
    nap_label_path(paths[0].buildings).unlink()
    monkeypatch.setattr(dem, "_create_dem_gti", lose_tile)
    with pytest.raises(ValueError) as error:
        bouw_dem_tiles(run, **options)
    assert f"{lost}: ontbreekt" in str(error.value)
    assert _identities(published) == before

    # The existing resume rules restore the tile and the label.
    monkeypatch.setattr(dem, "_create_dem_gti", create)
    bouw_dem_tiles(run, **options)
    assert lost.is_file() and nap_label_path(paths[0].buildings).is_file()
    np.testing.assert_array_equal(read(run / "dem.gti.gpkg"), values)
    _verify_products(run, box(0, 0, 64, 64))


def test_02d_interrupted_publication_keeps_previous_cog_and_completes_later(
    floor_below_terrain, monkeypatch
):
    """02-D: an interrupted COG export keeps the old COG; the next run completes."""
    run, options = floor_below_terrain
    old_cog = _identities([run / "dem.tif"])
    values = read(run / "dem.tif")
    nap_label_path(_tiles(run, options["landuse_tiles"])[0].terrain).unlink()

    def interrupted(*args, **kwargs):
        raise RuntimeError("onderbroken COG-export")

    with monkeypatch.context() as patch:
        patch.setattr(legenda, "create_cog_file", interrupted)
        with pytest.raises(RuntimeError, match="onderbroken"):
            bouw_dem_tiles(run, **options)
    assert _identities([run / "dem.tif"]) == old_cog
    assert not (run / "dem_complete.json").exists()

    _forbid_recalculation(monkeypatch)
    bouw_dem_tiles(run, **options)
    assert (run / "dem_complete.json").is_file()
    np.testing.assert_array_equal(read(run / "dem.tif"), values)
    _verify_products(run, box(0, 0, 64, 64))


def test_pub12_f1_rejected_provenance_palette_keeps_previous_products(tmp_path):
    good_tile = tmp_path / "goed.tif"
    bad_tile = tmp_path / "fout.tif"
    for path in (good_tile, bad_tile):
        colors = dict(herkomst.COLORMAP)
        if path == bad_tile:
            colors[5] = (255, 0, 0, 255)
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            width=300,
            height=300,
            count=1,
            dtype="uint8",
            nodata=0,
            crs="EPSG:28992",
            transform=from_origin(0, 300, 1, 1),
        ) as raster:
            raster.write(np.full((300, 300), 5, dtype=np.uint8), 1)
            raster.write_colormap(1, colors)
    herkomst.publish_provenance(tmp_path, [good_tile])
    products = [
        tmp_path / f"dem_bron{suffix}"
        for suffix in (".gti.gpkg", ".tif", ".tif.aux.xml", ".qml")
    ]
    retained = [*products, good_tile, bad_tile]
    before = _identities(retained)

    with pytest.raises(ValueError, match="Kleurentabel wijkt af"):
        herkomst.publish_provenance(tmp_path, [bad_tile])

    assert _identities(retained) == before
    assert set(tmp_path.glob("dem_bron*")) == set(products)


def test_02d_no_stray_files_after_publication(floor_below_terrain):
    """02-D: publication leaves no temporary or staged mosaics behind."""
    run, _ = floor_below_terrain
    names = sorted(os.listdir(run))
    assert "dem.gti.gpkg" in names and "dem_bron.gti.gpkg" in names
    assert not [name for name in names if name.startswith(".") and "gti" in name]
    assert not [name for name in names if ".publish." in name]
    assert not [name for name in names if name.endswith(".vrt")]


def test_02b_single_tile_cogs_follow_the_cog_rule(tmp_path, monkeypatch):
    """GTI-03-F2: one tile with production overviews, as in an area within 5 km.

    ``dem.vrt`` always had two sources per tile (terrain and floor levels), so
    ``dem.tif`` is unchanged. ``dem_bron.vrt`` had one source per tile; with one
    tile the VRT route copied its overviews (factors 4..256). The GTI route
    computes them from the full resolution with nearest, as with more tiles.
    """
    from test_functioneel_landgebruik_gti import (
        _assert_overviews_equal,
        _cog_from_full_resolution,
    )
    from wswo_lagen.functioneel_landgebruik import landgebruik_berekenen as landuse
    from wswo_lagen.functioneel_landgebruik.gebouwen import ensure_building_index

    size, resolution = 256, 0.25
    buildings = gpd.GeoDataFrame(
        {"identificatie": ["1"], "code": [20], "source_code": [10]},
        geometry=[box(100.1, 100.1, 140.9, 130.9)],
        crs=28992,
    )
    buildings.to_file(tmp_path / "bag.gpkg", layer="pand")
    index = ensure_building_index(tmp_path / "bag.gpkg", tmp_path / "index.sqlite")
    ground = gpd.GeoDataFrame(
        {"code": [78], "source_code": [2]}, geometry=[box(0, 0, size, size)], crs=28992
    )
    monkeypatch.setattr(landuse, "_validate_sources_exist", lambda *args: None)
    monkeypatch.setattr(
        landuse, "_read_buitendijks_area", lambda *args: box(1e5, 1e5, 1e5 + 1, 1e5 + 1)
    )
    monkeypatch.setattr(
        landuse, "_prepare_priority_sources", lambda *a, **k: [ground, buildings]
    )
    tile = tmp_path / "landgebruik" / "t" / "functioneel_landgebruik.tif"
    landuse.bouw_functioneel_landgebruik(
        tile,
        bounds=(0, 0, size, size),
        resolution_m=resolution,
        gap_fill_distance_m=0,
        download_missing=False,
        building_index_path=index,
    )
    cells = int(size / resolution)
    heights = np.random.default_rng(1).integers(100, 400, (cells, cells))
    heights = heights.astype("int16")
    heights[200:260, 300:500] = -9999
    ahn_tile = tmp_path / "ahn.tif"
    with rasterio.open(
        ahn_tile,
        "w",
        driver="GTiff",
        height=cells,
        width=cells,
        count=1,
        dtype="int16",
        nodata=-9999,
        crs=28992,
        transform=rasterio.transform.from_origin(0, size, resolution, resolution),
    ) as output:
        output.write(heights, 1)
        output.scales = (0.01,)
    run = tmp_path / "dem"
    bouw_dem_tiles(
        run,
        ahn_vrt_path=ahn_tile,
        landuse_tiles=[tile],
        config=DemConfig(interpolation_max_distance_m=3),
    )
    [paths] = _tiles(run, [tile])
    with rasterio.open(paths.provenance) as stored:
        assert stored.overviews(1)[:2] == [4, 8]
    reference = _vrt_reference(run, tmp_path / "referentie", [tile])

    # dem.tif: two sources per tile, so the VRT route already followed the rule.
    height_rat = build_elevation_rat(
        configured_elevation_style(), exports.elevation_bounds_m(reference["dem"])
    )
    old_dem = create_cog_file(
        reference["dem"],
        tmp_path / "referentie" / "dem.tif",
        show_progress=False,
        overview_resampling="average",
        raster_attribute_table=height_rat,
    )
    _assert_same_mosaic(run / "dem.tif", old_dem)
    _assert_overviews_equal(run / "dem.tif", old_dem)

    # dem_bron.tif: same cells; overviews from the full resolution, nearest.
    old_provenance = create_cog_file(
        reference["dem_bron"],
        tmp_path / "referentie" / "dem_bron.tif",
        show_progress=False,
        raster_attribute_table=build_palette_rat(herkomst.PALETTE),
    )
    _assert_same_mosaic(run / "dem_bron.tif", old_provenance)
    _assert_same_mosaic(run / "dem_bron.gti.gpkg", reference["dem_bron"])
    with rasterio.open(run / "dem_bron.gti.gpkg") as mosaic:
        assert mosaic.overviews(1) == []
    with rasterio.open(run / "dem_bron.tif") as cog:
        assert cog.tags(ns="IMAGE_STRUCTURE")["OVERVIEW_RESAMPLING"] == "NEAREST"
    (tmp_path / "regel").mkdir()
    _assert_overviews_equal(
        run / "dem_bron.tif",
        _cog_from_full_resolution(
            run / "dem_bron.gti.gpkg", tmp_path / "regel" / "dem_bron.tif"
        ),
    )


def test_nap_label_temporary_name_is_shorter_than_the_tile_temporary(
    floor_below_terrain, monkeypatch
):
    """GTI-F1: the label fits wherever the tile itself could be written."""
    run, options = floor_below_terrain
    written = []
    translate = exports.gdal.Translate

    def record(destination, *args, **kwargs):
        written.append(Path(destination))
        return translate(destination, *args, **kwargs)

    monkeypatch.setattr(exports.gdal, "Translate", record)
    paths = _tiles(run, options["landuse_tiles"])
    for path in [p.terrain for p in paths] + [p.buildings for p in paths]:
        nap_label_path(path).unlink()
    exports._create_dem_gti(
        run / "dem.gti.gpkg",
        terrain=[p.terrain for p in paths],
        buildings=[p.buildings for p in paths],
    )
    assert len(written) == 2 * len(paths)
    for temporary in written:
        tile_temporary = min(
            (p.terrain.with_suffix(".tmp.tif") for p in paths),
            key=lambda t: len(t.name),
        )
        assert len(temporary.name) < len(tile_temporary.name)
        assert not temporary.exists()
