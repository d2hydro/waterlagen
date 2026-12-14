"""Toets de rasterligging in een uitgepakt QGIS-kaartpakket."""

import os
from shutil import copyfile
from zipfile import ZipFile

import pytest
from afwateringseenheden import qgis_project
from afwateringseenheden.discharge_delivery import package_project
from afwateringseenheden.management_input import create_management_input
from osgeo import gdal, osr
from test_qgis_overview_regressions import _digest, _edition, _layer_sources

_BOUNDS = (150000.0, 400000.0, 150020.0, 400020.0)
_WORLD_FILE = "10\n0\n0\n-10\n150005\n400015\n"


@pytest.mark.parametrize(
    ("extension", "world_file"),
    [
        (".tiff", None),
        (".tif", ".tfw"),
        (".tiff", ".tiffw"),
        (".tif", ".wld"),
    ],
)
def test_klantzip_behoudt_geo_tiff_ligging(tmp_path, pyqgis, extension, world_file):
    delivery = tmp_path / "gepubliceerde-editie"
    delivery.mkdir()
    raster = delivery / f"afvoerraster{extension}"
    _write_tiff(raster, embedded_transform=world_file is None)
    if world_file is not None:
        raster.with_suffix(world_file).write_text(_WORLD_FILE, encoding="ascii")
    project = delivery / "Kaart.qgz"
    env = os.environ.copy()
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
    env.update(
        QT_QPA_PLATFORM="offscreen",
        PYTHONUTF8="1",
        DELIVERY_PROJECT=str(project),
        DELIVERY_SOURCE=str(raster),
        DELIVERY_EXTENT=repr(_BOUNDS),
    )
    command = qgis_project._qgis_command(env)
    qgis_project._run_qgis(command, env, delivery, _CHECK.encode("utf-8"))

    archive = package_project(project, tmp_path / "klant.zip")
    detached = tmp_path / "ontvanger"
    with ZipFile(archive) as zipped:
        zipped.extractall(detached)
    delivery.rename(tmp_path / "editie-verplaatst")
    env.pop("DELIVERY_SOURCE")
    env["DELIVERY_PROJECT"] = str(detached / project.name)

    qgis_project._run_qgis(command, env, detached, _CHECK.encode("utf-8"))


def test_qgis_overzicht_houdt_identieke_tiff_met_andere_ligging_apart(tmp_path, pyqgis):
    raster_name = "afvoerraster.tiff"
    source = tmp_path / raster_name
    _write_tiff(source, embedded_transform=False)
    raster_hash = _digest(source)
    editions = []
    for name, x in (("lente", 150005), ("zomer", 160005), ("herhaling", 150005)):
        folder = tmp_path / name
        editions.append(
            _edition(
                folder, name, {"raster": {"naam": raster_name, "sha256": raster_hash}}
            )
        )
        copyfile(source, folder / raster_name)
        (folder / "afvoerraster.tfw").write_text(
            f"10\n0\n0\n-10\n{x}\n400015\n", encoding="ascii"
        )

    distribution = create_management_input(tmp_path / "invoer.gpkg")
    project = qgis_project.create_discharge_overview(
        editions, tmp_path / "Kaart.qgz", distribution=distribution
    )
    raster_layers = {
        name: uri
        for name, uri in _layer_sources(project).items()
        if name.startswith("Afvoerraster")
    }

    assert raster_layers == {
        "Afvoerraster (mm/dag) · lente, herhaling": f"./lente/{raster_name}",
        "Afvoerraster (mm/dag) · zomer": f"./zomer/{raster_name}",
    }


def _write_tiff(raster, *, embedded_transform):
    with gdal.ExceptionMgr():
        crs = osr.SpatialReference()
        crs.ImportFromEPSG(28992)
        dataset = gdal.GetDriverByName("GTiff").Create(str(raster), 2, 2, 1)
        dataset.SetProjection(crs.ExportToWkt())
        if embedded_transform:
            dataset.SetGeoTransform((150000, 10, 0, 400020, 0, -10))
        dataset.GetRasterBand(1).Fill(12)
        dataset = None


_CHECK = r"""
import ast
import os
from shutil import copyfile
from pathlib import Path

from qgis.core import QgsApplication, QgsPointXY, QgsProject, QgsRasterLayer

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
path = os.environ["DELIVERY_PROJECT"]
source = os.environ.get("DELIVERY_SOURCE")
if source:
    layer = QgsRasterLayer(source, "Afvoerraster (mm/dag)", "gdal")
    project.addMapLayer(layer)
    assert project.write(path)
else:
    assert project.read(path)
    layer, = project.mapLayers().values()
    assert Path(layer.source()).resolve().is_relative_to(Path(path).parent)
assert layer.isValid()
assert layer.crs().authid() == "EPSG:28992"
extent = layer.extent()
observed = (extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum())
assert observed == ast.literal_eval(os.environ["DELIVERY_EXTENT"]), observed
assert layer.dataProvider().sample(QgsPointXY(150005, 400015), 1) == (12, True)
project.clear()
"""
