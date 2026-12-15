"""Kies AHN-tegels op dekking en combineer verschillende hoogtecoderingen."""

import hashlib
import json
import os
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
import requests
from rasterio.transform import from_origin
from shapely.geometry import box

from waterlagen._production import ProductionRun, production_run
from waterlagen._sources import SourcePreparation
from waterlagen.ahn import dekking, productie
from waterlagen.ahn import download as ahn_download
from waterlagen.ahn.gti import LAYER
from waterlagen.ahn.provenance import AHNSelection
from waterlagen.areas import area_from_bounds
from waterlagen.datastore import DataStore
from waterlagen.source_provenance import (
    prepare_public_source_files,
    resolve_source_file,
    sha256_file,
)
from wswo_lagen.dem import workflow

FIELDS = {4: "url", 5: "AHN5_05M_M", 6: "dtm_05"}


def write_tile(path, left, values, *, dtype="int16", scale=0.01, nodata=-32768):
    """Write one row of 0.5 m cells starting at ``left``, top at y=1."""
    values = np.array([values] * 2, dtype=dtype)
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=values.shape[1],
        height=2,
        count=1,
        dtype=dtype,
        crs=28992,
        nodata=nodata,
        transform=from_origin(left, 1, 0.5, 0.5),
    ) as dst:
        dst.scales = (scale,)
        dst.write(values, 1)
    return path


def write_index(store, version, sheets):
    """Store an offline tile index: ``{name: (xmin, xmax)}`` with y 0..1."""
    cache = store.ahn_cache() if version == 4 else store.ahn_cache() / f"ahn{version}"
    cache.mkdir(parents=True, exist_ok=True)
    gpd.GeoDataFrame(
        {
            "tile_id": list(sheets),
            FIELDS[version]: [f"https://example.invalid/{name}.tif" for name in sheets],
        },
        geometry=[box(xmin, 0, xmax, 1) for xmin, xmax in sheets.values()],
        crs=28992,
    ).to_file(cache / "ahn_dtm_05_index.gpkg", layer="tiles")


def publish_kilometers(monkeypatch, *, locations, names):
    """Publish named synthetic tiles independently of the expected sheet grid."""
    normal_required = dekking.required
    monkeypatch.setattr(
        dekking,
        "required",
        lambda geometry, product: (
            {
                location: location
                for location in locations
                if dekking.tile_geometry(product, location).intersection(geometry).area
                > 0
            }
            if product.kilometer
            else normal_required(geometry, product)
        ),
    )

    def publication(cache, product):
        tiles = names.get(product, ())
        return dekking.Publication(
            dekking.time.time(),
            "",
            product,
            {tile: f"https://example.invalid/{tile}.TIF" for tile in tiles},
            {tile: dekking.sheet_location(tile) for tile in tiles},
        )

    monkeypatch.setattr(dekking, "publication", publication)


def write_kilometer(store, version, name, height, *, masked=False, scale=0.01, shift=0):
    left, bottom, _, top = dekking.kilometer_bounds(dekking.sheet_location(name))
    path = store.ahn_tiles(version) / f"{name}.tif"
    path.parent.mkdir(parents=True, exist_ok=True)
    dtype, nodata = ("int16", -32768) if scale == 0.01 else ("float32", -9999)
    values = np.full((2000, 2000), height, dtype=dtype)
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True):
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            width=2000,
            height=2000,
            count=1,
            dtype=dtype,
            crs=28992,
            nodata=nodata,
            transform=from_origin(left + shift, top, 0.5, 0.5),
            compress="deflate",
            tiled=True,
            blockxsize=256,
            blockysize=256,
        ) as raster:
            raster.write(values, 1)
            raster.scales = (scale,)
            if masked:
                mask = np.full(values.shape, 255, dtype="uint8")
                mask[0, 1] = 0
                raster.write_mask(mask)
    return path


def read_metres(path):
    with rasterio.open(path) as src:
        data = src.read(1, masked=True).astype("float64") * src.scales[0]
        return data.filled(np.nan)[0]


def version_strip(index, path):
    with rasterio.open(index) as source:
        profile = dict(
            driver="GTiff",
            width=source.width,
            height=2,
            count=1,
            dtype="uint8",
            transform=source.transform,
            crs=source.crs,
        )
    with rasterio.open(path, "w", **profile):
        pass
    return productie.export_ahn_versions(index, [path], path.parent / "export")


def test_ahn_revision_proof_survives_download_staging(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path / "data")
    tile = tmp_path / "supplier.tif"
    with rasterio.open(
        tile,
        "w",
        driver="GTiff",
        width=32,
        height=32,
        count=1,
        dtype="float32",
        crs=28992,
        transform=from_origin(12000, 377016, 0.5, 0.5),
        nodata=-9999,
        tiled=True,
        blockxsize=16,
        blockysize=16,
    ) as raster:
        raster.write(np.ones((32, 32), dtype=np.float32), 1)
    cached = store.ahn_tiles(4) / "M_01.tif"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(tile.read_bytes())
    with rasterio.open(tile, "r+") as raster:
        raster.write(np.full((32, 32), 2, dtype=np.float32), 1)
    raw = tile.read_bytes()
    download_sha256 = hashlib.sha256(raw).hexdigest()
    url = "https://example.org/M_01.tif"
    area = box(12000, 377000, 12016, 377016)
    index = gpd.GeoDataFrame({"url": [url]}, geometry=[area], index=["M_01"], crs=28992)
    monkeypatch.setattr(productie, "get_tiles_features", lambda **kwargs: index)

    def get(requested, **kwargs):
        assert requested == url
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "image/tiff"
        response._content = raw
        return response

    monkeypatch.setattr(ahn_download, "http_get", get)
    register = store.source_data_dir / "source_metadata.json"
    register.parent.mkdir(parents=True, exist_ok=True)
    policy = {"license": "CC0-1.0", "rights": "Intern archiveren toegestaan"}
    register.write_text(
        json.dumps(
            {
                "source:AHN4": policy,
                download_sha256: {"archive_allowed": True},
            }
        ),
        encoding="utf-8",
    )
    selection = productie._prepare_version(
        store, area, SourcePreparation(refresh=True, store=store), 4
    )
    [sheet] = selection.sheets
    assert ".revisies" in sheet.path.parts and sheet.path.is_file()
    run = ProductionRun(tmp_path, {"source_files": {}})
    sources = productie.AHNSelection(publications=[selection]).register(run, store)
    received = sources["ahn4_M_01_tif"]
    assert received.reference is not None
    assert received.reference.sha256 != download_sha256
    acquisition = received.parents["acquisition"]
    assert acquisition.reference == received.reference
    assert acquisition.parents["input_1"].origin.download_url == url
    assert acquisition.parents["input_1"].origin.downloaded_at is not None
    downloaded = received.parents["acquisition"].parents["input_1"].reference
    assert downloaded is not None and downloaded.sha256 == download_sha256
    assert resolve_source_file(store, downloaded).read_bytes() == raw
    assert resolve_source_file(store, received.reference) == sheet.path
    register.write_text(
        json.dumps(
            {
                "source:AHN4": policy,
                download_sha256: {"archive_allowed": True},
                received.reference.sha256: {"archive_allowed": True},
            }
        ),
        encoding="utf-8",
    )

    public = prepare_public_source_files(store, {"ahn_selection": sources})

    assert (
        public["ahn_selection"]["ahn4_M_01_tif"]["reference"]["sha256"]
        == received.reference.sha256
    )


def test_selected_generations_pin_sha256_before_mosaic_reuse(tmp_path, monkeypatch):
    share = tmp_path / "extern"
    store = DataStore(_env_file=(), data_dir=tmp_path, ahn6_data_dir=share)
    newer, other = "AHN6_2026_M_0_0", "AHN5_M_1000_0"
    publish_kilometers(
        monkeypatch,
        locations=("0_0", "1000_0"),
        names={
            dekking.Product.AHN6_KM: (newer,),
            dekking.Product.AHN5_KM: (other,),
        },
    )
    first = write_kilometer(store, 6, newer, 600)
    second = write_kilometer(store, 5, other, 500)
    params = dict(run_id="r", parameters={}, track_source_files=True)
    with production_run(store.processed_data_dir, "dem", "nederland", **params) as run:
        productie.prepare_ahn(
            store,
            box(0, 0, 2000, 1000),
            run.path / "ahn.vrt",
            SourcePreparation(offline=True),
            versions=(6, 5),
            include_version_raster=True,
            run=run,
        )
        selected = run.metadata["source_files"]["ahn_selection"]
        assert selected[f"ahn6_{newer}_tif"]["details"]["survey_year"] == "2026"
        assert selected[f"ahn6_{newer}_msk"]["reference"] is None
        assert selected[f"ahn6_{newer}_tif"]["reference"]["sha256"] == sha256_file(
            first
        )
        assert selected[f"ahn5_{other}_tif"]["reference"]["sha256"] == sha256_file(
            second
        )
        assert selected[f"ahn6_{newer}_tif"]["problem"] == "unknown_conversion"
        assert selected[f"ahn5_{other}_tif"]["problem"] == "unknown_conversion"
    stat = first.stat()
    with first.open("r+b") as output:
        output.write(b"changed")
    os.utime(first, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    with pytest.raises(ValueError, match="gewijzigd"):
        with production_run(
            store.processed_data_dir, "dem", "nederland", resume=True, **params
        ):
            pytest.fail("Gewijzigd AHN-bestand bij hervatten geaccepteerd")


@pytest.mark.parametrize("m_to_cm", [True, False])
def test_latest_uses_disjoint_tiles_and_keeps_masked_cells(
    tmp_path, monkeypatch, m_to_cm
):
    monkeypatch.setattr(productie.settings, "m_to_cm", m_to_cm)
    share = tmp_path / "gedeeld"
    store = DataStore(_env_file=(), data_dir=tmp_path, ahn6_data_dir=share)
    older, newer = "AHN6_2025_M_0_0", "AHN6_2026_M_0_0"
    ahn5_old, ahn5 = "AHN5_M_0_0", "AHN5_M_1000_0"
    ahn4 = "AHN4_M_2000_0"
    publish_kilometers(
        monkeypatch,
        locations=("0_0", "1000_0", "2000_0", "3000_0"),
        names={
            dekking.Product.AHN6_KM: (older, newer),
            dekking.Product.AHN5_KM: (ahn5_old, ahn5),
            dekking.Product.AHN4_KM: (ahn4,),
        },
    )
    original = write_kilometer(store, 6, newer, 6.0, scale=1.0, masked=True)
    before = hashlib.sha256(original.read_bytes()).hexdigest()
    write_kilometer(store, 5, ahn5, 500)
    write_kilometer(store, 4, ahn4, 400)

    target = productie.prepare_ahn(
        store,
        box(0, 0, 3000, 1000),
        tmp_path / "run" / "ahn.vrt",
        SourcePreparation(offline=True),
        versions=productie.LATEST_AHN,
        include_version_raster=True,
    )
    # A separate run must use the same stored metadata for the original
    # kilometer sheets and for any existing normalized copies.
    with monkeypatch.context() as guards:
        open_raster = rasterio.open
        open_file = Path.open

        def prohibit_raster_opens(path, *args, **kwargs):
            assert Path(path).suffix != ".tif", f"AHN-tegel opnieuw geopend: {path}"
            return open_raster(path, *args, **kwargs)

        def prohibit_tiff_reads(path, *args, **kwargs):
            assert path.suffix != ".tif", (
                f"AHN-tegel opnieuw als bestand gelezen: {path}"
            )
            return open_file(path, *args, **kwargs)

        guards.setattr(rasterio, "open", prohibit_raster_opens)
        guards.setattr(Path, "open", prohibit_tiff_reads)
        second = productie.prepare_ahn(
            store,
            box(0, 0, 3000, 1000),
            tmp_path / "second" / "ahn.vrt",
            SourcePreparation(offline=True),
            versions=productie.LATEST_AHN,
            include_version_raster=True,
        )
    with rasterio.open(target) as first_raster, rasterio.open(second) as second_raster:
        assert first_raster.profile == second_raster.profile
        assert first_raster.scales == second_raster.scales
    np.testing.assert_array_equal(read_metres(target), read_metres(second))
    version_path = version_strip(target, tmp_path / "strip.tif")
    sources = gpd.read_file(target, layer=LAYER)
    assert {Path(path).name for path in sources.source_path} == {
        name + ".tif" for name in (newer, ahn5, ahn4)
    }
    assert sorted(tuple(geometry.bounds) for geometry in sources.geometry) == [
        (0, 0, 1000, 1000),
        (1000, 0, 2000, 1000),
        (2000, 0, 3000, 1000),
    ]

    cells = [0, 1, 1999, 2000, 3999, 4000]
    np.testing.assert_allclose(read_metres(target)[cells], [6, np.nan, 6, 5, 5, 4])
    with rasterio.open(target) as heights:
        assert heights.dtypes[0] == ("int16" if m_to_cm else "float32")
    with rasterio.open(version_path) as versions:
        assert versions.read(1)[0, cells].tolist() == [6, 0, 6, 5, 5, 4]
    assert hashlib.sha256(original.read_bytes()).hexdigest() == before


def test_latest_offline_uses_last_publication_and_requires_chosen_local_file(
    tmp_path, monkeypatch
):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    ahn5 = "AHN5_M_0_0"
    names = {
        dekking.Product.AHN6_KM: ("AHN6_2026_M_1000_0",),
        dekking.Product.AHN5_KM: (ahn5,),
    }
    publish_kilometers(monkeypatch, locations=("0_0",), names=names)
    write_kilometer(store, 5, ahn5, 500)
    target = tmp_path / "run" / "ahn.vrt"
    args = (store, box(0, 0, 1000, 1000), target, SourcePreparation(offline=True))
    index = productie.prepare_ahn(
        *args, versions=productie.LATEST_AHN, include_version_raster=True
    )
    assert read_metres(index)[0] == 5
    with rasterio.open(version_strip(index, tmp_path / "strip.tif")) as versions:
        assert versions.read(1)[0, 0] == 5

    ahn6 = "AHN6_2026_M_0_0"
    names[dekking.Product.AHN6_KM] = (ahn6,)
    with pytest.raises(FileNotFoundError, match=ahn6):
        productie.prepare_ahn(
            *args, versions=productie.LATEST_AHN, include_version_raster=True
        )


def test_fixed_ahn5_and_latest_use_different_sheets_and_only_fetch_the_missing_km(
    tmp_path, monkeypatch
):
    from requests import Response

    store = DataStore(_env_file=(), data_dir=tmp_path)
    area = box(0, 0, 2000, 1000)
    first, missing = "AHN5_M_0_0", "AHN5_M_1000_0"
    names = {dekking.Product.AHN5_KM: (first, missing)}
    publish_kilometers(monkeypatch, locations=("0_0", "1000_0"), names=names)
    # Keep one KM file in canonical storage and the other only in a mock HTTP response.
    km = store.ahn_cache() / "ahn5/dtm_05/km"
    km.mkdir(parents=True)
    cached = write_kilometer(store, 5, first, 500).rename(km / f"{first}.tif")
    original = cached.read_bytes()
    old_mtime = cached.stat().st_mtime_ns
    fixture_store = DataStore(_env_file=(), data_dir=tmp_path / "http-fixture")
    payload = write_kilometer(fixture_store, 5, missing, 400).read_bytes()
    calls = []

    def http_get(url, **kwargs):
        calls.append(url)
        assert url == f"https://example.invalid/{missing}.TIF"
        response = Response()
        response.status_code = 200
        response._content = payload
        return response

    monkeypatch.setattr(ahn_download, "http_get", http_get)
    monkeypatch.setattr(
        dekking,
        "refresh",
        lambda cache, _, *, product, **kw: dekking.publication(cache, product),
    )
    top = write_tile(store.ahn_cache() / "ahn5/dtm_05/top/M_01AA1.tif", 0, [123])
    top_name, top_location = "2025_M_01AA1", "0_0_2000_1000"
    publication = dekking.Publication(
        dekking.time.time(),
        "",
        dekking.Product.AHN5_TOP,
        {top_name: f"https://example.invalid/{top_name}.TIF"},
        {top_name: top_location},
    )
    fixed_coverage = dekking.SheetCoverage({top_location: "M_01AA1"}, publication)

    fixed = productie.prepare_ahn_selection(
        store,
        area,
        SourcePreparation(offline=True),
        versions=(5,),
        fixed_coverage=fixed_coverage,
    )
    assert [(sheet.name, sheet.path) for sheet in fixed.publications[0].sheets] == [
        (top_name, top)
    ]
    assert calls == []

    latest = productie.prepare_ahn_selection(
        store, area, SourcePreparation(), versions=productie.LATEST_AHN
    )
    assert [group.product for group in latest.publications] == [dekking.Product.AHN5_KM]
    assert [sheet.path for sheet in latest.publications[0].sheets] == [
        cached,
        km / f"{missing}.tif",
    ]
    assert calls == [f"https://example.invalid/{missing}.TIF"]
    assert cached.read_bytes() == original
    assert cached.stat().st_mtime_ns == old_mtime
    offline = productie.prepare_ahn_selection(
        store, area, SourcePreparation(offline=True), versions=productie.LATEST_AHN
    )
    assert offline.publications[0].sheets == latest.publications[0].sheets
    assert len(calls) == 1


def test_drainage_selects_all_2941_published_kilometer_sheets(tmp_path, monkeypatch):
    locations = tuple(f"{x}_413000" for x in range(1000, 3_002_000, 1000))
    unpublished = set(locations[99:159])
    published = [location for location in locations if location not in unpublished]
    names = {
        dekking.Product.AHN5_KM: tuple(f"AHN5_M_{loc}" for loc in published[:-11]),
        dekking.Product.AHN4_KM: tuple(f"AHN4_M_{loc}" for loc in published[-11:]),
    }
    publish_kilometers(monkeypatch, locations=locations, names=names)
    chosen = productie._select_latest(
        tmp_path,
        box(1000, 413000, 3_002_000, 414000),
        SourcePreparation(offline=True),
        productie.LATEST_AHN,
        allow_unpublished=True,
    )
    assert [(version, len(selected)) for version, _, selected in chosen] == [
        (5, 2930),
        (4, 11),
    ]
    assert {loc for _, _, selected in chosen for loc in selected} == set(published)
    assert "100000_413000" in unpublished


@pytest.mark.parametrize(
    "version, product, tile, location, blank_location",
    [
        (5, dekking.Product.AHN4_TOP, "M_01AA1", "0_0_1000_1000", "1000_0_2000_1000"),
        (6, dekking.Product.AHN5_KM, "AHN5_M_0_0", "0_0", "1000_0"),
        (6, dekking.Product.AHN4_KM, "AHN4_M_0_0", "0_0", "1000_0"),
    ],
)
def test_drainage_fixed_generation_requires_otherwise_published_locations(
    tmp_path, monkeypatch, version, product, tile, location, blank_location
):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    name = location if product.kilometer else tile
    requested = []

    def publication(cache, candidate):
        requested.append(candidate)
        urls = (
            {tile: f"https://example.invalid/{tile}.TIF"}
            if candidate == product
            else {}
        )
        return dekking.Publication(
            dekking.time.time(), "", candidate, urls, dict.fromkeys(urls, location)
        )

    monkeypatch.setattr(dekking, "publication", publication)
    monkeypatch.setattr(
        dekking,
        "required",
        lambda geometry, candidate: {location: name, blank_location: "UNPUBLISHED"},
    )
    target = tmp_path / "ahn.gti.gpkg"
    with pytest.raises(
        ValueError, match=rf"AHN{version}.*{name}.*--ahn-version latest"
    ) as error:
        productie.prepare_ahn(
            store,
            box(0, 0, 2000, 1000),
            target,
            SourcePreparation(offline=True),
            versions=(version,),
            publication_coverage=True,
        )
    assert "UNPUBLISHED" not in str(error.value)
    assert requested == (
        list(dekking.KILOMETER.values())
        if product.kilometer
        else [dekking.Product.AHN4_TOP, dekking.Product.AHN5_TOP]
    )
    assert not target.exists()


@pytest.mark.parametrize("downloaded", ["valid", "missing", "invalid"])
def test_drainage_online_requires_the_selected_raster(
    tmp_path, monkeypatch, downloaded
):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    new = "AHN6_2026_M_0_0"
    old = "AHN5_M_0_0"
    publish_kilometers(
        monkeypatch,
        locations=("0_0", "1000_0"),
        names={dekking.Product.AHN6_KM: (new,), dekking.Product.AHN5_KM: (old,)},
    )
    original = write_kilometer(store, 5, old, 500)
    payload = b"geen raster"
    if downloaded == "valid":
        supplier = DataStore(_env_file=(), data_dir=tmp_path / "supplier")
        payload = write_kilometer(supplier, 6, new, 600).read_bytes()
    calls = []

    def http_get(url, **kwargs):
        calls.append(url)
        response = requests.Response()
        response.url = url
        response.status_code = 404 if downloaded == "missing" else 200
        response._content = payload
        return response

    monkeypatch.setattr(ahn_download, "http_get", http_get)
    monkeypatch.setattr(ahn_download, "RETRY_DELAY_S", 0)
    monkeypatch.setattr(
        dekking,
        "refresh",
        lambda cache, _, *, product, **kw: dekking.publication(cache, product),
    )
    target = tmp_path / "ahn.gti.gpkg"
    args = (store, box(0, 0, 2000, 1000), target, SourcePreparation())
    options = dict(versions=productie.LATEST_AHN, publication_coverage=True)
    if downloaded == "valid":
        assert read_metres(productie.prepare_ahn(*args, **options))[0] == 6
    else:
        with pytest.raises(RuntimeError, match=new):
            productie.prepare_ahn(*args, **options)
        assert not target.exists()
    assert read_metres(original)[0] == 5
    assert set(calls) == {f"https://example.invalid/{new}.TIF"}


@pytest.mark.parametrize("versions", [productie.LATEST_AHN, (6,)])
def test_drainage_stops_when_no_sheet_is_published(tmp_path, monkeypatch, versions):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    publish_kilometers(monkeypatch, locations=("0_0",), names={})
    with pytest.raises(ValueError, match="Geen gepubliceerde AHN-tegels"):
        productie.prepare_ahn(
            store,
            box(0, 0, 1000, 1000),
            tmp_path / "ahn.gti.gpkg",
            SourcePreparation(offline=True),
            versions=versions,
            publication_coverage=True,
        )


def test_run_keeps_realized_selection_after_publication_changes(tmp_path, monkeypatch):
    from requests import Response

    store = DataStore(_env_file=(), data_dir=tmp_path)
    ahn6, ahn5 = "AHN6_2025_M_0_0", "AHN5_M_1000_0"
    names = {
        dekking.Product.AHN6_KM: (ahn6,),
        dekking.Product.AHN5_KM: (ahn5,),
    }
    publish_kilometers(monkeypatch, locations=("0_0", "1000_0"), names=names)
    first = write_kilometer(store, 6, ahn6, 600)
    second = write_kilometer(store, 5, ahn5, 500)

    def prepare(run, *, offline=True):
        return productie.prepare_ahn(
            store,
            box(0, 0, 2000, 1000),
            run.path / "ahn.vrt",
            SourcePreparation(offline=offline),
            versions=productie.LATEST_AHN,
            include_version_raster=True,
            run=run,
        )

    def production(run_id, **options):
        return production_run(
            tmp_path, "dem", "gebied", run_id=run_id, parameters={}, **options
        )

    with production("original") as run:
        original = prepare(run)
    metadata_path = original.parent / "run.json"
    original_timestamp = original.stat().st_mtime_ns
    latest = store.ahn_cache() / "ahn_latest_dtm_05.gti.gpkg"
    initial = gpd.read_file(latest, layer=LAYER)
    assert initial.set_index("rd_location").generation.to_dict() == {
        "0_0": 6,
        "1000_0": 5,
    }
    new_ahn6 = "AHN6_2026_M_1000_0"
    names[dekking.Product.AHN6_KM] = (ahn6, new_ahn6)
    remote = DataStore(_env_file=(), data_dir=tmp_path / "remote")
    response_tiff = write_kilometer(remote, 6, new_ahn6, 700).read_bytes()
    requested = []

    def download(url, **options):
        requested.append(url)
        response = Response()
        response.status_code = 200
        response._content = response_tiff
        response.headers["Content-Type"] = "image/tiff"
        return response

    monkeypatch.setattr(ahn_download, "http_get", download)
    monkeypatch.setattr(
        dekking,
        "refresh",
        lambda cache, _, *, product, **kw: dekking.publication(cache, product),
    )

    stored = json.loads(metadata_path.read_text(encoding="utf-8"))
    selection = AHNSelection.model_validate(stored["source_provenance"]["ahn"])
    assert {
        (sheet.location, group.generation): (sheet.name, sheet.path)
        for group in selection.publications
        for sheet in group.sheets
    } == {("0_0", 6): (ahn6, first), ("1000_0", 5): (ahn5, second)}
    for group in selection.publications:
        assert group.catalog_checked
        assert group.catalog_url == group.product.url
        for sheet in group.sheets:
            assert (
                sheet.catalog_download_url
                == f"https://example.invalid/{sheet.name}.TIF"
            )

    with production("current") as run:
        current = prepare(run, offline=False)
    assert requested == [f"https://example.invalid/{new_ahn6}.TIF"]
    local = gpd.read_file(latest, layer=LAYER)
    assert local.set_index("rd_location").generation.to_dict() == {
        "0_0": 6,
        "1000_0": 6,
    }
    with production("original", resume=True) as run:
        prepare(run)
    assert original.stat().st_mtime_ns == original_timestamp
    assert read_metres(original)[2000] == 5
    assert read_metres(current)[2000] == 7
    assert (
        json.loads(metadata_path.read_text(encoding="utf-8"))["source_provenance"]
        == stored["source_provenance"]
    )
    original.unlink()
    with production("original", resume=True) as run:
        assert prepare(run) == original
    assert read_metres(original)[2000] == 5
    assert len(requested) == 1
    second.with_suffix(".tif.msk").touch()
    with pytest.raises(ValueError, match="AHN-bronbestand gewijzigd"):
        with production("original", overwrite=True) as run:
            prepare(run)


def test_refresh_same_sheet_name_keeps_previous_runs_on_original_bytes(
    tmp_path, monkeypatch
):
    from requests import Response

    store = DataStore(_env_file=(), data_dir=tmp_path)
    name = "AHN6_2026_M_0_0"
    publish_kilometers(
        monkeypatch, locations=("0_0",), names={dekking.Product.AHN6_KM: (name,)}
    )
    original = write_kilometer(store, 6, name, 500)
    original_bytes = original.read_bytes()
    remote = DataStore(_env_file=(), data_dir=tmp_path / "remote")
    new_bytes = write_kilometer(remote, 6, name, 800).read_bytes()
    requests = []

    def download(url, **options):
        requests.append(url)
        response = Response()
        response.status_code = 200
        response._content = new_bytes
        response.headers["Content-Type"] = "image/tiff"
        return response

    monkeypatch.setattr(ahn_download, "http_get", download)
    monkeypatch.setattr(
        dekking,
        "refresh",
        lambda cache, _, *, product, **kw: dekking.publication(cache, product),
    )

    def prepare(run_id, preparation, *, resume=False):
        with production_run(
            tmp_path, "dem", "gebied", run_id=run_id, resume=resume, parameters={}
        ) as run:
            return productie.prepare_ahn(
                store,
                box(0, 0, 1000, 1000),
                run.path / "ahn.vrt",
                preparation,
                versions=(6,),
                include_version_raster=True,
                run=run,
            )

    previous = prepare("previous", SourcePreparation(offline=True))
    with rasterio.open(previous) as live:
        refreshed = prepare("refresh", SourcePreparation(refresh=True))
        assert live.read(1, window=rasterio.windows.Window(0, 0, 1, 1)).item() == 500
    assert read_metres(refreshed)[0] == 8
    assert (
        read_metres(prepare("previous", SourcePreparation(offline=True), resume=True))[
            0
        ]
        == 5
    )
    assert read_metres(prepare("new", SourcePreparation(offline=True)))[0] == 8
    assert original.read_bytes() == original_bytes
    assert requests == [f"https://example.invalid/{name}.TIF"]


def test_latest_requires_all_sheets_before_tile_download(tmp_path, monkeypatch):
    locations = tuple(f"{i * 1000}_0" for i in range(10))
    names = {
        dekking.Product.AHN6_KM: tuple(
            f"AHN6_2026_M_{location}" for location in locations[:-1]
        )
    }
    publish_kilometers(monkeypatch, locations=locations, names=names)
    monkeypatch.setattr(
        productie,
        "_prepare_tiles",
        lambda *a, **k: pytest.fail("tile preparation begun"),
    )
    store = DataStore(_env_file=(), data_dir=tmp_path)
    target = tmp_path / "run" / "ahn.vrt"
    with pytest.raises(ValueError, match="9000_0"):
        productie.prepare_ahn(
            store,
            box(0, 0, 10000, 1000),
            target,
            SourcePreparation(offline=True),
            versions=productie.LATEST_AHN,
        )
    assert not target.parent.exists()

    names.clear()
    with pytest.raises(ValueError, match="0_0.*9000_0"):
        productie.prepare_ahn(
            store,
            box(0, 0, 10000, 1000),
            target,
            SourcePreparation(offline=True),
            versions=productie.LATEST_AHN,
        )


def test_shifted_kilometer_raster_is_rejected_before_mosaic(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    name = "AHN6_2026_M_0_0"
    publish_kilometers(
        monkeypatch, locations=("0_0",), names={dekking.Product.AHN6_KM: (name,)}
    )
    write_kilometer(store, 6, name, 600, shift=0.5)
    target = tmp_path / "run" / "ahn.vrt"
    with pytest.raises(ValueError, match="onjuiste RD-kilometergrenzen"):
        productie.prepare_ahn(
            store,
            box(0, 0, 1000, 1000),
            target,
            SourcePreparation(offline=True),
            versions=productie.LATEST_AHN,
        )
    assert not target.parent.exists()


def test_unreachable_shared_folder_uses_local_download(tmp_path, monkeypatch):
    """Daniel's review: a disconnected share must not block local tiles."""
    store = DataStore(
        _env_file=(),
        data_dir=tmp_path,
        ahn4_data_dir=tmp_path / "losgekoppeld",
        ahn_download_dir=tmp_path / "lokaal",
    )
    write_index(store, 4, {"M_01": (0, 2)})
    local = write_tile(tmp_path / "lokaal" / "AHN4" / "M_01.tif", 0, [1, 2, 3, 4])
    monkeypatch.delenv("WATERLAGEN_INTERACTIVE_DOWNLOAD", raising=False)
    selection = productie._prepare_version(
        store, box(0, 0, 2, 1), SourcePreparation(offline=True), 4
    )
    assert [sheet.path for sheet in selection.sheets] == [local]


def test_centimetre_conversion_rounds_and_rejects_overflow():
    heights = np.array([[1.239, -0.016, -1.999, np.nan, -9999.0]], dtype="float32")
    stored, nodata = ahn_download.array_float_m_to_cm_int(heights, nodata=-9999.0)
    assert nodata == -32768
    np.testing.assert_array_equal(stored, [[124, -2, -200, -32768, -32768]])
    with pytest.raises(ValueError, match="Int16-bereik"):
        ahn_download.array_float_m_to_cm_int(
            np.array([[327.68]], dtype="float32"), nodata=None
        )


def test_damaged_tile_is_not_reused(tmp_path):
    tile = write_tile(tmp_path / "tegel.tif", 0, list(range(64)))
    assert ahn_download._is_reusable_ahn_tile(tile)
    tile.write_bytes(tile.read_bytes()[:-40])
    assert not ahn_download._is_reusable_ahn_tile(tile)


def test_vrt_of_an_empty_download_folder_reports_missing_tiles(tmp_path):
    with pytest.raises(FileNotFoundError, match="Geen AHN-tegels"):
        ahn_download.create_vrt_file(Path(tmp_path))


def test_ahn_metadata_cache_does_not_follow_the_results_folder(tmp_path):
    shared = {
        "_env_file": (),
        "data_dir": tmp_path,
        "ahn_data_dir": tmp_path / "archief",
    }
    standard = DataStore(**shared)
    elsewhere = DataStore(**shared, processed_data_dir=tmp_path / "andere uitvoer")
    assert standard.ahn_cache() == elsewhere.ahn_cache()
    assert standard.ahn_cache() == standard.source_data_dir / "ahn"


def test_normalized_tiles_retain_their_archive_identity(tmp_path, monkeypatch):
    # Exercise the full temporary raster and manifest paths on Windows.
    source_dir = tmp_path / "brongegevens".ljust(160 - len(str(tmp_path)) - 1, "_")
    store = DataStore(_env_file=(), data_dir=tmp_path, source_data_dir=source_dir)
    monkeypatch.setattr(productie.settings, "m_to_cm", True)
    first, second = (
        write_tile(
            tmp_path / archive / "M_01.tif",
            0,
            [height],
            dtype="float32",
            scale=1.0,
            nodata=-9999,
        )
        for archive, height in [("archief_a", 1.5), ("archief_b", 4.5)]
    )
    newer = write_tile(tmp_path / "newer.tif", 0, [600])
    first_sources = productie._normalize_sources(store, {first: 4, newer: 6})
    second_sources = productie._normalize_sources(store, {second: 4, newer: 6})
    first_copy = next(path for path, version in first_sources.items() if version == 4)
    second_copy = next(path for path, version in second_sources.items() if version == 4)
    assert first_copy != second_copy
    assert len(first_copy.parent.name) == 16
    np.testing.assert_allclose(read_metres(first_copy), [1.5])
    np.testing.assert_allclose(read_metres(second_copy), [4.5])


def test_same_stat_ahn_change_keeps_old_normalized_tile(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    monkeypatch.setattr(productie.settings, "m_to_cm", True)
    original = write_tile(
        tmp_path / "M_01.tif", 0, [1.5], dtype="float32", scale=1, nodata=-9999
    )
    other = write_tile(tmp_path / "M_02.tif", 0.5, [600])
    sources = {original: 4, other: 6}
    old_copy = next(iter(productie._normalize_sources(store, sources)))
    old_stat = original.stat()
    with rasterio.open(original, "r+") as dataset:
        dataset.write(np.full((2, 1), 4.5, dtype="float32"), 1)
    os.utime(original, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    assert original.stat().st_size == old_stat.st_size
    new_copy = next(iter(productie._normalize_sources(store, sources)))
    assert old_copy != new_copy
    np.testing.assert_allclose(read_metres(old_copy), [1.5])
    np.testing.assert_allclose(read_metres(new_copy), [4.5])


def test_changed_normalized_copy_is_rebuilt(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    monkeypatch.setattr(productie.settings, "m_to_cm", True)
    original = write_tile(
        tmp_path / "M_01.tif", 0, [1.5], dtype="float32", scale=1, nodata=-9999
    )
    other = write_tile(tmp_path / "M_02.tif", 0.5, [600])
    sources = {original: 4, other: 6}
    with productie.open_validation_cache(store.ahn_cache()) as validations:
        normalized = productie._normalize_sources(
            store, sources, validation_cache=validations
        )
    copy = next(iter(normalized))
    copy.write_bytes(b"invalid")

    with productie.open_validation_cache(store.ahn_cache()) as validations:
        rebuilt = productie._normalize_sources(
            store, sources, validation_cache=validations
        )

    assert rebuilt == normalized
    np.testing.assert_allclose(read_metres(copy), [1.5])


def test_dem_refuses_to_resume_with_the_previous_ahn_selection(tmp_path, monkeypatch):
    store = DataStore(_env_file=(), data_dir=tmp_path)
    area = area_from_bounds((100000, 510000, 100010, 510010))
    options = dict(area=area, data_store=store, run_id="bronproef", offline=True)

    def no_landuse(*args, **kwargs):
        raise RuntimeError("stop before reading input data")

    monkeypatch.setattr(workflow, "resolve_landuse", no_landuse)
    with pytest.raises(RuntimeError, match="stop before reading"):
        workflow.main(**options)
    manifest = store.processed_data_dir / "dem" / area.value / "bronproef" / "run.json"
    saved = json.loads(manifest.read_text(encoding="utf-8"))
    saved["parameters"].pop("ahn_sheet_layout")
    manifest.write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(ValueError, match="andere instellingen"):
        workflow.main(**options, resume=True)


def test_two_processes_share_normalized_cache_after_interrupted_writer(
    tmp_path, monkeypatch
):
    import subprocess
    import sys

    store = DataStore(_env_file=(), data_dir=tmp_path)
    monkeypatch.setattr(productie.settings, "m_to_cm", True)
    old = write_tile(
        tmp_path / "orig.tif", 0, [3], dtype="float32", scale=1, nodata=-9999
    )
    newer = write_tile(tmp_path / "new.tif", 1, [600])
    original = old.read_bytes()
    real_write = productie._write_normalized

    def interrupted(*args):
        real_write(*args)
        raise RuntimeError("writer stopped before manifest")

    monkeypatch.setattr(productie, "_write_normalized", interrupted)
    with pytest.raises(RuntimeError, match="before manifest"):
        productie._normalize_sources(store, {old: 4, newer: 6})
    assert not list(store.ahn_cache().rglob("*.inputs.json"))

    code = """
from pathlib import Path
import sys
from waterlagen.ahn import productie
from waterlagen.datastore import DataStore
root = Path(sys.argv[1])
store = DataStore(_env_file=(), data_dir=root)
productie.settings.m_to_cm = True
sources = productie._normalize_sources(store, {root/'orig.tif': 4, root/'new.tif': 6})
productie._mosaic(root / sys.argv[2] / 'ahn.vrt', sources)
"""
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(tmp_path), run],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for run in ("run-a", "run-b")
    ]
    for process in processes:
        stdout, stderr = process.communicate(timeout=30)
        assert not process.returncode, stdout + stderr
    for run in ("run-a", "run-b"):
        np.testing.assert_allclose(
            read_metres(tmp_path / run / "ahn.vrt"), [3, np.nan, 6]
        )
        with rasterio.open(tmp_path / run / "ahn_versie.vrt") as raster:
            assert raster.read(1)[0].tolist() == [4, 0, 6]
    assert len(list(store.ahn_cache().rglob("*.inputs.json"))) == 1
    assert old.read_bytes() == original
