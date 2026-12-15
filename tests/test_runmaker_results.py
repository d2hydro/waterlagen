"""Toets eigendom, selectief hergebruik en herstel van Runmaker-resultaten."""

import hashlib
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock
from xml.etree import ElementTree
from zipfile import ZipFile

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from pyproj import Transformer
from rasterio.transform import from_origin
from shapely.geometry import Point
from test_afwateringseenheden_watersysteem import standalone_model as standalone_model
from tools.runscript_maken import (
    drainage_design,
    drainage_project,
    drainage_results,
    run_execution,
)
from tools.runscript_maken.browser_app import RunApplication
from tools.runscript_maken.drainage_runfile import read_form
from waterlagen._run_lock import production_lock


@pytest.fixture
def analysis_run(tmp_path, request, monkeypatch):
    model = request.getfixturevalue("standalone_model")
    results = tmp_path / "uitvoer"
    goal_file = tmp_path / "doelen.gpkg"
    gpd.GeoDataFrame(geometry=[Point(2, 0)], crs=28992).to_file(
        goal_file, layer="doelen"
    )
    xy = Transformer.from_crs(28992, 4326, always_xy=True).transform(0, 0)
    state = {
        "name": "proef",
        "basis": str(model),
        "wvSaved": False,
        "points": [
            {
                "code": "S1",
                "klass": "doorlaat",
                "functie": "verdelen",
                "eenheid": "%",
                "xy": list(xy),
                "van": "a",
                "naar": "c",
                "aansl": "passage",
                "vals": {"winter": {"v": 50.0}},
            }
        ],
        "groups": [],
        "scenarios": [
            {"code": "winter", "calc": True, "load": {"type": "vast", "mmd": 2}},
            {"code": "zomer", "calc": True, "load": {"type": "vast", "mmd": 1}},
        ],
        "analyses": {
            "sets": [
                {
                    "id": "set-winter",
                    "name": "eigen",
                    "scenario": "winter",
                    "source": "puntenbestand",
                    "path": str(goal_file),
                    "layer": "doelen",
                }
            ]
        },
        "discharge": {"accept": True},
    }
    form = {
        "run": state,
        "production": {"output_root": str(results)},
        "when": "analyse",
    }
    app = RunApplication(Path.cwd(), Mock())
    launcher = Mock()
    monkeypatch.setattr(run_execution, "start_run", launcher)
    folder = results / "afwateringseenheden/testgebied/proef"
    return app, form, launcher, folder


def _prepare(app, form, launcher):
    response = drainage_design.dispatch(app, "start-run", form)
    form["run"].update(
        {
            key: response[key]
            for key in (
                "run_file",
                "basis_sha256",
                "basis_scope",
                "saved_at",
            )
        }
    )
    content = launcher.call_args.args[1]
    return content, hashlib.sha256(content).hexdigest(), None, Path.cwd()


def _files(folder):
    return tuple(
        folder / name
        for name in (
            "afwateringsgebieden/eigen.gpkg",
            "stationaire_afvoer/winter.gpkg",
            "stationaire_afvoer/zomer.gpkg",
        )
    )


def _versions(paths):
    return [(path.stat().st_mtime_ns, path.read_bytes()) for path in paths]


def test_gestarte_analyse_weigert_inmiddels_gewijzigde_waterverdeling(
    analysis_run, tmp_path
):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    paths = _files(folder)
    previous = _versions(paths)
    queued = _prepare(app, form, launcher)

    changed = tmp_path / "gewijzigde_waterverdeling.gpkg"
    form["run"]["points"][0]["vals"]["winter"]["v"] = 60.0
    drainage_design._write_distribution(changed, form["run"])
    changed.replace(folder / "waterverdeling.gpkg")

    try:
        run_execution.execute(*queued)
    except ValueError as error:
        assert "gewijzigd" in str(error) or "wijkt af" in str(error)
    else:
        assert _versions(paths) == previous, (
            "De gestarte analyse verving een resultaat met gewijzigde waterverdeling. "
            f"De kaartselectie meldt '{drainage_results.read_selection(folder)['status']}'."
        )
        pytest.fail(
            "De gestarte analyse heeft de gewijzigde waterverdeling geaccepteerd."
        )
    assert _versions(paths) == previous


def test_gewijzigde_opslag_toont_eerder_resultaat_als_gewijzigd(analysis_run):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    initial = _versions(_files(folder))
    calculated = drainage_results.read_selection(folder)
    assert calculated["status"] == "voltooid"

    form["run"]["scenarios"][1]["load"]["mmd"] = 3
    saved = drainage_design.dispatch(app, "save-run", form)
    reopened = drainage_design.dispatch(app, "open-run", {"path": saved["run_file"]})

    assert reopened["run"]["scenarios"][1]["load"]["mmd"] == 3
    assert saved["config_sha256"] != calculated["revisie"]
    assert _versions(_files(folder)) == initial
    assert reopened["analysis_progress"]["status"] == "gewijzigd"


def test_gewijzigd_belastingsraster_met_bewaarde_schrijftijd(analysis_run, tmp_path):
    app, form, launcher, folder = analysis_run
    raster = tmp_path / "belasting.tif"
    with rasterio.open(
        raster,
        "w",
        driver="GTiff",
        height=10,
        width=10,
        count=1,
        transform=from_origin(-5, 5, 1, 1),
        crs=28992,
        dtype="float32",
    ) as dataset:
        dataset.write(np.full((10, 10), 2, dtype="float32"), 1)

    run = form["run"]
    run["analyses"]["sets"] = []
    run["scenarios"][0].update(load={"type": "kaart", "file": str(raster)}, factor=100)
    run["scenarios"][1]["calc"] = False
    run_execution.execute(*_prepare(app, form, launcher))
    status_request = {"path": str(folder / "run.toml")}
    progress = drainage_design.dispatch(app, "analysis-progress", status_request)
    assert progress["status"] == "voltooid"
    result = _files(folder)[1]
    original_result = result.read_bytes()
    original_raster = raster.read_bytes()
    before = raster.stat()
    with rasterio.open(raster, "r+") as dataset:
        dataset.write(np.full((10, 10), 4, dtype="float32"), 1)
    os.utime(raster, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = raster.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    assert raster.read_bytes() != original_raster
    assert result.read_bytes() == original_result
    progress = drainage_design.dispatch(app, "analysis-progress", status_request)
    assert (progress["status"], progress["resultaten"]) == ("gewijzigd", [])


def test_kaart_raster_publiceert_identieke_inhoud_een_keer(
    analysis_run, tmp_path, pyqgis, monkeypatch
):
    from afwateringseenheden import qgis_project

    app, form, launcher, folder = analysis_run
    raster = tmp_path / "belasting.tif"
    profile = {
        "driver": "GTiff",
        "width": 10,
        "height": 10,
        "count": 1,
        "dtype": "float32",
        "crs": 28992,
        "transform": from_origin(-5, 5, 1, 1),
    }
    with rasterio.open(raster, "w", **profile) as dataset:
        dataset.write(np.full((10, 10), 4, dtype="float32"), 1)
    run = form["run"]
    run["analyses"]["sets"] = []
    run["scenarios"][0].update(load={"type": "kaart", "file": str(raster)}, factor=25)
    run["scenarios"][1]["calc"] = False
    project = folder / "proef.qgz"
    cache = folder / "kaartlagen-rasters"

    run_execution.execute(*_prepare(app, form, launcher))
    first_source = _qgis_raster_source(project)
    assert not Path(first_source).is_absolute()
    original = folder / first_source
    assert set(cache.iterdir()) == {original}
    original_bytes = original.read_bytes()
    earlier = project.with_name("eerdere-kaart.qgz")
    earlier.write_bytes(project.read_bytes())
    run_execution.execute(*_prepare(app, form, launcher))
    assert _qgis_raster_source(project) == first_source
    assert set(cache.iterdir()) == {original}

    def failed_raster(_source, target, _factor):
        target.write_bytes(b"afgebroken uitvoer")
        raise RuntimeError("Proeffout bij kaartraster")

    run["scenarios"][0]["factor"] = 50
    with monkeypatch.context() as patch:
        patch.setattr(qgis_project, "_write_effective_raster", failed_raster)
        run_execution.execute(*_prepare(app, form, launcher))
    assert not project.exists()
    assert "Proeffout bij kaartraster" in (folder / "analyse.log").read_text(
        encoding="utf-8"
    )
    assert set(cache.iterdir()) == {original}
    assert not list(folder.glob("raster-*"))

    run_execution.execute(*_prepare(app, form, launcher))
    new_source = folder / _qgis_raster_source(project)
    assert new_source != original
    assert set(cache.iterdir()) == {original, new_source}
    assert _qgis_raster_source(earlier) == first_source
    assert original.read_bytes() == original_bytes
    with rasterio.open(new_source) as dataset:
        assert dataset.read(1)[0, 0] == 2


_PAM_STATISTICS = """<PAMDataset><PAMRasterBand band="1"><Metadata>
<MDI key="STATISTICS_MINIMUM">0</MDI>
<MDI key="STATISTICS_MAXIMUM">24.75</MDI>
<MDI key="STATISTICS_MEAN">12.375</MDI>
<MDI key="STATISTICS_STDDEV">7.2165176854212</MDI>
<MDI key="STATISTICS_VALID_PERCENT">100</MDI>
<MDI key="STATISTICS_APPROXIMATE">YES</MDI>
</Metadata></PAMRasterBand></PAMDataset>"""


@pytest.mark.parametrize(
    ("suffix", "content", "allowed"),
    [
        pytest.param(".aux.xml", _PAM_STATISTICS, True, id="statistieken"),
        pytest.param(
            ".aux.xml",
            _PAM_STATISTICS.replace(
                "</Metadata>", "</Metadata><NoDataValue>-9999</NoDataValue>"
            ),
            False,
            id="nodata",
        ),
        pytest.param(
            ".aux.xml",
            _PAM_STATISTICS.replace(
                "</PAMDataset>", "<GeoTransform>0,1,0,0,0,1</GeoTransform></PAMDataset>"
            ),
            False,
            id="georeferentie",
        ),
        pytest.param(
            ".aux.xml",
            _PAM_STATISTICS.replace(
                "<Metadata>", '<Metadata domain="IMAGE_STRUCTURE">'
            ),
            False,
            id="metadatadomein",
        ),
        pytest.param(
            ".aux.xml",
            _PAM_STATISTICS.replace("STATISTICS_MINIMUM", "STATISTICS_ANDERS"),
            False,
            id="onbekende-sleutel",
        ),
        pytest.param(
            ".aux.xml",
            _PAM_STATISTICS.replace("24.75", "nan"),
            False,
            id="ongeldig-getal",
        ),
        pytest.param(".aux.xml", "<PAMDataset", False, id="ongeldige-xml"),
        pytest.param(".msk", "masker", False, id="los-masker"),
        pytest.param(".rrd", "overzichten", False, id="onverwacht-formaat"),
    ],
)
def test_kaart_raster_negeert_alleen_pam_statistieken(
    tmp_path, suffix, content, allowed
):
    from afwateringseenheden.qgis_project import _share_effective_rasters

    staged = tmp_path / "genormaliseerd.tif"
    payload = b"identieke rasterinhoud"
    staged.write_bytes(payload)
    shared = tmp_path / "kaartlagen-rasters"
    shared.mkdir()
    target = shared / f"{hashlib.sha256(payload).hexdigest()}.tif"
    target.write_bytes(payload)
    pam = Path(f"{target}{suffix}")
    pam.write_text(content, encoding="ascii")

    if allowed:
        assert _share_effective_rasters([staged], shared) == {str(staged): str(target)}
    else:
        with pytest.raises(ValueError, match="onverwachte zijbestanden"):
            _share_effective_rasters([staged], shared)
    assert target.read_bytes() == payload
    assert pam.read_text(encoding="ascii") == content


def test_kaart_raster_publiceert_geen_zijbestanden_uit_staging(tmp_path):
    from afwateringseenheden.qgis_project import _share_effective_rasters

    staged = tmp_path / "genormaliseerd.tif"
    staged.write_bytes(b"rasterinhoud")
    staged.with_suffix(".tif.aux.xml").write_text(_PAM_STATISTICS, encoding="ascii")
    shared = tmp_path / "kaartlagen-rasters"

    with pytest.raises(ValueError, match="onverwachte zijbestanden"):
        _share_effective_rasters([staged], shared)
    assert not list(shared.iterdir())


def test_kaart_raster_weigert_pam_verwijzing(tmp_path):
    from afwateringseenheden.qgis_project import _share_effective_rasters

    staged = tmp_path / "genormaliseerd.tif"
    payload = b"identieke rasterinhoud"
    staged.write_bytes(payload)
    shared = tmp_path / "kaartlagen-rasters"
    shared.mkdir()
    target = shared / f"{hashlib.sha256(payload).hexdigest()}.tif"
    target.write_bytes(payload)
    statistics = tmp_path / "statistieken.xml"
    statistics.write_text(_PAM_STATISTICS, encoding="ascii")
    try:
        target.with_suffix(".tif.aux.xml").symlink_to(statistics)
    except OSError as error:
        if (
            not isinstance(error, PermissionError)
            and getattr(error, "winerror", None) != 1314
        ):
            raise
        pytest.skip("De omgeving staat symbolische links niet toe.")

    with pytest.raises(ValueError, match="onverwachte zijbestanden"):
        _share_effective_rasters([staged], shared)


def test_statuscontrole_herleest_inhoud_bij_gelijke_bestandskenmerken(tmp_path):
    source = tmp_path / "invoer"
    source.write_bytes(b"eerste")
    path = Mock(spec=Path, wraps=source)
    path.stat.return_value = source.stat()
    assert (
        drainage_results.status_checksum(path) == hashlib.sha256(b"eerste").hexdigest()
    )

    source.write_bytes(b"andere")

    assert (
        drainage_results.status_checksum(path) == hashlib.sha256(b"andere").hexdigest()
    )


def test_alleen_gewijzigde_doelen_belasting_en_doorgangen(analysis_run):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    paths = _files(folder)
    first = _versions(paths)
    area = gpd.read_file(paths[0], layer="afvoergebied").geometry.area.sum()
    run_execution.execute(*_prepare(app, form, launcher))
    assert _versions(paths) == first

    form["run"]["scenarios"][1]["load"]["mmd"] = 3
    run_execution.execute(*_prepare(app, form, launcher))
    summer = _versions(paths)
    assert summer[:2] == first[:2] and summer[2] != first[2]

    form["run"]["points"][0]["vals"]["winter"]["v"] = 60.0
    run_execution.execute(*_prepare(app, form, launcher))
    positive = _versions(paths)
    assert (
        positive[0] == summer[0]
        and positive[1] != summer[1]
        and positive[2] == summer[2]
    )

    form["run"]["points"][0]["vals"]["winter"]["v"] = 0.0
    run_execution.execute(*_prepare(app, form, launcher))
    closed = _versions(paths)
    assert (
        closed[0] != positive[0]
        and closed[1] != positive[1]
        and closed[2] == positive[2]
    )
    assert gpd.read_file(paths[0], layer="afvoergebied").geometry.area.sum() < area

    goal_path = Path(form["run"]["analyses"]["sets"][0]["path"])
    gpd.GeoDataFrame(geometry=[Point(2.1, 0)], crs=28992).to_file(
        goal_path, layer="doelen"
    )
    run_execution.execute(*_prepare(app, form, launcher))
    edited = _versions(paths)
    assert edited[0] != closed[0] and edited[1:] == closed[1:]
    assert {path.name for path in paths[0].parent.iterdir()} == {"eigen.gpkg"}
    assert not (folder / "controle.gpkg").exists()


def test_uitvinken_en_opnieuw_selecteren_met_dezelfde_bestanden(analysis_run):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    paths = _files(folder)
    initial = _versions(paths)
    assert drainage_results.read_selection(folder)["resultaten"] == [
        path.relative_to(folder).as_posix() for path in paths
    ]
    for scenario in form["run"]["scenarios"]:
        scenario["available"] = False
    run_execution.execute(*_prepare(app, form, launcher))
    assert drainage_results.read_selection(folder)["resultaten"] == []
    assert _versions(paths) == initial

    form["run"]["scenarios"][0]["available"] = True
    run_execution.execute(*_prepare(app, form, launcher))
    assert drainage_results.read_selection(folder)["resultaten"] == [
        path.relative_to(folder).as_posix() for path in paths[:2]
    ]
    assert _versions(paths) == initial

    form["run"]["analyses"]["sets"][0]["id"] = "andere-set"
    with pytest.raises(ValueError, match="ander resultaat"):
        run_execution.execute(*_prepare(app, form, launcher))
    assert _versions(paths) == initial


def test_kaartselectie_vernieuwt_met_eigen_naam_en_behoudt_bestanden(
    analysis_run, pyqgis, monkeypatch
):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    paths = _files(folder)
    initial = _versions(paths)
    project = folder / "proef.qgz"
    original = project.read_bytes()
    copied = folder / "handmatige-kopie.qgz"
    copied.write_bytes(original)
    assert _qgis_groups(project) >= {
        "Afwateringsgebieden",
        "Stationaire afvoer",
        "Waterverdeling",
    }
    drainage_design.dispatch(app, "save-run", form)
    assert project.read_bytes() == original
    for scenario in form["run"]["scenarios"]:
        scenario["available"] = False
    drainage_design.dispatch(app, "save-run", form)
    assert not project.exists()
    run_execution.execute(*_prepare(app, form, launcher))
    assert _versions(paths) == initial
    assert _qgis_groups(project) >= {"01 Afwateringseenheden"}
    assert not _qgis_groups(project) & {"Afwateringsgebieden", "Stationaire afvoer"}
    assert copied.read_bytes() == original

    form["run"]["scenarios"][0]["available"] = True
    form["run"]["label"] = "Winter & eigen punten"
    run_execution.execute(*_prepare(app, form, launcher))
    assert _versions(paths) == initial
    renamed = folder / "Winter & eigen punten.qgz"
    assert _qgis_groups(renamed) >= {"eigen", "winter"}
    assert "zomer" not in _qgis_groups(renamed)
    assert not project.exists()
    assert copied.read_bytes() == original

    form["run"]["analyses"]["sets"].clear()
    run_execution.execute(*_prepare(app, form, launcher))
    assert "Afwateringsgebieden" not in _qgis_groups(renamed)
    assert "winter" in _qgis_groups(renamed)
    assert _versions(paths) == initial

    def failed_qgis(*_args, **_kwargs):
        assert not renamed.exists()
        raise RuntimeError("PyQGIS-proeffout")

    with monkeypatch.context() as patch:
        patch.setattr(drainage_project, "create_run_project", failed_qgis)
        run_execution.execute(*_prepare(app, form, launcher))
        assert drainage_results.read_selection(folder)["status"] == "voltooid"
        assert "PyQGIS-proeffout" in (folder / "analyse.log").read_text(
            encoding="utf-8"
        )
        assert not renamed.exists()
        assert _versions(paths) == initial
        assert copied.read_bytes() == original


def _qgis_groups(project):
    return {node.get("name") for node in _qgis_xml(project).iter("layer-tree-group")}


def _qgis_raster_source(project):
    (source,) = [
        value.text
        for value in _qgis_xml(project).findall("./projectlayers/maplayer/datasource")
        if value.text and value.text.endswith(".tif")
    ]
    return source


def _qgis_xml(project):
    with ZipFile(project) as archive:
        (definition,) = [name for name in archive.namelist() if name.endswith(".qgs")]
        return ElementTree.fromstring(archive.read(definition))


def test_model_opnieuw_aanwijzen_en_zelfstandige_kopie(analysis_run, tmp_path):
    app, form, launcher, folder = analysis_run
    original_model = Path(form["run"]["basis"])
    run_execution.execute(*_prepare(app, form, launcher))
    initial = _versions(_files(folder))
    moved = tmp_path / "Model verplaatst.gpkg"
    original_model.rename(moved)
    reopened = drainage_design.dispatch(
        app, "open-run", {"path": str(folder / "run.toml")}
    )
    assert reopened["run"]["basis_sha256"] == form["run"]["basis_sha256"]
    assert "ontbreekt" in reopened["run"]["basisError"]
    assert reopened["run"]["analyses"]["sets"][0]["id"] == "set-winter"

    form["run"]["basis"] = str(moved)
    run_execution.execute(*_prepare(app, form, launcher))
    assert _versions(_files(folder)) == initial
    assert read_form(folder / "run.toml")["run"]["basis"] == str(moved)
    saved = drainage_design.dispatch(
        app,
        "save-run",
        form | {"save_as": True, "run": form["run"] | {"name": "kopie"}},
    )
    config = Path(saved["run_file"])
    assert config.parent != folder
    assert (config.parent / "waterverdeling.gpkg").is_file()
    assert not (config.parent / moved.name).exists()
    assert not (config.parent / "stationaire_afvoer").exists()
    with moved.open("ab") as stream:
        stream.write(b"andere inhoud")
    with pytest.raises(ValueError, match="inhoud.*gewijzigd"):
        _prepare(app, form, launcher)
    assert _versions(_files(folder)) == initial


def test_fout_bij_vervanging_en_gelijktijdige_schrijver(analysis_run, monkeypatch):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    paths = _files(folder)
    initial = _versions(paths)
    form["run"]["scenarios"][0]["load"]["mmd"] = 4
    args = _prepare(app, form, launcher)
    with monkeypatch.context() as patch:
        replace = Path.replace

        def block(path, target):
            if target == paths[1]:
                raise PermissionError("GeoPackage staat open")
            return replace(path, target)

        patch.setattr(Path, "replace", block)
        with pytest.raises(PermissionError, match="staat open"):
            run_execution.execute(*args)
    assert _versions(paths) == initial
    progress = drainage_results.read_selection(folder)
    assert progress["status"] == "mislukt"
    assert progress["resultaten"] == ["afwateringsgebieden/eigen.gpkg"]
    assert "staat open" in (folder / progress["log"]).read_text(encoding="utf-8")

    if sys.platform == "win32":
        with (
            paths[1].open("rb"),
            pytest.raises(PermissionError, match="Sluit het GeoPackage"),
        ):
            run_execution.execute(*args)
        assert _versions(paths) == initial

    with monkeypatch.context() as patch:

        def interrupt(step, log):
            staged = Path(step[step.index("--uitvoer") + 1])
            staged.write_bytes(b"onvolledig resultaat")
            raise KeyboardInterrupt

        patch.setattr(drainage_results, "_run_step", interrupt)
        with pytest.raises(KeyboardInterrupt):
            run_execution.execute(*args)
        assert _versions(paths) == initial
        assert "onderbroken" in drainage_results.read_selection(folder)["fout"]

    locking_code = (
        "from pathlib import Path; import sys\n"
        "from waterlagen._run_lock import production_lock\n"
        "with production_lock(Path(sys.argv[1])):\n"
        " print('gereed', flush=True); sys.stdin.readline()\n"
    )
    run_status = folder / drainage_results.SELECTION_FILE
    abandoned = json.loads(run_status.read_text(encoding="utf-8"))
    abandoned.update(status="bezig", fout="")
    run_status.write_text(json.dumps(abandoned), encoding="utf-8")
    interrupted = drainage_results.read_selection(folder)
    assert interrupted["status"] == "mislukt"
    assert interrupted["resultaten"] == ["afwateringsgebieden/eigen.gpkg"]
    assert set(interrupted["eerdere_resultaten"]) == {
        "stationaire_afvoer/winter.gpkg",
        "stationaire_afvoer/zomer.gpkg",
    }
    before_lock = _versions((run_status, folder / drainage_results.ANALYSIS_LOG))
    with subprocess.Popen(
        [sys.executable, "-c", locking_code, str(folder)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        assert process.stdout.readline().strip() == "gereed"
        try:
            with pytest.raises(ValueError, match="vergrendeld"):
                run_execution.execute(*args)
            with pytest.raises(ValueError, match="vergrendeld"):
                drainage_design.dispatch(app, "save-run", form)
            assert _versions(paths) == initial
            assert (
                _versions((run_status, folder / drainage_results.ANALYSIS_LOG))
                == before_lock
            )
        finally:
            process.kill()
            process.wait(timeout=10)
    run_execution.execute(*args)
    restored = _versions(paths)
    assert (
        restored[0] == initial[0]
        and restored[1] != initial[1]
        and restored[2] == initial[2]
    )
    assert drainage_results.read_selection(folder)["status"] == "voltooid"


def test_vreemde_map_pad_en_junction_worden_geweigerd(analysis_run, tmp_path):
    app, form, launcher, folder = analysis_run
    foreign = folder.with_name("vreemd")
    foreign.mkdir(parents=True)
    original = {"run": form["run"] | {"name": foreign.name}}
    with pytest.raises(ValueError, match="runnaam bestaat al"):
        drainage_design.dispatch(app, "save-run", form | original)
    assert not list(foreign.iterdir())
    settings = form["run"]["analyses"]["sets"][0]
    settings["name"] = "../eigen"
    with pytest.raises(ValueError, match="geen pad"):
        _prepare(app, form, launcher)
    settings["name"] = "eigen"
    args = _prepare(app, form, launcher)

    unrelated = tmp_path / "onafhankelijke-resultaten"
    unrelated.mkdir()
    protected = unrelated / "eigen.gpkg"
    protected.write_bytes(b"van een andere productie")
    link = folder / "afwateringsgebieden"
    if sys.platform == "win32":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(unrelated)], check=True
        )
    else:
        link.symlink_to(unrelated, target_is_directory=True)
    try:
        with pytest.raises(ValueError, match="andere locatie"):
            run_execution.execute(*args)
        assert protected.read_bytes() == b"van een andere productie"
    finally:
        if sys.platform == "win32":
            link.rmdir()
        else:
            link.unlink()


def test_browserexport_materieert_eigen_run_bij_uitvoering(analysis_run, tmp_path):
    app, form, _, folder = analysis_run
    model = Path(form["run"]["basis"])
    model_before = model.read_bytes()
    app.dialogs.save.return_value = tmp_path / "Analyse buiten Runmaker.ps1"
    exported = drainage_design.dispatch(app, "export-run", form)
    assert not folder.exists()
    snapshot = Path(exported["snapshot"])
    content = snapshot.read_bytes()
    values = read_form(snapshot)
    assert values["metadata"]["run_directory"] == str(folder)

    run_execution.execute(
        content,
        hashlib.sha256(content).hexdigest(),
        run_execution._input_digest(values),
        Path.cwd(),
        snapshot_directory=tmp_path,
    )
    saved = read_form(folder / "run.toml")
    assert saved["run"]["basis"] == str(model)
    assert saved["run"]["basis_sha256"] == hashlib.sha256(model_before).hexdigest()
    assert saved["run"]["source"] == "waterverdeling.gpkg"
    assert (folder / "waterverdeling.gpkg").is_file()
    assert all(path.is_file() for path in _files(folder))
    assert list(model.parent.iterdir()) == [model]
    assert model.read_bytes() == model_before


def test_export_van_ander_concept_is_geen_berekening_van_opgeslagen_invoer(
    analysis_run, tmp_path
):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    paths = _files(folder)
    original = _versions(paths)
    config = folder / "run.toml"
    original_config = config.read_bytes()
    form["run"]["scenarios"][1]["load"]["mmd"] = 3
    script = tmp_path / "apart.ps1"
    app.dialogs.save.return_value = script
    drainage_design.dispatch(app, "export-run", form)
    snapshot = script.with_suffix(".toml")
    content = snapshot.read_bytes()
    inputs = run_execution._input_digest(read_form(snapshot))
    run_execution.execute(
        content,
        hashlib.sha256(content).hexdigest(),
        inputs,
        app.project,
        snapshot_directory=snapshot.parent,
    )
    reopened = drainage_design.dispatch(app, "open-run", {"path": str(config)})
    selected = drainage_results.read_selection(folder)
    assert config.read_bytes() == original_config
    assert reopened["run"]["scenarios"][1]["load"]["mmd"] == 1
    current = _versions(paths)
    assert current[:2] == original[:2] and current[2] != original[2]
    assert reopened["analysis_progress"]["status"] == "gewijzigd", json.dumps(selected)
    assert selected["resultaten"] == [
        path.relative_to(folder).as_posix() for path in paths[:2]
    ]
    assert selected["eerdere_resultaten"] == ["stationaire_afvoer/zomer.gpkg"]


def test_status_bij_gelijke_opslag_verplaatsing_en_uitvinken(
    analysis_run, tmp_path, monkeypatch
):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    selection_file = folder / drainage_results.SELECTION_FILE
    original = _versions((*_files(folder), selection_file))
    configured_model = Path(form["run"]["basis"])
    moved = tmp_path / "verplaatst.gpkg"
    configured_model.rename(moved)
    form["run"].update(basis=str(moved), label="Andere naam")
    saved = drainage_design.dispatch(app, "save-run", form)
    config = {"path": saved["run_file"]}
    assert saved["analysis_progress"]["status"] == "voltooid"
    assert (
        drainage_design.dispatch(app, "analysis-progress", config)
        == saved["analysis_progress"]
    )

    product_root = drainage_design._product_run_root
    monkeypatch.setattr(
        drainage_design,
        "_product_run_root",
        lambda value=None: product_root(value) if value else folder.parent.parent,
    )
    assert (
        drainage_design.dispatch(app, "listed-runs", {})["runs"][0]["analysis_status"]
        == "voltooid"
    )
    form["run"]["scenarios"][1]["available"] = False
    saved = drainage_design.dispatch(app, "save-run", form)
    status = saved["analysis_progress"]
    assert status["status"] == "gewijzigd"
    assert status["resultaten"] == [
        "afwateringsgebieden/eigen.gpkg",
        "stationaire_afvoer/winter.gpkg",
    ]
    assert status["eerdere_resultaten"] == ["stationaire_afvoer/zomer.gpkg"]
    assert (
        drainage_design.dispatch(app, "open-run", config)["analysis_progress"] == status
    )
    listed = drainage_design.dispatch(app, "listed-runs", {})["runs"][0]
    assert (listed["status"], listed["analysis_status"]) == ("draft", "gewijzigd")
    assert _versions((*_files(folder), selection_file)) == original
    area, winter, summer = _files(folder)
    staging = tmp_path / "wissel.gpkg"
    winter.rename(staging)
    summer.rename(winter)
    staging.rename(summer)
    assert drainage_results.read_selection(folder)["resultaten"] == [
        area.relative_to(folder).as_posix()
    ]


@pytest.mark.parametrize("route", ["start", "export"])
def test_gevalideerde_waterverdeling_kan_niet_wijzigen_bij_verkrijgen_slot(
    analysis_run, monkeypatch, tmp_path, route
):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    previous = _versions(_files(folder))
    queued = _prepare(app, form, launcher)
    source = folder / "waterverdeling.gpkg"
    snapshot_directory = None
    if route == "export":
        app.dialogs.save.return_value = tmp_path / "later.ps1"
        exported = drainage_design.dispatch(app, "export-run", form)
        snapshot = Path(exported["snapshot"])
        content = snapshot.read_bytes()
        values = read_form(snapshot)
        source = Path(values["run"]["source"])
        queued = (
            content,
            hashlib.sha256(content).hexdigest(),
            run_execution._input_digest(values),
            app.project,
        )
        snapshot_directory = snapshot.parent

    changed = tmp_path / "andere-waterverdeling.gpkg"
    form["run"]["points"][0]["vals"]["winter"]["v"] = 60.0
    drainage_design._write_distribution(changed, form["run"])

    @contextmanager
    def replace_bound_input(directory):
        with production_lock(directory):
            changed.replace(source)
            yield

    monkeypatch.setattr("waterlagen._run_lock.production_lock", replace_bound_input)
    plan = Mock(side_effect=AssertionError("Er mag nog geen plan worden gemaakt."))
    monkeypatch.setattr(run_execution, "_analysis_steps", plan)
    with pytest.raises(ValueError, match="gewijzigd|wijkt af"):
        run_execution.execute(*queued, snapshot_directory=snapshot_directory)
    plan.assert_not_called()
    assert _versions(_files(folder)) == previous


def test_vreemde_runmap_krijgt_geen_statusbestand(analysis_run):
    app, form, launcher, folder = analysis_run
    queued = _prepare(app, form, launcher)
    config = folder / "run.toml"
    content = config.read_text(encoding="utf-8").replace(
        'name = "proef"', 'name = "vreemd"'
    )
    config.write_text(content, encoding="utf-8")
    previous = sorted(folder.iterdir())
    with pytest.raises(ValueError, match="andere run"):
        run_execution.execute(*queued)
    assert sorted(folder.iterdir()) == previous
    assert not (folder / drainage_results.SELECTION_FILE).exists()


def test_uitvoering_hasht_model_opnieuw_na_statuscontrole(analysis_run):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    queued = _prepare(app, form, launcher)
    assert drainage_results.read_selection(folder)["status"] == "voltooid"
    previous = _versions(_files(folder))
    model = Path(form["run"]["basis"])
    stamp = model.stat()
    with model.open("r+b") as stream:
        stream.seek(-1, os.SEEK_END)
        changed = bytes([stream.read(1)[0] ^ 1])
        stream.seek(-1, os.SEEK_END)
        stream.write(changed)
    os.utime(model, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert model.stat().st_size == stamp.st_size
    assert model.stat().st_mtime_ns == stamp.st_mtime_ns
    with pytest.raises(ValueError, match="inhoud.*gewijzigd"):
        run_execution.execute(*queued)
    assert _versions(_files(folder)) == previous


def test_rekenstap_leest_de_getoetste_waterverdeling(
    analysis_run, monkeypatch, tmp_path
):
    app, form, launcher, folder = analysis_run
    queued = _prepare(app, form, launcher)
    original = folder / "waterverdeling.gpkg"
    original_bytes = original.read_bytes()
    form["run"]["points"][0]["vals"]["winter"]["v"] = 60.0
    changed = tmp_path / "tijdelijke-wijziging.gpkg"
    drainage_design._write_distribution(changed, form["run"])
    real_step = drainage_results._run_step

    def temporarily_replace_source(step, log):
        source = Path(step[step.index("--waterverdeling") + 1])
        assert source != original
        original.write_bytes(changed.read_bytes())
        try:
            assert source.read_bytes() == original_bytes
            real_step(step, log)
        finally:
            original.write_bytes(original_bytes)

    monkeypatch.setattr(drainage_results, "_run_step", temporarily_replace_source)
    run_execution.execute(*queued)
    assert drainage_results.read_selection(folder)["status"] == "voltooid"
    for path in _files(folder):
        metadata = gpd.read_file(path, layer="scenario")
        assert metadata["waterverdeling"].item() == str(original)
