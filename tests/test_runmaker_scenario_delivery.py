"""Controleer de uitvoer van een geëxporteerde Runmaker-analyse."""

import json
import os
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from sqlite3 import connect
from unittest.mock import Mock
from xml.etree import ElementTree
from zipfile import ZipFile

import geopandas as gpd
import numpy as np
import pyogrio
import pytest
import rasterio
import test_afwateringseenheden_upstream
from afwateringseenheden import qgis_project
from afwateringseenheden.analysis_plan import execute_plan
from afwateringseenheden.management_input import create_management_input
from afwateringseenheden.runmaker_package import OpenPackageError, package_identity
from afwateringseenheden.upstream_area_index import index_area_results
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point, box
from test_afwateringseenheden_watersysteem import standalone_model as standalone_model
from test_discharge import _raster
from test_management_input import _write_points

from tools.runscript_maken.drainage_design import _commands
from tools.runscript_maken.drainage_runfile import encode_form, read_form
from tools.runscript_maken.run_execution import _input_digest, execute, export_run
from tools.runscript_maken.script import read_commands

completed_run = test_afwateringseenheden_upstream.completed_run


def test_gebiedsindex_behoudt_identiteit_en_slaat_open_resultaat_over(
    tmp_path, monkeypatch
):
    from afwateringseenheden import upstream_area_index

    path = tmp_path / "gebied.gpkg"
    for table in ("afvoergebied", "waterlopen"):
        gpd.GeoDataFrame(
            {"doel_id": ["stuw-A"]}, geometry=[Point(0, 0)], crs=28992
        ).to_file(path, layer=table)
    digest = package_identity(path)

    def plan(table):
        with closing(connect(path)) as db:
            return db.execute(
                f"EXPLAIN QUERY PLAN SELECT fid FROM {table} WHERE doel_id = ?",
                ("stuw-A",),
            ).fetchone()[-1]

    with monkeypatch.context() as patch:
        patch.setattr(
            upstream_area_index,
            "check_writable_package",
            Mock(side_effect=OpenPackageError("Bestand open in QGIS")),
        )
        index_area_results(path, existing=True)
        assert "SCAN" in plan("afvoergebied")

    index_area_results(path, existing=True)
    for table in ("afvoergebied", "waterlopen"):
        assert f"idx_{table}_doel_id" in plan(table)
    assert package_identity(path) == digest
    index_area_results(path, existing=True)


@pytest.mark.parametrize(
    ("mode", "groups"),
    [
        ("basis", ["01 Afwatering", "02 Watersysteem", "03 Achtergrondkaarten"]),
        (
            "sets",
            [
                "01 Afwatering",
                "02 Watersysteem",
                "03 Achtergrondkaarten",
            ],
        ),
        (
            "afvoer",
            [
                "01 Afvoerkaarten",
                "02 Afwatering",
                "03 Watersysteem",
                "04 Achtergrondkaarten",
            ],
        ),
        (
            "gemengd",
            [
                "01 Afvoerkaarten",
                "02 Afwatering",
                "03 Watersysteem",
                "04 Invoer waterverdeling",
                "05 Achtergrondkaarten",
            ],
        ),
    ],
)
def test_runmaker_project_opent_met_exact_de_gekozen_resultaten(
    tmp_path, request, mode, groups, pyqgis
):
    fixture_model = request.getfixturevalue("standalone_model")
    basis = fixture_model.with_name("Extern model & netwerk.gpkg")
    fixture_model.rename(basis)
    if mode == "gemengd":
        gpd.GeoDataFrame(
            {
                "bron": ["BGT", "HyDAMO/GKW"],
                "reden": ["Vistrap", "Nevenfunctie"],
                "ingangen": ["[[2,3]]", "[[4,5]]"],
                "verbindingen": ["[[2,3]]", "[[4,5]]"],
            },
            geometry=[
                LineString([(0, -3), (0, 0), (3, 0)]),
                LineString([(-3, -3), (0, 0), (3, 3)]),
            ],
            crs=28992,
        ).to_file(basis, layer="vispassages")
        for name, geometry in (
            ("duikers_afwateringsgrens", LineString([(0, 0), (1, 1)])),
            ("duikervlakken_afwateringsgrens", box(0, 0, 1, 1)),
        ):
            gpd.GeoDataFrame(geometry=[geometry], crs=28992).to_file(
                basis.parent / "signaalkaart.gpkg", layer=name
            )
    original_model = basis.read_bytes()
    goals = tmp_path / "doelen.gpkg"
    gpd.GeoDataFrame(
        # Punt 3 ligt in het gebied, maar verder dan 2 m van een waterloop.
        # Punt 4 ligt buiten de gebiedsselectie en hoort ook niet in de controle.
        geometry=[Point(-0.25, 0), Point(-0.25, -0.25), Point(-3, 3), Point(20, 20)],
        crs=28992,
    ).to_file(goals, layer="punten")
    sets = [
        {
            "name": name,
            "scenario": "alles_open",
            "source": "puntenbestand",
            "path": str(goals),
            "layer": "punten",
            "withLines": True,
            "withSub": True,
        }
        for name in ("set-a", "set-b")
    ]
    scenarios = [
        {
            "code": code,
            "calc": mode in {"afvoer", "gemengd"},
            "load": {"type": "vast", "mmd": load},
        }
        for code, load in (("alles_open", 2), ("winter", 4))
    ]
    root = tmp_path / "resultaten"
    run = {
        "name": "proef",
        "basis": str(basis),
        "scenarios": scenarios,
        "analyses": {"sets": sets if mode in {"sets", "gemengd"} else []},
        "points": [],
        "groups": [],
        "discharge": {"accept": True, "zip": mode == "gemengd"},
    }
    if mode == "gemengd":
        raster = tmp_path / "belasting.tif"
        values = np.full((10, 10), 4, dtype="float32")
        values[0, 0] = -9999
        with rasterio.open(
            raster,
            "w",
            driver="GTiff",
            count=1,
            width=10,
            height=10,
            dtype="float32",
            crs="EPSG:28992",
            nodata=-9999,
            transform=from_origin(-5, 5, 1, 1),
        ) as dataset:
            dataset.write(values, 1)
        scenarios[1]["load"] = {"type": "kaart", "file": str(raster)}
        scenarios[1]["factor"] = 25
        distribution = create_management_input(
            tmp_path / "invoer.gpkg", scenarios=("alles_open", "winter")
        )
        _write_points(
            distribution,
            [
                {
                    "code": "S1",
                    "classificatie": "inlaat",
                    "functie": "verdelen",
                    "eenheid": "%",
                    "winter": 0.0,
                    "van_waterloop": "a",
                    "naar_waterloop": "c",
                    "geometry": Point(0, 0),
                }
            ],
        )
        sets[1]["scenario"] = "winter"
        run.update(source=str(distribution), wvSaved=True, points=[{"klass": "inlaat"}])
    form = {"run": run, "production": {"output_root": str(root)}, "when": "analyse"}
    content = encode_form(form, snapshot=True)
    execute(content, sha256(content).hexdigest(), _input_digest(form), Path.cwd())
    directory = root / "afwateringseenheden/testgebied/proef"
    project = directory / "proef - Scenarioresultaten.qgz"
    assert list(directory.rglob("*.qgz")) == [project]
    if mode == "sets":
        log = (directory / "analyse.log").read_text(encoding="utf-8")
        assert "INFO [alles open] Bereken set set-a" in log
        assert "INFO [voorbereiding] Bereken set" not in log
    expected = (
        {basis, basis.parent / "signaalkaart.gpkg"} if mode == "gemengd" else {basis}
    )
    assert set(basis.parent.iterdir()) == expected
    assert basis.read_bytes() == original_model
    assert {path.name for path in directory.glob("*.gpkg")} == (
        {"waterverdeling.gpkg"} if mode == "gemengd" else set()
    )
    assert _project_groups(project) == groups
    env = _project_env(project, RUNMAKER_MODE=mode, RUNMAKER_EXTERNAL=str(basis))
    qgis_project._run_qgis(
        qgis_project._qgis_command(env), env, directory, _CHECK_RUN.encode("utf-8")
    )
    assert basis.read_bytes() == original_model
    package = directory / "proef - Scenarioresultaten.zip"
    assert package.is_file() == (mode == "gemengd")
    if mode != "gemengd":
        return
    with ZipFile(project) as archive:
        (definition,) = [name for name in archive.namelist() if name.endswith(".qgs")]
        xml = ElementTree.fromstring(archive.read(definition))
    routes = [
        layer
        for layer in xml.findall("./projectlayers/maplayer")
        if "|layername=vispassages" in layer.findtext("datasource", "")
    ]
    assert len(routes) == 1
    assert routes[0].findtext("layername") == "Vispassages"
    assert "bgt" in routes[0].findtext("datasource")
    assert (
        routes[0]
        .find("./renderer-v2/symbols/symbol/layer/Option/Option[@name='line_style']")
        .get("value")
        == "dot"
    )
    node = xml.find(
        "./layer-tree-group/layer-tree-group[@name='03 Watersysteem']/layer-tree-layer[@name='Vispassages']"
    )
    assert node.get("checked") == "Qt::Checked"
    for folder in ("stationaire_afvoer", "afwateringsgebieden"):
        assert any(
            "vispassages" in dict(pyogrio.list_layers(path))
            for path in (directory / folder).glob("*.gpkg")
        )
    destination = tmp_path / "ontvanger"
    with ZipFile(package) as archive:
        archive.extractall(destination)
    (copied_model,) = destination.rglob(basis.name)
    assert copied_model.read_bytes() == original_model
    raster.unlink()
    # Een losse runverplaatsing laat de gecontroleerde externe bron op zijn plek.
    moved = tmp_path / "verplaatste-run"
    directory.rename(moved)
    env["RUNMAKER_PROJECT"] = str(moved / project.name)
    qgis_project._run_qgis(
        qgis_project._qgis_command(env), env, moved, _CHECK_RUN.encode("utf-8")
    )
    basis.parent.rename(tmp_path / "verplaatste-bron")
    goals.rename(tmp_path / "verplaatste-doelen.gpkg")
    distribution.rename(tmp_path / "verplaatste-invoer.gpkg")
    moved.rename(tmp_path / "onbereikbare-run")
    env.update(RUNMAKER_PROJECT=str(destination / project.name), RUNMAKER_PORTABLE="1")
    qgis_project._run_qgis(
        qgis_project._qgis_command(env), env, destination, _CHECK_RUN.encode("utf-8")
    )


def test_basisproductie_levert_herkenbare_kaart_met_beschikbare_basislagen(
    tmp_path, request, monkeypatch, pyqgis
):
    from afwateringseenheden import cli

    model = request.getfixturevalue("standalone_model")
    root = tmp_path / "resultaten"
    folder = root / "afwateringseenheden/waterschap_38/run-naamloos"
    form = {
        "run": {"name": folder.name, "label": "", "area": {"label": "Aa en Maas"}},
        "production": {
            "mode": "authorities",
            "authorities": ["38"],
            "layers": ["afwateringseenheden"],
            "run_id": folder.name,
            "output_root": str(root),
        },
        "when": "nieuw",
    }

    def complete_basis(*_args, **_kwargs):
        assert not list(folder.glob("*.qgz"))
        (folder / model.name).write_bytes(model.read_bytes())
        (folder / "run.json").write_text(
            json.dumps({"dataset": "afwateringseenheden", "status": "complete"}),
            encoding="utf-8",
        )
        for file, layer in [
            ("controle.gpkg", "ongekoppelde_kunstwerken"),
            ("controle.gpkg", "vispassages"),
            ("brandlagen.gpkg", "hydamo_duikers"),
            ("signaalkaart.gpkg", "duiker_op_grens"),
            ("watersysteem.gpkg", "hydroobject_primair"),
        ]:
            gpd.GeoDataFrame(geometry=[Point(0, 0)], crs=28992).to_file(
                folder / file, layer=layer
            )

    monkeypatch.setattr(cli, "cli", complete_basis)
    content = encode_form(
        form,
        metadata={"run_owner": "test-eigen-basis", "run_directory": str(folder)},
        snapshot=True,
    )
    execute(content, sha256(content).hexdigest(), None, Path.cwd())
    (project,) = folder.glob("Aa en Maas ????-??-?? ??-??-?? - Afwateringseenheden.qgz")
    assert _project_groups(project) == [
        "01 Afwatering",
        "02 Watersysteem",
        "03 Achtergrondkaarten",
    ]
    assert not list(folder.glob("*.zip"))
    with ZipFile(project) as archive:
        (definition,) = [name for name in archive.namelist() if name.endswith(".qgs")]
        xml = ElementTree.fromstring(archive.read(definition))
    sources = {
        layer.findtext("datasource").split("|")[0]
        for layer in xml.findall("./projectlayers/maplayer")
        if layer.findtext("provider") != "wms"
    }
    check = xml.find(
        "./layer-tree-group/layer-tree-group[@name='02 Watersysteem']/layer-tree-group[@name='Overige controles']/layer-tree-layer[@name='Vispassages ter controle']"
    )
    assert check.get("checked") == "Qt::Unchecked"
    assert sources == {
        "./afwateringseenheden.gpkg",
        "./brandlagen.gpkg",
        "./controle.gpkg",
        "./signaalkaart.gpkg",
        "./watersysteem.gpkg",
    }
    execute(content, sha256(content).hexdigest(), None, Path.cwd())
    assert list(folder.glob("*.qgz")) == [project]
    moved = tmp_path / "verplaatste-basis"
    folder.rename(moved)
    env = _project_env(
        moved / project.name, RUNMAKER_MODE="basis", RUNMAKER_PORTABLE="1"
    )
    qgis_project._run_qgis(
        qgis_project._qgis_command(env), env, moved, _CHECK_RUN.encode("utf-8")
    )


def _project_groups(project):
    assert project.is_file(), (project.parent / "analyse.log").read_text(
        encoding="utf-8"
    )
    with ZipFile(project) as archive:
        (definition,) = [name for name in archive.namelist() if name.endswith(".qgs")]
        xml = ElementTree.fromstring(archive.read(definition))
    return [
        node.get("name") for node in xml.findall("./layer-tree-group/layer-tree-group")
    ]


def _project_env(project, **values):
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
        RUNMAKER_PROJECT=str(project),
        **values,
    )
    return env


_CHECK_RUN = r"""
import os
from pathlib import Path

from qgis.core import Qgis, QgsApplication, QgsExpression, QgsExpressionContext, QgsExpressionContextUtils, QgsPointXY, QgsProject

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
assert project.read(os.environ["RUNMAKER_PROJECT"])
root = project.layerTreeRoot()
layers = [node.layer() for node in root.findLayers()]
assert all(layer.isValid() for layer in layers), [layer.name() for layer in layers if not layer.isValid()]
assert project.crs().authid() == "EPSG:28992"
portable = os.environ.get("RUNMAKER_PORTABLE") == "1"
for layer in layers:
    if layer.providerType() == "wms":
        assert "type=xyz" in layer.source()
        continue
    source = Path(layer.source().split("|")[0]).resolve(strict=True)
    if portable:
        assert source.is_relative_to(Path.cwd()), source
    elif layer.name() in {"hydroobject_segment", "Gekoppelde kunstwerken"}:
        assert source == Path(os.environ["RUNMAKER_EXTERNAL"]), source
structures, = project.mapLayersByName("Gekoppelde kunstwerken")
assert {row["kunstwerk_code"] for row in structures.getFeatures()} == {"S1"}
assert structures.featureCount() == 2  # Twee verbindingen van dezelfde stuw.
assert structures.isInScaleRange(60000) and not structures.isInScaleRange(60001)
long_names = {
    "Stuw kiezen (met Select Features)",
    "Punt kiezen (met Objecten selecteren)",
    "Afwateringsgebied van de gekozen stuw",
    "Afwateringsgebied van het gekozen punt",
}
assert all(len(node.name()) <= 32 or node.name() in long_names for node in root.findLayers())
for node in root.findLayers():
    parent = node.parent()
    depth = 0
    while parent != root:
        depth += 1
        parent = parent.parent()
    assert depth <= 3 or (depth == 4 and node.parent().name() == "Controle"), node.name()
    if node.name() == "hydroobject_segment" and node.layer().labelsEnabled():
        settings = node.layer().labeling().settings()
        assert settings.scaleVisibility and settings.minimumScale == 10000

def visible_ids(layer):
    context = QgsExpressionContext()
    context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
    rule, = layer.renderer().rootRule().children()
    predicate = QgsExpression(rule.filterExpression())
    matched = set()
    for row in layer.getFeatures():
        context.setFeature(row)
        if predicate.evaluate(context):
            matched.add(row["doel_id"])
        assert not predicate.hasEvalError(), predicate.evalErrorString()
    return matched

mode = os.environ["RUNMAKER_MODE"]
if mode in {"sets", "gemengd"}:
    group = root.findGroup("Afwateringsgebieden")
    assert not group.itemVisibilityChecked() and not group.isExpanded()
    branches, targets = [], []
    selector, = project.mapLayersByName("Punt kiezen (met Objecten selecteren)")
    assert root.findLayer(selector.id()).parent() == group.parent()
    assert selector.isInScaleRange(100000) and selector.isInScaleRange(400000)
    for name, scenario in (("set-a", "Alles open"), ("set-b", "Winter")):
        title = scenario if mode == "gemengd" else f"Alles open · {name}"
        branch = group.findGroup(title)
        assert branch is not None, [item.name() for item in group.children()]
        results = [node.layer() for node in branch.children() if hasattr(node, "layer")]
        assert any(layer.name() == "Afwateringsgebied van het gekozen punt" for layer in results)
        assert any(layer.name() == "Waterlopen van het gekozen punt" for layer in results)
        branches.append(branch)
        targets.append(results)
        assert len(results) == 3
        assert all(not visible_ids(layer) for layer in results)
        checks = [node.layer() for node in branch.findGroup("Controle").findLayers()]
        control, = [layer for layer in checks if layer.name() == "controle"]
        missing, = [row for row in control.getFeatures() if row["reden"] == "Geen waterloop binnen 2 m."]
        assert missing["doel_id"] == "punt-3"
        assert all(row["doel_id"] != "punt-4" for row in control.getFeatures())
        assert all(row["doel_id"] != "punt-4" for row in selector.getFeatures())
        features = {row["doel_id"]: row for row in selector.getFeatures()}
        assert features["punt-1"].geometry().asPoint().x() == 0
        assert features["punt-1"]["afstand_m"] == 0.25
        assert features["punt-2"].geometry().asPoint().y() == 0
        if mode == "gemengd" and name == "set-b":
            decisions, = [layer for layer in checks if layer.name() == "scenarioregels"]
            decision, = decisions.getFeatures()
            assert decision["code"] == "S1"
            passages, = [layer for layer in checks if layer.name() == "passages"]
            closed = {(row["van_segment"], row["naar_segment"]): row for row in passages.getFeatures()}
            assert set(closed) == {(1, 3), (2, 3)}, closed
            assert closed[1, 3]["toestand"] == "dicht" and closed[1, 3]["waarde"] == 0.0
            assert closed[2, 3]["toestand"] == "dicht"
            routes, = project.mapLayersByName("Vispassages")
            assert root.findLayer(routes.id()).isVisible()
            assert routes.customProperty("rendering/renderAboveLabels")
            signals = root.findGroup("02 Afwatering").findGroup("Signaalkaart")
            assert signals and not signals.isExpanded() and not signals.isVisible()
            for title in ("BGT-duikerlijnen", "BGT-duikervlakken"):
                signal, = project.mapLayersByName(title)
                assert signal.featureCount() == 1
                assert signals.findLayer(signal.id()).itemVisibilityChecked()
            assert routes.featureCount() == 1
            assert [row["bron"] for row in routes.getFeatures()] == ["BGT"]
    for key in ("punt-1", "punt-2"):
        row, = [row for row in selector.getFeatures() if row["doel_id"] == key]
        selector.selectByIds([row.id()])
        assert all(visible_ids(layer) == {key} for layers in targets for layer in layers)
if mode in {"afvoer", "gemengd"}:
    group = root.findGroup("01 Afvoerkaarten")
    assert {node.name() for node in group.children()} == {"alles_open", "winter"}
    assert group.isExpanded()
    assert not root.findGroup("03 Watersysteem").isExpanded()
    if mode == "gemengd":
        assert not root.findGroup("04 Invoer waterverdeling").itemVisibilityChecked()
    start = "winter" if mode == "gemengd" else "alles_open"
    for branch in group.children():
        assert branch.isExpanded() == (branch.name() == start)
        assert branch.itemVisibilityChecked() == (branch.name() == start)
        for node in branch.findLayers():
            if node.name().startswith("Specifieke afvoer"):
                assert not node.itemVisibilityChecked() and branch.children()[-1] == node
                order = root.layerOrder()
                flow_nodes = branch.findGroup("Afvoerkaart").findLayers()
                assert all(order.index(item.layer()) < order.index(node.layer()) for item in flow_nodes)
                drainage_nodes = root.findGroup("02 Afwatering").findLayers()
                for item in drainage_nodes:
                    layer = item.layer()
                    if not layer.isSpatial():
                        continue
                    above_raster = order.index(layer) < order.index(node.layer())
                    assert above_raster == (layer.customProperty("waterlagen/rol") == "afwateringsdoelen")
        flow, = [node.layer() for node in branch.findLayers() if node.name() == "Totale afvoer (m³/s)"]
        assert any("q_m3s" in rule.filterExpression() for rule in flow.renderer().rootRule().children())
        flow_group = branch.findGroup("Afvoerkaart")
        assert flow_group.itemVisibilityChecked() and not flow_group.isExpanded()
        assert branch.findGroup("Controletabellen") is None
        assert branch.findGroup("Controles en onzekerheden") is None
        assert not any(node.name() == "waterbalans" for node in branch.findLayers())
        attention = [node for node in branch.findLayers() if node.name() == "Aandachtspunten"]
        assert len(attention) <= 1
        for node in attention:
            assert node.parent() == branch and not node.itemVisibilityChecked()
            assert not node.isExpanded() and not node.layer().hasScaleBasedVisibility()
if mode == "gemengd":
    from qgis.core import QgsLayerTreeModel
    model = QgsLayerTreeModel(root)
    for code, index in (("winter", 1), ("alles_open", 0), ("winter", 1)):
        project.mapThemeCollection().applyTheme(code, root, model)
        assert root.findLayer(selector.id()).isVisible()
        assert branches[index].isVisible() and not branches[1-index].isVisible()
        assert selector.selectedFeatureCount() == 1
        assert all(root.findLayer(layer.id()).isVisible() for layer in targets[index])
    raster, = project.mapLayersByName("Specifieke afvoer (mm/dag) 25%")
    from qgis.PyQt.QtGui import QPainter
    assert raster.blendMode() == QPainter.CompositionMode_Multiply
    assert raster.customProperty("waterlagen/rasterpercentage") == 25
    assert raster.dataProvider().sample(QgsPointXY(-3.5, 4.5), 1) == (1.0, True)
    assert not raster.dataProvider().sample(QgsPointXY(-4.5, 4.5), 1)[1]
print(Qgis.QGIS_VERSION, mode, "uitgepakt" if portable else "QGZ", len(layers), flush=True)
os._exit(0)
"""


def test_openingsbeeld_met_verdeelregels_en_debietlabels(tmp_path, request, pyqgis):
    basis = request.getfixturevalue("standalone_model")
    distribution = create_management_input(
        tmp_path / "invoer.gpkg", scenarios=("winter", "zomer")
    )
    _write_points(
        distribution,
        [
            {
                "code": "S1",
                "classificatie": "inlaat",
                "functie": "verdelen",
                "eenheid": "%",
                "zomer": 50.0,
                "winter": 0.0,
                "van_waterloop": "a",
                "naar_waterloop": "c",
                "geometry": Point(0, 0),
            },
            {
                "code": "L1",
                "classificatie": "lozing",
                "functie": "externe aanvoer",
                "eenheid": "m³/s",
                "zomer": 0.8,
                "naar_waterloop": "c",
                "geometry": Point(1, 0),
            },
        ],
    )
    run = {
        "name": "openingsbeeld",
        "basis": str(basis),
        "scenarios": [
            {"code": code, "calc": True, "load": {"type": "vast", "mmd": 2}}
            for code in ("winter", "zomer")
        ],
        "analyses": {
            "sets": [{"name": "stuwen", "scenario": "zomer", "source": "alle-stuwen"}],
            "subareas": {"source": "alle-stuwen"},
        },
        "source": str(distribution),
        "wvSaved": True,
        "points": [{"klass": "inlaat"}],
        "groups": [],
        "discharge": {"accept": True},
    }
    form = {"run": run, "production": {"output_root": str(tmp_path)}, "when": "analyse"}
    content = encode_form(form, snapshot=True)
    execute(content, sha256(content).hexdigest(), _input_digest(form), Path.cwd())
    folder = tmp_path / "afwateringseenheden/testgebied/openingsbeeld"
    project = folder / "openingsbeeld - Scenarioresultaten.qgz"

    def read_tree(path):
        with ZipFile(path) as archive:
            definition = next(
                name for name in archive.namelist() if name.endswith(".qgs")
            )
            return ElementTree.fromstring(archive.read(definition))

    def assert_node(parent, name, checked, expanded):
        (node,) = [item for item in parent if item.get("name") == name]
        assert node.get("checked") == f"Qt::{'Checked' if checked else 'Unchecked'}", (
            name
        )
        assert node.get("expanded") == str(int(expanded)), name
        return node

    xml = read_tree(project)
    tree = xml.find("layer-tree-group")
    cards = assert_node(tree, "01 Afvoerkaarten", True, True)
    assert_node(cards, "winter", False, False)
    summer = assert_node(cards, "zomer", True, True)
    assert cards.find("layer-tree-group") is summer
    assert_node(summer, "Afvoerkaart", True, False)
    supply = assert_node(summer, "Aanvoer en waterverdeling", True, True)
    assert summer.find("layer-tree-group") is supply
    rules = assert_node(supply, "Verdeelregels", True, True)
    assert tree.find(".//layer-tree-layer") is rules
    external = assert_node(supply, "Aanvoer van buiten (m³/s)", True, False)
    calculated = assert_node(supply, "Berekend debiet (m³/s)", True, False)
    drainage = assert_node(tree, "02 Afwatering", True, True)
    points = assert_node(drainage, "Stuw kiezen (met Select Features)", True, True)
    areas = assert_node(drainage, "Afwateringsgebieden", False, False)
    assert_node(areas, "Zomer", True, False)
    parts = assert_node(drainage, "Afwateringsdeelgebieden", True, False)
    units = assert_node(drainage, "Afwateringseenheden", True, False)
    drainage_nodes = [item for item in drainage if item.get("name")]
    assert drainage_nodes == [points, parts, areas, units]
    assert_node(parts, "Deelgebieden", True, False)
    assert_node(parts, "Waterlopen in het deelgebied", True, False)
    assert_node(parts, "Controle", False, False)
    system = assert_node(tree, "03 Watersysteem", True, False)
    waterways = assert_node(system, "Waterlopen", True, False)
    assert_node(waterways, "hydroobject_segment", True, False)
    assert_node(tree, "04 Invoer waterverdeling", False, False)
    backgrounds = assert_node(tree, "05 Achtergrondkaarten", False, False)
    assert_node(backgrounds, "OpenStreetMap", True, True)
    assert_node(backgrounds, "PDOK-luchtfoto", False, True)
    for node, field, condition in (
        (external, "q_uitwisseling_m3s", "IS NOT NULL"),
        (calculated, "q_berekend_m3s", "IS NULL"),
    ):
        (layer,) = [
            item
            for item in xml.findall("projectlayers/maplayer")
            if item.findtext("id") == node.get("id")
        ]
        (symbol,) = layer.findall("renderer-v2/symbols/symbol/layer")
        assert symbol.get("class") == "SimpleMarker"
        assert f'|subset="q_uitwisseling_m3s" {condition}' in layer.findtext(
            "datasource"
        )
        label = layer.find("labeling/settings/text-style").get("fieldName")
        assert field in label and '"code"' not in label
        assert ("→" in label) == (node is external)
        assert (
            layer.find("labeling/settings/text-style/background").get("shapeDraw")
            == "1"
        )
        rendering = layer.find("labeling/settings/rendering")
        assert rendering.get("scaleVisibility") == "1"
        assert float(rendering.get("scaleMax")) == 100000
        assert layer.findtext("previewExpression") == '"code"'

    single = qgis_project.create_run_project(
        folder / "alleen-winter.qgz",
        basis,
        owner="proef",
        title="Alleen winter",
        areas=[],
        discharge=[folder / "stationaire_afvoer/winter.gpkg"],
        distribution=folder / "waterverdeling.gpkg",
    )
    cards = assert_node(
        read_tree(single).find("layer-tree-group"), "01 Afvoerkaarten", True, True
    )
    assert_node(cards, "winter", True, True)


def test_export_maakt_alleen_gekozen_scenarios_en_set(tmp_path, request):
    basis = request.getfixturevalue("standalone_model")
    raster = _raster(tmp_path / "belasting.tif", [[8.64] * 2] * 2)
    state = {
        "name": "proef",
        "basis": str(basis),
        "source": str(tmp_path / "oude-waterverdeling.gpkg"),
        "points": [],
        "groups": [],
        "wvSaved": False,
        "discharge": {
            "root": str(tmp_path / "historische-resultatenmap"),
            "accept": False,  # Ook een oude run wacht niet meer op invoer.
            "shortestLoopRoute": False,
            "references": True,
            "qgis": True,
            "zip": True,
        },
        "analyses": {
            "sets": [
                {
                    "name": "alle_stuwen-winter",
                    "scenario": "winter",
                    "source": "alle-stuwen",
                }
            ],
        },
        "scenarios": [
            {
                "code": "winter",
                "calc": True,
                "load": {"type": "vast", "mmd": 8.64},
                "factor": 5,
            },
            {
                "code": "eigen",
                "calc": True,
                "load": {"type": "kaart", "file": str(raster)},
                "factor": 50,
            },
            {"code": "zomer", "calc": False},
        ],
    }
    root = tmp_path / "resultaten"
    form = {"run": state, "production": {"output_root": str(root)}, "when": "analyse"}
    content = encode_form(form, snapshot=True)
    script = tmp_path / "rekenen.ps1"
    export_run(script, tmp_path, content)
    reopened = read_form(script.with_suffix(".toml"))
    assert reopened["run"]["scenarios"] == state["scenarios"]
    steps = [
        read_commands(command)[0]
        for command in _commands(Mock(project=tmp_path), reopened)
    ]
    assert len(steps) == 3
    _, winter, own = steps
    assert "--mm-per-dag" in winter and "--rasterpercentage" not in winter
    assert own[own.index("--rasterpercentage") + 1] == "50"
    for words in (winter, own):
        assert "--waterverdeling" not in words
        assert "--qgis-project" not in words
        assert "--zonder-kortste-lusroute" in words
        assert "--accepteer-waarschuwingen" in words

    before = basis.read_bytes()
    execute(content, sha256(content).hexdigest(), _input_digest(reopened), Path.cwd())
    run_directory = root / "afwateringseenheden/testgebied/proef"
    directory = run_directory / "stationaire_afvoer"
    assert {path.name for path in directory.iterdir()} == {"winter.gpkg", "eigen.gpkg"}
    assert {
        path.name for path in (run_directory / "afwateringsgebieden").iterdir()
    } == {"alle_stuwen-winter.gpkg"}
    winter_info = pyogrio.read_dataframe(
        directory / "winter.gpkg", layer="scenario"
    ).iloc[0]
    own_info = pyogrio.read_dataframe(directory / "eigen.gpkg", layer="scenario").iloc[
        0
    ]
    assert winter_info.mm_per_dag == pytest.approx(8.64)
    assert own_info.rasterpercentage == 50
    assert not own_info.kortste_lusroute
    assert own_info.meldingen_bevestigd
    assert list(basis.parent.iterdir()) == [basis]
    assert (run_directory / "run.toml").is_file()
    assert (run_directory / "analyse.log").is_file()
    assert not (run_directory / "controle.gpkg").exists()
    assert not (tmp_path / "historische-resultatenmap").exists()
    assert basis.read_bytes() == before


def test_eigen_doelen_blijven_selecteerbaar_in_losse_en_verplaatste_kaart(
    tmp_path, completed_run, pyqgis
):
    basis_dir = completed_run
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
    env.update(QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1")
    distribution = create_management_input(
        tmp_path / "invoer.gpkg", scenarios=("laag", "hoog")
    )
    _write_points(
        distribution,
        [
            {
                "code": "S1",
                "classificatie": "inlaat",
                "functie": "verdelen",
                "eenheid": "%",
                "laag": 0,
                "hoog": 80,
                "van_waterloop": "bron-50",
                "naar_waterloop": "bron-60",
                "geometry": Point(9.5, 2.5),
            }
        ],
    )
    goals = tmp_path / "punten.gpkg"
    goal_ids = {"vrije'plek", "zijtak"}
    gpd.GeoDataFrame(
        {"doel_id": ["vrije'plek", "zijtak"], "segment_id": [60, 40]},
        geometry=[Point(10, 2.5), Point(6.5, 3.8)],
        crs=28992,
    ).to_file(goals, layer="invoerpunten")
    output = tmp_path / "resultaten"
    # Oefen de historische levering met expliciet gekozen analyses.
    point_areas = {}
    steps = []
    for inlet_state in ("open", "dicht"):
        area = (
            basis_dir
            / "bovenstrooms"
            / f"afstroomgebieden-inlaten-{inlet_state}"
            / "afvoergebied.gpkg"
        )
        flags = (
            ["--zonder-inlaten"]
            if inlet_state == "open"
            else [
                "--inlaten",
                str(distribution),
                "--classificatielaag",
                "inlaten_doorlaten",
            ]
        )
        steps.append(
            [
                "bovenstrooms",
                "--bestaande-run",
                str(basis_dir),
                "--waterdoelen",
                str(goals),
                "--puntenlaag",
                "invoerpunten",
                "--uitvoer",
                str(area),
                "--met-deelvlakken",
                "--met-waterlopen",
                "--qgis-project",
                *flags,
            ],
        )
        point_areas[inlet_state] = area
    cards = []
    for code, load in (("laag", 1), ("hoog", 8)):
        steps.append(
            [
                "afvoerkaart",
                "--bestaande-run",
                str(basis_dir),
                "--mm-per-dag",
                str(load),
                "--waterverdeling",
                str(distribution),
                "--kies-scenario",
                code,
                "--scenario",
                code,
                "--scenariomap",
                str(output),
                "--accepteer-waarschuwingen",
            ]
        )
        cards.append(output / code / "afvoerkaart.gpkg")
    project = output / "proef-scenarios.qgz"
    package = output / "proef-scenarios.zip"
    steps.append(
        [
            "afvoerkaart-leveren",
            str(project),
            *map(str, cards),
            "--invoer",
            str(distribution),
            "--afstroomgebieden-open",
            str(point_areas["open"]),
            "--afstroomgebieden-dicht",
            str(point_areas["dicht"]),
            "--zip",
            str(package),
        ]
    )
    execute_plan(steps, None, [])
    with ZipFile(project) as archive:
        xml = ElementTree.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )
    groups = {node.get("name") for node in xml.iter("layer-tree-group")}
    assert {"laag", "hoog"} <= groups
    assert "--inlaten-open" not in steps[-1]
    assert "--inlaten-dicht" not in steps[-1]
    assert "Afwateringsgebieden bij eigen punten" in groups
    assert "03 Afvoergebied met inlaten open of dicht" not in groups

    results = {}
    for inlet_state in ("open", "dicht"):
        source = point_areas[inlet_state]
        assert source.is_file()
        areas = gpd.read_file(source, layer="afvoergebied").set_index("doel_id")
        assert set(areas.index) == goal_ids
        extent = {name: list(shape.bounds) for name, shape in areas.geometry.items()}
        assert extent["vrije'plek"] != extent["zijtak"]
        results[inlet_state] = {
            "project": str(source.with_suffix(".qgz")),
            "extent": extent,
        }
    assert (
        results["open"]["extent"]["vrije'plek"]
        != results["dicht"]["extent"]["vrije'plek"]
    )
    env["RUNMAKER_AREAS"] = json.dumps(results)
    env["RUNMAKER_PROJECT"] = str(project)
    qgis_project._run_qgis(
        qgis_project._qgis_command(env), env, tmp_path, _CHECK.encode("utf-8")
    )

    destination = tmp_path / "ontvanger"
    with ZipFile(package) as archive:
        archive.extractall(destination)
    basis_dir.rename(tmp_path / "basis-verplaatst")
    output.rename(tmp_path / "resultaten-verplaatst")
    distribution.rename(tmp_path / "invoer-verplaatst.gpkg")
    goals.rename(tmp_path / "punten-verplaatst.gpkg")
    env["RUNMAKER_PROJECT"] = str(destination / project.name)
    env["RUNMAKER_PORTABLE"] = "1"
    qgis_project._run_qgis(
        qgis_project._qgis_command(env), env, destination, _CHECK.encode("utf-8")
    )


_CHECK = r"""
import json
import os
from pathlib import Path

from qgis.core import QgsApplication, QgsExpression, QgsExpressionContext, QgsExpressionContextUtils, QgsProject

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
results = json.loads(os.environ["RUNMAKER_AREAS"])
portable = os.environ.get("RUNMAKER_PORTABLE") == "1"

def select_action(project_path, extents):
    assert project.read(project_path)
    group = project.layerTreeRoot().findGroup("Afwateringsgebieden")
    selector, area, lines, units = [node.layer() for node in group.findLayers()]
    action = selector.actions().defaultAction("Canvas")
    assert action.name() == "Toon afvoergebied"
    assert all(layer.featureCount() == 0 for layer in (area, lines, units))
    context = QgsExpressionContext()
    context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(selector))
    goals = {feature["doel_id"]: feature for feature in selector.getFeatures()}
    assert goals.keys() == extents.keys()
    for goal, feature in goals.items():
        context.setFeature(feature)
        command = QgsExpression.replaceExpressionText(action.command(), context)
        exec(command, {})
        for layer in (area, lines, units):
            assert {item["doel_id"] for item in layer.getFeatures()} == {goal}
        selected, = area.getFeatures()
        extent = selected.geometry().boundingBox()
        assert [extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum()] == extents[goal]
    project.clear()

if not portable:
    for source in results.values():
        select_action(source["project"], source["extent"])

assert project.read(os.environ["RUNMAKER_PROJECT"])
layers = list(project.mapLayers().values())
assert layers
invalid = [layer.name() for layer in layers if not layer.isValid()]
assert not invalid, invalid
if portable:
    for layer in layers:
        if layer.providerType() in {"ogr", "gdal"}:
            assert Path(layer.source().split("|")[0]).resolve().is_relative_to(Path.cwd())

group = project.layerTreeRoot().findGroup("Afwateringsgebieden bij eigen punten")
for state, source in results.items():
    branch = group.findGroup(f"Inlaten {state}")
    selector, area, lines, units = [node.layer() for node in branch.findLayers()]
    extents = source["extent"]
    ids = {feature["doel_id"]: feature.id() for feature in selector.getFeatures()}
    assert ids.keys() == extents.keys()
    for goal in (None, *ids):
        selector.selectByIds([] if goal is None else [ids[goal]])
        for layer in (area, lines, units):
            context = QgsExpressionContext()
            context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
            rule, = layer.renderer().rootRule().children()
            predicate = QgsExpression(rule.filterExpression())
            selected = []
            for feature in layer.getFeatures():
                context.setFeature(feature)
                if predicate.evaluate(context):
                    selected.append(feature)
                assert not predicate.hasEvalError(), predicate.evalErrorString()
            assert {feature["doel_id"] for feature in selected} == ({goal} if goal else set())
            if goal is not None and layer is area:
                feature, = selected
                extent = feature.geometry().boundingBox()
                assert [extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum()] == extents[goal]
os._exit(0)
"""
