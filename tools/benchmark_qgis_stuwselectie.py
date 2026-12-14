"""Meet native QGIS-stuwselectie en wielzoom in een uitgepakt klantproject."""

import argparse
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from statistics import median
from time import perf_counter

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsExpressionContext,
    QgsExpressionContextUtils,
    QgsFeatureRequest,
    QgsMapRendererParallelJob,
    QgsProject,
    QgsVectorLayer,
)
from qgis.gui import QgsLayerTreeMapCanvasBridge, QgsMapCanvas
from qgis.PyQt.QtCore import QEventLoop, QPoint, QPointF, Qt, QTimer
from qgis.PyQt.QtGui import QWheelEvent

RESULT_ROLES = ("stuwgebied", "stuwwaterlopen", "stuweenheden")


def _role(layer):
    return layer.customProperty("waterlagen/rol", "")


def _redraw_ms(canvas: QgsMapCanvas, action: Callable[[], None]) -> float:
    loop = QEventLoop()
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    finished = False

    def rendered():
        nonlocal finished
        finished = True
        loop.quit()

    canvas.mapCanvasRefreshed.connect(rendered)
    try:
        timeout.start(60_000)
        start = perf_counter()
        action()
        if not finished:
            loop.exec()
        if not finished:
            raise TimeoutError("Geen voltooid kaartbeeld na 60 seconden.")
        canvas.viewport().repaint()
        return round((perf_counter() - start) * 1000, 1)
    finally:
        timeout.stop()
        canvas.mapCanvasRefreshed.disconnect(rendered)


def _image_digest(canvas: QgsMapCanvas) -> str:
    image = canvas.viewport().grab().toImage()
    pixels = image.constBits()
    pixels.setsize(image.sizeInBytes())
    return hashlib.sha256(pixels).hexdigest()[:16]


def _selected_segments(canvas: QgsMapCanvas, layer: QgsVectorLayer) -> list[int]:
    rule = layer.renderer().rootRule().children()[0]
    context = QgsExpressionContext()
    context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
    context.appendScope(
        QgsExpressionContextUtils.mapSettingsScope(canvas.mapSettings())
    )
    request = QgsFeatureRequest().setFilterExpression(rule.filterExpression())
    request.setExpressionContext(context)
    request.setSubsetOfAttributes(["segment_id"], layer.fields())
    request.setFlags(Qgis.FeatureRequestFlag.NoGeometry)
    return sorted(
        {int(feature["segment_id"]) for feature in layer.getFeatures(request)}
    )


def _wheel(canvas: QgsMapCanvas, direction: int) -> None:
    viewport = canvas.viewport()
    center = viewport.rect().center()
    event = QWheelEvent(
        QPointF(center),
        QPointF(viewport.mapToGlobal(center)),
        QPoint(),
        QPoint(0, 120 * direction),
        Qt.NoButton,
        Qt.NoModifier,
        Qt.NoScrollPhase,
        False,
    )
    QgsApplication.sendEvent(viewport, event)


def _layer_render_ms(canvas: QgsMapCanvas) -> dict[str, int]:
    timings = {}
    for layer in canvas.layers():
        settings = canvas.mapSettings()
        settings.setLayers([layer])
        job = QgsMapRendererParallelJob(settings)
        loop = QEventLoop()
        job.finished.connect(loop.quit)
        job.start()
        loop.exec()
        timings[_role(layer) or layer.name()] = job.renderingTime()
    return dict(sorted(timings.items(), key=lambda item: -item[1]))


def _check_selection(canvas, layers, expected_label, empty_digest):
    digest = _image_digest(canvas)
    assert (digest == empty_digest) == (expected_label is None)
    labels = [
        label.labelText
        for label in canvas.labelingResults().allLabels()
        if label.layerID == layers["stuwgebied"].id()
    ]
    assert labels == ([] if expected_label is None else [expected_label]), labels
    measurements = {}
    for role, layer in layers.items():
        segments = _selected_segments(canvas, layer)
        assert bool(segments) == (expected_label is not None), role
        measurements[role] = {
            "count": len(segments),
            "segment_signature": hashlib.sha256(
                json.dumps(segments).encode()
            ).hexdigest()[:16],
        }
    return {"label": expected_label, "segments": measurements}


def main() -> None:
    """Open het project en rapporteer herhaalde metingen in milliseconden."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="QGZ in de uitgepakte leveringsmap.")
    parser.add_argument("--targets", nargs=2, required=True, metavar=("STUW1", "STUW2"))
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument(
        "--profile", action="store_true", help="Render lagen ook afzonderlijk."
    )
    args = parser.parse_args()
    if args.repeats < 1 or args.targets[0] == args.targets[1]:
        parser.error("Geef twee verschillende stuwen en minstens één herhaling op.")

    app = QgsApplication([], False)
    app.initQgis()
    project = QgsProject.instance()
    start = perf_counter()
    if not project.read(str(args.project.resolve())):
        raise ValueError(f"Kan {args.project} niet openen.")
    open_ms = round((perf_counter() - start) * 1000, 1)
    root = project.layerTreeRoot()
    invalid = [node.name() for node in root.findLayers() if not node.layer().isValid()]
    if invalid:
        raise ValueError(f"Ongeldige kaartlagen: {invalid}")

    discharge = next(
        node
        for node in root.findLayers()
        if _role(node.layer()) == "debieten" and node.isVisible()
    )
    group = discharge.parent().parent()
    scenario = group.customProperty("waterlagen/scenario")
    nodes = {_role(node.layer()): node for node in group.findLayers()}
    for role in ("stuwselectie", *RESULT_ROLES):
        nodes[role].setItemVisibilityCheckedParentRecursive(True)
    for node in root.findLayers():
        if node.layer().providerType() == "wms":
            node.setItemVisibilityChecked(False)
    selector = nodes["stuwselectie"].layer()
    layers = {role: nodes[role].layer() for role in RESULT_ROLES}

    canvas = QgsMapCanvas()
    canvas.resize(1280, 800)
    canvas.setProject(project)
    canvas.setDestinationCrs(project.crs())
    canvas.setCachingEnabled(True)
    canvas.setParallelRenderingEnabled(True)
    bridge = QgsLayerTreeMapCanvasBridge(root, canvas)
    canvas.setExtent(project.viewSettings().defaultViewExtent())
    bridge.setCanvasLayers()
    canvas.show()
    first_ms = _redraw_ms(canvas, canvas.refresh)
    empty_digest = _image_digest(canvas)
    features = {
        str(feature["code"]): feature
        for feature in selector.getFeatures()
        if feature["code"] in args.targets
    }
    if missing := set(args.targets) - features.keys():
        raise ValueError(f"Stuwen ontbreken in de kaart: {sorted(missing)}")

    first, second = args.targets
    ids = {code: feature.id() for code, feature in features.items()}
    names = ("select", "switch", "clear", "wheel_in", "wheel_out")
    measurements = {name: [] for name in names}
    verified = {}
    for repetition in range(args.repeats + 1):
        for name, target in (("select", first), ("switch", second), ("clear", None)):
            active_ids = [] if target is None else [ids[target]]
            elapsed = _redraw_ms(canvas, lambda: selector.selectByIds(active_ids))
            assert selector.selectedFeatureIds() == active_ids
            if repetition == 0:
                expected_label = (
                    None
                    if target is None
                    else json.loads(features[target]["resultaten"])[scenario]
                )
                verified[target or "no_selection"] = _check_selection(
                    canvas, layers, expected_label, empty_digest
                )
            else:
                measurements[name].append(elapsed)

        _redraw_ms(canvas, lambda: selector.selectByIds([ids[second]]))
        initial_scale = canvas.scale()
        for name, direction in (("wheel_in", 1), ("wheel_out", -1)):
            elapsed = _redraw_ms(canvas, lambda: _wheel(canvas, direction))
            if repetition:
                measurements[name].append(elapsed)
            if direction == 1:
                assert canvas.scale() < initial_scale
            else:
                assert abs(canvas.scale() / initial_scale - 1) < 0.01
        _redraw_ms(canvas, selector.removeSelection)

    result = {
        "project": str(args.project),
        "qgis": Qgis.QGIS_VERSION,
        "scenario": scenario,
        "visible_layers": [_role(layer) or layer.name() for layer in canvas.layers()],
        "project_read_ms": open_ms,
        "first_canvas_ms": first_ms,
        "samples_ms": measurements,
        "median_ms": {name: median(samples) for name, samples in measurements.items()},
        "verified_selection": verified,
    }
    if args.profile:
        _redraw_ms(canvas, lambda: selector.selectByIds([ids[second]]))
        result["isolated_layer_render_ms"] = _layer_render_ms(canvas)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    canvas.freeze()
    del bridge
    canvas.setLayers([])
    canvas.close()
    project.clear()


if __name__ == "__main__":
    main()
