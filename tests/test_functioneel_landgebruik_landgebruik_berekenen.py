from xml.etree import ElementTree as ET

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from shapely.geometry import box

from waterlagen.datastore import DataStore
from waterlagen.functioneel_landgebruik import (
    FunctioneelLandgebruikSources,
    bouw_functioneel_landgebruik,
)
from waterlagen.functioneel_landgebruik import landgebruik_berekenen as build_mod
from waterlagen.raster.config import RasterOutputConfig


def _patch_sources(monkeypatch, prepared_sources=()):
    monkeypatch.setattr(build_mod, "_download_missing_sources", lambda *args: None)
    monkeypatch.setattr(build_mod, "_validate_sources_exist", lambda sources: None)
    monkeypatch.setattr(build_mod, "_read_buitendijks_area", lambda *args: object())
    monkeypatch.setattr(
        build_mod,
        "_prepare_priority_sources",
        lambda *args, **kwargs: list(prepared_sources),
    )


def test_output_crs_must_match_project(tmp_path):
    target = tmp_path / "result.tif"
    with pytest.raises(ValueError, match="Raster-CRS"):
        bouw_functioneel_landgebruik(target, bounds=(0, 0, 1, 1), crs="EPSG:4326")
    assert not target.exists()


def test_liwo_crs_must_match_project(tmp_path):
    path = tmp_path / "liwo.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 1, 1)], crs=4326).to_file(
        path, layer="buitendijks_gebied_uit_liwo", driver="GPKG"
    )
    sources = FunctioneelLandgebruikSources(buitendijks_gpkg=path)
    with pytest.raises(ValueError, match="CRS van LIWO buitendijks"):
        build_mod._read_buitendijks_area(
            sources, build_mod.FunctioneelLandgebruikLayers()
        )


def test_sources_are_derived_from_injected_datastore(tmp_path):
    data_store = DataStore(data_dir=tmp_path / "data")

    sources = FunctioneelLandgebruikSources.from_datastore(data_store)

    assert sources.bgt_gpkg == data_store.bgt_dir / "bgt.gpkg"
    assert sources.bag_gpkg == data_store.bag_dir / "bag-light.gpkg"
    assert sources.brp_gpkg == (
        data_store.brp_dir / "brpgewaspercelen_definitief_2025.gpkg"
    )
    assert sources.top10nl_gpkg == data_store.top10nl_dir / "top10nl_Compleet.gpkg"
    assert sources.buitendijks_gpkg == (
        data_store.source_data_dir / "liwo" / "buitendijks_gebied_uit_liwo.gpkg"
    )


def test_build_allocates_one_full_tile_raster_and_reuses_it(tmp_path, monkeypatch):
    layers = [
        gpd.GeoDataFrame(
            {"code": [78], "source_code": [source]}, geometry=[box(0, 0, 1, 1)]
        )
        for source in (1, 2, 3)
    ]
    _patch_sources(monkeypatch, prepared_sources=layers)
    raster_ids = []

    def fake_rasterize(raster, data, transform, *, value_column="code"):
        if value_column == "code":
            raster_ids.append(id(raster))
            raster[:, :] = len(raster_ids)
        else:
            raster[:, :] = 12
        return raster

    monkeypatch.setattr(build_mod, "rasterize_features", fake_rasterize)
    target = tmp_path / "landgebruik.tif"
    bouw_functioneel_landgebruik(
        target_path=target,
        bounds=(0, 0, 16, 16),
        resolution_m=1,
        gap_fill_distance_m=0,
        output_config=RasterOutputConfig(block_size=16, overview_factors=(2,)),
        download_missing=False,
    )
    assert len(set(raster_ids)) == 1
    with rasterio.open(tmp_path / "bronnen" / target.name) as sources:
        assert np.all(sources.read(1) == 12)
    palette = ET.parse(target.with_suffix(".qml")).findall(
        "./pipe/rasterrenderer/colorPalette/paletteEntry"
    )
    labels = {int(entry.attrib["value"]): entry.attrib for entry in palette}
    assert labels[100]["label"] == "100 — Water"
    assert all("binnendijks" not in entry["label"] for entry in labels.values())
    assert "Water (buitendijks)" in labels[228]["label"]
    assert "Overig gras/natuur" in labels[182]["label"]
    assert "Agrarisch" not in labels[182]["label"]
    assert labels[0]["alpha"] == "0"
    with rasterio.open(target) as src:
        assert src.read(1).min() == 3
        assert src.read(1).max() == 3


def test_build_resolves_road_conflicts_and_preserves_coverage_and_priority(
    tmp_path, monkeypatch
):
    ground = gpd.GeoDataFrame(
        {"code": [78], "source_code": [2]}, geometry=[box(0, 0, 4, 1)], crs=28992
    )
    roads = gpd.GeoDataFrame(
        {"code": [75, 74, 74, 74], "source_code": [9] * 4},
        geometry=[
            box(0.49, 0.45, 0.51, 0.55),
            box(0.01, 0.05, 0.44, 0.95),
            box(1.02, 0.05, 1.08, 0.95),
            box(2.02, 0.05, 2.08, 0.95),
        ],
        crs=28992,
    )
    building = gpd.GeoDataFrame(
        {"code": [0], "source_code": [10]},
        geometry=[box(2.1, 0.1, 2.2, 0.2)],
        crs=28992,
    )
    _patch_sources(monkeypatch, prepared_sources=[ground, roads, building])
    target = tmp_path / "wegen.tif"
    bouw_functioneel_landgebruik(
        target,
        bounds=(0, 0, 4, 1),
        resolution_m=1,
        gap_fill_distance_m=0,
        output_config=RasterOutputConfig(block_size=16, overview_factors=()),
        download_missing=False,
    )
    with rasterio.open(target) as result:
        np.testing.assert_array_equal(result.read(1), [[75, 74, 0, 78]])
    with rasterio.open(tmp_path / "bronnen" / target.name) as source:
        np.testing.assert_array_equal(source.read(1), [[9, 9, 10, 2]])


def test_build_default_output_is_tiled_512_with_mode_overviews(tmp_path, monkeypatch):
    _patch_sources(monkeypatch)

    target = tmp_path / "landgebruik_default.tif"
    bouw_functioneel_landgebruik(
        gap_fill_distance_m=0,
        target_path=target,
        bounds=(0, 0, 1024, 1024),
        resolution_m=1,
        download_missing=False,
    )

    with rasterio.open(target) as src:
        assert src.profile["tiled"] is True
        assert src.block_shapes == [(512, 512)]
        assert src.overviews(1) == [4, 8, 16, 32, 64, 128, 256]
        assert src.tags(ns="rio_overview")["resampling"] == "mode"
        assert src.nodata == 0
        assert src.descriptions == ("Landgebruik",)


def test_build_accepts_custom_output_config(tmp_path, monkeypatch):
    _patch_sources(monkeypatch)

    target = tmp_path / "landgebruik_custom.tif"
    bouw_functioneel_landgebruik(
        gap_fill_distance_m=0,
        target_path=target,
        bounds=(0, 0, 64, 64),
        resolution_m=1,
        output_config=RasterOutputConfig(block_size=16, overview_factors=(2, 4)),
        download_missing=False,
    )

    with rasterio.open(target) as src:
        assert src.block_shapes == [(16, 16)]
        assert src.overviews(1) == [2, 4]


def test_explicit_landgebied_limits_gap_filling(tmp_path, monkeypatch):
    boundary = tmp_path / "eigen_landsgrens.gpkg"
    gpd.GeoDataFrame(geometry=[box(0, 0, 2, 4)], crs=28992).to_file(
        boundary, layer="landgebied", driver="GPKG"
    )
    donor = gpd.GeoDataFrame(
        {"code": [100], "source_code": [12]},
        geometry=[box(0, 0, 1, 1)],
        crs=28992,
    )
    _patch_sources(monkeypatch, prepared_sources=[donor])
    target = tmp_path / "landgebruik.tif"
    bouw_functioneel_landgebruik(
        target,
        bounds=(0, 0, 4, 4),
        resolution_m=1,
        gap_fill_distance_m=5,
        landgebied_path=boundary,
        download_missing_sources=False,
        output_config=RasterOutputConfig(block_size=16, overview_factors=()),
    )
    with rasterio.open(target) as result:
        values = result.read(1)
    assert np.all(values[:, :2] == 100)
    assert np.all(values[:, 2:] == 0)
