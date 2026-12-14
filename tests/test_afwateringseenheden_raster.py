import json
from hashlib import sha256
from pathlib import Path
from shutil import copy2

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from afwateringseenheden import (
    Brandlaag,
    BrandlagenConfig,
    prepare_watersysteem_rasters,
)
from afwateringseenheden import raster as raster_module
from afwateringseenheden import tiles as drainage_tiles
from afwateringseenheden._coverage import _file_version
from osgeo import gdal
from rasterio.transform import from_origin
from shapely.geometry import LineString, box

from waterlagen.ahn import productie as ahn
from waterlagen.ahn.gti import verify_snapshot
from waterlagen.ahn.migratie import migrate_vrt
from waterlagen.raster.tiles import Tile
from waterlagen.settings import settings

CRS = settings.crs
NODATA = -32768


def test_prepare_rasters_verifies_pinned_gti(source_paths, tmp_path, monkeypatch):
    vrt, watersysteem = source_paths
    index = migrate_vrt(
        vrt,
        tmp_path / "ahn.gti.gpkg",
        selection=None,
        generation=4,
        version_lut=ahn._version_lut,
    )
    assert verify_snapshot(index) == vrt
    resample = raster_module._resample_dem

    def resample_gti(source, *args):
        assert source.driver == "GTI"
        return resample(source, *args)

    monkeypatch.setattr(raster_module, "_resample_dem", resample_gti)
    options = dict(
        ahn_vrt_path=index, watersysteem_path=watersysteem, output_dir=tmp_path / "out"
    )
    assert prepare_watersysteem_rasters(
        box(0, 0, 8, 8), burn_depth_m=0, **options
    ).dem_path.is_file()
    overview = vrt.with_suffix(".tif.ovr")
    overview.write_bytes(b"new overview")
    with pytest.raises(ValueError, match=r"AHN-bronbestand gewijzigd: .*\.ovr"):
        prepare_watersysteem_rasters(box(0, 0, 8, 8), burn_depth_m=0, **options)


@pytest.mark.parametrize("boundary_crs", [CRS, "EPSG:3857"])
def test_landsgrens_fills_dutch_cells_only_and_invalidates_unmasked_cache(
    source_paths, tmp_path, monkeypatch, boundary_crs
) -> None:
    ahn_vrt_path, watersysteem_path = source_paths
    landsgrens_path = tmp_path / "bestuurlijke.gpkg"
    boundary = gpd.GeoDataFrame(geometry=[box(0, 0, 4, 8)], crs=CRS)
    boundary.to_crs(boundary_crs).to_file(landsgrens_path, layer="landgebied")
    kwargs = {
        "burn_depth_m": 0,
        "ahn_vrt_path": ahn_vrt_path,
        "watersysteem_path": watersysteem_path,
        "output_dir": tmp_path / "output",
    }
    # Existing unmasked output must not hide the newly requested boundary.
    result = prepare_watersysteem_rasters(box(0, 0, 8, 8), **kwargs)
    with rasterio.open(result.dem_path) as dem:
        assert not np.ma.getmaskarray(dem.read(1, masked=True)).any()
    kwargs["landsgrens_path"] = landsgrens_path
    prepare_watersysteem_rasters(box(0, 0, 8, 8), **kwargs)
    with rasterio.open(result.dem_path) as dem:
        data = dem.read(1, masked=True)
        assert not np.ma.getmaskarray(data[:, :2]).any()
        assert np.all(data[:, :2] == 1000)
        assert np.ma.getmaskarray(data[:, 2:]).all()
        assert dem.scales == (0.01,)
        assert dem.nodata == NODATA
    version = result.dem_path.stat().st_mtime_ns
    monkeypatch.setattr(
        raster_module,
        "_resample_dem",
        lambda *args: pytest.fail("unchanged boundary should reuse rasters"),
    )
    assert prepare_watersysteem_rasters(box(0, 0, 8, 8), **kwargs) == result
    assert result.dem_path.stat().st_mtime_ns == version


def test_prepare_regenerates_old_landsgrens_mask_at_a_touching_edge(
    source_paths: tuple[Path, Path], tmp_path: Path
) -> None:
    ahn_vrt_path, watersysteem_path = source_paths
    boundary_path = tmp_path / "bestuurlijke.gpkg"
    gpd.GeoDataFrame(geometry=[box(-8, 0, 0, 8)], crs=CRS).to_file(
        boundary_path, layer="landgebied"
    )
    options = {
        "burn_depth_m": 0,
        "ahn_vrt_path": ahn_vrt_path,
        "watersysteem_path": watersysteem_path,
        "landsgrens_path": boundary_path,
        "output_dir": tmp_path / "output",
    }
    result = prepare_watersysteem_rasters(box(0, 0, 8, 8), **options)
    # Previous masking rasterized the touching edge as a false strip of coverage.
    previous_version = sha256(
        f"{boundary_path.resolve()}:{_file_version(boundary_path)}".encode()
    ).hexdigest()
    with rasterio.open(result.dem_path, "r+") as dem:
        data = dem.read(1)
        data[:, 0] = 1000
        dem.write(data, 1)
        dem.update_tags(waterlagen_dem_landsgrens=previous_version)

    assert prepare_watersysteem_rasters(box(0, 0, 8, 8), **options) == result

    with rasterio.open(result.dem_path) as dem:
        assert np.ma.getmaskarray(dem.read(1, masked=True)).all()
        assert dem.tags()["waterlagen_dem_landsgrens"] != previous_version


def _write_ahn_vrt(tmp_path: Path) -> Path:
    source_path = tmp_path / "dtm_05.tif"
    data = np.full((16, 16), 1000, dtype=np.int16)
    data[4:12, 4:12] = NODATA
    with rasterio.open(
        source_path,
        "w",
        driver="GTiff",
        width=16,
        height=16,
        count=1,
        dtype="int16",
        nodata=NODATA,
        crs=CRS,
        transform=from_origin(0, 8, 0.5, 0.5),
    ) as destination:
        destination.scales = (0.01,)
        destination.write(data, 1)

    vrt_path = tmp_path / "dtm_05.vrt"
    gdal.BuildVRT(str(vrt_path), [str(source_path)]).FlushCache()
    return vrt_path


def _write_watersysteem(path: Path) -> Path:
    primary = gpd.GeoDataFrame(
        {"naam": ["primair"]},
        geometry=[LineString([(1, 0), (1, 8)])],
        crs=CRS,
    )
    secondary = gpd.GeoDataFrame(
        {"naam": ["secundair"]},
        geometry=[LineString([(0, 1), (8, 1)])],
        crs=CRS,
    )
    segments = gpd.GeoDataFrame(
        {
            "segment_key": ["primair:0001", "primair:0002"],
            "afwateringsdoel": [True, True],
        },
        geometry=[
            LineString([(1, 0), (1, 8)]),
            LineString([(3, 0), (3, 8)]),
        ],
        crs=CRS,
    )
    primary.to_file(path, layer="hydroobject_primair", driver="GPKG", index=False)
    secondary.to_file(path, layer="hydroobject_secundair", mode="a", index=False)
    segments.to_file(path, layer="hydroobject_segment", mode="a", index=False)
    return path


@pytest.fixture
def source_paths(tmp_path: Path) -> tuple[Path, Path]:
    return _write_ahn_vrt(tmp_path), _write_watersysteem(tmp_path / "watersysteem.gpkg")


def test_prepare_rejects_segments_without_afwateringsdoel(source_paths, tmp_path):
    from waterlagen._geopandas import read_file

    ahn_vrt_path, watersysteem_path = source_paths
    segments = read_file(watersysteem_path, layer="hydroobject_segment")
    segments.drop(columns="afwateringsdoel").to_file(
        watersysteem_path, layer="hydroobject_segment", index=False
    )
    with pytest.raises(
        ValueError, match="hydroobject_segment requires afwateringsdoel"
    ):
        prepare_watersysteem_rasters(
            box(0, 0, 8, 8),
            burn_depth_m=1.5,
            ahn_vrt_path=ahn_vrt_path,
            watersysteem_path=watersysteem_path,
            output_dir=tmp_path / "output",
        )


def test_prepare_watersysteem_rasters_preserves_grid_scale_and_burn_priority(
    source_paths: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    ahn_vrt_path, watersysteem_path = source_paths

    result = prepare_watersysteem_rasters(
        box(0, 0, 8, 8),
        burn_depth_m=1.5,
        ahn_vrt_path=ahn_vrt_path,
        watersysteem_path=watersysteem_path,
        output_dir=tmp_path / "output",
    )

    with (
        rasterio.open(result.dem_path) as dem,
        rasterio.open(result.hydroobject_segment_path) as segments,
    ):
        assert dem.crs == segments.crs
        assert dem.transform == segments.transform
        assert dem.res == segments.res == (2.0, 2.0)
        assert dem.shape == segments.shape == (4, 4)
        assert dem.dtypes == ("int16",)
        assert dem.scales == (0.01,)
        assert not np.ma.getmaskarray(dem.read(1, masked=True)).any()

        elevations = dem.read(1)
        assert np.all(elevations[:, 0] == 700)
        assert np.all(elevations[-1, 1:] == 850)
        assert elevations[-1, 0] == 700

        segment_values = segments.read(1)
        assert np.all(segment_values[:, 0] == 1)
        assert np.all(segment_values[:, 1] == 2)
        assert np.all(segment_values[:, 2:] == 0)


def test_fill_dem_nodata_fills_internal_gaps() -> None:
    data = np.array(
        [
            [0.0, 1.0, 2.0],
            [1.0, np.nan, 3.0],
            [2.0, 3.0, 4.0],
        ]
    )

    result = raster_module._fill_dem_nodata(data)

    assert np.isfinite(result).all()


def test_waternet_exclusion_updates_dem_targets_and_provenance(source_paths, tmp_path):
    from afwateringseenheden.sources import WatersysteemSources
    from afwateringseenheden.waternet import prepare_waternet

    from waterlagen.raster.grid import RasterGrid

    ahn_path, network_path = source_paths
    primary = gpd.GeoDataFrame(geometry=[LineString([(1, 0), (1, 8)])], crs=CRS)
    empty = primary.iloc[:0].copy()
    culverts = gpd.GeoDataFrame(
        {
            "bronbestand": ["hydamo.gpkg"],
            "bronlaag": ["duikersifonhevel"],
            "bron_fid": [1],
            "bron_id": ["culvert-1"],
        },
        geometry=[LineString([(1, 3), (1, 5)])],
        crs=CRS,
    )
    data = WatersysteemSources(primary, empty, primary, empty, culverts=culverts)
    extra = empty.copy()
    extra["broncode"] = []
    grid = RasterGrid.from_bounds((0, 0, 8, 8), resolution=2, crs=CRS)
    config = BrandlagenConfig()
    prepare_waternet(data, extra, [grid], network_path, config)
    result = prepare_watersysteem_rasters(
        box(0, 0, 8, 8),
        burn_depth_m=100,
        ahn_vrt_path=ahn_path,
        watersysteem_path=network_path,
        output_dir=tmp_path / "net_output",
    )
    with (
        rasterio.open(result.dem_path) as dem,
        rasterio.open(result.hydroobject_segment_path) as targets,
        rasterio.open(result.brandbron_path) as provenance,
    ):
        assert dem.read(1)[1, 0] == 1000  # Original +10 m, not a burned trench.
        assert targets.read(1)[1, 0] == 0
        assert provenance.read(1)[1, 0] == 0
        assert dem.read(1)[0, 0] == -19000
        assert targets.read(1)[0, 0] == 1


def test_fill_dem_nodata_searches_the_full_raster(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = np.array(
        [
            [np.nan, np.nan, np.nan],
            [np.nan, 2.0, np.nan],
            [np.nan, np.nan, np.nan],
        ]
    )

    observed: dict[str, np.ndarray | float] = {}

    def fake_fillnodata(
        image: np.ndarray,
        *,
        mask: np.ndarray,
        max_search_distance: float,
        nodata: float,
    ) -> np.ndarray:
        observed["mask"] = mask
        observed["max_search_distance"] = max_search_distance
        return np.full(image.shape, 2.0)

    monkeypatch.setattr(raster_module, "fillnodata", fake_fillnodata)

    result = raster_module._fill_dem_nodata(data)

    assert np.all(result == 2.0)
    assert np.array_equal(observed["mask"], np.isfinite(data))
    assert observed["max_search_distance"] == pytest.approx(np.hypot(*data.shape))


@pytest.mark.parametrize("unfilled", [np.nan, np.inf, np.finfo(np.float32).min])
def test_fill_dem_nodata_recovers_only_remaining_gaps(
    monkeypatch: pytest.MonkeyPatch, unfilled: float
) -> None:
    data = np.array([[1.123456789, np.nan, np.nan, 4.123456789]])
    original = data.copy()
    monkeypatch.setattr(
        raster_module,
        "fillnodata",
        lambda *args, **kwargs: np.array([[1.0, 2.5, unfilled, 4.0]]),
    )

    result = raster_module._fill_dem_nodata(data)

    np.testing.assert_array_equal(result, [[data[0, 0], 2.5, data[0, 3], data[0, 3]]])
    np.testing.assert_array_equal(data, original)


def test_fill_dem_nodata_recovers_an_isolated_covered_edge_cell(caplog) -> None:
    data = np.full((3, 3), np.nan)
    data[2, 0] = 10.123456789
    original = data.copy()
    coverage = np.isfinite(data)
    coverage[0, 2] = True

    with caplog.at_level("INFO", logger=raster_module.__name__):
        result = raster_module._fill_dem_nodata(data, coverage)

    assert result[0, 2] == data[2, 0]
    assert result[2, 0] == data[2, 0]
    assert np.isnan(result[~coverage]).all()
    assert "Filling 1 remaining covered DEM cells" in caplog.text
    np.testing.assert_array_equal(data, original)


def test_nearest_dem_value_searches_beyond_the_first_window_with_donors() -> None:
    data = np.full((11, 11), np.nan)
    data[9, 9] = 10.0  # Found in radius 4, but farther away than the next donor.
    data[0, 5] = 20.0
    donors = np.isfinite(data)

    assert raster_module._nearest_dem_value(data, donors, 5, 5) == 20.0


def test_fill_dem_nodata_excludes_finite_outside_values_as_donors() -> None:
    data = np.full((3, 3), np.nan)
    data[2, 0] = 10.0
    data[0, 1] = 999.0
    coverage = np.zeros(data.shape, dtype=bool)
    coverage[2, 0] = True
    coverage[0, 2] = True

    result = raster_module._fill_dem_nodata(data, coverage)

    assert result[0, 2] == 10.0
    np.testing.assert_array_equal(result[~coverage], data[~coverage])


@pytest.mark.parametrize("outside_value", [np.nan, 999.0])
def test_fill_dem_nodata_rejects_coverage_without_donors(outside_value) -> None:
    data = np.array([[np.nan, outside_value]])
    coverage = np.array([[True, False]])

    with pytest.raises(ValueError, match="no finite elevation values"):
        raster_module._fill_dem_nodata(data, coverage)


def test_resample_dem_rejects_a_square_outside_the_ahn_vrt(
    source_paths: tuple[Path, Path],
) -> None:
    ahn_vrt_path, _ = source_paths
    grid = raster_module._grid_for_square(box(10, 10, 18, 18), resolution_m=2)

    with (
        rasterio.open(ahn_vrt_path) as source,
        pytest.raises(ValueError, match="does not intersect AHN VRT extent"),
    ):
        raster_module._resample_dem(source, grid)


def test_prepare_watersysteem_rasters_cleans_temporary_files_after_failure(
    source_paths: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ahn_vrt_path, watersysteem_path = source_paths
    output_dir = tmp_path / "output"

    def fail_write(*args, **kwargs) -> None:
        raise RuntimeError("segment raster write failed")

    monkeypatch.setattr(raster_module, "_write_segment_raster", fail_write)

    with pytest.raises(RuntimeError, match="segment raster write failed"):
        prepare_watersysteem_rasters(
            box(0, 0, 8, 8),
            burn_depth_m=1.5,
            ahn_vrt_path=ahn_vrt_path,
            watersysteem_path=watersysteem_path,
            output_dir=output_dir,
        )

    assert not list(output_dir.glob(".*.tif.*.tif"))
    assert not (output_dir / "dem_2m.tif").exists()
    assert not (output_dir / "hydroobject_segment.tif").exists()


def test_prepare_watersysteem_rasters_reuses_a_valid_pair(
    source_paths: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ahn_vrt_path, watersysteem_path = source_paths
    output_dir = tmp_path / "output"
    expected = prepare_watersysteem_rasters(
        box(0, 0, 8, 8),
        burn_depth_m=1.5,
        ahn_vrt_path=ahn_vrt_path,
        watersysteem_path=watersysteem_path,
        output_dir=output_dir,
    )
    monkeypatch.setattr(
        raster_module,
        "_resample_dem",
        lambda *args, **kwargs: pytest.fail("valid rasters should be reused"),
    )

    result = prepare_watersysteem_rasters(
        box(0, 0, 8, 8),
        burn_depth_m=1.5,
        ahn_vrt_path=ahn_vrt_path,
        watersysteem_path=watersysteem_path,
        output_dir=output_dir,
        overwrite=False,
    )

    assert result == expected


def test_fill_excludes_outside_targets_and_preserves_finite_values(monkeypatch) -> None:
    coverage = np.zeros((9, 9), dtype=bool)
    coverage[1:8, 1:6] = True
    data = np.full(coverage.shape, np.nan)
    data[coverage] = 10.123456789
    data[4, 3] = np.nan
    valid = np.isfinite(data)
    original_fill = raster_module.fillnodata

    def checked_fill(image, *, mask, max_search_distance, nodata):
        assert np.array_equal(mask == 0, coverage & ~valid)
        assert np.all(mask[~coverage])
        assert np.all(image[~coverage] == nodata)
        assert max_search_distance == pytest.approx(np.hypot(*data.shape))
        return original_fill(
            image, mask=mask, max_search_distance=max_search_distance, nodata=nodata
        )

    monkeypatch.setattr(raster_module, "fillnodata", checked_fill)
    result = raster_module._fill_dem_nodata(data, coverage)
    assert np.array_equal(result[valid], data[valid])
    assert np.isfinite(result[coverage]).all()
    assert np.isnan(result[~coverage]).all()
    assert result[4, 3] == pytest.approx(10.123456789)


def test_no_interpolation_for_exterior_nodata_only(monkeypatch) -> None:
    data = np.array([[1.0, np.nan]])
    monkeypatch.setattr(
        raster_module, "fillnodata", lambda *a, **kw: pytest.fail("No targets")
    )
    result = raster_module._fill_dem_nodata(data, np.array([[True, False]]))
    assert np.array_equal(result, data, equal_nan=True)


def test_prepare_preserves_exterior_nodata_through_burning_and_reuse(
    source_paths, tmp_path
) -> None:
    vrt, watersysteem = source_paths
    kwargs = {
        "burn_depth_m": 1.5,
        "ahn_vrt_path": vrt,
        "watersysteem_path": watersysteem,
        "output_dir": tmp_path / "covered",
    }
    result = prepare_watersysteem_rasters(box(-2, -2, 10, 10), **kwargs)
    with rasterio.open(result.dem_path) as source:
        values = source.read(1, masked=True)
        assert source.nodata == NODATA
        assert values[1:5, 1:5].count() == 16
        assert values.count() == 16
        assert (
            source.tags()["waterlagen_dem_coverage"] == raster_module.COVERAGE_VERSION
        )
    assert prepare_watersysteem_rasters(box(-2, -2, 10, 10), **kwargs) == result


def test_old_outputs_without_coverage_policy_are_regenerated(
    source_paths, tmp_path
) -> None:
    vrt, watersysteem = source_paths
    kwargs = {
        "burn_depth_m": 1.5,
        "ahn_vrt_path": vrt,
        "watersysteem_path": watersysteem,
        "output_dir": tmp_path / "old",
    }
    result = prepare_watersysteem_rasters(box(0, 0, 8, 8), **kwargs)
    with rasterio.open(result.dem_path, "r+") as source:
        source.update_tags(waterlagen_dem_coverage="source_extents_v1")
        source.write(np.full((4, 4), -123, dtype="int16"), 1)
    prepare_watersysteem_rasters(box(0, 0, 8, 8), **kwargs)
    with rasterio.open(result.dem_path) as source:
        assert (
            source.tags()["waterlagen_dem_coverage"] == raster_module.COVERAGE_VERSION
        )
        assert not np.any(source.read(1) == -123)


@pytest.mark.parametrize("reverse", [False, True])
def test_optional_burn_priority_zero_defaults_and_cache(
    source_paths, tmp_path, reverse
):
    vrt, watersysteem = source_paths
    path = tmp_path / "optional.gpkg"
    features = gpd.GeoDataFrame(
        {"brandwaarde": [2, 4, 0, -1, -3], "prioriteit": [1, 1, 2, 1, 1]},
        geometry=[
            box(0, 0, 4, 8),
            box(0, 0, 4, 8),
            box(2, 4, 4, 8),
            box(4, 0, 8, 8),
            box(4, 0, 8, 8),
        ],
        crs=CRS,
    )
    if reverse:
        features = features.iloc[::-1]
    features.to_file(path, layer="objects")
    config = BrandlagenConfig((Brandlaag(path, "objects"),))
    options = {
        "burn_depth_m": 1.5,
        "ahn_vrt_path": vrt,
        "watersysteem_path": watersysteem,
        "output_dir": tmp_path / "optional_output",
        "brandlagen": config,
    }
    result = prepare_watersysteem_rasters(box(0, 0, 8, 8), **options)
    with (
        rasterio.open(result.dem_path) as dem,
        rasterio.open(result.hydroobject_segment_path) as seg,
    ):
        # Primary beats even the larger positive optional value; secondary is last row.
        np.testing.assert_array_equal(
            dem.read(1),
            [
                [700, 1000, 700, 700],
                [700, 1000, 700, 700],
                [700, 1400, 700, 700],
                [700, 850, 850, 850],
            ],
        )
        original_segments = seg.read(1)
    version = result.dem_path.stat().st_mtime_ns
    prepare_watersysteem_rasters(box(0, 0, 8, 8), **options)
    assert result.dem_path.stat().st_mtime_ns == version
    features.loc[4, "brandwaarde"] = -5
    features.to_file(path, layer="objects")
    prepare_watersysteem_rasters(box(0, 0, 8, 8), **options)
    with (
        rasterio.open(result.dem_path) as dem,
        rasterio.open(result.hydroobject_segment_path) as seg,
    ):
        assert dem.read(1)[0, 2] == 500
        np.testing.assert_array_equal(seg.read(1), original_segments)
    # Removing the optional configuration must also invalidate the pair.
    options["brandlagen"] = None
    prepare_watersysteem_rasters(box(0, 0, 8, 8), **options)
    with rasterio.open(result.dem_path) as dem:
        assert dem.read(1)[0, 2] == 1000
    options["burn_depth_m"] = 2
    prepare_watersysteem_rasters(box(0, 0, 8, 8), **options)
    with rasterio.open(result.dem_path) as dem:
        assert dem.read(1)[0, 0] == 600


def test_optional_burn_retains_exterior_nodata_and_rejects_overflow(
    source_paths, tmp_path
):
    vrt, watersysteem = source_paths
    path = tmp_path / "optional.gpkg"
    gpd.GeoDataFrame(geometry=[box(-2, -2, 10, 10)], crs=CRS).to_file(
        path, layer="objects"
    )
    options = {
        "burn_depth_m": 1,
        "ahn_vrt_path": vrt,
        "watersysteem_path": watersysteem,
        "output_dir": tmp_path / "optional_output",
    }
    config = BrandlagenConfig(
        (Brandlaag(path, "objects"),), brandwaarde=1, prioriteit=0
    )
    result = prepare_watersysteem_rasters(
        box(-2, -2, 10, 10), brandlagen=config, **options
    )
    with rasterio.open(result.dem_path) as dem:
        assert dem.read(1, masked=True).count() == 16
    with rasterio.open(result.brandbron_path) as sources:
        assert sources.read(1, masked=True).count() == 16
    before = result.dem_path.read_bytes()
    huge = BrandlagenConfig(config.lagen, brandwaarde=1000, prioriteit=0)
    with pytest.raises(ValueError, match="do not fit"):
        prepare_watersysteem_rasters(box(-2, -2, 10, 10), brandlagen=huge, **options)
    assert result.dem_path.read_bytes() == before


@pytest.mark.parametrize("reverse", [False, True])
def test_water_sources_show_priority_fallback_zero_and_hydamo(
    source_paths, tmp_path, reverse
):
    vrt, watersysteem = source_paths
    path = tmp_path / "water.gpkg"
    for name, geometry in (
        ("bgt_waterdeel", box(0, 0, 4, 8)),
        ("top10nl_waterdeel_vlak", box(0, 0, 6, 8)),
        ("correcties", box(2, 6, 4, 8)),
    ):
        gpd.GeoDataFrame(geometry=[geometry], crs=CRS).to_file(path, layer=name)
    layers = [
        Brandlaag(path, "bgt_waterdeel", prioriteit=2),
        Brandlaag(path, "top10nl_waterdeel_vlak", prioriteit=1),
        Brandlaag(path, "correcties", brandwaarde=0, prioriteit=3),
    ]
    if reverse:
        layers.reverse()
    codes = {layer.layer: index for index, layer in enumerate(layers, start=3)}
    options = {
        "burn_depth_m": 100,
        "ahn_vrt_path": vrt,
        "watersysteem_path": watersysteem,
        "output_dir": tmp_path / "output",
        "brandlagen": BrandlagenConfig(tuple(layers), brandwaarde=-100),
    }
    result = prepare_watersysteem_rasters(box(0, 0, 8, 8), **options)
    bgt, top, own = (
        codes[name]
        for name in ("bgt_waterdeel", "top10nl_waterdeel_vlak", "correcties")
    )
    with (
        rasterio.open(result.brandbron_path) as source,
        rasterio.open(result.dem_path) as dem,
    ):
        np.testing.assert_array_equal(
            source.read(1),
            [[1, own, top, 0], [1, bgt, top, 0], [1, bgt, top, 0], [1, 2, 2, 2]],
        )
        np.testing.assert_array_equal(
            dem.read(1),
            [
                [-19000, 1000, -9000, 1000],
                [-19000, -9000, -9000, 1000],
                [-19000, -9000, -9000, 1000],
                [-19000, -9000, -9000, -9000],
            ],
        )
        assert source.transform == dem.transform
        assert source.crs == dem.crs
        legend = json.loads(source.tags()["broncodes"])
        assert legend["1"] == "HYDAMO primair"
        assert legend[str(bgt)].endswith(" / bgt_waterdeel")
    snapshot = gpd.read_file(tmp_path / "output" / "brandlagen_voorbereid.gpkg")
    assert dict(zip(snapshot.bronlaag, snapshot.broncode)) == codes
    assert set(snapshot.prioriteit) == {1, 2, 3}
    # Missing diagnostic output is restored instead of silently reusing the DEM pair.
    result.brandbron_path.unlink()
    prepare_watersysteem_rasters(box(0, 0, 8, 8), **options)
    assert result.brandbron_path.is_file()


@pytest.mark.parametrize("brandwaarde", [-10009.0, -10008.99999, 1e39])
def test_float_burn_rejects_nodata_collision_and_overflow(
    source_paths, tmp_path, brandwaarde
):
    _, watersysteem = source_paths
    source = tmp_path / "floating.tif"
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=4,
        height=4,
        count=1,
        dtype="float32",
        nodata=-9999,
        crs=CRS,
        transform=from_origin(0, 8, 2, 2),
    ) as dataset:
        dataset.write(np.full((4, 4), 10, dtype="float32"), 1)
    path = tmp_path / "burn.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 8, 8)], crs=CRS).to_file(path, layer="objects")
    config = BrandlagenConfig(
        (Brandlaag(path, "objects"),),
        brandwaarde=brandwaarde,
        prioriteit=0,
    )
    with pytest.raises(ValueError, match="NoData|do not fit"):
        prepare_watersysteem_rasters(
            box(0, 0, 8, 8),
            burn_depth_m=0,
            brandlagen=config,
            ahn_vrt_path=source,
            watersysteem_path=watersysteem,
            output_dir=tmp_path / "result",
        )
    assert not (tmp_path / "result" / "dem_2m.tif").exists()


@pytest.mark.parametrize(
    "method",
    [
        None,
        "nearest",
        "bilinear",
        "cubic",
        "cubic_spline",
        "lanczos",
        "average",
        "min",
        "max",
        "med",
        "q1",
        "q3",
    ],
)
def test_dem_resampling_real_warp_and_metadata(source_paths, tmp_path, method):
    from afwateringseenheden._resampling import _validate_dem_resampling

    method_options = {} if method is None else {"dem_resampling": method}
    method = method or "min"
    ahn, network = source_paths
    rows, columns = np.indices((16, 16))
    data = (rows**2 + columns**2).astype(np.int16)
    with rasterio.open(tmp_path / "dtm_05.tif", "r+") as source:
        source.write(data, 1)
        source.offsets = (2.5,)
    ahn = tmp_path / "dtm_05.tif"
    grid = raster_module._grid_for_square(box(0, 0, 8, 8), resolution_m=2)
    with rasterio.open(ahn) as source:
        values = raster_module._resample_dem(
            source, grid, resampling=_validate_dem_resampling(method)
        )
        default = raster_module._resample_dem(source, grid)
        minimum = raster_module._resample_dem(
            source, grid, resampling=_validate_dem_resampling("min")
        )
    np.testing.assert_array_equal(default, minimum)
    assert np.isfinite(values).all()
    if method == "nearest":
        np.testing.assert_array_equal(values, data[2::4, 2::4])
    elif method == "average":
        expected = data.reshape(4, 4, 4, 4).mean(axis=(1, 3))
        np.testing.assert_allclose(values, expected)
    elif method == "min":
        np.testing.assert_array_equal(values, data[::4, ::4])
    result = prepare_watersysteem_rasters(
        box(0, 0, 8, 8),
        burn_depth_m=0,
        ahn_vrt_path=ahn,
        watersysteem_path=network,
        output_dir=tmp_path / "output",
        **method_options,
    )
    with rasterio.open(result.dem_path) as dem:
        assert dem.tags()["waterlagen_dem_resampling"] == method
        assert dem.crs == CRS
        assert dem.transform == grid.transform
        assert dem.dtypes == ("int16",)
        assert dem.scales == (0.01,)
        assert dem.offsets == (2.5,)
        assert dem.nodata == NODATA
        np.testing.assert_array_equal(dem.read(1), np.rint(values).astype(np.int16))


@pytest.mark.parametrize(
    "tag,requested,reuse",
    [
        (None, "bilinear", True),
        (None, "min", False),
        (None, "average", False),
        ("average", "average", True),
        ("average", "bilinear", False),
        ("unknown", "bilinear", False),
    ],
)
def test_dem_resampling_cache_identity(
    source_paths, tmp_path, monkeypatch, tag, requested, reuse
):
    ahn, network = source_paths
    options = {
        "burn_depth_m": 0,
        "ahn_vrt_path": ahn,
        "watersysteem_path": network,
        "output_dir": tmp_path / "output",
    }
    result = prepare_watersysteem_rasters(
        box(0, 0, 8, 8), **options, dem_resampling="bilinear"
    )
    if tag is None:
        dataset = gdal.Open(str(result.dem_path), gdal.GA_Update)
        dataset.SetMetadataItem("waterlagen_dem_resampling", None)
        dataset = None
    else:
        with rasterio.open(result.dem_path, "r+") as dem:
            dem.update_tags(waterlagen_dem_resampling=tag)
    before = result.dem_path.read_bytes()
    original = raster_module._resample_dem
    calls = []

    def resample(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(raster_module, "_resample_dem", resample)
    prepare_watersysteem_rasters(box(0, 0, 8, 8), **options, dem_resampling=requested)
    assert bool(calls) is not reuse
    if reuse:
        assert result.dem_path.read_bytes() == before


@pytest.mark.parametrize("method", ["gauss", "AVERAGE", "", None, 1])
def test_invalid_dem_resampling_fails_before_outputs(tmp_path, method):
    with pytest.raises(ValueError, match="nearest, bilinear"):
        prepare_watersysteem_rasters(
            box(0, 0, 8, 8),
            burn_depth_m=0,
            output_dir=tmp_path / "absent",
            dem_resampling=method,
        )
    assert not (tmp_path / "absent").exists()


def test_retry_after_rejected_drainage_build(source_paths, tmp_path, monkeypatch):
    vrt, watersysteem = source_paths
    sheet = vrt.with_suffix(".tif")
    index = migrate_vrt(
        vrt,
        tmp_path / "ahn.gti.gpkg",
        selection=None,
        generation=4,
        version_lut=ahn._version_lut,
    )
    grid = box(0, 0, 8, 8)
    options = dict(ahn_vrt_path=index, watersysteem_path=watersysteem)

    def metres(path):
        with rasterio.open(path) as raster:
            return raster.read(1)[0, 0] * raster.scales[0] + raster.offsets[0]

    clean = prepare_watersysteem_rasters(
        grid, burn_depth_m=0, output_dir=tmp_path / "clean", **options
    )
    assert metres(clean.dem_path) == 10
    assert verify_snapshot(index) == vrt

    original = tmp_path / "original.tif"
    prepare = raster_module._prepare_rasters

    def build_after_source_replacement(**kwargs):
        sheet.replace(original)
        copy2(original, sheet)
        with rasterio.open(sheet, "r+") as changed:
            values = changed.read(1)
            values[values != changed.nodata] += 500
            changed.write(values, 1)
        return prepare(**kwargs)

    output = tmp_path / "retry"
    try:
        with monkeypatch.context() as patch:
            patch.setattr(
                raster_module, "_prepare_rasters", build_after_source_replacement
            )
            with pytest.raises(ValueError, match=r"AHN-bronbestand gewijzigd: .*\.tif"):
                prepare_watersysteem_rasters(
                    grid, burn_depth_m=0, output_dir=output, **options
                )
        rejected = output / raster_module.DEM_FILENAME
        if rejected.exists():
            print(f"Na afwijzing staat {metres(rejected):g} m op schijf.")
    finally:
        if original.exists():
            original.replace(sheet)

    assert verify_snapshot(index) == vrt
    resumed = prepare_watersysteem_rasters(
        grid, burn_depth_m=0, output_dir=output, **options
    )
    print(f"Na terugzetten en opnieuw uitvoeren blijft {metres(resumed.dem_path):g} m.")
    assert metres(resumed.dem_path) == metres(clean.dem_path)


def test_source_rejection_keeps_prepared_brand_tile_rasters(
    source_paths, tmp_path, monkeypatch
):
    vrt, watersysteem = source_paths
    index = migrate_vrt(
        vrt,
        tmp_path / "ahn.gti.gpkg",
        selection=None,
        generation=4,
        version_lut=ahn._version_lut,
    )
    square = box(0, 0, 8, 8)
    brand_source = tmp_path / "brand.gpkg"
    gpd.GeoDataFrame(geometry=[box(4, 4, 6, 6)], crs=CRS).to_file(
        brand_source, layer="brand"
    )
    brands = BrandlagenConfig(lagen=(Brandlaag(brand_source, "brand", -1, 1),))
    prepared = raster_module._prepare_brandlagen(
        brands,
        [raster_module._grid_for_square(square, resolution_m=2)],
        tmp_path / "voorbereid.gpkg",
    )
    assert prepared is not None
    output = tmp_path / "output"
    rasters = prepare_watersysteem_rasters(
        square,
        burn_depth_m=0,
        ahn_vrt_path=index,
        watersysteem_path=watersysteem,
        output_dir=output,
        brandlagen=brands,
    )
    published = (
        rasters.dem_path,
        rasters.hydroobject_segment_path,
        rasters.brandbron_path,
    )
    with rasterio.open(rasters.dem_path) as dem:
        assert dem.read(1)[0, 0] * dem.scales[0] + dem.offsets[0] == 10
    expected = [(path.read_bytes(), path.stat().st_mtime_ns) for path in published]
    job = drainage_tiles._TileJob(
        tile=Tile("0_0_8_8", 0, 0, 0, 0, 8, 8),
        output_dir=output,
        ahn_vrt_path=index,
        watersysteem_path=watersysteem,
        burn_depth_m=0,
        tile_buffer_m=0,
        resolution_m=2,
        max_fill_depth_m=1,
        overwrite=True,
        engine="pcraster",
        crs=CRS,
        random_seed=None,
        brandlagen=prepared,
    )
    sheet = vrt.with_suffix(".tif")
    original = tmp_path / "original.tif"
    prepare = drainage_tiles._prepare_rasters

    def replace_before_preparing(**kwargs):
        assert kwargs["prepared"] == prepared
        sheet.replace(original)
        copy2(original, sheet)
        with rasterio.open(sheet, "r+") as raster:
            data = raster.read(1, masked=True)
            raster.write((data + 500).filled(raster.nodata), 1)
        return prepare(**kwargs)

    monkeypatch.setattr(drainage_tiles, "_prepare_rasters", replace_before_preparing)
    monkeypatch.setattr(
        drainage_tiles,
        "calculate_subcatchments",
        lambda *a, **k: pytest.fail("rasters afgewezen"),
    )
    try:
        with pytest.raises(ValueError, match=r"AHN-bronbestand gewijzigd: .*\.tif"):
            drainage_tiles._calculate_tile(job)
    finally:
        if original.exists():
            original.replace(sheet)
    assert [
        (path.read_bytes(), path.stat().st_mtime_ns) for path in published
    ] == expected
    assert verify_snapshot(index) == vrt
