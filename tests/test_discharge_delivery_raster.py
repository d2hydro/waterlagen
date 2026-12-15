"""Toets de rasterligging in een uitgepakt QGIS-kaartpakket."""

import json
import os
import sqlite3
from contextlib import closing
from shutil import copyfile
from zipfile import ZipFile

import pytest
import rasterio
from afwateringseenheden import qgis_project
from afwateringseenheden.discharge_delivery import package_project
from afwateringseenheden.discharge_project_data import overview_data
from afwateringseenheden.management_input import create_management_input
from afwateringseenheden.water_distribution import create_water_distribution
from osgeo import gdal, osr
from test_qgis_overview_regressions import _digest, _edition, _layer_sources
from test_qgis_scenario_settings import _check_qgis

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


def test_scenariokaart_toont_het_werkelijk_gebruikte_raster_in_de_zip(tmp_path, pyqgis):
    areas = []
    for name, factor in (("zomer", 5), ("maatgevend", 100)):
        folder = tmp_path / name
        area = _edition(folder, name, {})
        source = folder / "afvoerraster.tif"
        _write_tiff(source, embedded_transform=False)
        world = source.with_suffix(".tfw")
        world.write_text(_WORLD_FILE, encoding="ascii")
        with gdal.ExceptionMgr(), gdal.Open(str(source), gdal.GA_Update) as raster:
            band = raster.GetRasterBand(1)
            band.SetNoDataValue(0)
            band.WriteRaster(1, 1, 1, 1, bytes(1))
        manifest = area.with_name("scenario.json")
        metadata = json.loads(manifest.read_bytes())
        metadata["rasterpercentage"] = factor
        metadata["bestanden"] = {
            "raster": {"naam": source.name, "sha256": _digest(source)},
            "raster.tfw": {"naam": world.name, "sha256": _digest(world)},
        }
        manifest.write_text(json.dumps(metadata), encoding="utf-8")
        areas.append(area)
    project = qgis_project.create_discharge_overview(areas, tmp_path / "Kaart.qgz")
    package = package_project(project, tmp_path / "Kaart.zip")
    detached = tmp_path / "ontvanger"
    with ZipFile(package) as archive:
        archive.extractall(detached)
    rasters = {
        label: source
        for label, source in _layer_sources(detached / project.name).items()
        if "afvoer (mm/dag)" in label or label.startswith("Afvoerraster")
    }
    assert set(rasters) == {
        "Specifieke afvoer (mm/dag) \u00b7 5%",
        "Specifieke afvoer (mm/dag) \u00b7 100%",
    }
    for name, expected in ((5, 0.6), (100, 12)):
        with rasterio.open(
            detached / rasters[f"Specifieke afvoer (mm/dag) \u00b7 {name}%"]
        ) as layer:
            assert tuple(layer.bounds) == _BOUNDS
            values = layer.read(1, masked=True)
            assert values[0, 0] == pytest.approx(expected)
            assert values.mask[1, 1]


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


@pytest.mark.parametrize(
    ("damage", "filename"),
    [
        ("worldfile ontbreekt", "belasting.tfw"),
        ("worldfile gewijzigd", "belasting.tfw"),
        ("masker ontbreekt", "belasting.tiff.msk"),
        ("masker gewijzigd", "belasting.tiff.msk"),
        ("extra georeferentie", "belasting.tiff.aux.xml"),
    ],
)
def test_overzicht_en_zip_weigeren_afwijkende_rasterinvoer(
    tmp_path, pyqgis, damage, filename
):
    folder = tmp_path / "editie"
    area = _edition(folder, "lente", {})
    raster = folder / "belasting.tiff"
    world = raster.with_suffix(".tfw")
    mask = folder / "belasting.tiff.msk"
    pam = folder / "belasting.tiff.aux.xml"
    _write_tiff(raster, embedded_transform=False)
    with gdal.config_option("GDAL_TIFF_INTERNAL_MASK", "NO"), gdal.ExceptionMgr():
        with gdal.Open(str(raster), gdal.GA_Update) as dataset:
            band = dataset.GetRasterBand(1)
            band.CreateMaskBand(gdal.GMF_PER_DATASET)
            band.GetMaskBand().Fill(255)
    world.write_text(_WORLD_FILE, encoding="ascii")
    manifest = area.with_name("scenario.json")
    metadata = json.loads(manifest.read_bytes())
    metadata["bestanden"] = {
        role: {"naam": path.name, "sha256": _digest(path)}
        for role, path in (
            ("raster", raster),
            ("raster.tfw", world),
            ("raster.msk", mask),
        )
    }
    manifest.write_text(json.dumps(metadata), encoding="utf-8")
    distribution = create_management_input(tmp_path / "invoer.gpkg")
    project = qgis_project.create_discharge_overview(
        [area], tmp_path / "Kaart.qgz", distribution=distribution
    )
    if damage.endswith("ontbreekt"):
        (folder / filename).unlink()
    elif damage == "masker gewijzigd":
        with gdal.ExceptionMgr(), gdal.Open(str(mask), gdal.GA_Update) as dataset:
            dataset.GetRasterBand(1).Fill(0)
        assert mask.is_file()
    elif damage == "worldfile gewijzigd":
        world.write_text(_WORLD_FILE.replace("150005", "160005"), encoding="ascii")
    else:
        pam.write_text(
            "<PAMDataset><GeoTransform>0,1,0,0,0,1</GeoTransform></PAMDataset>"
        )
    candidate = tmp_path / "Nieuw.qgz"
    with pytest.raises(ValueError, match=filename):
        qgis_project.create_discharge_overview(
            [area], candidate, distribution=distribution
        )
    assert not candidate.exists()
    with pytest.raises(ValueError, match=filename):
        package_project(project, tmp_path / "Klant.zip")
    assert not (tmp_path / "Klant.zip").exists()


def test_qgis_behoudt_geregistreerde_pam_en_groepeert_alleen_gelijke_belasting(
    tmp_path, pyqgis
):
    raster_name = "belasting.tif"
    source = tmp_path / raster_name
    _write_tiff(source, embedded_transform=True)
    stats = '<Metadata><MDI key="STATISTICS_MINIMUM">12</MDI></Metadata>'
    editions = []
    pam_paths = {}
    for name, metadata in (
        ("zonder", None),
        ("alleen_stats", stats),
        ("met_nodata", "<NoDataValue>12</NoDataValue>"),
        ("nodata_en_stats", "<NoDataValue>12</NoDataValue>" + stats),
    ):
        folder = tmp_path / name
        records = {"raster": {"naam": raster_name, "sha256": _digest(source)}}
        area = _edition(folder, name, records)
        editions.append(area)
        copyfile(source, folder / raster_name)
        if metadata:
            content = f'<PAMDataset><PAMRasterBand band="1">{metadata}</PAMRasterBand></PAMDataset>'
            pam = folder / (raster_name + ".aux.xml")
            pam_paths[pam] = content.encode()
            pam.write_bytes(pam_paths[pam])
            records["raster.aux.xml"] = {"naam": pam.name, "sha256": _digest(pam)}
            manifest = folder / "scenario.json"
            info = json.loads(manifest.read_bytes())
            info["bestanden"] = records
            manifest.write_text(json.dumps(info), encoding="utf-8")
    project = qgis_project.create_discharge_overview(
        editions,
        tmp_path / "Kaart.qgz",
        distribution=create_management_input(tmp_path / "invoer.gpkg"),
    )
    layers = {
        name for name in _layer_sources(project) if name.startswith("Afvoerraster")
    }
    assert layers == {
        "Afvoerraster (mm/dag) · zonder, alleen_stats",
        "Afvoerraster (mm/dag) · met_nodata, nodata_en_stats",
    }
    assert {path: path.read_bytes() for path in pam_paths} == pam_paths
    archive = package_project(project, tmp_path / "Klant.zip")
    detached = tmp_path / "ontvanger"
    with ZipFile(archive) as zipfile:
        zipfile.extractall(detached)
    for name, uri in _layer_sources(detached / project.name).items():
        if name.startswith("Afvoerraster"):
            with gdal.ExceptionMgr(), gdal.Open(str(detached / uri)) as dataset:
                expected_nodata = 12 if "met_nodata" in name else None
                assert dataset.GetRasterBand(1).GetNoDataValue() == expected_nodata
    # Oude edities kunnen de statistiekcache naast het raster missen in hun manifest.
    cache = tmp_path / "zonder" / (raster_name + ".aux.xml")
    cache.write_bytes(next(iter(pam_paths.values())))
    identities = [
        item["raster_identity"] for item in overview_data(editions)["scenarios"]
    ]
    assert identities[0] == identities[1]
    manifest = editions[0].with_name("scenario.json")
    info = json.loads(manifest.read_bytes())
    info["rasterzijbestanden_vastgelegd"] = True
    manifest.write_text(json.dumps(info), encoding="utf-8")
    cache.write_text(
        "<PAMDataset><GeoTransform>0,1,0,0,0,1</GeoTransform></PAMDataset>"
    )
    with pytest.raises(ValueError, match="Onverwacht rasterzijbestand"):
        overview_data(editions)


@pytest.mark.parametrize(
    "legacy", [False, True], ids=["drie-tabellen", "vijf-tabellen"]
)
def test_beheerbron_met_beschadigd_raster_laat_resultaatkaart_toe(
    tmp_path, pyqgis, caplog, legacy
):
    distribution = tmp_path / "invoer.gpkg"
    codes = ("winter", "droog", "nat", "kapot")
    paths = (None, "laag.tif", "hoog.tif", "onleesbaar.tif")
    for filename in paths[1:3]:
        _write_tiff(tmp_path / filename, embedded_transform=True)
    raster = tmp_path / "onleesbaar.tif"
    raster.write_bytes(b"Geen raster")
    if legacy:
        create_water_distribution(distribution)
        with closing(sqlite3.connect(distribution)) as database, database:
            database.executemany(
                "INSERT INTO scenario(scenarioid, code, naam, belastingtype, mm_per_dag, rasterpad) "
                "VALUES(?, ?, ?, ?, ?, ?)",
                [
                    (
                        f"id-{code}",
                        code,
                        code,
                        "raster" if path else "constant",
                        None if path else 2,
                        path,
                    )
                    for code, path in zip(codes, paths, strict=True)
                ],
            )
    else:
        create_management_input(distribution, scenarios=codes)
        with closing(sqlite3.connect(distribution)) as database, database:
            database.execute("ALTER TABLE scenario ADD COLUMN rasterpad TEXT")
            database.executemany(
                "UPDATE scenario SET rasterpad=? WHERE scenario=?",
                zip(paths, codes, strict=True),
            )
    area = _edition(tmp_path / "constante", "winter", {})
    project = qgis_project.create_discharge_overview(
        [area], tmp_path / "Kaart.qgz", distribution=distribution
    )
    _check_qgis(tmp_path, _CHECK_OPTIONAL_RASTER, TEST_PROJECT=str(project))
    assert "Optioneel afvoerraster uit het beheerbestand" in caplog.text
    assert raster.name in caplog.text

    edition = tmp_path / "gearchiveerd"
    area = _edition(
        edition, "winter", {"raster": {"naam": raster.name, "sha256": _digest(raster)}}
    )
    copyfile(raster, edition / raster.name)
    candidate = tmp_path / "Ongeldige kaart.qgz"
    with pytest.raises(RuntimeError, match="afvoerraster.*onleesbaar.tif"):
        qgis_project.create_discharge_overview(
            [area], candidate, distribution=distribution
        )
    assert not candidate.exists()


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


_CHECK_OPTIONAL_RASTER = r"""
import os
from qgis.core import QgsApplication, QgsProject

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
assert project.read(os.environ["TEST_PROJECT"]), "De resultaatkaart opent niet."
flow, = project.mapLayersByName("Totale afvoer (m³/s)")
assert flow.isValid() and next(flow.getFeatures())["q_m3s"] == 0.1, flow.source()
rasters = {layer.name(): layer for layer in project.mapLayers().values() if layer.name().startswith("Afvoerraster")}
assert set(rasters) == {"Afvoerraster (mm/dag) · droog", "Afvoerraster (mm/dag) · nat"}, list(rasters)
assert all(layer.isValid() for layer in rasters.values())
assert rasters["Afvoerraster (mm/dag) · droog"].source().endswith("laag.tif")
assert rasters["Afvoerraster (mm/dag) · nat"].source().endswith("hoog.tif")
root = project.layerTreeRoot()
sources = root.findGroup("05 Brongegevens")
assert root.children()[-1].name() == "06 Achtergrondkaarten"
children = [child.name() for child in sources.children()]
assert any("onleesbaar.tif" in name for name in children), children
project.clear()
"""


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
