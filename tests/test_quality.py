import json
import shutil

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point, box

from waterlagen._filesystem import sha256_file, write_json
from waterlagen._production import production_run
from waterlagen.areas import ProductionArea, area_from_bounds
from wswo_lagen.cbs_quality import measure_cbs_quality
from wswo_lagen.quality import save_quality_control, verify_quality_for_publication
from wswo_lagen.raster_quality import measure_raster_quality


def _raster(path, values, nodata):
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=values.shape[1],
        height=values.shape[0],
        count=1,
        dtype=values.dtype,
        crs="EPSG:28992",
        transform=from_origin(0, 2, 1, 1),
        nodata=nodata,
    ) as raster:
        raster.write(values, 1)
    return path


def _boundary(path, geometry):
    gpd.GeoDataFrame(geometry=[geometry], crs=28992).to_file(path, layer="landgebied")
    return path


def test_final_dem_coverage_respects_centres_water_and_valid_terrain(tmp_path):
    boundary = _boundary(tmp_path / "land.gpkg", box(0, 0, 1.5, 2))
    values = np.array([[10, -9999, -9999], [20, 5, -9999]], dtype="int16")
    primary = _raster(tmp_path / "dem.tif", values, -9999)
    alternative = _raster(
        tmp_path / "dem_float.tif",
        np.where(values == -9999, np.nan, values).astype("float32"),
        np.nan,
    )
    landuse = _raster(
        tmp_path / "landgebruik.tif",
        np.array([[100, 228, 228], [8, 228, 100]], dtype="uint8"),
        0,
    )
    diagnostics = tmp_path / "nodata.gpkg"
    gpd.GeoDataFrame(
        {"categorie": ["Gebouw"], "reden": ["Geen vloerpeil gevonden"]},
        geometry=[box(0, 0, 1, 1)],
        crs=28992,
    ).to_file(diagnostics, layer="nodata")
    control = tmp_path / "controle.gpkg"
    measures, findings = measure_raster_quality(
        primary,
        boundary,
        control,
        float_dem=alternative,
        water_tiles=[landuse],
        water_codes=(100, 228),
        diagnostics=diagnostics,
    )
    assert measures.total.cells == 6
    assert measures.total.nodata_cells == 3
    assert measures.total.nodata_percentage == 50
    assert measures.inside_landgebied.cells == 4
    assert measures.inside_landgebied.nodata_cells == 1
    assert measures.inside_landgebied.nodata_denominator_cells == 4
    assert measures.inside_landgebied.nodata_area_m2 == 1
    assert measures.outside_landgebied.nodata_cells == 2
    assert measures.open_water.cells == 3 and measures.open_water.nodata_cells == 1
    assert measures.other_land.cells == 1 and measures.other_land.nodata_cells == 0
    assert [finding.code for finding in findings] == ["nodata_binnen_landgebied"]
    gaps = gpd.read_file(control, layer="raster_nodata")
    assert gaps.cellen.sum() == 3
    assert not gaps.covers(Point(0.5, 0.5)).any()
    assert gpd.read_file(control, layer="diagnostiek").covers(Point(0.5, 0.5)).any()

    values[0, 0] = -9999
    _raster(primary, values, -9999)
    with pytest.raises(ValueError, match="NoData-dekking"):
        measure_raster_quality(
            primary,
            boundary,
            tmp_path / "afwijkend.gpkg",
            float_dem=alternative,
            water_tiles=[landuse],
            water_codes=(100, 228),
        )


def test_no_gaps_is_valid_but_missing_or_changed_control_blocks(tmp_path):
    with production_run(
        tmp_path, "functioneel_landgebruik", "nederland", run_id="r", parameters={}
    ) as run:
        boundary = _boundary(run.path / "land.gpkg", box(0, 0, 4, 4))
        raster = _raster(
            run.path / "functioneel_landgebruik.tif", np.array([[1]], dtype="uint8"), 0
        )
    inputs = {"landgebied": boundary}
    with pytest.raises(ValueError, match="kwaliteit.json"):
        verify_quality_for_publication(run.path)
    save_quality_control(
        run,
        {raster.name: raster},
        inputs,
        lambda path: measure_raster_quality(raster, boundary, path),
    )
    report = verify_quality_for_publication(run.path)
    assert report.measurement.total.cells == 1
    assert report.layers["raster_nodata"] == 0
    assert report.findings == []
    _raster(raster, np.array([[0]], dtype="uint8"), 0)
    with pytest.raises(ValueError, match="Gecontroleerde eindbestanden") as error:
        verify_quality_for_publication(run.path)
    assert raster.name in str(error.value)
    assert report.products[raster.name] in str(error.value)
    assert sha256_file(raster) in str(error.value)


def test_failed_quality_keeps_completed_production_available(tmp_path):
    with production_run(
        tmp_path, "functioneel_landgebruik", "nederland", run_id="r", parameters={}
    ) as run:
        raster = _raster(
            run.path / "functioneel_landgebruik.tif", np.array([[1]], dtype="uint8"), 0
        )

    def failed(path):
        raise OSError("Controlebestand tijdelijk onschrijfbaar")

    save_quality_control(run, {raster.name: raster}, {}, failed)
    metadata = json.loads((run.path / "run.json").read_bytes())
    assert raster.exists()
    assert metadata["status"] == "complete"
    assert metadata["quality_control"]["status"] == "failed"
    with pytest.raises(ValueError, match="Kwaliteitscontrole blokkeert publicatie"):
        verify_quality_for_publication(run.path)


def _cbs_inputs(path, rows, requested_vbos):
    codes = [row["buurtcode"] for row in rows]
    original = path / "statline.json"
    original.write_text(
        json.dumps(
            {
                "metadata": {"report_year": 2025, "table_identifier": "86165NED"},
                "rows": rows,
            }
        ),
        encoding="utf-8",
    )
    outlines = path / "wijkenbuurten.gpkg"
    gpd.GeoDataFrame(
        {"buurtcode": codes},
        geometry=[box(i, 0, i + 1, 1) for i in range(len(rows))],
        crs=28992,
    ).to_file(outlines, layer="buurten")
    bag = []
    for i, count in enumerate(requested_vbos):
        bag.extend(
            [
                {
                    "buurtcode": codes[i],
                    "identificatie": f"{i}-{j}",
                    "geometry": Point(i + 0.5, 0.5),
                }
                for j in range(count)
            ]
        )
    geo = gpd.GeoDataFrame(bag, geometry="geometry", crs=28992)
    bag_path = path / "bag.gpkg"
    geo.to_file(bag_path, layer="bag_vbo")
    return original, outlines, bag_path, geo


def test_two_cbs_differences_do_not_disappear_in_net_zero(tmp_path):
    rows = [
        {"buurtcode": code, "personenautos_totaal": 100, "aantal_huishoudens": 10}
        for code in ("BU1", "BU2")
    ]
    original, outlines, bag, points = _cbs_inputs(tmp_path, rows, [1, 1])
    area = ProductionArea("nederland", box(0, 0, 2, 1), "EPSG:28992")
    with production_run(
        tmp_path, "autos", "nederland", run_id="r", parameters={}
    ) as run:
        output = run.path / "autos.gpkg"
        points.assign(personenautos=[0, 200]).to_file(output, layer="autos")
    save_quality_control(
        run,
        {output.name: output},
        {"buurtkaart": outlines, "cbs": original, "bag": bag},
        lambda path: measure_cbs_quality(
            "autos", output, original, outlines, bag, area, path
        ),
    )
    raw = json.loads((run.path / "kwaliteit.json").read_bytes())
    stats = raw["measurement"]["methods"]["personenautos"]
    assert (stats["shortage"], stats["excess"], stats["difference"]) == (100, 100, 0)
    assert stats["different_neighbourhoods"] == 2
    control = gpd.read_file(run.path / "controle.gpkg", layer="cbs_buurtcontrole")
    assert control["verschil"].tolist() == [-100, 100]
    assert control["verschil_pct"].tolist() == [-100, 100]
    with pytest.raises(ValueError, match="2 CBS-buurten"):
        verify_quality_for_publication(run.path)

    # Verwisselde buurtverschillen behouden alle totalen en de afwijkingstelling.
    path = run.path / "controle.gpkg"
    control["verschil"] = list(reversed(control["verschil"]))
    control["verschil_pct"] = list(reversed(control["verschil_pct"]))
    control.to_file(path, layer="cbs_buurtcontrole")
    raw["control_sha256"] = sha256_file(path)
    report_path = run.path / "kwaliteit.json"
    write_json(report_path, raw)
    meta = json.loads((run.path / "run.json").read_bytes())
    meta["quality_control"]["report_sha256"] = sha256_file(report_path)
    write_json(run.path / "run.json", meta)
    with pytest.raises(ValueError, match="Verschillen per CBS-buurt wijken af"):
        verify_quality_for_publication(run.path)


def test_cbs_household_method_unknown_zero_and_missing_homes(tmp_path):
    rows = [
        {
            "buurtcode": code,
            "aantal_inwoners": residents,
            "aantal_huishoudens": households,
        }
        for code, residents, households in (
            ("BU1", 100, 40),
            ("BU2", 0, 1),
            ("BU3", None, None),
            ("BU4", 80, 20),
        )
    ]
    original, outlines, bag, points = _cbs_inputs(tmp_path, rows, [50, 1, 1, 0])
    area = ProductionArea("nederland", box(0, 0, 4, 1), "EPSG:28992")
    output = tmp_path / "inwoners.gpkg"
    points.assign(
        inwoners_obv_woonvbo=[2.0] * 50 + [0.0, None],
        inwoners_obv_huishoudens=[2.5] * 50 + [0.0, None],
    ).to_file(output, layer="inwoners")
    control = tmp_path / "controle.gpkg"
    result, findings = measure_cbs_quality(
        "inwoners", output, original, outlines, bag, area, control
    )
    assert result.neighbourhoods == 4
    summary = result.methods["inwoners_obv_huishoudens"]
    assert (summary.reference, summary.result, summary.excess, summary.shortage) == (
        180,
        125,
        25,
        80,
    )
    assert summary.unknown_reference_neighbourhoods == 1
    assert {finding.code: finding.severity for finding in findings} == {
        "onbekend_cbs": "warning",
        "zonder_woonvbo": "warning",
    }
    data = gpd.read_file(control, layer="cbs_buurtcontrole")
    primary = data[data.methode.eq("inwoners_obv_woonvbo")].set_index("buurtcode")
    secondary = data[data.methode.eq("inwoners_obv_huishoudens")].set_index("buurtcode")
    assert primary.loc["BU1", "berekende_som"] == 100
    assert secondary.loc["BU1", "berekende_som"] == 125
    assert secondary.loc["BU1", "reden"] == "huishoudensmethode"
    assert primary.loc["BU2", "referentie"] == 0
    assert np.isnan(primary.loc["BU2", "verschil_pct"])
    assert np.isnan(primary.loc["BU3", "referentie"])
    assert np.isnan(primary.loc["BU3", "berekende_som"])
    assert primary.loc["BU4", "reden"] == "zonder_woonvbo"

    # Een regionale grens binnen een buurt behoudt het hele buurtvlak en totale waarden.
    region = area_from_bounds((0.2, 0.2, 0.8, 0.8))
    selected_bag = tmp_path / "selectie_bag.gpkg"
    points.loc[points.buurtcode.eq("BU1")].to_file(selected_bag, layer="bag_vbo")
    subset = tmp_path / "selectie_inwoners.gpkg"
    gpd.read_file(output, layer="inwoners").loc[
        lambda data: data.buurtcode.eq("BU1")
    ].to_file(subset, layer="inwoners")
    subset_control = tmp_path / "selectie_controle.gpkg"
    subset_result, no_findings = measure_cbs_quality(
        "inwoners",
        subset,
        original,
        outlines,
        selected_bag,
        region,
        subset_control,
    )
    assert subset_result.neighbourhoods == 1
    assert subset_result.methods["inwoners_obv_huishoudens"].result == 125
    assert set(gpd.read_file(subset_control, layer="cbs_buurtcontrole").area) == {1}
    assert no_findings == []

    with production_run(
        tmp_path, "inwoners", region.value, run_id="leeg", parameters={}
    ) as run:
        target = run.path / "inwoners.gpkg"
        shutil.copyfile(subset, target)

    def empty_control(path):
        gpd.read_file(subset_control, layer="cbs_buurtcontrole").iloc[:0].to_file(
            path, layer="cbs_buurtcontrole"
        )
        return subset_result, no_findings

    save_quality_control(run, {target.name: target}, {}, empty_control)
    assert (
        "Volledige CBS-buurtcontrole ontbreekt"
        in run.metadata["quality_control"]["error"]
    )
    with pytest.raises(ValueError, match="Kwaliteitscontrole blokkeert publicatie"):
        verify_quality_for_publication(run.path)
