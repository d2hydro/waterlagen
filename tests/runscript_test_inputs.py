"""Kleine lokale bronbestanden voor Run Maker-tests."""

import json
import shutil

import geopandas as gpd
from shapely.geometry import Point, box

from wswo_lagen.functioneel_landgebruik.landgebruikstabel import DEFAULT_MAPPING_CSV


def make_input(folder, option):
    path = folder / (
        "Aa's "
        + option.flag
        + (option.file_pattern.removeprefix("*") if option.kind != "directory" else "")
    )
    if option.flag == "landuse-run":
        path.mkdir()
        (path / "tiles").mkdir()
        (path / "tiles/functioneel_landgebruik_test.tif").touch()
        (path / "tiles.gpkg").touch()
        (path / "landgebruik_met_code.csv").touch()
        (path / "run.json").write_text(
            json.dumps({"dataset": "functioneel_landgebruik", "status": "complete"})
        )
    elif option.flag == "mapping-csv":
        shutil.copyfile(DEFAULT_MAPPING_CSV, path)
    elif option.flag == "inlaten-doorlaten":
        gpd.GeoDataFrame(
            {"functie": ["Inlaat"]}, geometry=[Point(10, 10)], crs=28992
        ).to_file(path, layer="kunstwerken")
    elif option.flag == "extra-afwateringsdoelen":
        frame = gpd.GeoDataFrame(geometry=[Point(10, 10)], crs=28992)
        frame.to_file(path, layer="gemalen")
        frame.to_file(path, layer="uitlaten")
    elif option.flag == "ahn-vrt":
        path.write_text(
            '<VRTDataset rasterXSize="1" rasterYSize="1"><SRS>EPSG:28992</SRS>'
            '<VRTRasterBand dataType="Float32" band="1"/></VRTDataset>',
            encoding="utf-8",
        )
    else:
        if option.flag == "eigen-hydamo":
            layers = ["hydroobject", "gemaal", "stuw", "duikersifonhevel"]
        else:
            layers = [
                "bgt_waterdeel",
                "bgt_ondersteunendwaterdeel",
                "bgt_wegdeel",
                "bgt_ondersteunendwegdeel",
                "bgt_begroeidterreindeel",
                "bgt_onbegroeidterreindeel",
            ]
        frame = gpd.GeoDataFrame(geometry=[box(10, 10, 20, 20)], crs=28992)
        for layer in layers:
            if option.flag == "eigen-hydamo":
                frame = frame.assign(nen3610id=f"NL.WBHCODE.38.{layer}.1")
                if layer == "hydroobject":
                    frame = frame.assign(categorieoppwaterlichaam="primair")
            frame.to_file(path, layer=layer)
    return path
