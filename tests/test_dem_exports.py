import hashlib
import xml.etree.ElementTree as ET

import numpy as np
import pytest
import rasterio
from osgeo import gdal
from pydantic import ValidationError
from rasterio.transform import from_origin

from wswo_lagen.dem import exports
from waterlagen.raster.vrt import _run_cog_validator
from waterlagen.settings import Settings


@pytest.mark.parametrize(
    "limits", [("0", "40"), ("40", "40"), ("50", "-2"), ("-inf", "50"), ("nan", "50")]
)
def test_height_style_limits_from_env_file(tmp_path, monkeypatch, limits):
    monkeypatch.delenv("ELEVATION_STYLE_MIN_M", raising=False)
    monkeypatch.delenv("ELEVATION_STYLE_MAX_M", raising=False)
    env_file = tmp_path / ".env"
    low, high = limits
    env_file.write_text(
        f"ELEVATION_STYLE_MIN_M={low}\nELEVATION_STYLE_MAX_M={high}\n",
        encoding="utf-8",
    )
    if limits == ("0", "40"):
        settings = Settings(_env_file=env_file)
        assert settings.elevation_style_min_m == 0
        assert settings.elevation_style_max_m == 40
    else:
        with pytest.raises(ValidationError):
            Settings(_env_file=env_file)


@pytest.mark.parametrize(
    "scale,offset,nodata",
    [(0.01, 2.35, -9999), (1, 0, -9999), (0.1, -4.5, float("nan"))],
)
def test_float_export_decodes_heights_masks_and_compression(
    tmp_path, scale, offset, nodata
):
    source = tmp_path / "dem.tif"
    target = tmp_path / "dem_float.tif"
    values = (
        np.arange(-512, 512)
        .reshape(32, 32)
        .astype("float32" if np.isnan(nodata) else "int16")
    )
    values[0, :4] = nodata
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=32,
        height=32,
        count=1,
        dtype=values.dtype,
        nodata=nodata,
        crs=28992,
        transform=from_origin(0, 32, 1, 1),
    ) as dst:
        dst.write(values, 1)
        dst.scales, dst.offsets = (scale,), (offset,)
    original = hashlib.sha256(source.read_bytes()).hexdigest()
    exports.create_float_dem(source, target)
    exports.validate_float_dem(source, target)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original
    with rasterio.open(target) as actual:
        assert actual.dtypes == ("float32",)
        assert actual.scales == (1.0,)
        assert actual.offsets == (0.0,)
        assert actual.units == ("m",)
        assert actual.compression.value == "ZSTD"
        assert actual.tags(ns="IMAGE_STRUCTURE")["PREDICTOR"] == "3"
        assert actual.overviews(1)
        assert np.isnan(actual.read(1)[0, :4]).all()
    _run_cog_validator(target)
    assert not list(tmp_path.glob("*.tmp.*"))
    assert not list(tmp_path.glob("*.publish.*"))


def test_failed_float_validation_keeps_existing_output(tmp_path, monkeypatch):
    source = tmp_path / "dem.tif"
    target = tmp_path / "dem_float.tif"
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=32,
        height=32,
        count=1,
        dtype="int16",
        nodata=-9999,
        crs=28992,
        transform=from_origin(0, 32, 1, 1),
    ) as dst:
        dst.write(np.ones((32, 32), dtype="int16"), 1)
    exports.create_float_dem(source, target)
    before = target.read_bytes()

    def fail(*args):
        raise ValueError("simulated float validation failure")

    monkeypatch.setattr(exports, "validate_float_dem", fail)
    with pytest.raises(ValueError, match="simulated"):
        exports.create_float_dem(source, target)
    assert target.read_bytes() == before
    assert not list(tmp_path.glob("*.tmp.*"))
    assert not list(tmp_path.glob("*.publish.*"))


@pytest.mark.parametrize(
    "scale,unit,crs,message",
    [
        (None, "m", 7415, "expected height scale"),
        (0, "m", 7415, "positive scale"),
        (-0.01, "m", 7415, "positive scale"),
        (float("nan"), "m", 7415, "positive scale"),
        (0.01, None, 7415, "unit 'm'"),
        (0.01, "cm", 7415, "unit 'm'"),
        (0.01, "m NAP", 7415, "unit 'm'"),
        (0.01, "m", 28992, "NAP height"),
    ],
)
def test_rejects_missing_or_wrong_height_metadata(tmp_path, scale, unit, crs, message):
    path = tmp_path / "dem.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=16,
        height=16,
        count=1,
        dtype="int16",
        crs=crs,
        transform=from_origin(0, 16, 1, 1),
    ) as dst:
        dst.write(np.ones((16, 16), dtype="int16"), 1)
    # VRT exposes absent metadata directly; GeoTIFF can infer scale/unit from
    # its vertical CRS keys, masking a deliberately malformed test case.
    vrt = path.with_suffix(".vrt")
    with gdal.Translate(str(vrt), str(path), format="VRT"):
        pass
    tree = ET.parse(vrt)
    band = tree.getroot().find("VRTRasterBand")
    for name, value in (("Scale", scale), ("UnitType", unit)):
        element = band.find(name)
        if element is not None:
            band.remove(element)
        if value is not None:
            ET.SubElement(band, name).text = str(value)
    tree.write(vrt)
    with pytest.raises(ValueError, match=message):
        exports._validate_dem_metadata(vrt, expected_scale=0.01)


def test_float_validation_checks_unit(tmp_path):
    source = tmp_path / "source.tif"
    target = tmp_path / "float.tif"
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=16,
        height=16,
        count=1,
        dtype="int16",
        nodata=-9999,
        crs=7415,
        transform=from_origin(0, 16, 1, 1),
    ) as dst:
        dst.write(np.ones((16, 16), dtype="int16"), 1)
        dst.scales = (0.01,)
        dst.units = ("m",)
    exports.create_float_dem(source, target)
    # Alter a VRT copy to avoid invalidating the COG's internal layout.
    invalid = tmp_path / "invalid.vrt"
    with gdal.Translate(str(invalid), str(target), format="VRT") as dataset:
        dataset.GetRasterBand(1).SetUnitType("cm")
    with pytest.raises(ValueError, match="unit 'm'"):
        exports.validate_float_dem(source, invalid)


@pytest.mark.parametrize("crs", [28992, 7415, 3857])
def test_dem_gti_adds_nap_without_changing_horizontal_grid(tmp_path, crs):
    """02-C: the mosaic declares NAP heights; grid, NoData and values stay put."""
    from pyproj import CRS

    source = tmp_path / "terrain.tif"
    target = tmp_path / "dem.gti.gpkg"
    with rasterio.open(
        source,
        "w",
        driver="GTiff",
        width=16,
        height=16,
        count=1,
        dtype="int16",
        nodata=-9999,
        crs=CRS.from_epsg(crs).to_2d(),
        transform=from_origin(0, 16, 1, 1),
    ) as dst:
        dst.write(np.full((16, 16), 123, dtype="int16"), 1)
        dst.units = ("m",)
        dst.scales = (0.01,)
    if crs == 7415:
        # A tile may already carry the compound CRS, here through a VRT.
        compound_source = source.with_suffix(".vrt")
        with gdal.Translate(
            str(compound_source), str(source), format="VRT", outputSRS="EPSG:7415"
        ):
            pass
        source = compound_source
    exports._create_dem_gti(target, terrain=[source], buildings=[])
    exports._validate_dem_metadata(target, expected_scale=0.01)
    with rasterio.open(source) as original, rasterio.open(target) as result:
        assert result.driver == "GTI"
        assert CRS(original.crs).to_2d() == CRS(result.crs).to_2d()
        assert CRS(result.crs).sub_crs_list[-1] == CRS.from_epsg(5709)
        assert result.transform == original.transform
        assert result.nodata == original.nodata
        np.testing.assert_array_equal(result.read(1), original.read(1))


def test_ahn_summary_matches_version_counts(tmp_path, monkeypatch):
    import json

    import numpy as np

    from waterlagen._production import ProductionRun
    from wswo_lagen.dem.workflow import _write_ahn_summary

    monkeypatch.setenv("WATERLAGEN_DATASTORE", str(tmp_path / "gebied.datastore"))
    folders = {"AHN6": str(tmp_path / "AHN6")}
    counts = np.zeros(256, dtype=np.int64)
    counts[[0, 6, 20, 30]] = [1, 3, 1, 1]
    _write_ahn_summary(ProductionRun(tmp_path, {}), counts, None, folders)
    summary = json.loads((tmp_path / "run.json").read_text("utf-8"))["ahn_herkomst"]
    assert summary["tegelmappen"] == folders
    assert summary["raster"] == "dem_bron.tif"
    assert summary["cellen_binnen_gebied"] == 6
    assert summary["verdeling"]["6"] == {"cellen": 3, "percentage": 50.0}
    assert summary["verdeling"]["20"] == {"cellen": 1, "percentage": 16.667}
    page = (tmp_path / "ahn_overzicht.html").read_text("utf-8")
    assert "gebied.datastore" in page and "AHN6 DTM 50%" in page
    assert 'href="dem_bron.tif"' in page


def test_ahn_summary_does_not_guess_a_datastore_file(tmp_path, monkeypatch):
    import json

    import numpy as np

    from waterlagen._production import ProductionRun
    from wswo_lagen.dem.workflow import _write_ahn_summary

    monkeypatch.delenv("WATERLAGEN_DATASTORE", raising=False)
    monkeypatch.chdir(tmp_path)
    counts = np.zeros(256, dtype=np.int64)
    counts[[0, 6]] = [1, 3]
    _write_ahn_summary(ProductionRun(tmp_path, {}), counts, 6, {})
    summary = json.loads((tmp_path / "run.json").read_text("utf-8"))["ahn_herkomst"]
    assert summary["datastore"] is None
    assert "Standaardopslag" in (tmp_path / "ahn_overzicht.html").read_text("utf-8")
