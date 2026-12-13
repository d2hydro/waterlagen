import os
from pathlib import Path
from zipfile import ZipFile

import geopandas as gpd
import pyogrio
import test_afwateringseenheden_upstream
from afwateringseenheden import discharge_cli, qgis_project
from afwateringseenheden.discharge_delivery import package_project
from shapely.geometry import LineString, box

completed_run = test_afwateringseenheden_upstream.completed_run


def test_klantkaart_behoudt_geselecteerde_waterlopen_en_referentiegebieden(
    tmp_path, completed_run, pyqgis
):
    waters = completed_run / "watersysteem.gpkg"
    connections = gpd.read_file(waters, layer="hydroobject_verbinding")
    is_stuw = connections.kunstwerk_bron_id.notna()
    connections.loc[is_stuw, "objecttype"] = "stuw"
    connections.loc[is_stuw, "kunstwerk_code"] = "S1"
    connections.to_file(waters, layer="hydroobject_verbinding", index=False)

    windows_source = r"C:\Bronbestanden\Daar's beheer\lokale-bron.gpkg"
    waterways = gpd.GeoDataFrame(
        {
            "fid": [21, 33, 39, 54, 72],
            "waterbeheercode": ["38", "38", "38", "9", "38"],
            "bronbestand": [
                str(completed_run / "hydamo.gpkg"),
                windows_source,
                None,
                str(completed_run / "andere-regio.gpkg"),
                str(completed_run / "onvolledige-bron.gpkg"),
            ],
            "bron_id": ["west", "oost", "onbekend", "buiten", "zonder-geometrie"],
        },
        geometry=[
            LineString([(0, 0), (0, 1)]),
            LineString([(2, 0), (2, 1)]),
            LineString([(3, 0), (3, 1)]),
            LineString([(4, 0), (4, 1)]),
            None,
        ],
        crs=28992,
    )
    table = "hydroobject_secundair"
    waterways.to_file(waters, layer=table, index=False)

    references = {}
    for state, xmax in (("open", 7), ("dicht", 3)):
        reference = tmp_path / f"{state}.gpkg"
        gpd.GeoDataFrame(
            {
                "nen3610id": ["NL.WBHCODE.38.Stuw.1"],
                "doel_id": ["afvoergebied-stuw"],
                "kunstwerkcode": ["S1"],
            },
            geometry=[box(0, 0, xmax, 1)],
            crs=28992,
        ).to_file(reference, layer="afvoergebied", index=False)
        references[state] = reference

    analysis = discharge_cli.analyse_discharge(
        discharge_cli.DischargeOptions(completed_run, constant=8.64)
    )
    edition = discharge_cli.write_discharge_scenario(analysis, tmp_path, confirmed=True)
    project = qgis_project.create_discharge_overview(
        [edition / "afvoerkaart.gpkg"],
        tmp_path / "overzicht.qgz",
        closed_areas=references["dicht"],
        open_areas=references["open"],
    )
    archive = package_project(project, tmp_path / "klant.zip")
    destination = tmp_path / "klant"
    with ZipFile(archive) as package:
        package.extractall(destination)

    (packed,) = destination.rglob(waters.name)
    selected = pyogrio.read_dataframe(packed, layer=table, fid_as_index=True)
    assert selected.bron_id.to_dict() == {21: "west", 33: "oost", 39: "onbekend"}
    assert len(pyogrio.read_dataframe(waters, layer=table)) == 5

    env = os.environ | {
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONUTF8": "1",
        "TEST_PROJECT": str(destination / project.name),
        "TEST_LOCAL_SOURCE_GROUP": Path(windows_source).name,
    }
    for key in (
        "PYTHONHOME",
        "PYTHONPATH",
        "QGIS_PREFIX_PATH",
        "QT_PLUGIN_PATH",
        "GDAL_DATA",
        "GDAL_DRIVER_PATH",
        "PROJ_DATA",
        "PROJ_LIB",
    ):
        env.pop(key, None)
    qgis_project._run_qgis(
        qgis_project._qgis_command(env), env, destination, _CHECK.encode("utf-8")
    )


_CHECK = r"""
import os
from qgis.core import QgsApplication, QgsProject

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
assert project.read(os.environ["TEST_PROJECT"])
root = project.layerTreeRoot()
waterways = root.findGroup("Waterlopen")
assert waterways is not None
assert waterways.findGroup("GKW HyDAMO").findGroup("Secundaire waterlopen")
assert waterways.findGroup(os.environ["TEST_LOCAL_SOURCE_GROUP"]).findGroup("Secundaire waterlopen")
assert waterways.findGroup("Bron onbekend").findGroup("Secundaire waterlopen")
connected = project.mapLayersByName("Verbonden")
assert len(connected) == 3
assert all(layer.isValid() and layer.featureCount() == 1 for layer in connected)
assert {f["bron_id"] for layer in connected for f in layer.getFeatures()} == {"west", "oost", "onbekend"}

for state, area in (("open", 7.0), ("dicht", 3.0)):
    layer, = project.mapLayersByName(f"Bovenstrooms gebied met inlaten {state}")
    assert layer.isValid() and layer.featureCount() == 1
    feature, = layer.getFeatures()
    assert feature.geometry().area() == area
    assert feature["waterlagen_doelsleutel"] == "38.stuw.1"

os._exit(0)
"""
