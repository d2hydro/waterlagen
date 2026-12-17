"""Controleer de blijvende OGR-bron van de native stuwselectie."""

import os
from pathlib import Path
from shutil import copy2
from xml.etree import ElementTree
from zipfile import ZipFile

import pyogrio
import pytest
import test_afwateringseenheden_upstream
from afwateringseenheden import discharge_cli, qgis_project

completed_run = test_afwateringseenheden_upstream.completed_run


def _project_selector(project):
    with ZipFile(project) as archive:
        definition = next(name for name in archive.namelist() if name.endswith(".qgs"))
        root = ElementTree.fromstring(archive.read(definition))
    assert root.find("./properties/Macros") is None
    selector = root.find(
        "./projectlayers/maplayer[layername='Selecteer één stuw op de kaart']"
    )
    assert selector is not None
    uri = selector.findtext("datasource")
    assert uri.startswith("./QGIS_hulplagen/")
    assert uri.endswith("/kaartlagen.gpkg|layername=stuwselectie")
    return (project.parent / uri.partition("|")[0]).resolve()


def test_heropenen_andere_naam_en_hergenereren_behouden_blijvende_selector(
    tmp_path, completed_run, monkeypatch, pyqgis
):
    # Houd het project buiten de Qt-tempmap, ook wanneer pytest zijn eigen map
    # op een tijdelijke schijf plaatst. Dat is dezelfde scheiding als productie.
    runtime = tmp_path / "qgis-runtime"
    runtime.mkdir()
    for key in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(key, str(runtime))
    output = tmp_path / "projecten"
    output.mkdir()
    system = completed_run / "watersysteem.gpkg"
    connections = pyogrio.read_dataframe(system, layer="hydroobject_verbinding")
    is_stuw = connections.kunstwerk_bron_id.notna()
    connections.loc[is_stuw, "objecttype"] = "stuw"
    connections.loc[is_stuw, "kunstwerk_code"] = "S1"
    pyogrio.write_dataframe(connections, system, layer="hydroobject_verbinding")
    analysis = discharge_cli.analyse_discharge(
        discharge_cli.DischargeOptions(completed_run, constant=8.64)
    )
    edition = discharge_cli.write_discharge_scenario(analysis, tmp_path, confirmed=True)
    area = edition / "afvoerkaart.gpkg"

    first = qgis_project.create_discharge_overview([area], output / "staging.qgz")
    first_source = _project_selector(first)
    original_selector = first_source.read_bytes()
    renamed = Path(copy2(first, output / "kaart.qgz"))
    assert _project_selector(renamed) == first_source

    second = qgis_project.create_discharge_overview([area], output / "nieuw.qgz")
    assert _project_selector(second) != first_source
    assert first_source.read_bytes() == original_selector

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
    env.update(QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1", TEST_PROJECT=str(renamed))
    qgis_project._run_qgis(
        qgis_project._qgis_command(env),
        env,
        output,
        """
import os
from base64 import b64decode
from qgis.PyQt.QtCore import QFile, QIODevice
from qgis.core import Qgis, QgsApplication, QgsProject, QgsSymbolLayer
app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
assert project.read(os.environ["TEST_PROJECT"])
selector, = project.mapLayersByName("Selecteer één stuw op de kaart")
for layer in project.mapLayers().values():
    assert layer.isValid() and not layer.isTemporary(), (layer.name(), layer.source())
assert selector.providerType() == "ogr" and selector.isValid()
assert not selector.isTemporary(), selector.source()
feature = next(selector.getFeatures())
assert selector.editorWidgetSetup(selector.fields().indexOf("resultaten")).type() == "Hidden"
marker = selector.renderer().symbol().symbolLayer(0)
icon = QFile(":/images/themes/default/mActionSelectRectangle.svg")
assert icon.open(QIODevice.ReadOnly)
assert b64decode(marker.path().removeprefix("base64:")) == bytes(icon.readAll())
assert marker.dataDefinedProperties().property(QgsSymbolLayer.Property.Name).isActive()
assert not selector.mapTipsEnabled()
assert selector.selectionProperties().selectionRenderingMode() == Qgis.SelectionRenderingMode.CustomSymbol
group, = project.layerTreeRoot().findGroup("01 Afvoerkaarten").children()
upstream = group.findGroup("Afwateringsgebieden")
assert not upstream.itemVisibilityChecked()
upstream.setItemVisibilityChecked(True)
area, = project.mapLayersByName("Afwateringsgebied bij gekozen stuw")
assert group.customProperty("waterlagen/scenario") in area.labeling().settings().fieldName
selector.selectByIds([feature.id()])
assert selector.selectedFeatureIds() == [feature.id()]
project.clear()
app.exitQgis()
""".encode("utf-8"),
    )

    def fail(_command, env, _workdir, _script):
        Path(env["WATERLAGEN_QGIS_LAYERS"]).write_bytes(b"onvolledige generatie")
        raise RuntimeError("Opzettelijk afgebroken")

    layers = output / "QGIS_hulplagen"
    assert not list(output.glob("kaartlagen-*"))
    directories = set(layers.iterdir())
    assert directories == {first_source.parent, _project_selector(second).parent}
    monkeypatch.setattr(qgis_project, "_run_qgis", fail)
    with pytest.raises(RuntimeError, match="Opzettelijk afgebroken"):
        qgis_project.create_discharge_overview([area], output / "afgebroken.qgz")
    assert not (output / "afgebroken.qgz").exists()
    assert set(layers.iterdir()) == directories
    assert first_source.read_bytes() == original_selector


def test_gelijktijdige_kaarten_krijgen_eigen_map(tmp_path, monkeypatch):
    from datetime import datetime
    from unittest.mock import Mock

    clock = Mock()
    clock.now.return_value = datetime(2026, 12, 16, 20, 37, 11)
    monkeypatch.setattr(qgis_project, "datetime", clock)
    project = tmp_path.resolve() / "kaart.qgz"
    first = qgis_project._new_map_directory(project)
    second = qgis_project._new_map_directory(project)
    assert first == project.parent / "QGIS_hulplagen" / "2026-12-16_203711"
    assert second == first.with_name("2026-12-16_203711-2")
    assert first.is_dir() and second.is_dir()
