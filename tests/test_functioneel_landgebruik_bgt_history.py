import geopandas as gpd
import numpy as np
import pytest
from rasterio.transform import from_origin
from shapely.geometry import box

from waterlagen.functioneel_landgebruik.bronnen_voorbereiden import (
    prepare_water,
    prepare_wegen,
)


@pytest.mark.parametrize(
    ("local_ids", "shared_code"), [(["z", "a"], 74), (None, 75), (["a", "a"], 75)]
)
def test_road_boundary_raster_is_independent_of_file_order(
    tmp_path, local_ids, shared_code
):
    from waterlagen.functioneel_landgebruik.rasteriseren import rasterize_features

    roads = gpd.GeoDataFrame(
        {
            "bgt-functie": ["rijbaan lokale weg", "voetpad"],
            "bgt-status": ["bestaand", "bestaand"],
            "eindRegistratie": [None, None],
            "objectEindTijd": [None, None],
        },
        geometry=[box(0, 0, 0.7, 0.5), box(0.7, 0, 1.5, 0.5)],
        crs=28992,
    )
    if local_ids is not None:
        roads["identificatie.lokaalID"] = local_ids
    for name, data in [("forward", roads), ("reverse", roads.iloc[::-1])]:
        path = tmp_path / f"{name}.gpkg"
        data.to_file(path, layer="bgt_wegdeel", index=False)
        classified = prepare_wegen(
            path,
            layer="bgt_wegdeel",
            bounds=(0, 0, 1.5, 0.5),
            buitendijks_area=box(20, 20, 21, 21),
        )
        result = np.zeros((1, 3), dtype="uint8")
        rasterize_features(result, classified, from_origin(0, 0.5, 0.5, 0.5))
        np.testing.assert_array_equal(result, [[74, shared_code, 75]])


@pytest.mark.parametrize("roads", [False, True])
@pytest.mark.parametrize("missing_field", [None, "eindRegistratie", "objectEindTijd"])
def test_bgt_current_registration_only(tmp_path, roads, missing_field):
    path = tmp_path / "bgt.gpkg"
    layer = "bgt_wegdeel" if roads else "bgt_waterdeel"
    data = gpd.GeoDataFrame(
        {
            "lokaalID": ["same", "same", "ended", "both", "planned", "unknown"],
            "bgt-status": ["bestaand"] * 4 + ["plan", None],
            "bgt-functie": ["voetpad"] * 6,
            "eindRegistratie": [None, "2026-01-01", None, "2026-01-01", None, None],
            "objectEindTijd": [None, None, "2026-01-01", "2026-01-01", None, None],
        },
        geometry=[box(i * 2, 0, i * 2 + 1, 1) for i in range(6)],
        crs="EPSG:28992",
    )
    if missing_field:
        data = data.drop(columns=missing_field)
    data.to_file(path, layer=layer, driver="GPKG")
    prepare = prepare_wegen if roads else prepare_water
    kwargs = {"layer": layer, "bounds": (-1, -1, 20, 2)}
    if roads:
        kwargs["buitendijks_area"] = box(100, 100, 101, 101)
    if missing_field:
        with pytest.raises(ValueError, match=missing_field):
            prepare(path, **kwargs)
        return
    result = prepare(path, **kwargs)
    assert len(result) == 1
    assert result.geometry.iloc[0].equals(data.geometry.iloc[0])
    assert result["code"].iloc[0] == (75 if roads else 100)
    # A window containing only the ended registrations must remain empty.
    kwargs["bounds"] = (2, -1, 20, 2)
    assert prepare(path, **kwargs).empty
