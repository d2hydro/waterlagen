"""Toets de exacte celoppervlakken en het delen van ongeschaalde bijdragen."""

from math import fsum
from unittest.mock import patch

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from afwateringseenheden import discharge_supply as supply
from rasterio.transform import from_origin
from shapely.geometry import box


@pytest.fixture
def raster(tmp_path):
    path = tmp_path / "afvoer.tif"
    values = np.arange(100, dtype="float64").reshape(10, 10)
    values[0, 0] = -9999
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=10,
        height=10,
        count=1,
        dtype="float64",
        crs=28992,
        nodata=-9999,
        transform=from_origin(0, 10, 1, 1),
    ) as target:
        target.write(values, 1)
    return path


@pytest.mark.parametrize(
    "shape",
    [
        box(1.1, 1.25, 1.9, 1.75),
        box(0.25, 0.5, 9.5, 8.75).difference(box(3.1, 3.2, 6.7, 6.8)),
        box(-1, 5.25, 5.5, 10.5),
    ],
    ids=["binnen-een-cel", "gat", "buiten-raster-en-nodata"],
)
def test_rastercellen_gelijk_aan_volledige_doorsnede(raster, shape):
    with rasterio.open(raster) as src:
        flow, missing = supply._integrate(src, shape, shape.area)
        values = src.read(1, masked=True)
        contributions = []
        for row, col in zip(*np.nonzero(~values.mask), strict=True):
            cell = box(col, 9 - row, col + 1, 10 - row)
            area = cell.intersection(shape).area
            contributions.append((area, area * values[row, col]))
    exact = fsum(value for _, value in contributions) / supply.MM_DAY_M2_PER_M3_SECOND
    gap = shape.area - fsum(a for a, _ in contributions)
    assert flow.known == pytest.approx(exact, rel=1e-12, abs=0)
    assert missing == pytest.approx(gap, abs=1e-12)
    assert flow.unknown == (gap > 1e-8)


def test_tijdelijke_bijdrage_voor_percentage_en_herstel(tmp_path, raster, capsys):
    units = gpd.GeoDataFrame(
        {"segment_id": [12, 15]},
        geometry=[box(0, 0, 10, 10), box(1, 1, 2, 2)],
        crs=28992,
    )

    def calculate(model="model", digest="raster", factor=100):
        cache = supply.supply_cache_path(tmp_path, model, {"": digest})
        return supply.measure_supply(
            units, None, raster, raster_percentage=factor, cache=cache
        )

    path = supply.supply_cache_path(tmp_path, "model", {"": "raster"})
    with patch.object(
        supply, "_unscaled_supply", wraps=supply._unscaled_supply
    ) as integrate:
        summer = calculate(factor=5)
        reference = calculate()
        assert integrate.call_count == 1
        assert summer.flows[12].unknown and reference.flows[12].unknown
        assert reference.missing_area == summer.missing_area == {12: 1, 15: 0}
        assert summer.flows[15].known == reference.flows[15].known * 0.05
        assert calculate(factor=0).flows[12].known == 0
        assert calculate(model="ander model") == reference
        assert calculate(digest="ander raster") == reference
        assert integrate.call_count == 3
        assert (
            supply.supply_cache_path(
                tmp_path, "model", {"": "raster", ".msk": "wijziging"}
            )
            != path
        )
        other = supply.supply_cache_path(tmp_path, "ander model", {"": "raster"})
        path.write_bytes(other.read_bytes())
        assert calculate() == reference
        path.write_bytes(b"onvolledig")
        assert calculate() == reference
        assert calculate() == reference
        assert integrate.call_count == 5
        assert capsys.readouterr().out.count("beschadigd") == 2


def test_raster_parallel_behoudt_volgorde_gaten_en_voortgang(
    raster, capsys, monkeypatch
):
    shapes = [
        box(i % 10, i // 10 % 10, i % 10 + 0.5 + (i % 3) * 0.3, i // 10 % 10 + 1)
        for i in range(500)
    ]
    units = gpd.GeoDataFrame(
        {"segment_id": list(range(500, 0, -1))}, geometry=shapes, crs=28992
    )
    monkeypatch.setattr(supply, "raster_workers", lambda: 1)
    reference = supply.measure_supply(units, None, raster, raster_percentage=5)
    capsys.readouterr()
    monkeypatch.setattr(supply, "raster_workers", lambda: 2)
    result = supply.measure_supply(units, None, raster, raster_percentage=5)
    assert result == reference
    assert list(result.flows) == list(reference.flows)
    output = capsys.readouterr().out
    assert "2 processen" in output and "500/500 eenheden verwerkt" in output
