import hashlib
import json
import shutil
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from multiprocessing import get_context
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest
import rasterio
import requests
from pandas.testing import assert_frame_equal
from rasterio.windows import from_bounds

from waterlagen import datastore as default_datastore
from waterlagen._geopandas import read_file
from waterlagen.afwateringseenheden import productie as drainage
from waterlagen.afwateringseenheden.brand_sources import _save_manifest
from waterlagen.areas import area_from_bounds
from waterlagen.autos.productie import main as produce_autos
from waterlagen.datastore import DataStore
from waterlagen.dem.workflow import main as produce_dem
from waterlagen.functioneel_landgebruik import parallel as landuse_parallel
from waterlagen.functioneel_landgebruik import productie as landuse
from waterlagen.inwoners.productie import main as produce_inwoners

FIXTURES = Path(__file__).parent / "fixtures" / "productiereferenties"
WSWO_AREA = (111420, 515250, 111560, 515360)
WSWO_INTERIOR = (111430, 515230, 111570, 515370)
DRAINAGE_AREA = (111698, 515100, 111785, 515179)
DRAINAGE_INTERIOR = (111706, 515108, 111784, 515176)
DRAINAGE_COVERAGE = (111090, 514900, 111900, 515725)
DRAINAGE_TILE = "111600_515000_111800_515200"


@pytest.fixture
def reference_dirs(tmp_path, monkeypatch):
    def reject_request(self, method, url, **kwargs):
        pytest.fail(f"Onverwacht netwerkverzoek in offline productie: {method} {url}")

    monkeypatch.setattr(requests.sessions.Session, "request", reject_request)
    profile = tmp_path / "lege-datastore"
    profile.write_text("DATA_DIR=lege-bronnen\n", encoding="utf-8")
    monkeypatch.setenv("WATERLAGEN_DATASTORE", str(profile))
    empty_store = DataStore(_env_file=profile)
    for field in DataStore.model_fields:
        monkeypatch.setattr(default_datastore, field, getattr(empty_store, field))
    # Een eerder gestarte forkserver kan nog het oorspronkelijke profiel hebben.
    monkeypatch.setattr(
        landuse_parallel,
        "ProcessPoolExecutor",
        partial(ProcessPoolExecutor, mp_context=get_context("spawn")),
    )
    checksums = json.loads((FIXTURES / "sha256.json").read_text(encoding="utf-8"))
    for filename in ("brondata.zip", "referentie.zip"):
        archive = FIXTURES / filename
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == checksums[filename]
        with ZipFile(archive) as fixtures:
            fixtures.extractall(tmp_path / archive.stem)
    return tmp_path / "brondata", tmp_path / "referentie"


def _store(source_data: Path, output: Path) -> DataStore:
    return DataStore(
        _env_file=(), source_data_dir=source_data, processed_data_dir=output
    )


def _assert_raster(
    actual: Path, expected: Path, bounds: tuple[int, int, int, int] | None = None
) -> None:
    with rasterio.open(actual) as result, rasterio.open(expected) as reference:
        assert result.crs == reference.crs
        assert result.count == reference.count == 1
        assert result.dtypes == reference.dtypes
        np.testing.assert_equal(result.nodata, reference.nodata)
        assert result.scales == reference.scales
        assert result.offsets == reference.offsets
        if bounds is None:
            assert result.shape == reference.shape
            assert result.transform == reference.transform
            if reference.colorinterp == (rasterio.enums.ColorInterp.palette,):
                assert result.colormap(1) == reference.colormap(1)
            actual_window = expected_window = None
        else:
            actual_window = from_bounds(*bounds, result.transform)
            expected_window = from_bounds(*bounds, reference.transform)
            assert result.window_transform(actual_window) == reference.window_transform(
                expected_window
            )
        masks = result.read_masks(1, window=actual_window)
        np.testing.assert_array_equal(
            masks, reference.read_masks(1, window=expected_window)
        )
        values = result.read(1, window=actual_window)[masks != 0]
        expected_values = reference.read(1, window=expected_window)[masks != 0]
        if np.issubdtype(values.dtype, np.floating):
            np.testing.assert_allclose(values, expected_values, rtol=0, atol=1e-5)
        else:
            np.testing.assert_array_equal(values, expected_values)


def _assert_layer(
    actual: Path,
    expected: Path,
    layer: str,
    keys: list[str],
    *,
    pair: str | None = None,
) -> None:
    result = read_file(actual, layer=layer).sort_values(keys).reset_index(drop=True)
    reference = (
        read_file(expected, layer=layer).sort_values(keys).reset_index(drop=True)
    )
    assert result.crs == reference.crs
    attribute_columns_to_drop = ["geometry"]
    if pair is not None:
        assert pair and result["output_pair"].eq(pair).all()
        assert result["output_pair"].dtype == reference["output_pair"].dtype
        attribute_columns_to_drop.append("output_pair")
    for frame in (result, reference):
        if "bronbestand" in frame:
            frame["bronbestand"] = (
                frame["bronbestand"]
                .str.replace("\\", "/", regex=False)
                .str.rsplit("/", n=1)
                .str[-1]
            )
    assert_frame_equal(
        result.drop(columns=attribute_columns_to_drop),
        reference.drop(columns=attribute_columns_to_drop),
        atol=1e-8,
        rtol=0,
    )
    assert result.geometry.geom_type.equals(reference.geometry.geom_type)
    assert (
        result.geometry.normalize()
        .geom_equals_exact(reference.geometry.normalize(), tolerance=1e-7)
        .all()
    )


def test_landgebruik_en_hydrodem(reference_dirs, tmp_path, monkeypatch):
    source, expected = reference_dirs
    area = area_from_bounds(WSWO_AREA)
    terrain = source / "ahn" / "dtm_05" / "M_19BZ1.tif"
    products = []
    for size in (200, 400):
        monkeypatch.setattr(landuse, "TEGELGROOTTE_M", size)
        store = _store(source, tmp_path / f"w{size}")
        landuse_raster = landuse.main(
            store, area=area, workers=1, run_id="referentie", offline=True
        )
        dem_raster = produce_dem(
            area=area,
            data_store=store,
            landuse_run=landuse_raster.parent,
            ahn_vrt=terrain,
            workers=1,
            building_workers=1,
            run_id="referentie",
            offline=True,
        )
        products.append((landuse_raster.parent, dem_raster.parent))

    (landuse_run, dem_run), (wider_landuse, wider_dem) = products
    for filename in (
        "functioneel_landgebruik.tif",
        "functioneel_landgebruik_bronnen.tif",
    ):
        _assert_raster(landuse_run / filename, expected / "landgebruik" / filename)
        _assert_raster(landuse_run / filename, wider_landuse / filename, WSWO_INTERIOR)
    building_ids = "functioneel_landgebruik_gebouw_ids.vrt"
    _assert_raster(
        landuse_run / building_ids, expected / "landgebruik" / "gebouw_ids.tif"
    )
    buildings = next((landuse_run / "tiles").rglob("gebouwen.gpkg"))
    with rasterio.open(buildings.with_name("gebouw_ids.tif")) as ids:
        pair = ids.tags()["output_pair"]
    _assert_layer(
        buildings,
        expected / "landgebruik" / "gebouwen.gpkg",
        "gebouwen",
        ["gebouw_id"],
        pair=pair,
    )
    liwo = "buitendijks_gebied_uit_liwo"
    _assert_layer(
        source / "liwo" / f"{liwo}.gpkg",
        expected / "landgebruik" / f"{liwo}.gpkg",
        liwo,
        ["klasse"],
    )
    for filename in ("ahn_bron.tif", "dem_bron.tif", "dem.tif", "dem_float.tif"):
        _assert_raster(dem_run / filename, expected / "dem" / filename)
        _assert_raster(dem_run / filename, wider_dem / filename, WSWO_INTERIOR)
    heights = dem_run / "gebouwhoogten.gpkg"
    _assert_layer(heights, expected / "dem" / heights.name, "gebouwen", ["gebouw_id"])


def test_inwoners_en_autos(reference_dirs, tmp_path):
    source, expected = reference_dirs
    # Gebruik voor beide CBS-producten alle VBO's in dezelfde volledige buurt.
    store = _store(source, tmp_path / "cbs")
    store.bag_file = source / "bag" / "bag-oud-rochdale.gpkg"
    area = area_from_bounds(WSWO_AREA)
    inwoners = produce_inwoners(store, area=area, run_id="referentie", offline=True)
    autos = produce_autos(store, area=area, run_id="referentie", offline=True)
    for actual, layer, key in (
        (store.bag_vbo_path, "bag_vbo", "identificatie"),
        (store.cbs_buurt_path, "cbs_buurt", "buurtcode"),
        (inwoners, "inwoners", "identificatie"),
        (autos, "autos", "identificatie"),
    ):
        _assert_layer(actual, expected / "cbs" / actual.name, layer, [key])
    residents = read_file(inwoners, layer="inwoners")
    cars = read_file(autos, layer="autos")
    assert residents["inwoners_obv_woonvbo"].sum() == pytest.approx(
        760, rel=0, abs=1e-8
    )
    assert residents["inwoners_obv_huishoudens"].sum() == pytest.approx(
        526 * 760 / 480, rel=0, abs=1e-8
    )
    assert cars["personenautos"].sum() == pytest.approx(322, rel=0, abs=1e-8)


def test_afwateringseenheden(reference_dirs, tmp_path, monkeypatch):
    pytest.importorskip("pcraster")
    source, expected = reference_dirs
    area = area_from_bounds(DRAINAGE_AREA)
    products = []
    monkeypatch.setattr(drainage, "DEFAULT_TILE_SIZE_M", 200)
    for buffer in (40, 60):
        monkeypatch.setattr(drainage, "_DEFAULT_TILE_BUFFER_M", buffer)
        store = _store(source, tmp_path / f"a{buffer}")
        archive = store.bgt_dir / area.value / "bgt_kunstwerkdeel.zip"
        if not archive.exists():
            archive.parent.mkdir(parents=True)
            shutil.copyfile(source / "bgt" / "regio-kunstwerkdeel.zip", archive)
            _save_manifest(archive, "bgt_kunstwerkdeel_archive", DRAINAGE_COVERAGE)
        result = drainage.main(
            store, area=area, workers=1, run_id="referentie", offline=True
        )
        products.append(result.parent)

    run, wider_run = products
    tile = run / "berekening" / "tegels" / DRAINAGE_TILE
    wider_tile = wider_run / "berekening" / "tegels" / DRAINAGE_TILE
    for filename in (
        "dem_2m.tif",
        "hydroobject_segment.tif",
        "brandbron.tif",
        "subcatchments.tif",
    ):
        _assert_raster(tile / filename, expected / "afwatering" / filename)
        _assert_raster(tile / filename, wider_tile / filename, DRAINAGE_INTERIOR)
    for filename, layer, keys in (
        ("watersysteem.gpkg", "hydroobject_segment", ["segment_id"]),
        (
            "watersysteem.gpkg",
            "hydroobject_verbinding",
            ["van_segment", "naar_segment", "objecttype", "kunstwerk_bron_id"],
        ),
        ("controle.gpkg", "duikers_waternet", ["bron_id"]),
        ("afwateringseenheden.gpkg", "afvoergebiedaanvoergebied", ["segment_id"]),
    ):
        _assert_layer(run / filename, expected / "afwatering" / filename, layer, keys)
    bgt = "bgt_duikers.gpkg"
    _assert_layer(
        run / "berekening" / "signaalkaart" / bgt,
        expected / "afwatering" / bgt,
        "bgt_duiker",
        ["gml_id"],
    )
    culverts = read_file(run / "controle.gpkg", layer="duikers_waternet")
    inspected = culverts.set_index("bron_id")["behandeling"]
    assert (
        inspected["duikersifonhevel:12.Duikersifonhevel.100017487"] == "primair_primair"
    )
    burning = json.loads((tile / "duiker_inbranding.json").read_text(encoding="utf-8"))
    assert (
        burning["objects"]["duikersifonhevel:12.Duikersifonhevel.100007450"][
            "toegepast"
        ]
        == 14
    )


def test_standaardmaten_productie():
    assert landuse.TEGELGROOTTE_M == 5000
    assert drainage.DEFAULT_TILE_SIZE_M == 10000
    assert drainage._DEFAULT_TILE_BUFFER_M == 2000
