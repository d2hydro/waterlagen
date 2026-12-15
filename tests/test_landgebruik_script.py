import hashlib
from dataclasses import replace

import pytest
from shapely.geometry import box

from waterlagen import _production
from waterlagen.datastore import DataStore
from waterlagen.areas import ProductionArea
from wswo_lagen.functioneel_landgebruik import FunctioneelLandgebruikSources
from wswo_lagen.functioneel_landgebruik.paths import building_paths, source_path

AREA = ProductionArea("nederland", box(0, 0, 10000, 5000), "EPSG:28992")


@pytest.fixture(autouse=True)
def local_selection(monkeypatch, tmp_path):
    from wswo_lagen.functioneel_landgebruik import productie

    monkeypatch.setattr(productie, "resolve_area", lambda *args: AREA)
    monkeypatch.setattr(
        productie, "ensure_land_boundary", lambda *args: tmp_path / "boundary.gpkg"
    )

    def sources(store, preparation, *, bgt_path=None, workers=1):
        sources = FunctioneelLandgebruikSources.from_datastore(store)
        return replace(sources, bgt_gpkg=bgt_path or sources.bgt_gpkg)

    monkeypatch.setattr(productie, "prepare_sources", sources)


def _load_landgebruik_script():
    from wswo_lagen.functioneel_landgebruik import productie

    return productie


def test_csv_mismatch_explains_runfolder_and_recovery(tmp_path, monkeypatch):
    landgebruik = _load_landgebruik_script()
    store = DataStore(
        _env_file=(), data_dir=tmp_path, processed_data_dir=tmp_path / "processed"
    )
    output = store.processed_data_dir / "functioneel_landgebruik" / "nederland" / "test"
    with _production.production_run(
        store.processed_data_dir,
        "functioneel_landgebruik",
        "nederland",
        run_id="test",
        producer="wswo-lagen",
        track_source_files=True,
        software_store=store,
        software_parameters={"local_bgt": False},
        parameters={
            "area": AREA.identity,
            "building_ids": True,
            "tile_layout_version": 2,
            "bgt_road_order": "local_id_then_code",
            "building_context_m": 5.0,
            "crs": landgebruik.settings.crs,
            "resolution_m": landgebruik.RESOLUTION_M,
            "gap_fill_distance_m": landgebruik.GAP_FILL_DISTANCE_M,
            "tile_size_m": landgebruik.TEGELGROOTTE_M,
            "diagnostics": landgebruik.CONTROLE_OPSLAAN,
            "csv_sha256": hashlib.sha256(
                landgebruik.LANDGEBRUIK_CSV.read_bytes()
            ).hexdigest(),
        },
    ):
        pass
    csv_path = output / "landgebruik_met_code.csv"
    csv_path.write_text("Andere CSV", encoding="utf-8")

    with pytest.raises(ValueError) as error:
        landgebruik.main(data_store=store, run_id="test", resume=True)

    message = str(error.value)
    assert str(output.resolve()) in message
    assert str(csv_path.resolve()) in message
    assert str(landgebruik.LANDGEBRUIK_CSV.resolve()) in message
    assert "Verwijder" in message
    assert "--run-id" in message
    assert "--overwrite" in message
    assert csv_path.read_text(encoding="utf-8") == "Andere CSV"


@pytest.mark.parametrize("configured_default", [False, True])
@pytest.mark.parametrize("prepared_bgt", [False, True])
@pytest.mark.parametrize("missing_bgt", [False, True])
def test_landgebruik_script_builds_tiles_gti_and_cog_in_order(
    tmp_path,
    monkeypatch,
    capsys,
    configured_default,
    prepared_bgt,
    missing_bgt,
):
    landgebruik = _load_landgebruik_script()
    monkeypatch.setattr(_production, "default_run_id", lambda: "test")
    events = []
    processed_dir = tmp_path / "processed"
    data_dir_root = tmp_path / "data"
    tiles_path = (
        processed_dir / "functioneel_landgebruik" / "nederland" / "test" / "tiles.gpkg"
    )
    tile_files = [
        tiles_path.parent / "tiles" / "tile-a.tif",
        tiles_path.parent / "tiles" / "tile-b.tif",
    ]

    def fake_build_tiles(**kwargs):
        events.append(("build_tiles", kwargs))
        import geopandas as gpd
        from shapely.geometry import box

        grid = gpd.GeoDataFrame(
            {
                "tile_id": ["a", "b"],
                "xmin": [0, 5000],
                "ymin": [0, 0],
                "xmax": [5000, 10000],
                "ymax": [5000, 5000],
            },
            geometry=[box(0, 0, 5000, 5000), box(5000, 0, 10000, 5000)],
            crs=28992,
        )
        grid.to_file(kwargs["target_path"], layer="tiles")
        return kwargs["target_path"]

    def fake_build_landgebruik_tiles(**kwargs):
        events.append(("build_landgebruik_tiles", kwargs))
        for tile in tile_files:
            for path in (tile, source_path(tile), *building_paths(tile)):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
        return tile_files

    def fake_create_gti_file(gti_file, tiles):
        events.append(
            (
                "create_gti_file",
                {"gti_file": gti_file, "files": [t.path for t in tiles]},
            )
        )
        gti_file.touch()
        return gti_file

    def fake_create_landuse_source_cog(vrt_path, raster_path, *, overwrite):
        events.append(
            (
                "create_landuse_source_cog",
                {"vrt_path": vrt_path, "raster_path": raster_path},
            )
        )
        raster_path.touch()
        return raster_path

    def fake_create_landuse_cog(vrt_path, raster_path, style_path, *, overwrite):
        events.append(
            (
                "create_landuse_cog",
                {
                    "vrt_file": vrt_path,
                    "cog_file": raster_path,
                    "style_path": style_path,
                    "overwrite": overwrite,
                },
            )
        )
        raster_path.touch()
        return raster_path

    data_store = DataStore(
        data_dir=data_dir_root,
        processed_data_dir=processed_dir,
        source_data_dir=tmp_path / "source",
    )
    monkeypatch.setattr(landgebruik.settings, "functioneel_landgebruik_workers", 2)
    original_read_info = landgebruik.pyogrio.read_info

    def read_info(*args, **kwargs):
        if str(kwargs.get("layer", "")).startswith("bgt_"):
            return {
                "features": 2,
                "fields": ["bgt-status", "eindRegistratie", "objectEindTijd"],
            }
        return original_read_info(*args, **kwargs)

    monkeypatch.setattr(landgebruik.pyogrio, "read_info", read_info)
    monkeypatch.setattr(landgebruik, "build_tiles", fake_build_tiles)
    monkeypatch.setattr(
        landgebruik,
        "bouw_functioneel_landgebruik_tiles",
        fake_build_landgebruik_tiles,
    )
    monkeypatch.setattr(landgebruik, "create_gti_file", fake_create_gti_file)
    monkeypatch.setattr(
        landgebruik, "create_landuse_source_cog", fake_create_landuse_source_cog
    )
    monkeypatch.setattr(landgebruik, "create_landuse_cog", fake_create_landuse_cog)

    default_bgt = data_store.bgt_dir / landgebruik.BGT_BESTAND
    default_bgt.parent.mkdir(parents=True, exist_ok=True)
    default_bgt.touch()
    bgt_path = None
    if prepared_bgt:
        bgt_path = tmp_path / "actuele_bgt.gpkg"
        bgt_path.touch()
    if missing_bgt:
        (bgt_path or default_bgt).unlink()
        with pytest.raises(FileNotFoundError, match="BGT-bestand ontbreekt"):
            landgebruik.main(data_store=data_store, bgt_path=bgt_path)
        assert events == []
        return
    if configured_default:
        monkeypatch.chdir(tmp_path)
        for name in ("DATA_DIR", "SOURCE_DATA_DIR", "PROCESSED_DATA_DIR"):
            monkeypatch.delenv(name, raising=False)
        (tmp_path / ".datastore").write_text(
            f"DATA_DIR={data_dir_root.as_posix()}\n"
            f"SOURCE_DATA_DIR={(tmp_path / 'source').as_posix()}\n"
            f"PROCESSED_DATA_DIR={processed_dir.as_posix()}\n",
            encoding="utf-8",
        )
        result = landgebruik.main(bgt_path=bgt_path)
    else:
        result = landgebruik.main(data_store=data_store, bgt_path=bgt_path)

    data_dir = processed_dir / "functioneel_landgebruik" / "nederland" / "test"
    tiles_dir = data_dir / "tiles"
    staged = {
        name: data_dir / f"{name}.publish.gti.gpkg"
        for name in (
            "functioneel_landgebruik",
            "functioneel_landgebruik_bronnen",
            "functioneel_landgebruik_gebouw_ids",
        )
    }
    cog_file = data_dir / "functioneel_landgebruik.tif"

    assert [event for event, _kwargs in events] == [
        "build_tiles",
        "build_landgebruik_tiles",
        "create_gti_file",
        "create_gti_file",
        "create_gti_file",
        "create_landuse_cog",
        "create_landuse_source_cog",
    ]
    assert events[0][1] == {
        "target_path": tiles_path.with_name("grid.gpkg"),
        "tile_size_m": 5000,
        "boundary_path": tmp_path / "boundary.gpkg",
        "overwrite": False,
    }
    assert events[1][1]["target_dir"] == tiles_dir
    assert events[1][1]["tiles_path"] == tiles_path
    assert events[1][1]["workers"] == 2
    assert events[1][1]["landgebied_path"] == tmp_path / "boundary.gpkg"
    assert events[1][1]["sources"].bgt_gpkg == (
        bgt_path or tmp_path / "source/bgt" / landgebruik.BGT_BESTAND
    )
    assert events[1][1]["overwrite"] is False
    assert events[1][1]["diagnostics_path"] == data_dir / "nodata.gpkg"
    assert events[1][1]["download_missing_sources"] is False
    assert events[2][1] == {
        "gti_file": staged["functioneel_landgebruik"],
        "files": tile_files,
    }
    assert events[5][1] == {
        "vrt_file": staged["functioneel_landgebruik"],
        "cog_file": cog_file,
        "style_path": cog_file.with_suffix(".qml"),
        "overwrite": False,
    }
    assert events[1][1]["gap_fill_distance_m"] == 1.0
    assert events[3][1] == {
        "gti_file": staged["functioneel_landgebruik_bronnen"],
        "files": [path.parent / "bronnen" / path.name for path in tile_files],
    }
    assert events[4][1] == {
        "gti_file": staged["functioneel_landgebruik_gebouw_ids"],
        "files": [path.parent / "gebouw_ids" / path.name for path in tile_files],
    }
    assert events[6][1] == {
        "vrt_path": staged["functioneel_landgebruik_bronnen"],
        "raster_path": data_dir / "functioneel_landgebruik_bronnen.tif",
    }
    for name, index in staged.items():
        assert not index.exists()
        assert (data_dir / f"{name}.gti.gpkg").is_file()
    assert not list(data_dir.glob("*.vrt"))
    assert (data_dir / "functioneel_landgebruik_bronnen.json").is_file()
    assert result == cog_file
    assert cog_file.with_suffix(".qml").is_file()

    assert capsys.readouterr().out == ""
    import json

    status = json.loads((data_dir / "status.json").read_text(encoding="utf-8"))
    assert status["stage"] == "Voltooid"
    assert status["completed_tiles"] == 2
    assert (
        data_dir / "landgebruik_met_code.csv"
    ).read_bytes() == landgebruik.LANDGEBRUIK_CSV.read_bytes()

    mapping_modified = (data_dir / "landgebruik_met_code.csv").stat().st_mtime_ns
    for mode in ("resume", "overwrite"):
        events.clear()
        assert (
            landgebruik.main(
                data_store=data_store, bgt_path=bgt_path, run_id="test", **{mode: True}
            )
            == cog_file
        )
        assert events[0][1]["overwrite"] is (mode == "overwrite")
        assert events[1][1]["overwrite"] is (mode == "overwrite")
        assert events[5][1]["overwrite"] is (mode == "overwrite")
        assert (
            data_dir / "landgebruik_met_code.csv"
        ).stat().st_mtime_ns == mapping_modified
