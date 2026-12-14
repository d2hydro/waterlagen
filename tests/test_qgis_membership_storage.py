"""Controleer de compacte stuwselectie in een opnieuw geopend QGIS-project."""

import os
from pathlib import Path

from afwateringseenheden import qgis_project


def test_stuwselectie_koppelt_hergebruikte_combinaties_na_heropenen(tmp_path, pyqgis):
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
        PYTHONDONTWRITEBYTECODE="1",
        WATERLAGEN_QGIS_WRITER_DIR=str(Path(qgis_project.__file__).parent),
    )
    command = qgis_project._qgis_command(env)
    qgis_project._run_qgis(command, env, tmp_path, _CHECK.encode())


_CHECK = r"""
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from qgis.core import (
    Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsExpression,
    QgsExpressionContext, QgsExpressionContextUtils, QgsGeometry, QgsProject,
)
from qgis.PyQt.QtCore import QMetaType

sys.path.insert(0, os.environ["WATERLAGEN_QGIS_WRITER_DIR"])
from _discharge_project_layers import write_layer
from _discharge_project_selection import (
    _add_selection_field, _member_overlay, _membership_filter, membership_layer,
)

app = QgsApplication([], False)
app.initQgis()
project = QgsProject.instance()
project.setFilePathStorage(Qgis.FilePathType.Relative)
project.setFileName(str(Path("selectie.qgz").resolve()))
crs = QgsCoordinateReferenceSystem("EPSG:28992")
source = Path("kaartlagen.gpkg")

def points(table, field, kind, positions):
    return write_layer(
        project, source, table, table, crs,
        (({field: value}, QgsGeometry.fromWkt(f"POINT({x} 0)")) for value, x in positions),
        Qgis.WkbType.Point, {field: kind},
    )

selector = points("stuwen", "selectie_id", QMetaType.Type.Int, [(1, 0), (2, 10)])
_add_selection_field(selector)
project.addMapLayer(selector)
large_segment = 4_000_000_000
locations = [(10, 0), (20, 10), (30, 20), (50, 1), (60, 11), (large_segment, 30)]
units = points("eenheden", "segment_id", QMetaType.Type.LongLong, locations)
scenarios = {
    "zomer": {"membership": {
        "10": ",1,", "20": ",2,", "30": ",1,", "60": ",2,", str(large_segment): ",1,",
    }},
    "winter": {"membership": {"50": ",1,", "60": ",2,"}},
}
table, aliases = membership_layer(project, source, scenarios, selector, units)
assert table.fields().names() == ["fid", "segment_id", "scenario_0", "label_0", "scenario_1", "label_1"]
assert not table.isSpatial()
assert table.getFeature(6)["segment_id"] == large_segment
assert aliases == {"zomer": ("scenario_0", "label_0"), "winter": ("scenario_1", "label_1")}
with closing(sqlite3.connect(source)) as db:
    assert db.execute("SELECT COUNT(*) FROM stuwselectie_combinaties").fetchone() == (5,)
    assert db.execute("SELECT COUNT(*) FROM stuwselectie_segment_koppeling").fetchone() == (6,)
    assert db.execute("SELECT * FROM stuwselectie_segmenten ORDER BY fid").fetchall() == [
        (1, 10, ",1,", ",1,", None, None),
        (2, 20, ",2,", ",2,", None, None),
        (3, 30, ",1,", None, None, None),
        (4, 50, None, None, ",1,", ",1,"),
        (5, 60, ",2,", None, ",2,", ",2,"),
        (6, large_segment, ",1,", None, None, None),
    ]

for scenario, columns in aliases.items():
    project.addMapLayer(_member_overlay(units, scenario, table, list(columns)))
assert project.write()
project.clear()
assert project.read(str(Path("selectie.qgz").resolve()))
selector, = project.mapLayersByName("stuwen")
selector.selectByIds([feature.id() for feature in selector.getFeatures() if feature["selectie_id"] == 1])

for scenario, segments, anchor in (("zomer", {10, 30, large_segment}, 10), ("winter", {50}, 50)):
    overlay, = project.mapLayersByName(scenario)
    join, = overlay.vectorJoins()
    assert join.isUsingMemoryCache() and join.joinLayer().isValid()
    membership, label = ("keuze_" + name for name in aliases[scenario])
    context = QgsExpressionContext()
    context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(overlay))
    for column, expected in ((membership, segments), (label, {anchor})):
        expression = QgsExpression(_membership_filter(selector, column))
        matches = set()
        for feature in overlay.getFeatures():
            context.setFeature(feature)
            if expression.evaluate(context):
                matches.add(feature["segment_id"])
        assert matches == expected

os._exit(0)
"""
