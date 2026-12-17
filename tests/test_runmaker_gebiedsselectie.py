"""Ruimtelijke selectie van dezelfde bron voor verschillende rungebieden."""

from unittest.mock import Mock

import geopandas as gpd
import pytest
from afwateringseenheden import extra_goals
from shapely.geometry import Point, box, mapping
from tools.runscript_maken.brandlagen import preview_area, preview_geometry


@pytest.mark.parametrize("crs", [28992, 4326])
def test_gebied_begrenst_bronlezing_met_rand_en_behoudt_fids(
    tmp_path, monkeypatch, crs
):
    source = tmp_path / "landelijk.gpkg"
    area = box(150000, 400000, 150100, 400100).difference(
        box(150030, 400030, 150070, 400070)
    )
    coords = [
        (150050, 400050),
        (150002, 400020),
        (149999, 400015),
        (149995, 400015),
        (150250, 400050),
    ]
    frame = gpd.GeoDataFrame(
        geometry=[Point(x, y) for x, y in coords], crs=28992
    ).to_crs(crs)
    frame.to_file(source, layer="doelen")
    reader = Mock(wraps=extra_goals.read_file)
    monkeypatch.setattr(extra_goals, "read_file", reader)
    selected = extra_goals.read_extra_goals(source, area=area)
    assert reader.call_args.kwargs["bbox"] is not None
    assert list(selected.points.index) == [2, 3]
    far = box(150230, 400000, 150300, 400100)
    assert list(extra_goals.read_extra_goals(source, area=far).points.index) == [5]
    assert len(extra_goals.read_extra_goals(source).points) == 5
    frame.loc[4, "geometry"] = (
        Point(150280, 400050) if crs == 28992 else Point(5.5, 52.3)
    )
    frame.to_file(source, layer="doelen")
    assert (
        selected.identity()
        == extra_goals.read_extra_goals(source, area=area).identity()
    )


def test_kaart_selecteert_opnieuw_bij_ander_gebied_en_ander_venster(tmp_path):
    source = tmp_path / "punten.gpkg"
    gpd.GeoDataFrame(geometry=[Point(5.1, 51.5), Point(5.6, 51.5)], crs=4326).to_file(
        source, layer="doelen"
    )

    def points(west, window=(5, 51, 6, 52)):
        area = preview_area(
            {"areas": [mapping(box(west, 51, west + 0.4, 52))], "window": window}
        )
        return [g.x for g in preview_geometry(source, "doelen", area)]

    assert points(5) == [5.1]
    assert points(5.5) == [5.6]
    assert points(5.5, (5, 51, 5.25, 52)) == []
    assert points(5) == [5.1]
