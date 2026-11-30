import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import Polygon, box

from waterlagen.functioneel_landgebruik.rasteriseren import (
    rasterize_features,
    rasterize_roads,
)


@pytest.mark.parametrize("column", ["code", "landgebruik-code", "code met spaties"])
def test_rasterize_preserves_priority_and_nodata_with_custom_column(column):
    raster = np.full((4, 4), 78, dtype="uint8")
    data = gpd.GeoDataFrame(
        {column: [30, 0, None, 100, 100]},
        geometry=[
            box(0, 0, 4, 4),
            box(1, 1, 3, 3),
            box(0, 0, 4, 4),
            None,
            Polygon(),
        ],
        crs="EPSG:28992",
    )

    result = rasterize_features(
        raster, data, from_origin(0, 4, 1, 1), value_column=column, all_touched=False
    )

    assert result is raster
    expected = np.full((4, 4), 30, dtype="uint8")
    expected[1:3, 1:3] = 0  # Open BAG-keuze wist eerder ingetekend landgebruik.
    np.testing.assert_array_equal(result, expected)


@pytest.mark.parametrize(
    ("strips", "expected"),
    [
        # Each strip is (code, left, right), measured across a 1 m cell.
        pytest.param([(74, 0, 0.44), (75, 0.49, 0.51)], 75, id="narrow-road-at-centre"),
        pytest.param([(75, -10, 0.1), (74, 0.6, 1)], 74, id="centre-in-gap-clip-area"),
        pytest.param([(74, 0, 0.5), (75, 0.5, 1)], 75, id="centre-on-boundary-tie"),
        pytest.param([(74, 0, 0.5), (75, 0.48, 0.52)], 74, id="boundary-and-interior"),
        pytest.param([(75, 0.4, 0.6), (74, 0.1, 0.9)], 74, id="overlapping-centres"),
        pytest.param(
            [(75, 0, 0.25), (75, 0.1, 0.3), (74, 0.55, 0.95)],
            74,
            id="overlap-within-code-counts-once",
        ),
        pytest.param(
            [(75, 0, 0.25), (75, 0.85, 1), (74, 0.55, 0.85)],
            75,
            id="add-disjoint-areas-of-same-code",
        ),
        pytest.param([(0, 0, 0.72), (75, 0.6, 0.9)], 0, id="explicit-zero-is-a-code"),
    ],
)
def test_road_conflict_uses_centre_then_union_area_then_code(strips, expected):
    roads = gpd.GeoDataFrame(
        {"code": [code for code, _, _ in strips]},
        geometry=[box(left, 0.1, right, 0.9) for _, left, right in strips],
        crs=28992,
    )
    for ordered in (roads, roads.iloc[::-1]):
        raster = np.full((1, 1), 78, dtype="uint8")
        rasterize_roads(raster, ordered, from_origin(0, 1, 1, 1))
        assert raster[0, 0] == expected
