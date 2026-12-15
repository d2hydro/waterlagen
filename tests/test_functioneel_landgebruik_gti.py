"""GTI-03 (#177): land use, sources and building IDs as relocatable GTI mosaics."""

import json
import os
import shutil
import sqlite3
from concurrent.futures import Future
from contextlib import closing
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from osgeo import gdal
from shapely.geometry import box

from waterlagen.areas import area_from_bounds
from waterlagen.datastore import DataStore
from waterlagen.raster import legenda as rat_legenda
from waterlagen.raster import vrt as raster_vrt
from waterlagen.raster.gti import same_nodata
from waterlagen.raster.vrt import (
    create_cog_file,
    create_vrt_file,
    validate_raster_attribute_table,
)
from wswo_lagen.dem.inputs import validate_landuse_run
from wswo_lagen.functioneel_landgebruik import FunctioneelLandgebruikSources
from wswo_lagen.functioneel_landgebruik import landgebruik_berekenen as landuse
from wswo_lagen.functioneel_landgebruik import parallel
from wswo_lagen.functioneel_landgebruik import productie
from wswo_lagen.functioneel_landgebruik.gebouwen import building_paths
from wswo_lagen.functioneel_landgebruik.legenda import (
    _build_raster_attribute_table,
    create_landuse_cog,
)

AREA = area_from_bounds((0, 0, 64, 64))
NAMES = list(productie.MOZAIEKEN)
COGS = ("functioneel_landgebruik.tif", "functioneel_landgebruik_bronnen.tif")
# Above UInt16 and Int32: only a full UInt32 keeps this building ID.
LARGE_ID = 4_000_000_000
# Tile ID: bounds, column and row of the production grid.
GRID = {
    "t00": ((0, 0, 32, 32), 0, 1),
    "t01": ((32, 0, 64, 32), 1, 1),
    "t10": ((0, 32, 32, 64), 0, 0),
    "t11": ((32, 32, 64, 64), 1, 0),
}


class _InlineExecutor:
    """Run tile jobs in this process, so the synthetic sources apply."""

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def submit(self, function, *args):
        future: Future = Future()
        try:
            future.set_result(function(*args))
        except Exception as error:  # noqa: BLE001 - reported through the future
            future.set_exception(error)
        return future


@pytest.fixture
def produce(tmp_path, monkeypatch):
    """Run the real production on four 32 m tiles with synthetic sources.

    Building ``...01`` crosses the junction of all four tiles and gets ID
    4,000,000,000. Water overwrites part of it; ground fills the rest.
    """
    store = DataStore(
        _env_file=(),
        data_dir=tmp_path / "data",
        source_data_dir=tmp_path / "source",
        processed_data_dir=tmp_path / "processed",
    )
    sources = FunctioneelLandgebruikSources.from_datastore(store)
    buildings = gpd.GeoDataFrame(
        {
            "identificatie": ["0000000000000001", "0000000000000002"],
            "code": [20, 20],
            "source_code": [10, 10],
        },
        geometry=[box(29.1, 29.1, 34.9, 34.9), box(8.1, 8.1, 11.9, 11.9)],
        crs=28992,
    )
    sources.bag_gpkg.parent.mkdir(parents=True, exist_ok=True)
    buildings.to_file(sources.bag_gpkg, layer="pand")
    gpd.GeoDataFrame(
        {"pand_identificatie": buildings["identificatie"]},
        geometry=buildings.representative_point(),
        crs=buildings.crs,
    ).to_file(sources.bag_gpkg, layer="verblijfsobject")
    sources.bgt_gpkg.parent.mkdir(parents=True, exist_ok=True)
    sources.bgt_gpkg.touch()
    ground = gpd.GeoDataFrame(
        {"code": [78], "source_code": [2]}, geometry=[box(0, 0, 64, 64)], crs=28992
    )
    water = gpd.GeoDataFrame(
        {"code": [100], "source_code": [12]}, geometry=[box(30, 30, 31, 31)], crs=28992
    )
    boundary = tmp_path / "landgebied.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 64, 64)], crs=28992).to_file(
        boundary, layer="landgebied"
    )

    monkeypatch.setattr(productie, "RESOLUTION_M", 1.0)
    monkeypatch.setattr(productie, "GAP_FILL_DISTANCE_M", 0.0)
    monkeypatch.setattr(productie, "CONTROLE_OPSLAAN", False)
    monkeypatch.setattr(productie, "resolve_area", lambda *args: AREA)
    monkeypatch.setattr(productie, "ensure_land_boundary", lambda *args: boundary)
    monkeypatch.setattr(productie, "prepare_sources", lambda *args, **kwargs: sources)
    read_info = productie.pyogrio.read_info

    def bgt_info(*args, **kwargs):
        if str(kwargs.get("layer", "")).startswith("bgt_"):
            return {"fields": ["bgt-status", "eindRegistratie", "objectEindTijd"]}
        return read_info(*args, **kwargs)

    monkeypatch.setattr(productie.pyogrio, "read_info", bgt_info)

    def grid(*, target_path, **kwargs):
        if not target_path.exists():
            bounds = [value[0] for value in GRID.values()]
            gpd.GeoDataFrame(
                {
                    "tile_id": list(GRID),
                    "column": [value[1] for value in GRID.values()],
                    "row": [value[2] for value in GRID.values()],
                    "xmin": [b[0] for b in bounds],
                    "ymin": [b[1] for b in bounds],
                    "xmax": [b[2] for b in bounds],
                    "ymax": [b[3] for b in bounds],
                },
                geometry=[box(*b) for b in bounds],
                crs=28992,
            ).to_file(target_path, layer="tiles")
        return target_path

    monkeypatch.setattr(productie, "build_tiles", grid)
    monkeypatch.setattr(parallel, "ProcessPoolExecutor", _InlineExecutor)
    monkeypatch.setattr(parallel, "_prepare_sources_once", lambda *a, **k: None)
    building_index = parallel.ensure_building_index

    def large_ids(*args, **kwargs):
        index = building_index(*args, **kwargs)
        with closing(sqlite3.connect(index)) as connection:
            connection.execute(
                "UPDATE gebouwen SET gebouw_id = ? WHERE identificatie = ? AND gebouw_id != ?",
                (LARGE_ID, "0000000000000001", LARGE_ID),
            )
            connection.commit()
        return index

    monkeypatch.setattr(productie, "ensure_building_index", large_ids)
    monkeypatch.setattr(parallel, "ensure_building_index", large_ids)
    monkeypatch.setattr(landuse, "_validate_sources_exist", lambda *args: None)
    monkeypatch.setattr(
        landuse, "_read_buitendijks_area", lambda *args: box(100, 100, 101, 101)
    )
    monkeypatch.setattr(
        landuse,
        "_prepare_priority_sources",
        lambda *args, **kwargs: [ground, buildings, water],
    )

    def run(**options) -> Path:
        return productie.main(
            store, area=AREA, workers=1, run_id="proef", offline=True, **options
        ).parent

    return run


def _tiles(run: Path) -> list[Path]:
    return [run / "tiles" / tile_id / "functioneel_landgebruik.tif" for tile_id in GRID]


def _companions(tile: Path) -> dict[str, Path]:
    return {name: companion(tile) for name, companion in productie.MOZAIEKEN.items()}


def _tile_files(run: Path) -> list[Path]:
    return [
        path
        for tile in _tiles(run)
        for path in (*_companions(tile).values(), building_paths(tile)[1])
    ]


def _reference_vrt(path: Path, files: list[Path]) -> Path:
    """Build a mosaic as the VRT route did, as under GDAL 3.13.

    GDAL 3.13 copies the band description of the first tile into the VRT;
    3.12 drops it. The tiles name their band on purpose (``Landgebruik``,
    ``Bron:laag``), so the expected product keeps it in both versions.
    Declare it afterwards, as the GTI-01 reference does for the unit.
    """
    create_vrt_file(path, files=files)
    with rasterio.open(files[0]) as first:
        description = first.descriptions[0]
    with gdal.Open(str(path), gdal.GA_Update) as dataset:
        band = dataset.GetRasterBand(1)
        if description and not band.GetDescription():
            band.SetDescription(description)
    return path


def _vrt_reference(run: Path, target: Path) -> dict[str, Path]:
    """Publish the run as the VRT route before #177 did, in a separate folder."""
    target.mkdir()
    mosaics = {}
    for name in NAMES:
        mosaics[name] = _reference_vrt(
            target / f"{name}.vrt",
            files=[_companions(tile)[name] for tile in _tiles(run)],
        )
    tif = target / "functioneel_landgebruik.tif"
    style = shutil.copy2(run / "functioneel_landgebruik.qml", target / "x.qml")
    create_landuse_cog(mosaics["functioneel_landgebruik"], tif, Path(style))
    create_cog_file(
        mosaics["functioneel_landgebruik_bronnen"],
        target / "functioneel_landgebruik_bronnen.tif",
        show_progress=False,
    )
    return mosaics


def _metadata(dataset) -> tuple:
    colormap = None
    try:
        colormap = dataset.colormap(1)
    except ValueError:
        pass
    return (
        dataset.shape,
        dataset.transform,
        dataset.crs,
        dataset.dtypes,
        dataset.scales,
        dataset.offsets,
        dataset.units,
        dataset.descriptions,
        colormap,
        [dataset.overviews(1)],
    )


def _assert_same_raster(actual: Path, expected: Path) -> None:
    with rasterio.open(actual) as left, rasterio.open(expected) as right:
        assert _metadata(left) == _metadata(right)
        assert same_nodata(left.nodata, right.nodata)
        np.testing.assert_array_equal(left.read(1), right.read(1))
        for factor in left.overviews(1):
            shape = (left.height // factor, left.width // factor)
            np.testing.assert_array_equal(
                left.read(1, out_shape=shape), right.read(1, out_shape=shape)
            )


def _identities(paths) -> dict[Path, tuple[bytes, int]]:
    return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}


def _forbid(*args, **kwargs):
    pytest.fail("Geldige tegels en COG's moeten worden hergebruikt")


def _read(path: Path) -> np.ndarray:
    with rasterio.open(path) as dataset:
        return dataset.read(1)


def _cell(path: Path, x: float, y: float):
    with rasterio.open(path) as dataset:
        row, column = dataset.index(x, y)
        return dataset.read(1)[row, column]


def test_03a_all_mosaics_and_cogs_equal_the_vrt_route(produce, tmp_path):
    """03-A: per cell class, source and ID, also across tile edges."""
    run = produce()
    reference = _vrt_reference(run, tmp_path / "vrt")

    for name in NAMES:
        index = run / f"{name}.gti.gpkg"
        with rasterio.open(index) as mosaic:
            assert mosaic.driver == "GTI"
        _assert_same_raster(index, reference[name])
    for name in COGS:
        _assert_same_raster(run / name, tmp_path / "vrt" / name)

    landuse_gti, sources_gti, ids_gti = (run / f"{name}.gti.gpkg" for name in NAMES)
    # The building at the four-tile junction keeps one ID in every tile.
    for x, y in ((29.5, 29.5), (34.5, 29.5), (29.5, 34.5), (34.5, 34.5)):
        assert (_cell(landuse_gti, x, y), _cell(sources_gti, x, y)) == (20, 10)
        assert _cell(ids_gti, x, y) == LARGE_ID
    # Water overwrites the building, ground has no building.
    assert (_cell(landuse_gti, 30.5, 30.5), _cell(sources_gti, 30.5, 30.5)) == (100, 12)
    assert _cell(ids_gti, 30.5, 30.5) == 0
    assert (_cell(landuse_gti, 50.5, 50.5), _cell(sources_gti, 50.5, 50.5)) == (78, 2)
    assert _cell(ids_gti, 50.5, 50.5) == 0
    assert set(np.unique(_read(ids_gti))) == {0, 2, LARGE_ID}


def test_03b_uint32_ids_legend_rat_colours_and_style(produce, tmp_path):
    """03-B: UInt32 with NoData 0, legend, source table, colours, RAT and QML."""
    run = produce()
    with rasterio.open(run / "functioneel_landgebruik_gebouw_ids.gti.gpkg") as ids:
        assert (ids.dtypes[0], ids.nodata, ids.crs.to_epsg()) == ("uint32", 0, 28992)
        assert ids.read(1).max() == LARGE_ID
    assert not (run / "functioneel_landgebruik_gebouw_ids.tif").exists()

    for name in NAMES:
        with rasterio.open(run / f"{name}.gti.gpkg") as mosaic:
            assert mosaic.crs.to_epsg() == 28992
            assert mosaic.res == (1.0, 1.0)
    # The band names of the tiles, in every GDAL version (GTI-03-F1).
    descriptions = {
        "functioneel_landgebruik.gti.gpkg": ("Landgebruik",),
        "functioneel_landgebruik.tif": ("Landgebruik",),
        "functioneel_landgebruik_bronnen.gti.gpkg": ("Bron:laag",),
        "functioneel_landgebruik_bronnen.tif": ("Bron:laag",),
        "functioneel_landgebruik_gebouw_ids.gti.gpkg": (None,),
    }
    for name, expected in descriptions.items():
        with rasterio.open(run / name) as dataset:
            assert dataset.descriptions == expected, name
    tif = run / "functioneel_landgebruik.tif"
    rat = _build_raster_attribute_table(run / "functioneel_landgebruik.qml")
    validate_raster_attribute_table(tif, rat, embedded=True)
    validate_raster_attribute_table(tif, rat)
    with (
        rasterio.open(tif) as cog,
        rasterio.open(run / "functioneel_landgebruik.gti.gpkg") as mosaic,
        rasterio.open(_tiles(run)[0]) as tile,
    ):
        assert cog.colormap(1) == mosaic.colormap(1) == tile.colormap(1)
        assert (cog.dtypes[0], cog.nodata) == ("uint8", 0)
    with rasterio.open(run / "functioneel_landgebruik_bronnen.tif") as cog:
        assert (cog.dtypes[0], cog.nodata, cog.crs.to_epsg()) == ("uint8", 0, 28992)
    legend = json.loads(
        (run / "functioneel_landgebruik_bronnen.json").read_text(encoding="utf-8")
    )
    assert legend["10"]["source_layer"] and legend["12"]["source_layer"]
    assert (run / "functioneel_landgebruik.qml").is_file()


def test_03c_moved_run_reads_identically(produce, tmp_path):
    """03-C / GTI-A: all three mosaics refer to the tiles relative to the run."""
    run = produce()
    expected = {}
    for name in NAMES:
        index = run / f"{name}.gti.gpkg"
        locations = gpd.read_file(index, layer="tegels")["location"]
        assert all(location.startswith("tiles/") for location in locations)
        expected[name] = _read(index)
    assert not list(run.glob("*.vrt"))

    moved = tmp_path / "elders" / "proef"
    shutil.copytree(run, moved)
    run.rename(run.with_name("weg"))
    os.chdir(tmp_path)
    for name in NAMES:
        with rasterio.open(moved / f"{name}.gti.gpkg") as mosaic:
            np.testing.assert_array_equal(mosaic.read(1), expected[name])


def test_03d_dem_uses_the_land_use_tiles_directly(produce):
    """03-D: HydroDEM reads tiles and companions; no mosaic is needed."""
    run = produce()
    for name in NAMES:
        (run / f"{name}.gti.gpkg").unlink()
    selected = validate_landuse_run(run, AREA, 5.0)
    assert selected.paths == _tiles(run)


def _make_vrt_run(run: Path) -> dict[str, Path]:
    """Turn a finished run into the layout before #177: VRTs, no GTIs."""
    mosaics = {}
    for name in NAMES:
        (run / f"{name}.gti.gpkg").unlink()
        mosaics[name] = _reference_vrt(
            run / f"{name}.vrt",
            files=[_companions(tile)[name] for tile in _tiles(run)],
        )
    return mosaics


def test_03c_resume_of_vrt_run_keeps_vrts_and_reuses_tiles_and_cogs(
    produce, monkeypatch
):
    """GTI-B: opening writes nothing; resume adds GTIs and reuses everything."""
    run = produce()
    vrts = _make_vrt_run(run)
    reused = [*_tile_files(run), *vrts.values(), *(run / name for name in COGS)]
    before = _identities(reused)

    # Only opening, or starting without --resume, writes nothing.
    everything = [path for path in run.rglob("*") if path.is_file()]
    opened = _identities(everything)
    for path in (*vrts.values(), *(run / name for name in COGS)):
        with rasterio.open(path) as dataset:
            dataset.read(1)
    with pytest.raises(ValueError, match="bestaat al"):
        produce()
    assert _identities(everything) == opened
    assert not list(run.glob("*.gti.gpkg"))

    monkeypatch.setattr(parallel, "bouw_functioneel_landgebruik", _forbid)
    monkeypatch.setattr(raster_vrt.gdal, "Translate", _forbid)
    produce(resume=True)

    assert _identities(reused) == before
    for name in NAMES:
        _assert_same_raster(run / f"{name}.gti.gpkg", vrts[name])
    assert not list(run.glob(".*.gti.gpkg"))
    assert not list(run.glob("*.publish.*"))
    status = json.loads((run / "status.json").read_text(encoding="utf-8"))
    assert status["stage"] == "Voltooid"

    # Resuming again changes no tile, mosaic or COG.
    products = [*reused, *(run / f"{name}.gti.gpkg" for name in NAMES)]
    after = _identities(products)
    produce(resume=True)
    assert _identities(products) == after


def test_03c_missing_building_id_tile_is_named_and_keeps_publication(produce):
    """GTI-C: two valid GeoTIFFs, one lost ID tile: named, nothing published."""
    run = produce()
    published = [
        *(run / f"{name}.gti.gpkg" for name in NAMES),
        *(run / name for name in COGS),
        run / "functioneel_landgebruik.tif.aux.xml",
    ]
    before = _identities(published)
    values = {name: _read(run / f"{name}.gti.gpkg") for name in NAMES}
    lost = building_paths(_tiles(run)[1])[0]
    lost.unlink()

    with pytest.raises(ValueError, match="Gebouwbestanden ontbreken") as error:
        produce(resume=True)
    message = str(error.value)
    assert lost.name in message
    assert f"Verwijder de tegelmap {lost.parent} en hervat" in message
    assert _identities(published) == before
    status = json.loads((run / "status.json").read_text(encoding="utf-8"))
    assert status["stage"] == "Mislukt"

    # Resuming again reports the same tile and still publishes nothing.
    with pytest.raises(ValueError, match="Gebouwbestanden ontbreken"):
        produce(resume=True)
    assert _identities(published) == before

    # Removing the tile folder lets the next resume rebuild only that tile.
    shutil.rmtree(lost.parent)
    produce(resume=True)
    assert lost.is_file()
    for name in NAMES:
        np.testing.assert_array_equal(_read(run / f"{name}.gti.gpkg"), values[name])
    for name in COGS:
        assert _identities([run / name]) == {run / name: before[run / name]}
        np.testing.assert_array_equal(
            _read(run / name), values[name.removesuffix(".tif")]
        )


def test_03c_invalid_tile_at_publication_is_named_and_keeps_publication(
    produce, monkeypatch
):
    """GTI-C: a tile that fails the mosaic check stops the whole publication."""
    run = produce()
    published = [
        *(run / f"{name}.gti.gpkg" for name in NAMES),
        *(run / name for name in COGS),
    ]
    before = _identities(published)
    lost = building_paths(_tiles(run)[2])[0]
    tiles = parallel.bouw_functioneel_landgebruik_tiles

    def lose_after_check(*args, **kwargs):
        result = tiles(*args, **kwargs)
        lost.unlink()
        return result

    monkeypatch.setattr(
        productie, "bouw_functioneel_landgebruik_tiles", lose_after_check
    )
    with pytest.raises(ValueError, match="niet gepubliceerd") as error:
        produce(resume=True)
    assert f"{lost}: ontbreekt" in str(error.value)
    assert _identities(published) == before
    assert not list(run.glob("*.publish.*"))
    assert not list(run.glob(".*.gti.gpkg"))


def test_03c_failed_cog_keeps_previous_publication_and_completes_later(
    produce, monkeypatch
):
    """GTI-C: a failed export keeps the previous mosaics and COGs."""
    run = produce()
    published = [
        *(run / f"{name}.gti.gpkg" for name in NAMES),
        *(run / name for name in COGS),
    ]
    before = _identities(published)
    published.append(run / "functioneel_landgebruik.tif.aux.xml")
    before = _identities(published)
    values = {name: _read(run / f"{name}.gti.gpkg") for name in NAMES}
    export = rat_legenda.create_cog_file

    def broken(*args, **kwargs):
        raise RuntimeError("schijf vol")

    monkeypatch.setattr(rat_legenda, "create_cog_file", broken)
    with pytest.raises(RuntimeError, match="schijf vol"):
        produce(overwrite=True)
    assert _identities(published) == before
    assert not list(run.glob("*.publish.*"))
    assert not list(run.glob(".*.gti.gpkg"))
    status = json.loads((run / "status.json").read_text(encoding="utf-8"))
    assert status["stage"] == "Mislukt"

    monkeypatch.setattr(rat_legenda, "create_cog_file", export)
    produce(resume=True)
    for name in NAMES:
        np.testing.assert_array_equal(_read(run / f"{name}.gti.gpkg"), values[name])
    status = json.loads((run / "status.json").read_text(encoding="utf-8"))
    assert status["stage"] == "Voltooid"


def test_03c_second_unchanged_run_keeps_all_products(produce):
    """GTI-D: a second, unchanged run changes no tile, mosaic or COG."""
    run = produce()
    products = [
        *_tile_files(run),
        *(run / f"{name}.gti.gpkg" for name in NAMES),
        *(run / name for name in COGS),
    ]
    before = _identities(products)
    produce(resume=True)
    assert _identities(products) == before
    assert not list(run.glob("*.publish.*"))
    assert not list(run.glob(".*.gti.gpkg"))


def _cog_from_full_resolution(mosaic: Path, target: Path) -> Path:
    """Apply the COG rule to the full-resolution cells only, without overviews."""
    with rasterio.open(mosaic) as source:
        profile = source.profile | {"driver": "GTiff", "tiled": False}
        plain = target.with_suffix(".plain.tif")
        with rasterio.open(plain, "w", **profile) as copy:
            copy.write(source.read(1), 1)
            try:
                copy.write_colormap(1, source.colormap(1))
            except ValueError:
                pass
    return create_cog_file(plain, target, show_progress=False)


def _assert_overviews_equal(actual: Path, expected: Path) -> None:
    with gdal.Open(str(actual)) as left, gdal.Open(str(expected)) as right:
        band, wanted = left.GetRasterBand(1), right.GetRasterBand(1)
        assert band.GetOverviewCount() == wanted.GetOverviewCount() > 0
        for level in range(wanted.GetOverviewCount()):
            np.testing.assert_array_equal(
                band.GetOverview(level).ReadAsArray(),
                wanted.GetOverview(level).ReadAsArray(),
            )


def test_03a_single_tile_cogs_compute_overviews_from_full_resolution(
    produce, tmp_path, monkeypatch
):
    """GTI-03-F2: one tile with production overviews, as in an area within 5 km.

    With one tile the VRT route copied that tile's overviews (land use with
    mode, factors 4..256); with more tiles it computed them from the full
    resolution. The GTI route always follows the rule of the COG export:
    overviews from the full resolution, nearest for classes and sources.
    """
    monkeypatch.setitem(globals(), "GRID", {"t00": ((0, 0, 32, 32), 0, 0)})
    monkeypatch.setattr(productie, "RESOLUTION_M", 1 / 32)
    run = produce()
    [tile] = _tiles(run)
    with rasterio.open(tile) as stored:
        assert stored.shape == (1024, 1024)
        assert stored.overviews(1)[:2] == [4, 8]
    reference = _vrt_reference(run, tmp_path / "vrt")

    (tmp_path / "regel").mkdir()
    for name in COGS:
        cog = run / name
        mosaic = run / name.replace(".tif", ".gti.gpkg")
        old = reference[name.removesuffix(".tif")]
        # Same cells as the VRT route; the mosaic itself offers no tile overviews.
        for current, previous in ((mosaic, old), (cog, tmp_path / "vrt" / name)):
            with rasterio.open(current) as left, rasterio.open(previous) as right:
                assert _metadata(left)[:9] == _metadata(right)[:9]
                np.testing.assert_array_equal(left.read(1), right.read(1))
        with rasterio.open(mosaic) as current:
            assert current.overviews(1) == []
        with rasterio.open(cog) as actual:
            assert actual.tags(ns="IMAGE_STRUCTURE")["OVERVIEW_RESAMPLING"] == "NEAREST"
        _assert_overviews_equal(
            cog, _cog_from_full_resolution(mosaic, tmp_path / "regel" / name)
        )


def test_publication_paths_are_not_longer_than_tile_paths(produce, monkeypatch):
    """GTI-F1: the mosaics fit wherever the tiles fit, as with the VRT route.

    A production tile file is ``tiles/<27-character ID>/<name>``; every index
    written in the run folder, temporary or staged, must be shorter.
    """
    from waterlagen.raster import gti

    tile_path = "tiles/111400_515200_111500_515300/functioneel_landgebruik_bronnen.tif"
    written = []
    write = gti.pyogrio.write_dataframe

    def record(frame, path, *args, **kwargs):
        written.append(Path(path))
        return write(frame, path, *args, **kwargs)

    monkeypatch.setattr(gti.pyogrio, "write_dataframe", record)
    run = produce()
    published = [
        run / f"{name}{suffix}"
        for name in NAMES
        for suffix in (".gti.gpkg", ".publish.gti.gpkg")
    ]
    indexes = [path for path in written if path.name.endswith(".gti.gpkg")]
    relative = [path.relative_to(run).as_posix() for path in [*indexes, *published]]
    assert len(indexes) == len(NAMES)
    assert max(len(path) for path in relative) < len(tile_path)
