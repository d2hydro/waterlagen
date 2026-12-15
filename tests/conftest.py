import importlib.util
import json
import os
import shutil
import subprocess
import sys
from functools import partial
from itertools import count
from pathlib import Path

import pytest


@pytest.fixture
def ahn_dir(tmp_path_factory):
    """Temporary directory for AHN-data."""
    d = tmp_path_factory.mktemp("ahn")
    return d


@pytest.fixture
def bgt_dir(tmp_path_factory):
    """Temporary directory for BGT-data."""
    d = tmp_path_factory.mktemp("bgt")
    return d


@pytest.fixture
def bag_dir(tmp_path_factory):
    """Temporary directory for BAG-data."""
    d = tmp_path_factory.mktemp("bag")
    return d


@pytest.fixture(scope="session")
def publication_productions(tmp_path_factory):
    from publication_fixtures import build_publication_productions

    return build_publication_productions(tmp_path_factory.mktemp("producties"))


@pytest.fixture(scope="session")
def reference_publication(publication_productions, tmp_path_factory):
    from publication_fixtures import build_reference_publication

    return build_reference_publication(
        publication_productions, tmp_path_factory.mktemp("publicaties")
    )


@pytest.fixture(scope="session")
def _available_pyqgis(tmp_path_factory):
    from afwateringseenheden import qgis_project

    env = os.environ | {"QT_QPA_PLATFORM": "offscreen", "PYTHONUTF8": "1"}
    for key in ("PYTHONHOME", "PYTHONPATH", "QGIS_PREFIX_PATH", "QT_PLUGIN_PATH"):
        env.pop(key, None)
    probe = b"""
from qgis.core import QgsField
from qgis.PyQt.QtCore import QMetaType

assert QgsField("test", QMetaType.Type.QString).name() == "test"
"""
    try:
        command = qgis_project._qgis_command(env)
        subprocess.run(
            command,
            env=env,
            cwd=tmp_path_factory.mktemp("pyqgis-probe"),
            input=probe,
            capture_output=True,
            check=True,
            timeout=30,
        )
    except subprocess.CalledProcessError as error:
        return error.stderr.decode("utf-8", errors="replace")
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        return str(error)
    return None


@pytest.fixture(scope="session")
def _pyqgis_coverage(tmp_path_factory):
    if importlib.util.find_spec("coverage") is None:
        return None
    import coverage

    active = coverage.Coverage.current()
    if active is None:
        return None
    library = tmp_path_factory.mktemp("pyqgis-coverage")
    # PyQGIS gebruikt een eigen Python-versie en kan de Pixi-extensie niet laden.
    shutil.copytree(
        Path(coverage.__file__).parent,
        library / "coverage",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyd", "*.so"),
    )
    return coverage, active, library


@pytest.fixture
def pyqgis(_available_pyqgis, _pyqgis_coverage, tmp_path, monkeypatch, pytestconfig):
    from afwateringseenheden import qgis_project

    if _available_pyqgis is not None:
        if os.environ.get("WATERLAGEN_REQUIRE_PYQGIS") == "1":
            pytest.fail(_available_pyqgis)
        pytest.skip(_available_pyqgis)
    offline = os.environ.get("WATERLAGEN_OFFLINE_TESTS") == "1"
    if _pyqgis_coverage is None and not offline:
        return

    guard = "from contextlib import nullcontext as network_guard"
    if offline:
        guard_path = pytestconfig.rootpath / "tools/offline_test_guard/pyqgis_guard.py"
        guard = (
            "from runpy import run_path\n"
            f"network_guard = run_path({str(guard_path)!r})['block_external_qgis_requests']"
        )
    writers = Path(qgis_project.__file__).resolve().parent
    writer_sources = {
        path.read_bytes(): path
        for path in (
            writers / "_qgis_project_writer.py",
            writers / "_discharge_project_writer.py",
            writers / "_runmaker_project_writer.py",
        )
    }
    launch = qgis_project._run_qgis
    invocation = count()

    def trace(
        command: str | list[str], env: dict[str, str], directory: Path, script: bytes
    ) -> None:
        writer = writer_sources.get(script)
        filename = str(writer) if writer else "<test PyQGIS>"
        if offline:
            env = env | {"QGIS_CUSTOM_CONFIG_PATH": str(tmp_path / "qgis-profile")}
        guarded_script = f"""
{guard}
with network_guard():
    exec(compile({script!r}, {filename!r}, "exec"), {{"__name__": "__main__"}})
"""
        if _pyqgis_coverage is None:
            launch(command, env, directory, guarded_script.encode("utf-8"))
            return

        coverage, active, library = _pyqgis_coverage
        trace_file = tmp_path / f".coverage.qgis.{next(invocation)}"
        wrapper = f"""
import sys

sys.path.insert(0, {str(library)!r})
from coverage import Coverage

measurement = Coverage(
    data_file={str(trace_file)!r},
    config_file=False,
    include=[{str(writers / "*.py")!r}],
    timid=True,
    branch={active.get_option("run:branch")!r},
)
measurement.set_option("run:patch", ["_exit"])
measurement.start()
try:
    exec({guarded_script!r})
finally:
    measurement.stop()
    measurement.save()
"""
        launch(command, env, directory, wrapper.encode("utf-8"))
        qgis_data = coverage.CoverageData(trace_file)
        qgis_data.read()
        if writer is not None:
            assert qgis_data.lines(str(writer)), f"{writer.name} is niet gemeten"
        map_path = None
        if active.get_option("run:relative_files"):
            map_path = partial(os.path.relpath, start=pytestconfig.rootpath)
        active.get_data().update(qgis_data, map_path=map_path)

    monkeypatch.setattr(qgis_project, "_run_qgis", trace)


@pytest.fixture
def offline_drainage_datastore(tmp_path, monkeypatch):
    """Use a writable datastore with a synthetic AHN4 raster."""
    import numpy as np
    import rasterio
    from afwateringseenheden import raster, tiles
    from rasterio.transform import from_origin
    from waterlagen.datastore import DataStore
    from waterlagen.raster.vrt import create_vrt_file

    store = DataStore(_env_file=(), data_dir=tmp_path / "datastore")
    vrt = store.ahn_vrt()
    vrt.parent.mkdir(parents=True)
    sheet = vrt.with_name("M_01AA1.tif")
    with rasterio.open(
        sheet,
        "w",
        driver="GTiff",
        width=32,
        height=32,
        count=1,
        dtype="int16",
        nodata=-32768,
        crs=28992,
        transform=from_origin(100000, 400016, 0.5, 0.5),
    ) as dataset:
        dataset.scales = (0.01,)
        dataset.write(np.full((32, 32), 1000, dtype="int16"), 1)
    create_vrt_file(vrt, files=[sheet])
    monkeypatch.setattr(raster, "default_datastore", store)
    monkeypatch.setattr(tiles, "default_datastore", store)


def _select_temp_root() -> Path:
    candidates = []
    for env_name in ("TMPDIR", "TEMP", "TMP"):
        value = os.environ.get(env_name)
        if value:
            candidates.append(Path(value))
    candidates.append(Path.cwd() / ".tmp_pytest_fallback")

    for root in candidates:
        try:
            root.mkdir(parents=True, exist_ok=True)
            probe = root / "pytest-probe"
            probe.mkdir(exist_ok=True)
            probe.rmdir()
            return root
        except Exception:
            continue

    fallback = Path.cwd() / ".tmp_pytest_fallback"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def pytest_configure(config):
    """Force pytest basetemp to a usable temp root (system temp when possible)."""
    if os.environ.get("WATERLAGEN_OFFLINE_TESTS") == "1":
        try:
            sys.audit("socket.getaddrinfo", "guard.invalid", None, 0, 0, 0)
        except RuntimeError as error:
            if "Offline tests prohibit external networking" not in str(error):
                raise
        else:
            raise pytest.UsageError("The offline Python socket guard did not start.")

    root = _select_temp_root()
    os.environ["PYTEST_TEMP_ROOT"] = str(root)
    base = root / f"pytest-session-{os.getpid()}"
    config.option.basetemp = str(base)


@pytest.fixture(autouse=True)
def _isolate_datastore_env(monkeypatch):
    """Keep a developer's datastore variables out of the tests."""
    from waterlagen.datastore import DataStore

    monkeypatch.delenv("WATERLAGEN_DATASTORE", raising=False)
    monkeypatch.delenv("WATERLAGEN_INTERACTIVE_DOWNLOAD", raising=False)
    for name in DataStore.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture(autouse=True)
def _isolate_local_preferences(request, monkeypatch, tmp_path_factory):
    """Bewaar Runmaker-voorkeuren tijdelijk tijdens tests."""
    if request.node.path.name.startswith("test_runscript_"):
        preferences = tmp_path_factory.mktemp("waterlagen-preferences")
        monkeypatch.setenv("LOCALAPPDATA", str(preferences))


@pytest.fixture(autouse=True)
def _set_temp_env(monkeypatch):
    """Redirect temp dirs to a workspace location to avoid system temp permissions."""
    temp_root = Path(os.environ.get("PYTEST_TEMP_ROOT", _select_temp_root()))
    monkeypatch.setenv("TMPDIR", str(temp_root))
    monkeypatch.setenv("TEMP", str(temp_root))
    monkeypatch.setenv("TMP", str(temp_root))


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session, exitstatus):
    """Skip tmpdir cleanup when basetemp is not readable (sandbox restrictions)."""
    tmp_path_factory = getattr(session.config, "_tmp_path_factory", None)
    if tmp_path_factory is None:
        return
    basetemp = tmp_path_factory._basetemp
    if basetemp is None:
        return
    try:
        next(basetemp.iterdir(), None)
    except PermissionError:
        tmp_path_factory._basetemp = None


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    """Select a shard after pytest has applied its regular test filters."""
    shard = os.environ.get("WATERLAGEN_TEST_SHARD")
    if shard is None:
        return
    from tools.test_shards import NODE_ID_PROPERTY, shard_assignments

    index, count = map(int, shard.split("/"))
    collection = [item.nodeid for item in items]
    timings = json.loads(
        (config.rootpath / "tests" / "offline_timings.json").read_text(encoding="utf-8")
    )
    selected = shard_assignments(collection, timings, count)[index]
    selected_ids = set(selected)
    deselected = [item for item in items if item.nodeid not in selected_ids]
    config.hook.pytest_deselected(items=deselected)
    items[:] = [item for item in items if item.nodeid in selected_ids]
    for item in items:
        item.user_properties.append((NODE_ID_PROPERTY, item.nodeid))

    if os.environ.get("PYTEST_XDIST_WORKER", "gw0") == "gw0":
        manifest = {"collection": collection, "selected": selected}
        path = Path(os.environ["WATERLAGEN_TEST_SELECTION"])
        path.write_text(json.dumps(manifest), encoding="utf-8")
