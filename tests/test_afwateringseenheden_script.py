import json
from shutil import copy2, copytree, ignore_patterns
from types import SimpleNamespace
from unittest.mock import Mock

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from afwateringseenheden import Brandlaag, BrandlagenConfig
from afwateringseenheden import productie as production
from afwateringseenheden.model import (
    CONNECTIONS_LAYER,
    SEGMENTS_LAYER,
    UNITS_LAYER,
    append_model_data,
    read_model,
)
from afwateringseenheden.workflow import (
    CALCULATION_NETWORK,
    INSPECTION_LAYERS,
    _network_run_dir,
)
from shapely.geometry import LineString, Point, box
from waterlagen.areas import ProductionArea, area_from_bounds
from waterlagen.datastore import DataStore


def test_small_waternet_workflow_create_resume_and_overwrite(tmp_path):
    from afwateringseenheden import (
        prepare_watersysteem,
        prepare_watersysteem_rasters,
        write_watersysteem,
    )
    from afwateringseenheden.waternet import prepare_waternet
    from test_afwateringseenheden_duikers import ahn
    from test_afwateringseenheden_waternet import line, optional, sources
    from waterlagen.raster.grid import RasterGrid

    data = sources(
        primary=[line((1, 10), (19, 10))],
        secondary=[line((15, 1), (15, 10))],
        culverts=[line((6, 10), (12, 10))],
    )
    data.primary["bron_id"] = "primary"
    data.targets["bron_id"] = "primary"
    data.secondary["bron_id"] = "secondary"
    network = prepare_watersysteem(
        data.targets, data.points, duikersifonhevel=data.culverts
    )
    source = ahn(tmp_path)
    grid = RasterGrid.from_bounds((0, 0, 20, 20), resolution=1, crs=data.primary.crs)
    previous_times = None
    previous_arrays = None
    for mode in ("create", "resume", "overwrite"):
        path = write_watersysteem(
            hydroobject_primair=data.primary,
            hydroobject_secundair=data.secondary,
            watersysteem=network,
            output_path=tmp_path / "watersysteem.gpkg",
            overwrite=mode == "overwrite",
        )
        prepare_waternet(
            data,
            optional(),
            [grid],
            path,
            BrandlagenConfig(),
            primary_culvert_pieces=network.hydroobject_primair_delen,
        )
        rasters = prepare_watersysteem_rasters(
            box(*grid.bounds),
            burn_depth_m=2,
            ahn_vrt_path=source,
            watersysteem_path=path,
            output_dir=tmp_path / "rasters",
            resolution_m=1,
            overwrite=mode == "overwrite",
        )
        with rasterio.open(rasters.dem_path) as dem:
            elevations = dem.read(1)
            assert elevations[dem.index(3, 10)] == 6
            assert elevations[dem.index(8, 10)] == 10
        with rasterio.open(rasters.hydroobject_segment_path) as targets:
            ids = targets.read(1)
            assert ids[targets.index(3, 10)] > 0
            assert ids[targets.index(8, 10)] == 0
        arrays = (elevations, ids)
        times = (path.stat().st_mtime_ns, rasters.dem_path.stat().st_mtime_ns)
        if previous_arrays is not None:
            for actual, expected in zip(arrays, previous_arrays, strict=True):
                np.testing.assert_array_equal(actual, expected)
            if mode == "resume":
                assert times == previous_times
            else:
                assert all(a != b for a, b in zip(times, previous_times, strict=True))
        previous_arrays, previous_times = arrays, times


@pytest.mark.parametrize("name", ["nederland", "alkmaar", "waterschap_38", "bounds"])
@pytest.mark.parametrize("optional_burn", [False, True])
@pytest.mark.parametrize("dem_resampling", [None, "bilinear", "average"])
def test_one_area_product_with_full_tiles_and_selected_authorities(
    tmp_path, monkeypatch, name, optional_burn, dem_resampling
):
    method_options = (
        {} if dem_resampling is None else {"dem_resampling": dem_resampling}
    )
    dem_resampling = dem_resampling or "min"
    store = DataStore(data_dir=tmp_path, _env_file=None)
    area = ProductionArea(name, box(150100, 400100, 151000, 401000), "EPSG:28992")
    if name == "bounds":
        area = area_from_bounds(area.geometry.bounds)
        name = area.value
    hydamo = store.hydamo_dir / "hydamo.gpkg"
    boundary = tmp_path / "boundary.gpkg"
    ahn = tmp_path / "ahn.vrt"
    gpd.GeoDataFrame(
        geometry=[box(149000, 399000, 161000, 411000)], crs=area.crs
    ).to_file(boundary, layer="landgebied")
    ahn.write_text("<VRTDataset />")
    hydro = gpd.GeoDataFrame(
        {
            "categorieoppwaterlichaam": ["primair", "secundair"],
            "nen3610id": ["NL.WBHCODE.38.p", "NL.WBHCODE.30.s"],
        },
        geometry=[LineString([(150000, 400000), (151000, 401000)])] * 2,
        crs=28992,
    )
    hydro.to_file(hydamo, layer="hydroobject")
    points = gpd.GeoDataFrame(
        {"nen3610id": ["NL.WBHCODE.38.point"]},
        geometry=[Point(150000, 400000)],
        crs=28992,
    )
    for layer in ("gemaal", "stuw"):
        points.to_file(hydamo, layer=layer)
    gpd.GeoDataFrame({"nen3610id": []}, geometry=[], crs=28992).to_file(
        hydamo, layer="duikersifonhevel"
    )
    rws = hydro.iloc[:1].copy()
    rws["nen3610id"] = "NL.WBHCODE.80.rws"
    rws.to_file(store.hydamo_dir / "rws_hydamo.gpkg", layer="hydroobject")
    monkeypatch.setattr(production, "require_pcraster", Mock())
    monkeypatch.setattr(production, "ensure_land_boundary", Mock(return_value=boundary))
    prepare_ahn = Mock(return_value=ahn)
    monkeypatch.setattr(production, "prepare_ahn", prepare_ahn)
    prepare = Mock(wraps=production.prepare_watersysteem)
    monkeypatch.setattr(production, "prepare_watersysteem", prepare)
    bgt_source = tmp_path / "bgt_signalen.gpkg"
    gpd.GeoDataFrame(
        {"gml_id": [], "identificatie.lokaalID": []}, geometry=[], crs=28992
    ).to_file(bgt_source, layer="bgt_duiker")
    monkeypatch.setattr(
        production, "prepare_bgt_signal_source", Mock(return_value=bgt_source)
    )

    def calculate_result(*args, **kwargs):
        target = kwargs["merged_output_path"]
        target.unlink(missing_ok=True)
        network = kwargs["watersysteem_path"]
        segment = gpd.read_file(network, layer=SEGMENTS_LAYER).iloc[0]
        areas = gpd.GeoDataFrame(
            {"segment_id": [segment.segment_id], "segment_key": [segment.segment_key]},
            geometry=[area.geometry],
            crs=area.crs,
        )
        areas.to_file(target, layer="afvoergebiedaanvoergebied")
        append_model_data(target, network, area.geometry, kwargs["model_metadata"])
        return SimpleNamespace(merged_path=target, skipped_tile_ids=())

    calculate = Mock(side_effect=calculate_result)
    monkeypatch.setattr(production, "calculate_afwateringseenheden_tiles", calculate)

    def prepare_waternet(sources, optional, grids, network_path, config, **kwargs):
        # Check the production contract without allocating 49 million cells
        # for every independent combination of area and command options.
        assert len(grids) == 1
        grid = grids[0]
        assert grid.bounds == (148000, 398000, 162000, 412000)
        assert grid.width == grid.height == 7000
        assert grid.resolution == 2
        assert set(sources.primary.waterbeheercode) == {"38", "80"}
        assert sources.culverts.empty
        assert optional.empty is (not optional_burn)
        assert config == (brandlagen or BrandlagenConfig())
        pieces = kwargs["primary_culvert_pieces"]
        assert set(pieces.bron_id) == set(sources.primary.bron_id)
        assert pieces.brandgeschikt.all()
        assert network_path.is_file()
        directory = _network_run_dir(network_path) / "berekening" / "waterlopen_duikers"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "manifest.json").write_text("{}", encoding="utf-8")

    waternet = Mock(side_effect=prepare_waternet)
    monkeypatch.setattr(production, "prepare_waternet", waternet)
    config = None
    if optional_burn:
        source = tmp_path / "burn.gpkg"
        gpd.GeoDataFrame(geometry=[area.geometry], crs=area.crs).to_file(
            source, layer="objects"
        )
        config = BrandlagenConfig(
            (Brandlaag(source, "objects"),), brandwaarde=1, prioriteit=0
        )
    brandlagen = config
    snap_options = {"waterloop_snapafstand": 1} if optional_burn else {}
    expected_snap = 1 if optional_burn else 2.0
    result = production.main(
        store,
        area=area,
        run_id="test",
        offline=True,
        workers=2,
        brandlagen=config,
        **method_options,
        **snap_options,
    )
    assert (
        result
        == store.processed_data_dir
        / "afwateringseenheden"
        / name
        / "test"
        / "afwateringseenheden.gpkg"
    )
    calculate.assert_called_once()
    waternet.assert_called_once()
    assert calculate.call_args.args[0].equals(area.geometry)
    assert calculate.call_args.kwargs["clip_to_area"] is False
    assert calculate.call_args.kwargs["dem_resampling"] == dem_resampling
    assert calculate.call_args.kwargs["workers"] == 2
    assert calculate.call_args.kwargs["tile_size_m"] == 10000
    assert calculate.call_args.kwargs["tile_buffer_m"] == 2000
    metadata_path = result.parent / "run.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert metadata["parameters"]["dem_resampling"] == dem_resampling
    assert metadata["parameters"]["waterloop_snapafstand"] == expected_snap
    assert metadata["parameters"]["ahn_version"] == "latest"
    assert metadata["parameters"]["tile_size_m"] == 10000
    assert calculate.call_args.kwargs["brandlagen"] == (config or BrandlagenConfig())
    assert calculate.call_args.kwargs["output_dir"] == (
        result.parent / "berekening" / "tegels"
    )
    assert prepare_ahn.call_args.args[2] == (
        result.parent / "berekening" / "ahn" / "ahn.vrt"
    )
    assert (result.parent / "brandlagen.gpkg").is_file()
    model = read_model(result)
    assert model.parameters["dem_resampling"] == dem_resampling
    assert model.area_name == name
    assert model.parameters["max_segment_length_m"] == 500
    assert model.parameters["resolution_m"] == 2
    assert set(model.sources) >= {"hydamo", "rijkswateren", "bgt_duikers", "ahn"}
    signals = gpd.read_file(
        result.parent / "signaalkaart.gpkg", layer="duikers_afwateringsgrens"
    )
    assert signals.empty
    assert list(signals.columns) == ["id", "bronhouder", "geometry"]
    assert (
        result.parent / "berekening" / "watersysteem" / "watersysteem.gpkg"
    ).is_file()
    assert (
        result.parent / "berekening" / "waterlopen_duikers" / "manifest.json"
    ).is_file()
    for old_directory in ("input", "intern", "waternet", "tiles"):
        assert not (result.parent / old_directory).exists()
    if optional_burn:
        assert (
            result.parent / "berekening" / "tegels" / "brandlagen_voorbereid.gpkg"
        ).exists()
    expected = {"38"} if name == "waterschap_38" else {"38", "80"}
    assert (result.parent / "controle.gpkg").is_file()
    assert prepare.call_args.kwargs["duikersifonhevel"].empty
    assert prepare.call_args.kwargs["duiker_tolerance"] == 0.5
    assert prepare.call_args.kwargs["max_aansluitlengte"] is None
    assert prepare.call_args.kwargs["max_complex_routelengte"] == 100.0
    assert set(prepare.call_args.args[0].waterbeheercode) == expected
    ahn_search_area = prepare_ahn.call_args.args[1]
    assert ahn_search_area.covers(box(150000, 400000, 160000, 410000))
    assert ahn_search_area.equals(box(149000, 399000, 161000, 411000))
    assert prepare_ahn.call_args.kwargs["versions"] == (6, 5, 4)
    assert prepare_ahn.call_args.kwargs["publication_coverage"] is True
    assert "required_coverage" not in prepare_ahn.call_args.kwargs
    for mode in ("resume", "overwrite"):
        production.main(
            store,
            area=area,
            run_id="test",
            offline=True,
            brandlagen=config,
            dem_resampling=dem_resampling,
            **{mode: True},
        )
        assert calculate.call_args.kwargs["overwrite"] is (mode == "overwrite")
        assert prepare.call_args.kwargs["waterloop_snapafstand"] == expected_snap
    if name == "waterschap_38":
        with pytest.raises(ValueError, match="andere instellingen"):
            production.main(
                store,
                area=area,
                run_id="test",
                offline=True,
                resume=True,
                brandlagen=config,
                dem_resampling=dem_resampling,
                overige_waterschappen=True,
            )
    if name == "bounds" and not optional_burn:
        original_metadata = metadata_path.read_text(encoding="utf-8")
        metadata["parameters"]["tile_size_m"] = 5000
        metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
        with pytest.raises(ValueError, match="andere instellingen"):
            production.main(
                store,
                area=area,
                run_id="test",
                offline=True,
                resume=True,
                dem_resampling=dem_resampling,
            )
        metadata_path.write_text(original_metadata, encoding="utf-8")
    if name == "bounds" and not optional_burn:
        original_metadata = metadata_path.read_text(encoding="utf-8")
        for mode in ("resume", "overwrite"):
            with pytest.raises(ValueError, match="andere instellingen"):
                production.main(
                    store,
                    area=area,
                    run_id="test",
                    offline=True,
                    dem_resampling="average"
                    if dem_resampling == "bilinear"
                    else "bilinear",
                    **{mode: True},
                )
            for explicit in (None, "unknown", "nearest"):
                changed = json.loads(original_metadata)
                changed["parameters"]["dem_resampling"] = explicit
                metadata_path.write_text(json.dumps(changed), encoding="utf-8")
                with pytest.raises(ValueError, match="andere instellingen"):
                    production.main(
                        store,
                        area=area,
                        run_id="test",
                        offline=True,
                        dem_resampling=dem_resampling,
                        **{mode: True},
                    )
            legacy = json.loads(original_metadata)
            legacy["parameters"].pop("dem_resampling")
            metadata_path.write_text(json.dumps(legacy), encoding="utf-8")
            calls_before = calculate.call_count
            legacy_bytes = metadata_path.read_bytes()
            with pytest.raises(ValueError, match="andere instellingen"):
                production.main(
                    store, area=area, run_id="test", offline=True, **{mode: True}
                )
            assert calculate.call_count == calls_before
            assert metadata_path.read_bytes() == legacy_bytes
            if dem_resampling == "bilinear":
                production.main(
                    store,
                    area=area,
                    run_id="test",
                    offline=True,
                    dem_resampling="bilinear",
                    **{mode: True},
                )
                migrated = json.loads(metadata_path.read_text(encoding="utf-8"))
                assert migrated["parameters"]["dem_resampling"] == "bilinear"
                assert not (result.parent / ".run.lock").exists()
            else:
                with pytest.raises(ValueError, match="andere instellingen"):
                    production.main(
                        store,
                        area=area,
                        run_id="test",
                        offline=True,
                        dem_resampling=dem_resampling,
                        **{mode: True},
                    )
            for changed_field in ("software_version", "other_parameter"):
                changed = json.loads(json.dumps(legacy))
                if changed_field == "software_version":
                    changed[changed_field] = "incompatible-version"
                else:
                    changed["parameters"]["tile_size_m"] = 5000
                metadata_path.write_text(json.dumps(changed), encoding="utf-8")
                with pytest.raises(ValueError, match="andere instellingen"):
                    production.main(
                        store,
                        area=area,
                        run_id="test",
                        offline=True,
                        dem_resampling="bilinear",
                        **{mode: True},
                    )
        metadata_path.write_text(original_metadata, encoding="utf-8")
        # The speculative identity read cannot authorize a changed run under lock.
        original_helper = production._compatible_run_parameters

        def changed_after_read(path, parameters, **kwargs):
            selected_parameters = original_helper(path, parameters, **kwargs)
            raced = json.loads(path.read_text(encoding="utf-8"))
            raced["parameters"]["tile_size_m"] = 5000
            path.write_text(json.dumps(raced), encoding="utf-8")
            return selected_parameters

        legacy = json.loads(original_metadata)
        legacy["parameters"].pop("dem_resampling")
        metadata_path.write_text(json.dumps(legacy), encoding="utf-8")
        with monkeypatch.context() as patch:
            patch.setattr(production, "_compatible_run_parameters", changed_after_read)
            with pytest.raises(ValueError, match="andere instellingen"):
                production.main(
                    store,
                    area=area,
                    run_id="test",
                    offline=True,
                    resume=True,
                    dem_resampling="bilinear",
                )
        metadata_path.write_text(original_metadata, encoding="utf-8")
    # Source changes must not reuse the already prepared network/tile outputs.
    rws["naam"] = "changed source"
    rws.to_file(store.hydamo_dir / "rws_hydamo.gpkg", layer="hydroobject")
    calls_before = calculate.call_count
    for legacy in (False, True):
        changed_sources = json.loads(metadata_path.read_text(encoding="utf-8"))
        if legacy:
            changed_sources["parameters"].pop("dem_resampling", None)
            metadata_path.write_text(json.dumps(changed_sources), encoding="utf-8")
        with pytest.raises(
            ValueError,
            match="andere bronbestanden"
            if not legacy or dem_resampling == "bilinear"
            else "andere instellingen",
        ):
            production.main(
                store,
                area=area,
                run_id="test",
                offline=True,
                resume=True,
                brandlagen=config,
                dem_resampling=dem_resampling,
            )
        assert calculate.call_count == calls_before


def test_bad_brandlagen_stop_before_heavy_sources(tmp_path, monkeypatch):
    store = DataStore(data_dir=tmp_path, _env_file=None)
    area = ProductionArea("alkmaar", box(150100, 400100, 151000, 401000), "EPSG:28992")
    source = tmp_path / "conflict.gpkg"
    gpd.GeoDataFrame(
        {"brandwaarde": [-1, 1], "prioriteit": [0, 0]},
        geometry=[area.geometry] * 2,
        crs=area.crs,
    ).to_file(source, layer="objects")
    monkeypatch.setattr(production, "require_pcraster", Mock())
    monkeypatch.setattr(
        production,
        "ensure_land_boundary",
        lambda *a: pytest.fail("Heavy inputs prepared"),
    )
    with pytest.raises(ValueError, match="opposite signs"):
        production.main(
            store,
            area=area,
            run_id="bad",
            brandlagen=BrandlagenConfig((Brandlaag(source, "objects"),)),
        )


@pytest.mark.parametrize("option", ["duiker_tolerance", "max_aansluitlengte"])
def test_invalid_culvert_options_stop_before_heavy_sources(monkeypatch, option):
    monkeypatch.setattr(production, "require_pcraster", lambda: pytest.fail("Too late"))
    with pytest.raises(ValueError, match="finite and non-negative"):
        production.main(**{option: float("nan")})


@pytest.mark.parametrize(
    "kwargs", [{"eigen_hydamo": "own.gpkg"}, {"overige_waterschappen": True}]
)
def test_authority_options_rejected_before_environment_or_sources(monkeypatch, kwargs):
    monkeypatch.setattr(production, "require_pcraster", lambda: pytest.fail("Too late"))
    with pytest.raises(ValueError, match="waterbeheercode"):
        production.main(area="alkmaar", **kwargs)


def test_own_contract_rejected_before_ahn(tmp_path, monkeypatch):
    store = DataStore(data_dir=tmp_path, _env_file=None)
    monkeypatch.setattr(
        production,
        "prepare_bgt_signal_source",
        Mock(return_value=tmp_path / "bgt_duikers.gpkg"),
    )
    for name in ("hydamo.gpkg", "rws_hydamo.gpkg"):
        (store.hydamo_dir / name).write_text("not read before own validation")
    own = tmp_path / "own.gpkg"
    gpd.GeoDataFrame(geometry=[Point(0, 0)], crs=28992).to_file(own, layer="gemaal")
    monkeypatch.setattr(production, "require_pcraster", Mock())
    monkeypatch.setattr(
        production, "ensure_land_boundary", Mock(return_value=tmp_path / "boundary")
    )
    monkeypatch.setattr(
        production,
        "prepare_ahn",
        lambda *a: pytest.fail("AHN prepared before validation"),
    )
    with pytest.raises(ValueError, match="missing required layers"):
        production.main(
            store,
            area=ProductionArea("waterschap_30", box(0, 0, 1, 1), "EPSG:28992"),
            eigen_hydamo=own,
            offline=True,
            run_id="invalid",
        )


@pytest.mark.parametrize("method", ["gauss", "AVERAGE", None, ""])
def test_production_validates_dem_method_before_heavy_work(monkeypatch, method):
    monkeypatch.setattr(
        production, "require_pcraster", lambda: pytest.fail("Heavy work started")
    )
    with pytest.raises(ValueError, match="nearest, bilinear"):
        production.main(dem_resampling=method)


@pytest.mark.parametrize(
    ("conflict", "own_delivery"), [(False, False), (True, False), (False, True)]
)
def test_pcraster_classificaties_horen_bij_de_analyse(
    tmp_path, monkeypatch, caplog, conflict, own_delivery
):
    pytest.importorskip("pcraster")
    from afwateringseenheden.upstream import analyze, read_analysis_classifications
    from afwateringseenheden.upstream_network import CompletedRun

    store = DataStore(data_dir=tmp_path, _env_file=None)
    area = ProductionArea("waterschap_38", box(2, 2, 46, 22), "EPSG:28992")
    hydamo = store.hydamo_dir / "hydamo.gpkg"
    rws = store.hydamo_dir / "rws_hydamo.gpkg"
    hydro = gpd.GeoDataFrame(
        {
            "categorieoppwaterlichaam": ["primair", "primair"],
            "nen3610id": ["NL.WBHCODE.38.A", "NL.WBHCODE.38.B"],
        },
        geometry=[
            LineString([(3, 11), (11, 11)]),
            LineString([(11, 11), (19, 11)]),
        ],
        crs=area.crs,
    )
    hydro.to_file(hydamo, layer="hydroobject")
    stuw = gpd.GeoDataFrame(
        {"nen3610id": ["NL.WBHCODE.38.Stuw.1"], "code": ["S1"]},
        geometry=[Point(11, 11)],
        crs=area.crs,
    )
    unlinked = gpd.GeoDataFrame(
        {"nen3610id": ["NL.WBHCODE.38.Stuw.2"], "code": ["S2"]},
        geometry=[Point(10, 4)],
        crs=area.crs,
    )
    stuw.to_file(hydamo, layer="stuw")
    unlinked.to_file(hydamo, layer="stuw", mode="a")
    for layer in ("gemaal", "duikersifonhevel"):
        stuw.iloc[:0].to_file(hydamo, layer=layer)
    hydro.iloc[:0].to_file(rws, layer="hydroobject")

    own = None
    if own_delivery:
        own = tmp_path / "eigen-hydamo.gpkg"
        hydro.assign(code=["A", "B"], nen3610id=["A", "B"]).to_file(
            own, layer="hydroobject"
        )
        stuw.assign(nen3610id="S1").to_file(own, layer="stuw")
        unlinked.assign(nen3610id="S2").to_file(own, layer="stuw", mode="a")
        for layer in ("gemaal", "duikersifonhevel"):
            stuw.iloc[:0].to_file(own, layer=layer)
        stuw = stuw.assign(nen3610id="NL.WBHCODE.38.Stuw.S1")

    classifications = tmp_path / "classificaties.gpkg"
    points = stuw.assign(functie=" iNLAAT ", naam="Eerste levering")
    if conflict:
        points = gpd.GeoDataFrame(
            {
                "nen3610id": [stuw.nen3610id.iloc[0]] * 2,
                "code": ["S1"] * 2,
                "functie": ["Inlaat", "Uitlaat"],
                "naam": ["Eerste levering", "Tweede levering"],
            },
            geometry=[Point(11, 11)] * 2,
            crs=area.crs,
        )
    points.to_file(classifications, layer="kunstwerken")
    boundary = tmp_path / "landsgrens.gpkg"
    gpd.GeoDataFrame(geometry=[box(-8, -8, 56, 56)], crs=area.crs).to_file(
        boundary, layer="landgebied"
    )
    bgt = tmp_path / "bgt.gpkg"
    gpd.GeoDataFrame(
        {"gml_id": [], "identificatie.lokaalID": []}, geometry=[], crs=area.crs
    ).to_file(bgt, layer="bgt_duiker")
    elevation = tmp_path / "ahn.tif"
    with rasterio.open(
        elevation,
        "w",
        driver="GTiff",
        width=32,
        height=32,
        count=1,
        dtype="float32",
        crs=area.crs,
        transform=rasterio.transform.from_origin(-8, 56, 2, 2),
    ) as raster:
        raster.write(np.full((32, 32), 10, dtype="float32"), 1)

    monkeypatch.setattr(production, "ensure_land_boundary", lambda *_: boundary)
    monkeypatch.setattr(production, "prepare_bgt_signal_source", lambda *_, **kw: bgt)
    monkeypatch.setattr(production, "prepare_ahn", lambda *_, **_options: elevation)
    monkeypatch.setattr(production, "DEFAULT_TILE_SIZE_M", 24)
    geometry = production._calculation_geometry
    calculate = production.calculate_afwateringseenheden_tiles

    # Keep both the prepared context and real raster calculation within 32 cells.
    monkeypatch.setattr(
        production,
        "_calculation_geometry",
        lambda tile, **kw: geometry(tile, tile_buffer_m=4),
    )

    def small_tiles(*args, **kwargs):
        kwargs["tile_buffer_m"] = 4
        return calculate(*args, **kwargs)

    monkeypatch.setattr(production, "calculate_afwateringseenheden_tiles", small_tiles)
    options = dict(
        area=area,
        workers=1,
        run_id="pcraster",
        offline=True,
        eigen_hydamo=own,
    )
    from geopandas.testing import assert_geodataframe_equal

    with_legacy_options = dict(
        inlaten_doorlaten=tmp_path / "bestaat-niet.gpkg",
        classificatielaag="oude-laag",
        classificatieveld="oude-klasse",
    )
    output = production.main(store, **options)
    other = production.main(
        store, **(options | {"run_id": "oude-opties"}), **with_legacy_options
    )
    assert "Geef ze op bij de analyse" in caplog.text
    assert_geodataframe_equal(gpd.read_file(output), gpd.read_file(other))

    run = output.parent
    assert set(
        gpd.list_layers(run / "watersysteem.gpkg").query("geometry_type.notna()")[
            "name"
        ]
    ) == set(INSPECTION_LAYERS)
    folder = tmp_path / "overdracht"
    folder.mkdir()
    copied_model = read_model(copy2(output, folder / output.name))
    for name in (SEGMENTS_LAYER, CONNECTIONS_LAYER):
        assert_geodataframe_equal(
            gpd.read_file(output, layer=name, fid_as_index=True),
            gpd.read_file(run / CALCULATION_NETWORK, layer=name, fid_as_index=True),
        )
    assert copied_model.parameters["waterbeheercode"] == "38"
    assert copied_model.coverage.equals(box(0, 0, 24, 24))
    assert [stuw.code for stuw in copied_model.linked_structures("stuw")] == ["S1"]
    unlinked_output = gpd.read_file(
        run / "controle.gpkg", layer="ongekoppelde_kunstwerken"
    )
    assert unlinked_output.code.tolist() == ["S2"]
    manifest_path = run / "run.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "complete"
    assert len(manifest["tegels_zonder_doelcellen"]) == 1
    assert "kunstwerkclassificaties" not in manifest["parameters"]
    assert "extra_afwateringsdoelen" not in manifest["parameters"]
    snapshot = run / "inlaten-en-doorlaten.gpkg"
    assert not snapshot.exists()
    assert not (other.parent / snapshot.name).exists()
    assessed, blocked = read_analysis_classifications(
        CompletedRun(run), classifications, layer="kunstwerken", field="functie"
    )
    assert len(blocked) == int(not conflict)
    if own_delivery:
        assert assessed.nen3610id.tolist() == ["NL.WBHCODE.38.Stuw.S1"]
    if conflict:
        assert assessed.classificatie.tolist() == ["Inlaat", "Uitlaat"]
        assert assessed.koppelstatus.eq("te beoordelen").all()
        assert assessed.beoordelingsreden.str.contains("Tweede levering").all()
    else:
        assert assessed.classificatie.tolist() == ["Inlaat"]
    [[upstream, downstream]] = json.loads(assessed.passages.iloc[0])

    goals = tmp_path / "doelen.gpkg"
    gpd.GeoDataFrame(
        {"doel_id": ["beneden"], "segment_id": [downstream]},
        geometry=[None],
        crs=area.crs,
    ).to_file(goals, layer="doelen")
    explicit = analyze(
        run,
        goals,
        classifications,
        classification_layer="kunstwerken",
        classification_field="functie",
    )
    open_network = analyze(run, goals, inherit_classifications=False)
    expected = {upstream, downstream} if conflict else {downstream}
    assert set(gpd.read_file(explicit, layer="waterlopen").segment_id) == expected
    assert set(gpd.read_file(open_network, layer="waterlopen").segment_id) == {
        upstream,
        downstream,
    }

    assessed.to_file(snapshot, layer="kunstwerkclassificaties", index=False)
    manifest["kunstwerkclassificaties"] = {
        "bestand": snapshot.name,
        "laag": "kunstwerkclassificaties",
    }
    manifest["parameters"]["kunstwerkclassificaties"] = {
        "beleid": "directe-passages-v1"
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    classified_bytes = snapshot.read_bytes()
    inherited = analyze(run, goals)
    assert_geodataframe_equal(
        gpd.read_file(inherited, layer="afvoergebied"),
        gpd.read_file(explicit, layer="afvoergebied"),
    )
    assert read_analysis_classifications(CompletedRun(run), None)[1] == blocked
    network_before_resume = (run / CALCULATION_NETWORK).stat().st_mtime_ns
    assert production.main(store, resume=True, **options) == output
    assert (run / CALCULATION_NETWORK).stat().st_mtime_ns == network_before_resume
    assert read_model(output).identity == copied_model.identity
    if not conflict and not own_delivery:
        _check_extra_goal_production(store, options, area)
    assert (
        production.main(
            store,
            resume=True,
            **(options | {"run_id": "oude-opties"}),
            **with_legacy_options,
        )
        == other
    )
    assert snapshot.read_bytes() == classified_bytes
    saved = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert "kunstwerkclassificaties" not in saved["parameters"]
    assert saved["kunstwerkclassificaties"] == manifest["kunstwerkclassificaties"]

    if not conflict:
        from afwateringseenheden.discharge_cli import (
            DischargeOptions,
            analyse_discharge,
        )
        from afwateringseenheden.management_input import create_management_input

        management = create_management_input(tmp_path / "waterverdeling.gpkg")
        point = points[["code", "geometry"]].assign(
            classificatie="Inlaat",
            functie="inlaten",
            eenheid="m³/s",
            zomer=None,
            winter=None,
            zomer_droog=None,
        )
        point.to_file(management, layer="inlaten_doorlaten", mode="a", index=False)
        direct_areas = analyze(other.parent, goals, management)
        assert_geodataframe_equal(
            gpd.read_file(inherited, layer="afvoergebied"),
            gpd.read_file(direct_areas, layer="afvoergebied"),
        )
        assert (
            read_analysis_classifications(CompletedRun(other.parent), management)[1]
            == blocked
        )

        # Een historische run bewaart alleen de eenheden in het modelbestand.
        archive = copytree(
            run,
            tmp_path / "archief",
            ignore=ignore_patterns(output.name, "watersysteem.gpkg"),
        )
        gpd.read_file(output, layer=UNITS_LAYER).to_file(
            archive / output.name, layer=UNITS_LAYER, index=False
        )
        copy2(run / CALCULATION_NETWORK, archive / "watersysteem.gpkg")
        management_run = analyse_discharge(
            DischargeOptions(
                archive, constant=2, classifications=management, season="zomer"
            )
        )
        legacy_run = analyse_discharge(DischargeOptions(archive, constant=2))
        assert management_run.original_blocked == legacy_run.original_blocked == blocked
        assert management_run.blocked == legacy_run.blocked == blocked
        assert management_run.result.flows == legacy_run.result.flows
        assert management_run.result.passages == legacy_run.result.passages
        assert management_run.result.balance_rows == legacy_run.result.balance_rows

        summer_run = analyse_discharge(
            DischargeOptions(run, constant=2, distribution=management, selected="zomer")
        )
        default_run = analyse_discharge(DischargeOptions(run, constant=2))
        assert summer_run.original_blocked == default_run.original_blocked == set()
        assert summer_run.blocked == default_run.blocked == set()
        assert summer_run.result.flows == default_run.result.flows
        assert summer_run.result.passages == default_run.result.passages
        assert summer_run.result.balance_rows == default_run.result.balance_rows
        assert summer_run.result.passages[upstream, downstream].value == pytest.approx(
            2 * 180 / 86_400_000
        )


def _check_extra_goal_production(store, options, area):
    source = store.source_data_dir / "extra-doelen.gpkg"
    chosen = gpd.GeoDataFrame(geometry=[Point(7, 11), Point(7, 22)], crs=area.crs)
    chosen.to_file(source, layer="gemalen")
    chosen.iloc[[0]].assign(geometry=[Point(15, 11)]).to_file(source, layer="uitlaten")
    source_bytes = source.read_bytes()
    extra_options = options | {
        "run_id": "extra-doelen",
        "extra_afwateringsdoelen": source,
        "extra_afwateringsdoelen_laag": "gemalen",
    }
    output = production.main(store, **extra_options)
    model = read_model(output)
    assert model.parameters["extra_afwateringsdoelen"]["layer"] == "gemalen"
    assert (
        model.sources["extra_afwateringsdoelen"]
        == model.parameters["extra_afwateringsdoelen"]
    )
    assert (
        sum(
            line.boundary.distance(Point(7, 11)) == 0
            for line in model.segments.geometry
        )
        == 2
    )
    assert (
        sum(
            line.boundary.distance(Point(15, 11)) == 0
            for line in model.segments.geometry
        )
        == 0
    )
    assert model.linked_structures("stuw")[0].code == "S1"
    controls = gpd.read_file(
        output.parent / "controle.gpkg", layer="extra_afwateringsdoelen"
    )
    assert controls.bron_fid.tolist() == [2]
    assert controls.geometry.tolist() == [Point(7, 22)]
    network = output.parent / CALCULATION_NETWORK
    before_resume = network.stat().st_mtime_ns
    assert production.main(store, resume=True, **extra_options) == output
    assert network.stat().st_mtime_ns == before_resume
    assert source.read_bytes() == source_bytes

    other_layer = extra_options | {"extra_afwateringsdoelen_laag": "uitlaten"}
    with pytest.raises(ValueError, match="andere instellingen"):
        production.main(store, resume=True, **other_layer)
    chosen.assign(geometry=[Point(9, 11), Point(7, 22)]).to_file(
        source, layer="gemalen"
    )
    with pytest.raises(ValueError, match="andere instellingen"):
        production.main(store, resume=True, **extra_options)
    assert network.stat().st_mtime_ns == before_resume
    assert read_model(output).parameters == model.parameters
