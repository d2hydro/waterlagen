import os
import xml.etree.ElementTree as ET
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from afwateringseenheden._coverage import _coverage_mask, _source_extent
from osgeo import gdal
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds
from shapely.geometry import box

from waterlagen._sources import SourcePreparation
from waterlagen.ahn import dekking, productie
from waterlagen.ahn.gti import IndexSheet, mosaic_grid, write_index
from waterlagen.datastore import DataStore
from waterlagen.raster.grid import RasterGrid

CRS = "EPSG:28992"


def _source(path: Path, *, x: float = 0) -> Path:
    data = np.ones((8, 8), dtype="int16")
    data[:, :2] = -999
    data[3:5, 4:6] = -999
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        count=1,
        width=8,
        height=8,
        dtype="int16",
        nodata=-999,
        crs=CRS,
        transform=from_origin(x, 8, 1, 1),
    ) as destination:
        destination.write(data, 1)
    return path


def _vrt(path: Path, sources: list[Path]) -> Path:
    gdal.BuildVRT(str(path), list(map(str, sources))).FlushCache()
    return path


def test_full_extent_includes_nodata_collar_and_internal_hole(tmp_path) -> None:
    vrt = _vrt(tmp_path / "test.vrt", [_source(tmp_path / "source.tif")])
    grid = RasterGrid.from_bounds((0, 0, 8, 8), resolution=1, crs=CRS)
    with rasterio.open(vrt) as source:
        coverage = _coverage_mask(source, grid)
    assert coverage.all()


def test_landsgrens_clips_source_tiles_and_reloads_changed_boundary(tmp_path) -> None:
    path = _source(tmp_path / "source.tif")
    boundary_path = tmp_path / "bestuurlijke.gpkg"
    geometry = box(-4, -4, 4, 12).difference(box(1, 3, 3, 5))
    gpd.GeoDataFrame(geometry=[geometry], crs=CRS).to_file(
        boundary_path, layer="landgebied"
    )
    grid = RasterGrid.from_bounds((-2, -2, 10, 10), resolution=1, crs=CRS)
    with rasterio.open(path) as source:
        coverage = _coverage_mask(source, grid, boundary_path)
    expected = np.zeros((12, 12), dtype=bool)
    expected[2:10, 2:6] = True
    expected[5:7, 3:5] = False
    np.testing.assert_array_equal(coverage, expected)

    previous = boundary_path.stat()
    gpd.GeoDataFrame(geometry=[box(20, 20, 30, 30)], crs=CRS).to_file(
        boundary_path, layer="landgebied"
    )
    os.utime(
        boundary_path,
        ns=(previous.st_atime_ns, previous.st_mtime_ns + 1_000_000_000),
    )
    with rasterio.open(path) as source:
        assert not _coverage_mask(source, grid, boundary_path).any()


def test_overlap_and_missing_tiles_are_unioned_on_target_grid(tmp_path) -> None:
    paths = [_source(tmp_path / f"{i}.tif", x=x) for i, x in enumerate([0, 6, 20])]
    vrt = _vrt(tmp_path / "test.vrt", paths)
    grid = RasterGrid.from_bounds((-2, -2, 30, 10), resolution=1, crs=CRS)
    with rasterio.open(vrt) as source:
        coverage = _coverage_mask(source, grid)
    expected = np.zeros((12, 32), dtype=bool)
    expected[2:10, 2:16] = True
    expected[2:10, 22:30] = True
    assert np.array_equal(coverage, expected)


@pytest.mark.parametrize("boundary", [box(-8, 0, 0, 8), box(-8, -8, 0, 0)])
def test_landsgrens_touching_only_the_grid_edge_has_no_coverage(
    tmp_path: Path, boundary
) -> None:
    path = _source(tmp_path / "source.tif")
    boundary_path = tmp_path / "bestuurlijke.gpkg"
    gpd.GeoDataFrame(geometry=[boundary], crs=CRS).to_file(
        boundary_path, layer="landgebied"
    )
    grid = RasterGrid.from_bounds((0, 0, 8, 8), resolution=1, crs=CRS)

    with rasterio.open(path) as source:
        coverage = _coverage_mask(source, grid, boundary_path)

    assert not coverage.any()


def test_cached_extents_are_invalidated_when_source_georeference_changes(
    tmp_path,
) -> None:
    path = _source(tmp_path / "source.tif")
    vrt = _vrt(tmp_path / "test.vrt", [path])
    grid = RasterGrid.from_bounds((0, 0, 8, 8), resolution=1, crs=CRS)
    with rasterio.open(vrt) as source:
        before = _coverage_mask(source, grid)
        misses = _source_extent.cache_info().misses
        assert np.array_equal(_coverage_mask(source, grid), before)
        assert _source_extent.cache_info().misses == misses
    previous = path.stat()
    with rasterio.open(path, "r+") as source:
        source.transform = from_origin(3, 8, 1, 1)
    os.utime(path, ns=(previous.st_atime_ns, previous.st_mtime_ns + 1_000_000_000))
    with rasterio.open(vrt) as source:
        after = _coverage_mask(source, grid)
    assert before[:, 2].all()
    assert not after[:, :3].any()
    assert after[:, 3:].all()
    assert _source_extent.cache_info().misses == misses + 1


def test_full_tiff_extent_ignores_vrt_crop_mapping_and_nodata_override(
    tmp_path,
) -> None:
    vrt = _vrt(tmp_path / "test.vrt", [_source(tmp_path / "source.tif")])
    tree = ET.parse(vrt)
    item = tree.find(".//ComplexSource")
    item.find("SrcRect").set("xOff", "2")
    item.find("SrcRect").set("xSize", "6")
    item.find("DstRect").set("xSize", "6")
    item.find("NODATA").text = "-123"
    tree.write(vrt)
    grid = RasterGrid.from_bounds((0, 0, 8, 8), resolution=1, crs=CRS)
    with rasterio.open(vrt) as source:
        coverage = _coverage_mask(source, grid)
    assert coverage.all()


def test_coverage_can_be_reprojected_to_a_shifted_target_grid(tmp_path) -> None:
    path = _source(tmp_path / "source.tif")
    with rasterio.open(path, "r+") as source:
        source.transform = from_origin(168000, 372000, 1, 1)
    bounds = transform_bounds(CRS, "EPSG:3857", 168000, 371992, 168008, 372000)
    grid = RasterGrid.from_bounds(bounds, resolution=1, crs="EPSG:3857")
    with rasterio.open(path) as source:
        coverage = _coverage_mask(source, grid)
    assert coverage.shape == (grid.height, grid.width)
    assert coverage.any()
    assert coverage.all()


def test_coverage_reads_metadata_only_even_for_all_nodata(
    tmp_path, monkeypatch
) -> None:
    from afwateringseenheden import _coverage

    path = _source(tmp_path / "empty.tif")
    with rasterio.open(path, "r+") as dataset:
        dataset.write(np.full((8, 8), -999, dtype="int16"), 1)
        dataset.write_mask(np.zeros((8, 8), dtype="uint8"))
    vrt = _vrt(tmp_path / "test.vrt", [path])
    grid = RasterGrid.from_bounds((-2, -2, 10, 10), resolution=2, crs=CRS)
    original_open = rasterio.open

    class MetadataOnly:
        def __enter__(self):
            self.dataset = original_open(path)
            self.driver = self.dataset.driver
            self.crs = self.dataset.crs
            self.bounds = self.dataset.bounds
            return self

        def __exit__(self, *args):
            self.dataset.close()

    with rasterio.open(vrt) as source:
        monkeypatch.setattr(_coverage.rasterio, "open", lambda *a, **kw: MetadataOnly())
        coverage = _coverage_mask(source, grid)
    expected = np.zeros((6, 6), dtype=bool)
    expected[1:5, 1:5] = True
    assert np.array_equal(coverage, expected)


@pytest.mark.parametrize("driver", ["VRT", "GTI"])
def test_nodata_at_source_edges_is_filled_but_gaps_between_extents_are_not(
    tmp_path, driver
) -> None:
    from afwateringseenheden.raster import _resample_dem

    paths = [_source(tmp_path / f"{i}.tif", x=x) for i, x in enumerate([0, 12])]
    if driver == "GTI":
        mosaic = tmp_path / "test.gti.gpkg"
        sheets = [
            IndexSheet.from_file(path, path.stem, path.stem, 4, opaque=False)
            for path in paths
        ]
        write_index(mosaic, sheets, mosaic_grid(sheets, CRS), sheets[0].band)
    else:
        mosaic = _vrt(tmp_path / "test.vrt", paths)
    grid = RasterGrid.from_bounds((-2, -2, 22, 10), resolution=2, crs=CRS)
    with rasterio.open(mosaic) as source:
        assert source.driver == driver
        coverage = _coverage_mask(source, grid)
        data = _resample_dem(source, grid, coverage)
    assert np.isfinite(data[coverage]).all()
    assert np.isnan(data[~coverage]).all()
    gap = data[1:5, 5:7]
    assert gap.size == 8 and np.isnan(gap).all()


def test_resampling_clears_values_on_excluded_source_boundary(tmp_path) -> None:
    from afwateringseenheden.raster import _resample_dem
    from rasterio.enums import Resampling
    from rasterio.warp import reproject

    # Een 1m-bron begint op x=3: precies het midden van een 2m-doelcel.
    path = _source(tmp_path / "source.tif", x=3)
    with rasterio.open(path, "r+") as source:
        source.write(np.full((8, 8), 7, dtype="int16"), 1)
    vrt = _vrt(tmp_path / "test.vrt", [path])
    grid = RasterGrid.from_bounds((0, -2, 14, 10), resolution=2, crs=CRS)
    with rasterio.open(vrt) as source:
        coverage = _coverage_mask(source, grid)
        unmasked = np.full(coverage.shape, np.nan)
        reproject(
            source=rasterio.band(source, 1),
            destination=unmasked,
            src_nodata=source.nodata,
            dst_transform=grid.transform,
            dst_crs=grid.crs,
            dst_nodata=np.nan,
            resampling=Resampling.bilinear,
        )
        assert (np.isfinite(unmasked) & ~coverage).any()
        data = _resample_dem(source, grid, coverage)

    assert np.isnan(data[~coverage]).all()
    assert np.isfinite(data[coverage]).all()
    valid_inside = np.isfinite(unmasked) & coverage
    np.testing.assert_array_equal(data[valid_inside], unmasked[valid_inside])


def test_gti_allows_a_rekentegel_outside_its_published_sheets(tmp_path) -> None:
    from afwateringseenheden.raster import _resample_dem

    path = _source(tmp_path / "M_01AA1.tif")
    mosaic = tmp_path / "test.gti.gpkg"
    sheets = [IndexSheet.from_file(path, path.stem, path.stem, 4, opaque=False)]
    write_index(mosaic, sheets, mosaic_grid(sheets, CRS), sheets[0].band)
    grid = RasterGrid.from_bounds((16, 0, 24, 8), resolution=2, crs=CRS)
    with rasterio.open(mosaic) as source:
        coverage = _coverage_mask(source, grid)
        data = _resample_dem(source, grid, coverage)
    assert not coverage.any()
    assert np.isnan(data).all()


def test_fixed_top_selection_keeps_unpublished_area_and_buffer_nodata(
    tmp_path, monkeypatch
) -> None:
    from afwateringseenheden.raster import _resample_dem

    store = DataStore(_env_file=(), data_dir=tmp_path)
    directory = store.ahn_tiles(4)
    directory.mkdir(parents=True)
    _source(directory / "M_01AA1.tif")
    _source(directory / "M_01AA3.tif", x=16)
    locations = {
        "M_01AA1": "0_0_8_8",
        "M_01AA3": "16_0_24_8",
        "M_01AA5": "32_0_40_8",
    }
    needed = {location: name for name, location in locations.items()}
    needed.update({"8_0_16_8": "M_01AA2", "24_0_32_8": "M_01AA4"})

    def publication(cache, product):
        names = locations if product == dekking.Product.AHN4_TOP else {}
        return dekking.Publication(
            dekking.time.time(),
            "",
            product,
            {name: f"https://example.invalid/{name}.TIF" for name in names},
            names,
        )

    sheet_grid = gpd.GeoDataFrame(
        {"tile_id": list(needed.values())},
        geometry=[
            dekking.tile_geometry(dekking.Product.AHN4_TOP, loc) for loc in needed
        ],
        crs=CRS,
    )
    monkeypatch.setattr(dekking, "_grid", lambda filename: sheet_grid)
    monkeypatch.setattr(dekking, "publication", publication)
    # M_01AA2 ligt in de kerntegel; M_01AA4 raakt alleen de buffer.
    search_area = box(0, 0, 32, 8)
    mosaic = productie.prepare_ahn(
        store,
        search_area,
        tmp_path / "ahn.gti.gpkg",
        SourcePreparation(offline=True),
        versions=(4,),
        publication_coverage=True,
    )
    grid = RasterGrid.from_bounds(search_area.bounds, resolution=1, crs=CRS)
    with rasterio.open(mosaic) as source:
        coverage = _coverage_mask(source, grid)
        data = _resample_dem(source, grid, coverage)
    assert np.isfinite(data[:, :8]).all()
    assert np.isnan(data[:, 8:16]).all()
    assert np.isfinite(data[:, 16:24]).all()
    assert np.isnan(data[:, 24:]).all()


@pytest.mark.parametrize("method", ["nearest", "bilinear", "average", "min", "max"])
def test_dem_methods_fill_only_covered_cells(tmp_path, method):
    from afwateringseenheden._resampling import _validate_dem_resampling
    from afwateringseenheden.raster import _resample_dem

    path = _source(tmp_path / "source.tif")
    boundary = tmp_path / "boundary.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 6, 8)], crs=CRS).to_file(
        boundary, layer="landgebied"
    )
    grid = RasterGrid.from_bounds((-2, -2, 10, 10), resolution=2, crs=CRS)
    with rasterio.open(path) as source:
        coverage = _coverage_mask(source, grid, boundary)
        data = _resample_dem(source, grid, coverage, _validate_dem_resampling(method))
    assert coverage.any()
    assert np.isfinite(data[coverage]).all()
    assert np.isnan(data[~coverage]).all()
    np.testing.assert_array_equal(data[coverage], 1)
