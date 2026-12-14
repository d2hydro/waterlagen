import json
import shutil
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from affine import Affine
from afwateringseenheden import (
    AfwateringseenhedenTileResult,
    SubcatchmentResult,
    WatersysteemRasters,
    calculate_afwateringseenheden_tiles,
)
from afwateringseenheden import tiles as tiles_module
from rasterio.transform import from_origin
from shapely.geometry import box

from waterlagen.raster.tiles import Tile
from waterlagen.settings import settings

pytestmark = pytest.mark.usefixtures("offline_drainage_datastore")


def _write_raster(path: Path, data: np.ndarray, *, nodata: float | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=data.shape[1],
        height=data.shape[0],
        count=1,
        dtype=data.dtype,
        nodata=nodata,
        crs=settings.crs,
        transform=from_origin(0, 1, 1, 1),
    ) as destination:
        destination.write(data, 1)


def _fake_rasters(output_dir: Path, *, segment_value: int = 1) -> WatersysteemRasters:
    rasters = WatersysteemRasters(
        dem_path=output_dir / "dem_2m.tif",
        hydroobject_segment_path=output_dir / "hydroobject_segment.tif",
    )
    _write_raster(
        rasters.hydroobject_segment_path,
        np.array([[segment_value]], dtype=np.int32),
        nodata=0,
    )
    _write_raster(rasters.dem_path, np.array([[1000]], dtype=np.int16), nodata=-32768)
    _write_raster(rasters.brandbron_path, np.array([[1]], dtype=np.int32), nodata=-1)
    return rasters


def _write_cached_tile(
    output_dir: Path,
    *,
    width: int,
    transform: Affine,
    crs: str,
    legacy: bool = False,
) -> None:
    tile_dir = output_dir / "100000_400000_100016_400016"
    tile_dir.mkdir(parents=True)
    subcatchments = gpd.GeoDataFrame(
        {"segment_id": [1], "segment_key": ["segment-a"]},
        geometry=[box(100000, 400000, 100016, 400016)],
        crs=crs,
    )
    subcatchments.to_file(
        tile_dir / tiles_module.SUBCATCHMENTS_GPKG_FILENAME,
        layer=tiles_module.SUBCATCHMENTS_LAYER,
        driver="GPKG",
        index=False,
    )
    # Current caches carry provenance, independently of their raster metadata.
    signature = tiles_module._burn_signature(
        tiles_module.default_datastore.afwateringseenheden_path / "watersysteem.gpkg",
        1,
        None,
    )
    completion = signature
    if not legacy:
        completion = json.dumps({"burn_signature": signature, "dem_resampling": "min"})
    (tile_dir / "subcatchments_burn.txt").write_text(completion, encoding="utf-8")
    _write_raster(
        tile_dir / "brandbron.tif", np.array([[1]], dtype=np.int32), nodata=-1
    )
    with rasterio.open(
        tile_dir / tiles_module.SUBCATCHMENTS_FILENAME,
        "w",
        driver="GTiff",
        width=width,
        height=width,
        count=1,
        dtype="int32",
        crs=crs,
        transform=transform,
    ) as destination:
        destination.write(np.ones((width, width), dtype=np.int32), 1)
    shutil.copyfile(
        tile_dir / tiles_module.SUBCATCHMENTS_FILENAME, tile_dir / "dem_2m.tif"
    )
    if not legacy:
        with rasterio.open(tile_dir / "dem_2m.tif", "r+") as dem:
            dem.update_tags(waterlagen_dem_resampling="min")


@pytest.mark.parametrize("tile_size_m", [None, 5000, 16])
def test_default_and_explicit_tile_sizes(tmp_path, monkeypatch, tile_size_m):
    calls = []

    def prepare(geometry, **kwargs):
        calls.append((geometry, kwargs))
        return _fake_rasters(kwargs["output_dir"], segment_value=0)

    monkeypatch.setattr(tiles_module, "prepare_watersysteem_rasters", prepare)
    options = {} if tile_size_m is None else {"tile_size_m": tile_size_m}
    result = calculate_afwateringseenheden_tiles(
        box(100002, 400002, 100008, 400008),
        burn_depth_m=1,
        output_dir=tmp_path,
        **options,
    )
    size = 10000 if tile_size_m is None else tile_size_m
    expected_core = box(100000, 400000, 100000 + size, 400000 + size)
    assert len(result.tile_results) == 1
    assert result.tile_results[0].tile.bounds == expected_core.bounds
    assert calls[0][0].bounds == (98000, 398000, 102000 + size, 402000 + size)
    assert calls[0][1]["resolution_m"] == 2.0
    selected = gpd.read_file(tmp_path / "tiles.gpkg", layer="tiles")
    assert selected.geometry.iloc[0].equals(expected_core)


def test_different_tile_size_does_not_reuse_previous_grid(tmp_path, monkeypatch):
    _write_cached_tile(
        tmp_path,
        width=8,
        transform=from_origin(100000, 400016, 2, 2),
        crs=settings.crs,
    )
    calls = []

    def prepare(geometry, **kwargs):
        calls.append(kwargs["output_dir"].name)
        return _fake_rasters(kwargs["output_dir"], segment_value=0)

    monkeypatch.setattr(tiles_module, "prepare_watersysteem_rasters", prepare)
    for size in (16, 32, 16):
        result = calculate_afwateringseenheden_tiles(
            box(100002, 400002, 100008, 400008),
            burn_depth_m=1,
            output_dir=tmp_path,
            tile_size_m=size,
            tile_buffer_m=0,
        )
        assert result.tile_results[0].tile.bounds == (
            100000,
            400000,
            100000 + size,
            400000 + size,
        )
        assert bool(result.skipped_tile_ids) is (size == 32)
    assert calls == ["100000_400000_100032_400032"]


def test_new_landsgrens_invalidates_cached_subcatchments_and_reaches_rasters(
    tmp_path, monkeypatch
) -> None:
    output_dir = tmp_path / "tiles"
    _write_cached_tile(
        output_dir,
        width=8,
        transform=from_origin(100000, 400016, 2, 2),
        crs=settings.crs,
    )
    landsgrens_path = tmp_path / "bestuurlijke.gpkg"
    gpd.GeoDataFrame(
        geometry=[box(100000, 400000, 100008, 400016)], crs=settings.crs
    ).to_file(landsgrens_path, layer="landgebied")
    calls = []

    def fake_prepare(geometry, **kwargs):
        calls.append(kwargs)
        return _fake_rasters(kwargs["output_dir"], segment_value=0)

    monkeypatch.setattr(tiles_module, "prepare_watersysteem_rasters", fake_prepare)
    result = calculate_afwateringseenheden_tiles(
        box(100000, 400000, 100016, 400016),
        burn_depth_m=1,
        output_dir=output_dir,
        landsgrens_path=landsgrens_path,
        tile_size_m=16,
        tile_buffer_m=0,
    )
    assert len(calls) == 1
    assert calls[0]["landsgrens_path"] == landsgrens_path
    assert result.skipped_tile_ids == ("100000_400000_100016_400016",)


def test_missing_burn_sources_prevents_incomplete_tile_reuse(tmp_path, monkeypatch):
    output_dir = tmp_path / "tiles"
    _write_cached_tile(
        output_dir,
        width=8,
        transform=from_origin(100000, 400016, 2, 2),
        crs=settings.crs,
    )
    source = output_dir / "100000_400000_100016_400016" / "brandbron.tif"
    source.unlink()
    calls = []

    def prepare(geometry, **kwargs):
        calls.append(geometry)
        return _fake_rasters(kwargs["output_dir"], segment_value=0)

    monkeypatch.setattr(tiles_module, "prepare_watersysteem_rasters", prepare)
    calculate_afwateringseenheden_tiles(
        box(100000, 400000, 100016, 400016),
        burn_depth_m=1,
        output_dir=output_dir,
        tile_size_m=16,
        tile_buffer_m=0,
    )
    assert len(calls) == 1
    assert source.is_file()


@pytest.mark.parametrize(
    ("optional_fields", "expected_boundary_issue", "expected_skipped_reason"),
    [
        ((), False, None),
        ((True,), True, None),
        ((True, "no segment cells"), True, "no segment cells"),
    ],
)
def test_tile_result_preserves_positional_arguments(
    tmp_path: Path,
    optional_fields: tuple[bool | str, ...],
    expected_boundary_issue: bool,
    expected_skipped_reason: str | None,
) -> None:
    tile = Tile("000000_000000_000016_000016", 0, 0, 0, 0, 16, 16)
    subcatchments = gpd.GeoDataFrame(geometry=[], crs=settings.crs)

    result = AfwateringseenhedenTileResult(
        tile, tmp_path, None, None, subcatchments, *optional_fields
    )

    assert result.has_boundary_issue is expected_boundary_issue
    assert result.skipped_reason == expected_skipped_reason
    assert result.calculation_buffer_m == 0.0


@pytest.mark.parametrize(
    ("tile_buffer_m", "resolution_m", "cached_resolution_m"),
    [
        (0.0, 2.0, 2.0),
        (4.0, 2.0, 2.0),
        (1.3, 0.1, 0.1),
        (1.3, 0.1, 0.10000000000000002),
    ],
)
def test_calculate_tiles_reuses_integer_and_fractional_cached_grids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tile_buffer_m: float,
    resolution_m: float,
    cached_resolution_m: float,
) -> None:
    output_dir = tmp_path / "tiles"
    _write_cached_tile(
        output_dir,
        width=round((16 + 2 * tile_buffer_m) / resolution_m),
        transform=from_origin(
            100000 - tile_buffer_m,
            400016 + tile_buffer_m,
            cached_resolution_m,
            cached_resolution_m,
        ),
        crs=settings.crs,
    )

    def fail_prepare(*args, **kwargs) -> WatersysteemRasters:
        pytest.fail("A matching cached tile should not be recalculated")

    monkeypatch.setattr(tiles_module, "prepare_watersysteem_rasters", fail_prepare)

    result = calculate_afwateringseenheden_tiles(
        box(100000, 400000, 100016, 400016),
        burn_depth_m=1,
        output_dir=output_dir,
        tile_size_m=16,
        tile_buffer_m=tile_buffer_m,
        resolution_m=resolution_m,
    )

    assert result.tile_results[0].subcatchments is None
    assert result.tile_results[0].calculation_buffer_m == pytest.approx(tile_buffer_m)
    assert result.merged_subcatchments.geometry.iloc[0].equals(
        box(100000, 400000, 100016, 400016)
    )


@pytest.mark.parametrize("clip", [False, True])
def test_selected_area_can_preserve_complete_output_core(tmp_path, clip):
    output_dir = tmp_path / "tiles"
    _write_cached_tile(
        output_dir,
        width=8,
        transform=from_origin(100000, 400016, 2, 2),
        crs=settings.crs,
    )
    area = box(100002, 400002, 100008, 400008)
    result = calculate_afwateringseenheden_tiles(
        area,
        burn_depth_m=1,
        output_dir=output_dir,
        tile_size_m=16,
        tile_buffer_m=0,
        clip_to_area=clip,
    )
    expected = area if clip else box(100000, 400000, 100016, 400016)
    assert result.merged_subcatchments.geometry.union_all().equals(expected)


def test_serial_failures_finish_other_tiles_without_publishing(tmp_path, monkeypatch):
    attempted = []

    def fail(job):
        attempted.append(job.tile.tile_id)
        raise ValueError(f"failure-{len(attempted)}")

    monkeypatch.setattr(tiles_module, "_calculate_tile_timed", fail)
    merged = tmp_path / "combined.gpkg"
    with pytest.raises(RuntimeError, match="failure-1.*failure-2"):
        calculate_afwateringseenheden_tiles(
            box(100000, 400000, 100032, 400016),
            burn_depth_m=1,
            output_dir=tmp_path / "tiles",
            merged_output_path=merged,
            tile_size_m=16,
            tile_buffer_m=0,
            workers=1,
        )
    assert len(attempted) == 2
    assert not merged.exists()


@pytest.mark.parametrize("mismatch", ["resolution", "buffer", "crs"])
def test_calculate_tiles_rejects_mismatched_cached_grids(
    tmp_path: Path, mismatch: str
) -> None:
    output_dir = tmp_path / "tiles"
    transform = from_origin(99998.7, 400017.3, 0.1, 0.1)
    crs = settings.crs
    expected_error = "CRS or resolution differs"
    if mismatch == "resolution":
        transform = from_origin(99998.7, 400017.3, 0.2, 0.2)
    elif mismatch == "buffer":
        transform = from_origin(99998.8, 400017.3, 0.1, 0.1)
        expected_error = "inconsistent buffer"
    else:
        crs = "EPSG:25832"
    _write_cached_tile(output_dir, width=186, transform=transform, crs=crs)

    with pytest.raises(ValueError, match=expected_error):
        calculate_afwateringseenheden_tiles(
            box(100000, 400000, 100016, 400016),
            burn_depth_m=1,
            output_dir=output_dir,
            tile_size_m=16,
            tile_buffer_m=1.3,
            resolution_m=0.1,
        )


def test_calculate_tiles_uses_buffered_tile_geometry_and_writes_merged_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepared_bounds: list[tuple[float, float, float, float]] = []

    def fake_prepare(ruimtelijk_vierkant, **kwargs) -> WatersysteemRasters:
        prepared_bounds.append(ruimtelijk_vierkant.bounds)
        return _fake_rasters(Path(kwargs["output_dir"]))

    def fake_calculate(rasters: WatersysteemRasters, **kwargs) -> SubcatchmentResult:
        tile_id = rasters.dem_path.parent.name
        if tile_id.startswith("000000"):
            subcatchments = gpd.GeoDataFrame(
                {"segment_id": [1], "segment_key": ["segment-a"]},
                geometry=[box(100, 100, 500, 500)],
                crs=settings.crs,
            )
        else:
            subcatchments = gpd.GeoDataFrame(
                {"segment_id": [2], "segment_key": ["segment-b"]},
                geometry=[box(2100, 100, 2500, 500)],
                crs=settings.crs,
            )
        return SubcatchmentResult(
            rasters.dem_path.parent / "ldd.tif",
            rasters.dem_path.parent / "subcatchments.tif",
            rasters.dem_path.parent / "afwateringseenheden.gpkg",
            subcatchments,
        )

    monkeypatch.setattr(tiles_module, "prepare_watersysteem_rasters", fake_prepare)
    monkeypatch.setattr(tiles_module, "calculate_subcatchments", fake_calculate)

    result = calculate_afwateringseenheden_tiles(
        box(0, 0, 3000, 1000),
        burn_depth_m=100,
        watersysteem_path=tmp_path / "watersysteem.gpkg",
        output_dir=tmp_path / "tiles",
        merged_output_path=tmp_path / "afwateringseenheden.gpkg",
        tile_size_m=2000,
        tile_buffer_m=10,
        resolution_m=2,
        overwrite=True,
    )

    assert prepared_bounds == [
        (-10.0, -10.0, 2010.0, 2010.0),
        (1990.0, -10.0, 4010.0, 2010.0),
    ]
    assert len(result.tile_results) == 2
    assert len(result.merged_subcatchments) == 2
    assert result.merged_path == tmp_path / "afwateringseenheden.gpkg"
    assert result.merged_path.exists()
    assert set(result.merged_subcatchments["segment_key"]) == {
        "segment-a",
        "segment-b",
    }
    written_tiles = gpd.read_file(tmp_path / "tiles" / "tiles.gpkg", layer="tiles")
    assert written_tiles["tile_id"].tolist() == [
        "000000_000000_002000_002000",
        "002000_000000_004000_002000",
    ]
    assert written_tiles.geometry.tolist() == [
        box(0, 0, 2000, 2000),
        box(2000, 0, 4000, 2000),
    ]


@pytest.mark.parametrize("outside_dem_coverage", [False, True])
def test_calculate_tiles_skips_tiles_without_usable_segment_cells(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outside_dem_coverage: bool,
) -> None:
    def fake_prepare(ruimtelijk_vierkant, **kwargs) -> WatersysteemRasters:
        rasters = _fake_rasters(
            Path(kwargs["output_dir"]), segment_value=int(outside_dem_coverage)
        )
        if outside_dem_coverage:
            _write_raster(
                rasters.dem_path, np.array([[-32768]], dtype=np.int16), nodata=-32768
            )
        return rasters

    def fail_calculate(*args, **kwargs) -> SubcatchmentResult:
        raise AssertionError("tiles without segment cells should be skipped")

    monkeypatch.setattr(tiles_module, "prepare_watersysteem_rasters", fake_prepare)
    monkeypatch.setattr(tiles_module, "calculate_subcatchments", fail_calculate)

    result = calculate_afwateringseenheden_tiles(
        box(0, 0, 1000, 1000),
        burn_depth_m=100,
        watersysteem_path=tmp_path / "watersysteem.gpkg",
        output_dir=tmp_path / "tiles",
        merged_output_path=tmp_path / "afwateringseenheden.gpkg",
        tile_size_m=1000,
        overwrite=True,
    )

    assert result.skipped_tile_ids == ("000000_000000_001000_001000",)
    assert result.tile_results[0].skipped_reason == "no hydroobject_segment cells"
    assert result.merged_path is None
    assert not (tmp_path / "afwateringseenheden.gpkg").exists()
    assert result.merged_subcatchments.empty


@pytest.mark.parametrize("missing", [-32768.0, np.nan, np.inf])
@pytest.mark.parametrize("covered_segment", [False, True])
def test_segment_cells_require_valid_dem_at_the_same_location(
    tmp_path: Path, missing: float, covered_segment: bool
) -> None:
    rasters = WatersysteemRasters(tmp_path / "dem.tif", tmp_path / "segments.tif")
    _write_raster(rasters.dem_path, np.array([[10.0, missing]]), nodata=-32768)
    _write_raster(
        rasters.hydroobject_segment_path,
        np.array([[int(covered_segment), 1]], dtype=np.int32),
        nodata=0,
    )

    assert tiles_module._has_segment_cells(rasters) is covered_segment


def test_calculate_tiles_reports_boundary_issues_without_recalculation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepared_bounds = []
    calculation_count = 0

    def fake_prepare(ruimtelijk_vierkant, **kwargs) -> WatersysteemRasters:
        prepared_bounds.append(ruimtelijk_vierkant.bounds)
        return _fake_rasters(Path(kwargs["output_dir"]))

    def fake_calculate(rasters: WatersysteemRasters, **kwargs) -> SubcatchmentResult:
        nonlocal calculation_count
        calculation_count += 1
        subcatchments = gpd.GeoDataFrame(
            {"segment_id": [1], "segment_key": ["segment-a"]},
            geometry=[box(50, 50, 1099, 200)],
            crs=settings.crs,
        )
        return SubcatchmentResult(
            rasters.dem_path.parent / "ldd.tif",
            rasters.dem_path.parent / "subcatchments.tif",
            rasters.dem_path.parent / "afwateringseenheden.gpkg",
            subcatchments,
        )

    monkeypatch.setattr(tiles_module, "prepare_watersysteem_rasters", fake_prepare)
    monkeypatch.setattr(tiles_module, "calculate_subcatchments", fake_calculate)

    result = calculate_afwateringseenheden_tiles(
        box(0, 0, 1000, 1000),
        burn_depth_m=100,
        watersysteem_path=tmp_path / "watersysteem.gpkg",
        output_dir=tmp_path / "tiles",
        tile_size_m=1000,
        tile_buffer_m=100,
        resolution_m=2,
        overwrite=True,
    )

    assert prepared_bounds == [(-100.0, -100.0, 1100.0, 1100.0)]
    assert calculation_count == 1
    assert result.tile_results[0].calculation_buffer_m == 100
    assert result.boundary_issue_tile_ids == ("000000_000000_001000_001000",)
    assert result.tile_results[0].has_boundary_issue
    assert result.tile_results[0].usable_subcatchments.empty


@pytest.mark.parametrize(
    ("options", "error", "message"),
    [
        ({"workers": True}, TypeError, "workers must be an integer"),
        ({"workers": 0}, ValueError, "workers must be at least 1"),
        ({"random_seed": True}, TypeError, "random_seed must be an integer"),
        ({"random_seed": 0}, ValueError, "random_seed must be positive"),
    ],
)
def test_calculate_tiles_rejects_invalid_worker_settings(options, error, message):
    with pytest.raises(error, match=message):
        calculate_afwateringseenheden_tiles(
            box(0, 0, 16, 16), burn_depth_m=1, **options
        )


def test_parallel_calculation_requires_existing_sources(tmp_path: Path) -> None:
    missing = tmp_path / "missing.vrt"
    with pytest.raises(FileNotFoundError) as error:
        calculate_afwateringseenheden_tiles(
            box(0, 0, 16, 16),
            burn_depth_m=1,
            ahn_vrt_path=missing,
            output_dir=tmp_path / "tiles",
            workers=2,
        )
    assert error.value.args == (missing,)


def test_cached_tile_requires_raster_metadata(tmp_path: Path) -> None:
    output_dir = tmp_path / "tiles"
    _write_cached_tile(
        output_dir,
        width=12,
        transform=from_origin(99996, 400020, 2, 2),
        crs=settings.crs,
    )
    raster = next(output_dir.glob("*/subcatchments.tif"))
    raster.unlink()
    with pytest.raises(FileNotFoundError, match="Cannot verify cached tile buffer"):
        calculate_afwateringseenheden_tiles(
            box(100000, 400000, 100016, 400016),
            burn_depth_m=1,
            output_dir=output_dir,
            tile_size_m=16,
        )


@pytest.mark.parametrize(
    "identity,tag,method,reuse",
    [
        ("legacy", None, "bilinear", True),
        ("legacy", "bilinear", "bilinear", True),
        ("legacy", "average", "bilinear", False),
        ("legacy", None, "average", False),
        ("legacy", None, "min", False),
        ("complete", "min", "min", True),
        ("complete", "average", "average", True),
        ("complete", "bilinear", "average", False),
        ("incomplete", "average", "average", False),
        ("malformed", "bilinear", "bilinear", False),
        ("missing", "bilinear", "bilinear", False),
        ("complete", "missing_dem", "bilinear", False),
    ],
)
def test_completion_and_dem_identity_control_tile_reuse(
    tmp_path, monkeypatch, identity, tag, method, reuse
):
    output = tmp_path / "tiles"
    _write_cached_tile(
        output,
        width=8,
        transform=from_origin(100000, 400016, 2, 2),
        crs=settings.crs,
        legacy=True,
    )
    tile = output / "100000_400000_100016_400016"
    manifest = tile / "subcatchments_burn.txt"
    signature = manifest.read_text(encoding="utf-8")
    if identity == "complete":
        manifest.write_text(
            json.dumps({"burn_signature": signature, "dem_resampling": method}),
            encoding="utf-8",
        )
    elif identity == "incomplete":
        manifest.write_text(json.dumps({"burn_signature": signature}), encoding="utf-8")
    elif identity == "malformed":
        manifest.write_text('{"burn_signature":', encoding="utf-8")
    elif identity == "missing":
        manifest.unlink()
    if tag == "missing_dem":
        (tile / "dem_2m.tif").unlink()
    elif tag is not None:
        with rasterio.open(tile / "dem_2m.tif", "r+") as dem:
            dem.update_tags(waterlagen_dem_resampling=tag)
    before = manifest.read_bytes() if manifest.exists() else None
    calls = []

    def prepare(geometry, **kwargs):
        calls.append(kwargs)
        assert not manifest.exists()
        return _fake_rasters(kwargs["output_dir"], segment_value=0)

    monkeypatch.setattr(tiles_module, "prepare_watersysteem_rasters", prepare)
    result = calculate_afwateringseenheden_tiles(
        box(100000, 400000, 100016, 400016),
        burn_depth_m=1,
        output_dir=output,
        tile_size_m=16,
        tile_buffer_m=0,
        dem_resampling=method,
    )
    assert bool(calls) is not reuse
    if reuse:
        assert result.tile_results[0].subcatchments is None
        assert manifest.read_bytes() == before
    else:
        assert calls[0]["dem_resampling"] == method
        assert not manifest.exists()


@pytest.mark.parametrize("method", ["gauss", "AVERAGE", "", None])
def test_tile_api_validates_dem_method_before_writing(tmp_path, method):
    with pytest.raises(ValueError, match="nearest, bilinear"):
        calculate_afwateringseenheden_tiles(
            box(0, 0, 16, 16),
            burn_depth_m=1,
            output_dir=tmp_path / "absent",
            dem_resampling=method,
        )
    assert not (tmp_path / "absent").exists()
