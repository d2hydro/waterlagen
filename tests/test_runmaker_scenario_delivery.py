"""Exercise the Runmaker scenario delivery on a small, completed drainage network."""

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock
from xml.etree import ElementTree
from zipfile import ZipFile

import geopandas as gpd
import pytest
from afwateringseenheden.qgis_project import _qgis_command, _run_qgis
from afwateringseenheden.analysis_plan import run_plan
from afwateringseenheden.management_input import create_management_input
from shapely.geometry import Point
from test_afwateringseenheden_upstream import completed_run as completed_run
from test_management_input import _write_points
from test_runscript_browser import app


def test_twee_scenarios_met_beide_referenties(tmp_path, request):
    basis_dir = request.getfixturevalue("completed_run")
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
    try:
        launcher = _qgis_command(env)
    except RuntimeError as error:
        pytest.skip(str(error))
    if subprocess.run(
        launcher,
        input=b"from qgis.core import QgsProject",
        env=env,
        capture_output=True,
        timeout=30,
    ).returncode:
        pytest.skip("Voor de opleverproef is een lokale PyQGIS-installatie nodig.")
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
    gpd.GeoDataFrame(
        {"doel_id": ["stuw"], "segment_id": [60]}, geometry=[Point(10, 2.5)], crs=28992
    ).to_file(goals, layer="doelen")
    output = tmp_path / "resultaten"
    dialogs = Mock()
    dialogs.save.return_value = tmp_path / "rekenen.bat"
    application = app.RunApplication(Path.cwd(), dialogs)
    state = {
        "name": "proef",
        "basis": str(basis_dir),
        "source": str(distribution),
        "points": [{"klass": "inlaat"}],
        "groups": [],
        "wvSaved": True,
        "discharge": {"root": str(output), "replay": [], "accept": True},
        "analyses": {
            "upstream": True,
            "upstreamTargets": str(goals),
            "goalLayer": "doelen",
            "inlets": "allebei",
            "withSub": False,
            "withLines": True,
        },
        "scenarios": [
            {
                "code": code,
                "calc": True,
                "load": {"type": "vast", "mmd": load},
                "factor": 100,
            }
            for code, load in (("laag", 1), ("hoog", 8))
        ],
    }
    application.dispatch(
        "drainage-design-save", {"run": state, "production": {}, "when": "analyse"}
    )
    plan = next(tmp_path.glob("afvoeranalyse-*.json"))
    tasks = json.loads(plan.read_text(encoding="utf-8"))["stappen"]
    assert [step[0] for step in tasks] == [
        "bovenstrooms",
        "bovenstrooms",
        "afvoerkaart",
        "afvoerkaart",
        "afvoerkaart-leveren",
    ]
    run_plan(plan)
    delivery = tasks[-1]
    with ZipFile(delivery[1]) as archive:
        xml = ElementTree.fromstring(
            archive.read(next(n for n in archive.namelist() if n.endswith(".qgs")))
        )
    groups = {node.get("name") for node in xml.iter("layer-tree-group")}
    assert {"laag", "hoog"} <= groups
    for flag in ("--inlaten-open", "--inlaten-dicht"):
        ref = Path(delivery[delivery.index(flag) + 1])
        assert ref.is_file()
        assert "stuw" in gpd.read_file(ref, layer="afvoergebied").doel_id.tolist()

    env["RUNMAKER_PROJECT"] = str(delivery[1])
    _run_qgis(
        launcher,
        env,
        tmp_path,
        b"""
import os
from qgis.core import QgsApplication, QgsProject
app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
assert project.read(os.environ["RUNMAKER_PROJECT"])
layers = list(project.mapLayers().values())
assert layers
invalid = [layer.name() for layer in layers if not layer.isValid()]
assert not invalid, invalid
os._exit(0)
""",
    )
