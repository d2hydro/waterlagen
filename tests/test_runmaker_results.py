"""Toets eigendom, selectief hergebruik en herstel van Runmaker-resultaten."""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from io import StringIO
from pathlib import Path
from threading import Event
from unittest.mock import Mock
from xml.etree import ElementTree
from zipfile import ZipFile

import geopandas as gpd
import numpy as np
import pytest
import rasterio
import tomllib
from pyproj import Transformer
from rasterio.transform import from_origin
from shapely.geometry import Point
from test_afwateringseenheden_watersysteem import standalone_model as standalone_model
from waterlagen._run_lock import production_lock

from tools.runscript_maken import (
    drainage_design,
    drainage_project,
    drainage_results,
    run_execution,
)
from tools.runscript_maken.analysis_console import analysis_timer, work_progress
from tools.runscript_maken.browser_app import RunApplication
from tools.runscript_maken.drainage_runfile import encode_form, encode_run, read_form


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
        "discharge": {},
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


def test_openen_en_volgen_tijdens_analyse_leest_geen_resultaatlagen(
    analysis_run, monkeypatch
):
    app, form, launcher, folder = analysis_run
    _prepare(app, form, launcher)
    config = {"path": str(folder / "run.toml")}
    state = {
        "format": 1,
        "run": "test",
        "status": "bezig",
        "revisie": "abc",
        "resultaten": ["eerder.gpkg"],
    }
    (folder / "kaartselectie.json").write_text(json.dumps(state), encoding="utf-8")
    checked = Mock(return_value={"status": "mislukt"})
    monkeypatch.setattr(drainage_design, "read_selection", checked)
    expected = {"status": "bezig", "revisie": "abc"}
    with drainage_design.production_lock(folder):
        opened = drainage_design.dispatch(
            app, "open-run", config | {"defer_results": True}
        )
        assert opened["analysis_progress"] == expected
        assert (
            drainage_design.dispatch(app, "analysis-progress", config | {"poll": True})
            == expected
        )
        checked.assert_not_called()
    # Na een onderbreking is het slot weg. Dan is wel een echte controle nodig.
    progress = drainage_design.dispatch(
        app, "analysis-progress", config | {"poll": True}
    )
    assert progress["status"] == "mislukt"
    checked.assert_called_once()
    assert checked.call_args.args == (folder,)
    assert callable(checked.call_args.kwargs["read_model_digest"])


def test_openen_controleert_opgeslagen_resultaten_apart(analysis_run, monkeypatch):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    config = {"path": str(folder / "run.toml")}
    expected = drainage_results.read_selection(folder)
    assert expected["status"] == "voltooid"
    area = _files(folder)[0]
    with closing(sqlite3.connect(area)) as db:
        assert ("idx_afvoergebied_doel_id",) in db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        ).fetchall()
    name = area.relative_to(folder).as_posix()
    assert expected["vingerafdrukken"][name]["stamp"] == drainage_results.result_stamp(
        area
    )
    with monkeypatch.context() as patch:

        def te_vroeg(*args):
            pytest.fail("De resultaten blokkeren het openen van de run.")

        patch.setattr(drainage_design, "read_selection", te_vroeg)
        opened = drainage_design.dispatch(
            app, "open-run", config | {"defer_results": True}
        )
        assert opened["analysis_progress"] == {"status": "controleren"}
        assert opened["run"]["basis_sha256"]
    assert drainage_design.dispatch(app, "analysis-progress", config) == expected

    # Een ontbrekend resultaat wordt pas bij de inhoudscontrole gedetecteerd.
    (folder / expected["resultaten"][0]).unlink()
    opened = drainage_design.dispatch(app, "open-run", config | {"defer_results": True})
    assert opened["analysis_progress"] == {"status": "controleren"}
    assert (
        drainage_design.dispatch(app, "analysis-progress", config)["status"]
        == "gewijzigd"
    )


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
    project = folder / "proef - Scenarioresultaten.qgz"
    cache = folder / "QGIS_hulplagen" / "rasters"

    run_execution.execute(*_prepare(app, form, launcher))
    first_source = _qgis_raster_source(project)
    assert not Path(first_source).is_absolute()
    original = folder / first_source
    assert set(cache.iterdir()) == {original}
    assert not list(folder.glob("kaartlagen-*"))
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
    assert not list(folder.rglob("raster-*"))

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
    # Ook bestaande runs met een oud, los QGIS-label behouden hun projectnaam.
    form["run"]["label"] = "Winter & eigen punten"
    run_execution.execute(*_prepare(app, form, launcher))
    paths = _files(folder)
    initial = _versions(paths)
    project = folder / "Winter & eigen punten - Scenarioresultaten.qgz"
    original = project.read_bytes()
    copied = folder / "handmatige-kopie.qgz"
    copied.write_bytes(original)
    assert _qgis_groups(project) >= {
        "Afwateringsgebieden",
        "01 Afvoerkaarten",
        "04 Invoer waterverdeling",
    }
    drainage_design.dispatch(app, "save-run", form)
    assert project.read_bytes() == original
    for scenario in form["run"]["scenarios"]:
        scenario["available"] = False
    drainage_design.dispatch(app, "save-run", form)
    assert project.read_bytes() == original
    run_execution.execute(*_prepare(app, form, launcher))
    assert _versions(paths) == initial
    assert _qgis_groups(project) >= {"01 Afwatering"}
    assert not _qgis_groups(project) & {"Afwateringsgebieden", "01 Afvoerkaarten"}
    assert copied.read_bytes() == original

    form["run"]["scenarios"][0]["available"] = True
    form["run"]["label"] = "Nieuwe naam"
    with pytest.raises(ValueError, match="naam staat vast"):
        drainage_design.dispatch(app, "save-run", form)
    assert not (folder / "Nieuwe naam - Scenarioresultaten.qgz").exists()
    assert _qgis_groups(project) >= {"01 Afwatering"}
    form["run"]["label"] = "Winter & eigen punten"
    run_execution.execute(*_prepare(app, form, launcher))
    assert _versions(paths) == initial
    # De gebiedsgroep toont de scenarionaam. De setnaam staat in het bronpad.
    assert _qgis_groups(project) >= {"Afwateringsgebieden", "Winter", "winter"}
    assert any(
        "eigen.gpkg" in (source.text or "")
        for source in _qgis_xml(project).iter("datasource")
    )
    assert "zomer" not in _qgis_groups(project)
    assert copied.read_bytes() == original

    form["run"]["analyses"]["sets"].clear()
    run_execution.execute(*_prepare(app, form, launcher))
    assert "Afwateringsgebieden" not in _qgis_groups(project)
    assert "winter" in _qgis_groups(project)
    assert _versions(paths) == initial

    def failed_qgis(*_args, **_kwargs):
        assert not project.exists()
        raise RuntimeError("PyQGIS-proeffout")

    with monkeypatch.context() as patch:
        patch.setattr(drainage_project, "create_run_project", failed_qgis)
        run_execution.execute(*_prepare(app, form, launcher))
        assert drainage_results.read_selection(folder)["status"] == "voltooid"
        assert "PyQGIS-proeffout" in (folder / "analyse.log").read_text(
            encoding="utf-8"
        )
        assert not project.exists()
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


def test_run_uit_andere_map_hergebruikt_model_bij_gewoon_opslaan(
    analysis_run, tmp_path, monkeypatch
):
    app, form, launcher, folder = analysis_run
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "voorkeuren"))
    store = Mock(processed_data_dir=tmp_path / "actief")
    monkeypatch.setattr(drainage_design, "DataStore", lambda: store)
    source = drainage_design.dispatch(app, "save-run", form)
    config = Path(source["run_file"])
    original = {p: p.read_bytes() for p in folder.iterdir() if p.is_file()}
    app.dialogs.open.return_value = config
    opened = drainage_design.dispatch(app, "open-run", {})
    run = opened["run"]
    assert opened["imported_from"] == str(config)
    assert "run_file" not in run and "run_directory" not in run
    assert "output_root" not in opened["production"]
    assert not run["name_locked"] and not run["basis_local"]
    assert not run["wvOwned"]
    # Gewoon opslaan, zonder save_as, met de actieve datastore.
    saved = drainage_design.dispatch(
        app, "save-run", {"run": run, "production": {}, "when": "analyse"}
    )
    target = store.processed_data_dir / "afwateringseenheden/testgebied/proef/run.toml"
    assert Path(saved["run_file"]) == target
    local = read_form(target)
    assert local["run"]["basis"] == form["run"]["basis"]
    assert local["run"]["basis_sha256"] == source["basis_sha256"]
    assert (target.parent / "waterverdeling.gpkg").is_file()
    assert {p: p.read_bytes() for p in folder.iterdir() if p.is_file()} == original
    reopened = drainage_design.dispatch(app, "open-run", {"path": str(target)})
    assert reopened["run"]["basis_source_name"] == "proef"
    assert "imported_from" not in reopened
    assert reopened["when"] == "analyse"
    with pytest.raises(ValueError, match="bestaat al"):
        drainage_design.dispatch(
            app, "save-run", {"run": run, "production": {}, "when": "analyse"}
        )
    launcher.assert_not_called()


def test_twee_runmappen_overdragen_en_opnieuw_rekenen(
    analysis_run, tmp_path, monkeypatch
):
    app, form, launcher, folder = analysis_run
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "voorkeuren"))
    old_root = Path(form["production"]["output_root"])
    store = Mock(processed_data_dir=old_root)
    monkeypatch.setattr(drainage_design, "DataStore", lambda: store)
    own = folder.with_name("eigen")
    own.mkdir(parents=True)
    model = own / "afwateringseenheden.gpkg"
    shutil.copyfile(form["run"]["basis"], model)
    digest = drainage_design.model_checksum(model)
    form["run"]["analyses"]["sets"][0].update(
        source="alle-stuwen", path=None, layer=None
    )
    form["run"].update(basis=str(own), basis_sha256=digest, basis_scope="testgebied")
    config = own / "run.toml"
    # Oude run met absolute paden. Pas Opslaan mag die omzetten.
    legacy = encode_form(
        form
        | {
            "datastore": str(old_root),
            "run": form["run"] | {"name": "eigen", "basis_local": True},
        },
        metadata={
            "run_owner": "eerste",
            "name_locked": True,
            "basis_result": str(own),
            "basis_production": form["production"],
        },
    )
    config.write_bytes(legacy)
    opened = drainage_design.dispatch(app, "open-run", {"path": str(config)})
    assert opened["run"]["basis"] == str(own)
    assert opened["run"]["name_locked"]
    assert config.read_bytes() == legacy
    drainage_design.dispatch(app, "save-run", opened)
    raw = tomllib.loads(config.read_text(encoding="utf-8"))
    assert raw["run"]["basis"] == raw["metadata"]["basis_result"] == "."
    assert "datastore" not in raw
    assert raw["production"]["output_root"] == os.path.relpath(old_root, own)
    assert (
        raw["metadata"]["basis_production"]["output_root"]
        == raw["production"]["output_root"]
    )
    run_execution.execute(
        *_prepare(
            app,
            drainage_design.dispatch(app, "open-run", {"path": str(config)}),
            launcher,
        )
    )
    form["run"].update(basis_source_name="eigen", basis_local=False)
    run_execution.execute(*_prepare(app, form, launcher))
    raw = tomllib.loads((folder / "run.toml").read_text(encoding="utf-8"))
    assert raw["run"]["basis"] == os.path.join("..", "eigen")
    assert all(path.is_file() for run in (own, folder) for path in _files(run))

    new_root = tmp_path / "ontvangen"
    shutil.copytree(old_root, new_root)
    store.processed_data_dir = new_root
    copied = new_root / folder.relative_to(old_root)
    source = copied.with_name("eigen")
    assert read_form(copied / "run.toml")["run"]["basis"] == str(source)
    old_root.rename(tmp_path / "oude-locatie-buiten-bereik")
    for directory in (source, copied):
        app.dialogs.open.return_value = directory / "run.toml"
        imported = drainage_design.dispatch(app, "open-run", {})
        run = imported["run"]
        assert "basisError" not in run
        assert run["basis"] == str(source) and run["basis_sha256"] == digest
        assert Path(run["source"]) == directory / "waterverdeling.gpkg"
        # Reken een andere belasting door, zodat er geen bestaand resultaat wordt getoond.
        run["name"] += "-nieuw"
        run["scenarios"][0]["load"]["mmd"] = 3
        imported["production"]["output_root"] = str(new_root)
        run_execution.execute(*_prepare(app, imported, launcher))
        assert all(path.is_file() for path in _files(directory.with_name(run["name"])))
    assert drainage_design.model_checksum(source) == digest
    app.dialogs.open.return_value = copied / "run.toml"
    # Een losse kopie vlak naast de TOML mag de ontbrekende run niet vervangen.
    shutil.copyfile(source / model.name, copied / model.name)
    source.rename(source.with_name("elders"))
    missing = drainage_design.dispatch(app, "open-run", {})
    assert (
        missing["run"]["basisError"]
        == "De afwateringseenheden komen uit run eigen. Die map is niet gevonden."
    )
    assert missing["missing_basis_directory"] == str(source)
    source.with_name("elders").rename(source)
    with (source / model.name).open("ab") as stream:
        stream.write(b"gewijzigd")
    wrong = drainage_design.dispatch(app, "open-run", {})
    assert (
        "inhoud" in wrong["run"]["basisError"]
        and "gewijzigd" in wrong["run"]["basisError"]
    )


@pytest.mark.skipif(os.name != "nt", reason="Twee Windows-stations")
def test_verwijzing_naar_andere_schijf_blijft_absoluut(tmp_path):
    other = "D:" if tmp_path.drive.upper() != "D:" else "C:"
    location = str(Path(other + os.sep) / "andere-run")
    values = {"run": {"name": "proef", "basis": location}, "production": {}}
    data = encode_run(tmp_path, values, {"basis_result": location})
    raw = tomllib.loads(data.decode())
    assert raw["run"]["basis"] == raw["metadata"]["basis_result"] == location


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
            pytest.raises(
                drainage_results.OpenPackageError, match="winter.gpkg is in gebruik"
            ),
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
    with pytest.raises(ValueError, match="bestaat al in dit gebied"):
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
    assert saved["run"]["basis_sha256"] == drainage_results.model_checksum(model)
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
    with pytest.raises(ValueError, match="naam staat vast"):
        drainage_design.dispatch(app, "save-run", form)
    assert _versions((*_files(folder), selection_file)) == original
    del form["run"]["label"]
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
    assert status["bijwerken"] == []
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


@pytest.mark.parametrize("confirm", [False, True])
def test_afvoerwaarschuwingen_kort_in_terminal_volledig_in_log(
    monkeypatch, capsys, confirm
):
    details = [
        "Waarschuwing: Segment 1. Gelijke verdeling aangenomen (50/50).\n",
        "Waarschuwing: Segment 2. Kortste routes bij meerdere lusuitgangen.\n",
        "Waarschuwing: Segment 3. Lustak eindigt zonder bekende bestemming.\n",
        "Waarschuwing: Er ontbreekt een rasterwaarde.\n",
    ]
    prompt = "Doorgaan en de afvoerkaart opslaan? [j/N]\n"
    lines = details[:1] * 690 + details[1:2] * 8 + details[2:3] * 9 + details[3:]
    if confirm:
        lines.append(prompt)

    @contextmanager
    def popen(*args, **kwargs):
        yield Mock(stdout=iter(lines), wait=Mock(return_value=0))

    monkeypatch.setattr(subprocess, "Popen", popen)
    log = StringIO()
    drainage_results._run_step(
        ["afvoerkaart"], drainage_results._StepLog(log, {}, "digest", None)
    )
    screen = capsys.readouterr().out
    assert "690 × gelijke verdeling" in screen
    assert "8 × kortste routes" in screen
    assert "9 × lustakken" in screen
    assert "Er ontbreekt een rasterwaarde." in screen
    assert "analyse.log" in screen
    assert len(screen.splitlines()) <= 4
    assert screen.endswith(prompt) == confirm
    assert log.getvalue() == "".join(lines)


@pytest.mark.parametrize(
    "error",
    [
        "Could not add feature: database or disk is full",
        "OSError: [Errno 28] No space left on device",
        "OSError: [WinError 112] There is not enough space on the disk",
        "GDAL: No space left on device",
        "Ongeldige geometrie",
    ],
)
def test_analysefout_toont_korte_melding_en_bewaart_ruw_log(
    tmp_path, monkeypatch, error
):
    launcher = r"D:\Waterlagen\run-maken-afwateringseenheden.bat"
    lines = [
        "INFO [alles open] 2000/2043 doelen verwerkt.\n",
        f"ERROR [alles open] {error} {launcher}\n",
        "INFO GeoPackage afgesloten.\n",
    ]

    @contextmanager
    def popen(*args, **kwargs):
        yield Mock(stdout=iter(lines), wait=Mock(return_value=1))

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(drainage_results, "_free_space", lambda _: 3_500_000_000)
    monkeypatch.setattr(drainage_results, "_disk_description", lambda _: "schijf D:")
    target = tmp_path / "alle_stuwen-alles_open.gpkg"
    with closing(sqlite3.connect(target)) as db:
        db.execute("CREATE TABLE proef (q REAL)")
        db.commit()
    stamp = drainage_results.result_stamp(target)
    log = StringIO()
    step_log = drainage_results._StepLog(
        log,
        {},
        "digest",
        None,
        label="Afwateringsgebieden · Alles open",
        target=target,
        needed=6_000_000_000,
        previous={target: stamp},
    )
    with pytest.raises(drainage_results._AnalysisStepFailure) as found:
        drainage_results._run_step(["bovenstrooms"], step_log)
    message = str(found.value)
    if error == "Ongeldige geometrie":
        assert message == error
    else:
        assert (
            "Afwateringsgebieden · Alles open niet opgeslagen. Schijf D: was vol."
            in message
        )
        assert "6 GB" in message and "3,5 GB vrij" in message
        assert "Maak ruimte vrij en kies opnieuw Starten." in message
        assert "De vorige resultaten zijn bewaard." in message
        with closing(sqlite3.connect(target)) as db:
            db.execute("INSERT INTO proef VALUES (1)")
            db.commit()
        assert "vorige resultaten" not in str(
            drainage_results._analysis_failure(step_log, error)
        )
    assert "INFO" not in message and launcher not in message
    assert log.getvalue() == "".join(lines)


def test_analysefout_behoudt_tijdstip_en_leest_ruimte_opnieuw(
    analysis_run, monkeypatch
):
    app, form, launcher, folder = analysis_run
    _prepare(app, form, launcher)
    config = folder / "run.toml"
    revision = drainage_results.status_checksum(config)
    owner = read_form(config)["metadata"]["run_owner"]
    error = drainage_results._AnalysisStepFailure(
        "Schijf D: was vol.", disk_needed=6_000_000_000
    )
    drainage_results.record_planning_failure(
        folder, owner, revision, form["run"]["basis_sha256"], error
    )
    plan = folder / drainage_results.SELECTION_FILE
    failed = json.loads(plan.read_text(encoding="utf-8"))
    assert failed["mislukt_om"]
    monkeypatch.setattr(drainage_results, "_free_space", lambda _: 30_000_000_000)
    progress = drainage_results.read_selection(folder)
    assert progress["mislukt_om"] == failed["mislukt_om"]
    assert progress["schijfruimte_nu"] == "30 GB"
    monkeypatch.setattr(drainage_results, "_free_space", lambda _: 1_000_000_000)
    assert "schijfruimte_nu" not in drainage_results.read_selection(folder)
    del failed["mislukt_om"]
    del failed["schijfruimte_nodig"]
    failed["fout"] = (
        "alle_stuwen-alles_open.gpkg: INFO [voorbereiding] 1700/2043 doelen verwerkt. "
        "INFO [voorbereiding] 1800/2043 doelen verwerkt. INFO [voorbereiding] 1900/2043 doelen verwerkt. "
        "INFO [voorbereiding] 2000/2043 doelen verwerkt. ERROR [voorbereiding] Analyse gestopt: "
        "Could not add feature to layer at index 107: failed to execute insert : database or disk is full"
    )
    plan.write_text(json.dumps(failed), encoding="utf-8")
    before = plan.read_bytes()
    monkeypatch.setattr(drainage_results, "_free_space", lambda _: 31_000_000_000)
    reopened = drainage_results.read_selection(folder)
    assert "INFO" not in reopened["fout"]
    assert "was vol" in reopened["fout"]
    assert reopened["schijfruimte_nu"] == "31 GB"
    assert plan.read_bytes() == before
    os.utime(plan, (1700000000, 1700000000))
    assert (
        drainage_results.datetime.fromisoformat(
            drainage_results.read_selection(folder)["mislukt_om"]
        ).timestamp()
        == 1700000000
    )


def test_opgeslagen_onbekende_fout_toont_alleen_error():
    raw = r"set.gpkg: INFO [voorbereiding] 1700/2043 doelen verwerkt. ERROR [zomer] Ongeldige geometrie. D:\Waterlagen\run-maken-afwateringseenheden.bat INFO [zomer] Berekening gestopt."
    assert drainage_results._saved_error_message(raw) == "Ongeldige geometrie."


def test_runnen_waarschuwt_bij_lage_schijfruimte(analysis_run, monkeypatch):
    app, form, launcher, folder = analysis_run
    monkeypatch.setattr(shutil, "disk_usage", lambda _: Mock(free=100_000_000))
    checked = drainage_design.dispatch(
        app, "preview", form | {"managed": True, "review_links": True}
    )
    warning = checked["replacements"]["schijfruimte_waarschuwing"]
    assert "100 MB vrij" in warning and "GB nodig" in warning
    _prepare(app, form, launcher)
    assert launcher.called and (folder / "run.toml").is_file()


def test_modelwijziging_blijft_zichtbaar_tot_herberekenen(analysis_run, monkeypatch):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    config = folder / "run.toml"
    original = form["run"]["basis_sha256"]
    model = Path(form["run"]["basis"])
    with closing(sqlite3.connect(model)) as db:
        db.execute("UPDATE metadata SET softwareversie='andere versie'")
        db.commit()
    reopened = drainage_design.dispatch(app, "open-run", {"path": str(config)})["run"]
    actual = reopened["basis_sha256"]
    assert actual != original
    assert reopened["previous_model_sha256"] == original
    assert not reopened.get("basisError")
    assert drainage_results.read_selection(folder)["status"] == "gewijzigd"
    request = form | {"run": reopened}
    saved = drainage_design.dispatch(app, "save-run", request)
    assert saved["basis_sha256"] == read_form(config)["run"]["basis_sha256"] == original
    queued = _prepare(app, request, launcher)
    unchanged = _versions(_files(folder))
    with monkeypatch.context() as patch:
        patch.setattr(
            drainage_results, "_run_step", Mock(side_effect=ValueError("Proeffout"))
        )
        with pytest.raises(ValueError, match="Proeffout"):
            run_execution.execute(*queued)
    failed = drainage_results.read_selection(folder)
    assert failed["status"] == "mislukt" and failed["vorig_model_sha256"] == original
    assert _versions(_files(folder)) == unchanged
    run_execution.execute(*queued)
    assert read_form(config)["run"]["basis_sha256"] == actual
    finished = drainage_results.read_selection(folder)
    assert finished["status"] == "voltooid" and "vorig_model_sha256" not in finished


def test_gewone_herberekening_behoudt_klant_zip(tmp_path, monkeypatch):
    form = {"run": {"name": "proef"}, "metadata": {"run_owner": "run-eigenaar"}}
    kaart = tmp_path / "proef - Scenarioresultaten.qgz"
    basiskaart = tmp_path / "proef - Afwateringseenheden.qgz"
    levering = tmp_path / "proef - Scenarioresultaten.zip"
    oud_project = tmp_path / "proef.qgz"
    oude_levering = tmp_path / "proef.zip"
    kaart.write_bytes(b"kaart")
    oud_project.write_bytes(b"oude kaart")
    oude_levering.write_bytes(b"oude levering")
    basiskaart.write_bytes(b"basiskaart")
    levering.write_bytes(b"levering")
    monkeypatch.setattr(drainage_project, "_project_owner", lambda _: "run-eigenaar")
    drainage_project.discard_run_project(tmp_path, form)
    assert not kaart.exists()
    assert basiskaart.read_bytes() == b"basiskaart"
    assert not oud_project.exists()
    assert oude_levering.read_bytes() == b"oude levering"
    assert levering.read_bytes() == b"levering"
    kaart.write_bytes(b"vorige scenarioresultaten")
    drainage_project.discard_run_project(tmp_path, form, analyses=False)
    assert not basiskaart.exists() and not kaart.exists()
    assert levering.exists()
    drainage_project.discard_run_project(tmp_path, form, transfer=True)
    assert not levering.exists()


def test_analyse_timer_verversing_zonder_subprocesuitvoer(monkeypatch):
    class Terminal(StringIO):
        def isatty(self) -> bool:
            return True

    terminal = Terminal()
    monkeypatch.setattr(sys, "stdout", terminal)
    with analysis_timer() as console:
        console.phase("Stationaire afvoer · Zomer")
        refresh = console.progress.refresh
        refreshed = Event()

        def observe_refresh():
            refresh()
            line = terminal.getvalue().rpartition("\r")[2]
            if "verstreken" in line and "00:00 verstreken" not in line:
                refreshed.set()

        monkeypatch.setattr(console.progress, "refresh", observe_refresh)
        assert refreshed.wait(4)
    assert "Stationaire afvoer · Zomer" in terminal.getvalue()


def test_analyse_schat_resterend_na_twee_werkmetingen():
    label, first = work_progress("200/1000 doelen verwerkt.", 10.0, None)
    assert label == "200/1000 doelen"
    label, _ = work_progress("400/1000 doelen verwerkt.", 15.0, first)
    assert label == "400/1000 doelen · nog ca. 0:00:15"
    label, _ = work_progress("1000/1000 doelen verwerkt.", 30.0, first)
    assert label == "1000/1000 doelen"


def test_analyse_venster_toont_fasen_en_bewaart_technische_details(monkeypatch):
    lines = [
        "INFO [voorbereiding] Bereken gebieden voor 1000 doelen met maximaal 4 rekenthreads.\n",
        "INFO [voorbereiding] 200/1000 doelen verwerkt.\n",
        "INFO [voorbereiding] Technische uitvoerlocatie.\n",
        "WARNING [voorbereiding] Controleer een aansluiting.\n",
    ]

    @contextmanager
    def popen(*args, **kwargs):
        yield Mock(stdout=iter(lines), wait=Mock(return_value=0))

    monkeypatch.setattr(subprocess, "Popen", popen)
    log = StringIO()
    console = Mock(live=True)
    drainage_results._run_step(
        ["bovenstrooms"],
        drainage_results._StepLog(
            log,
            {},
            "digest",
            None,
            console=console,
            label="Afwateringsgebieden · Zomer",
        ),
    )
    console.phase.assert_any_call(
        "Afwateringsgebieden · Zomer · Afwateringsdoelen verwerken"
    )
    console.phase.assert_any_call("Afwateringsgebieden · Zomer · 200/1000 doelen")
    console.message.assert_called_once_with(lines[-1])
    assert log.getvalue() == "".join(lines)


def test_model_open_in_qgis_blijft_bruikbaar_en_wal_wijziging_telt(analysis_run):
    app, form, launcher, folder = analysis_run
    model = Path(form["run"]["basis"])
    form["run"]["discharge"]["zip"] = True
    args = _prepare(app, form, launcher)
    digest = form["run"]["basis_sha256"]
    # QGIS houdt de schrijfverbinding in een eigen proces. Op POSIX kan
    # sluiten van een andere descriptor in hetzelfde proces de locks vrijgeven.
    editor = """
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
db.execute("PRAGMA wal_autocheckpoint=0")
db.execute("CREATE TABLE IF NOT EXISTS layer_styles (fid INTEGER PRIMARY KEY, stijl TEXT)")
db.execute("PRAGMA user_version=10400")
db.commit()
print("open", flush=True)
if sys.stdin.readline():
    assert db.execute("DELETE FROM hydroobject_segment WHERE fid=1").rowcount == 1
    print("bewerkt", flush=True)
    if sys.stdin.readline():
        db.commit()
        print("opgeslagen", flush=True)
        sys.stdin.readline()
db.close()
"""
    with subprocess.Popen(
        [sys.executable, "-c", editor, str(model)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        assert process.stdout.readline().strip() == "open"
        assert Path(f"{model}-wal").stat().st_size > 0
        assert drainage_design._check_bound_model(form["run"], model) == digest
        run_execution.execute(*args)
        assert drainage_results.read_selection(folder)["status"] == "voltooid"
        assert all(path.is_file() for path in _files(folder))
        with ZipFile(folder / "proef - Scenarioresultaten.zip") as archive:
            (member,) = [
                name for name in archive.namelist() if name.endswith("/" + model.name)
            ]
            assert not any(
                name.endswith(("-wal", "-shm")) for name in archive.namelist()
            )
            copy = archive.extract(member, folder / "testkopie")
            assert drainage_results.model_checksum(Path(copy)) == digest
        print("bewerk", file=process.stdin, flush=True)
        assert process.stdout.readline().strip() == "bewerkt"
        # Nog niet opgeslagen bewerkingen blijven buiten de berekening.
        assert drainage_results.model_checksum(model) == digest
        print("bewaar", file=process.stdin, flush=True)
        assert process.stdout.readline().strip() == "opgeslagen"
        assert Path(f"{model}-wal").stat().st_size > 0
        assert drainage_results.model_checksum(model) != digest
        with pytest.raises(ValueError, match="inhoud.*gewijzigd"):
            drainage_design._check_bound_model(form["run"], model)
        assert drainage_results.read_selection(folder)["status"] == "gewijzigd"


def test_oude_modelcontrole_na_wissel_sqlite_modus(tmp_path, request):
    from afwateringseenheden import runmaker_package as identity

    model = request.getfixturevalue("standalone_model")
    before = hashlib.sha256(model.read_bytes()).hexdigest()
    run = {"basis": str(model), "basis_sha256": before}
    target = tmp_path / "analyse"
    target.mkdir()
    with closing(sqlite3.connect(model)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        db.execute("SELECT COUNT(*) FROM hydroobject_segment").fetchone()
        assert Path(f"{model}-wal").exists()
        assert hashlib.sha256(model.read_bytes()).hexdigest() != before
        identity._VERIFIED.clear()
        assert drainage_design._check_bound_model(run, model) == before
        run_execution._capture_sources({"run": run}, target, before, None)
        assert (
            drainage_results.model_checksum(
                target / "model" / model.name, expected=before
            )
            == before
        )
        db.execute("DELETE FROM hydroobject_segment WHERE fid=1")
        db.commit()
        identity._VERIFIED.clear()
        with pytest.raises(ValueError, match="inhoud.*gewijzigd"):
            drainage_design._check_bound_model(run, model)


def test_modelcontrole_negeert_stijl_en_vacuum_maar_geen_geometrie(tmp_path):
    model = tmp_path / "afwateringseenheden.gpkg"
    with closing(sqlite3.connect(model)) as db:
        db.execute(
            "CREATE TABLE afvoergebiedaanvoergebied(fid INTEGER PRIMARY KEY,geom BLOB)"
        )
        db.execute("INSERT INTO afvoergebiedaanvoergebied VALUES (1, X'4321')")
        db.commit()
        original = drainage_results.model_checksum(model)
        db.execute("CREATE TABLE layer_styles(naam TEXT)")
        db.execute("INSERT INTO layer_styles VALUES ('andere kleur')")
        db.commit()
        db.execute("VACUUM")
        assert drainage_results.model_checksum(model) == original
        db.execute("UPDATE afvoergebiedaanvoergebied SET geom=X'1234'")
        db.commit()
        assert drainage_results.model_checksum(model) != original


def test_waterverdeling_herkent_gewijzigde_waarden_in_open_wal(tmp_path):
    source = tmp_path / "waterverdeling.gpkg"
    with closing(sqlite3.connect(source)) as db:
        db.execute("CREATE TABLE scenario(code TEXT)")
        before = drainage_results.distribution_checksum(source)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("SELECT * FROM scenario").fetchall()
        assert drainage_results.distribution_checksum(source) == before
        db.execute("INSERT INTO scenario VALUES ('winter')")
        db.commit()
        assert drainage_results.distribution_checksum(source) != before


def test_afvoerkaarten_delen_een_tijdelijke_rasterbijdrage(analysis_run, tmp_path):
    app, form, launcher, folder = analysis_run
    raster = tmp_path / "belasting.tif"
    with rasterio.open(
        raster,
        "w",
        driver="GTiff",
        width=10,
        height=10,
        count=1,
        dtype="float32",
        crs=28992,
        transform=from_origin(-5, 5, 1, 1),
    ) as target:
        target.write(np.full((10, 10), 4, dtype="float32"), 1)
    run = form["run"]
    run["analyses"]["sets"] = []
    for scenario, factor in zip(run["scenarios"], (100, 5), strict=True):
        scenario.update(
            load={"type": "kaart", "file": str(raster)}, factor=factor, calc=True
        )
    run_execution.execute(*_prepare(app, form, launcher))
    log = (folder / "analyse.log").read_text(encoding="utf8")
    assert log.count("Bereken de lokale bijdrage van het afvoerraster.") == 1
    assert log.count("Hergebruik de lokale bijdrage van het afvoerraster.") == 1
    assert not list(folder.rglob("bijdrage-*.json"))

    def total(code):
        with closing(
            sqlite3.connect(folder / "stationaire_afvoer" / f"{code}.gpkg")
        ) as db:
            return db.execute("SELECT SUM(q_lokaal_m3s) FROM debieten").fetchone()[0]

    assert total("winter") > 0
    assert total("zomer") == pytest.approx(total("winter") * 0.05)
    model = Path(run["basis"])
    original = _versions([model, _files(folder)[1]])
    run["scenarios"][1]["factor"] = 20
    saved = drainage_design.dispatch(app, "save-run", form)
    run.update(saved_at=saved["saved_at"])
    assert saved["analysis_progress"]["bijwerken"] == ["stationaire_afvoer/zomer.gpkg"]
    assert saved["analysis_progress"]["vervangingen"] == {
        "stationaire_afvoer/zomer.gpkg": {"analyse": "afvoerkaart", "scenario": "zomer"}
    }
    run_execution.execute(*_prepare(app, form, launcher))
    assert _versions([model, _files(folder)[1]]) == original
    assert total("zomer") == pytest.approx(total("winter") * 0.20)


def test_parallelle_sets_stoppen_samen_en_kunnen_opnieuw(analysis_run, monkeypatch):
    from threading import Event

    app, form, launcher, folder = analysis_run
    sets = form["run"]["analyses"]["sets"]
    sets.append(sets[0] | {"id": "set-zomer", "name": "tweede", "scenario": "zomer"})
    for scenario in form["run"]["scenarios"]:
        scenario["calc"] = False
    args = _prepare(app, form, launcher)
    monkeypatch.setattr(drainage_results, "area_workers", lambda count: (2, 4))
    real = drainage_results._run_step
    ready = Event()
    processes = []

    def interrupt(step, log):
        staged = Path(step[step.index("--uitvoer") + 1])
        assert log.batch.threads == 4
        if staged.stem == "tweede":
            assert ready.wait(10)
            staged.write_bytes(b"onvolledig")
            raise ValueError("onderbroken proef")
        with subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(20)"]
        ) as child:
            processes.append(child)
            log.batch.register(child)
            ready.set()
            child.wait(timeout=10)

    monkeypatch.setattr(drainage_results, "_run_step", interrupt)
    with pytest.raises(ValueError, match="tweede.gpkg: onderbroken proef"):
        run_execution.execute(*args)
    assert len(processes) == 1 and processes[0].returncode
    directory = folder / "afwateringsgebieden"
    assert not list(directory.iterdir())
    assert drainage_results.read_selection(folder)["status"] == "mislukt"
    monkeypatch.setattr(drainage_results, "_run_step", real)
    run_execution.execute(*_prepare(app, form, launcher))
    assert sorted(p.stem for p in directory.glob("*.gpkg")) == ["eigen", "tweede"]
    assert drainage_results.read_selection(folder)["status"] == "voltooid"
    log = (folder / "analyse.log").read_text(encoding="utf-8")
    assert "[eigen.gpkg]" in log and "[tweede.gpkg]" in log


def test_afwateringskeuzes_in_dezelfde_run(analysis_run):
    app, form, launcher, folder = analysis_run
    run = form["run"]
    model = Path(run["basis"])
    initial = _versions([model])
    analyses = run["analyses"]
    area = analyses["sets"][0]
    extra = area.copy()
    area.update(name="alle_stuwen", scenario="*", source="alle-stuwen", withLines=True)
    analyses["subareas"] = {"source": "alle-stuwen"}

    def execute():
        run_execution.execute(*_prepare(app, form, launcher))
        assert _versions([model]) == initial
        assert Path(run["run_file"]).parent == folder
        assert drainage_results.read_selection(folder)["status"] == "voltooid"

    execute()
    winter, summer = _files(folder)[1:]
    parts = folder / "afwateringsdeelgebieden" / "afwateringsdeelgebieden.gpkg"
    original = _versions([winter, summer, parts])
    target = folder / "afwateringsgebieden" / "alle_stuwen-winter.gpkg"
    area.update(name="alle_stuwen-winter", scenario="winter", withLines=False)
    execute()
    assert _versions([winter, summer, parts]) == original
    assert "waterlopen" not in set(gpd.list_layers(target).name)
    area.update(name="alle_stuwen", scenario="*", withLines=True)
    execute()
    assert "waterlopen" in set(gpd.list_layers(target).name)
    assert _versions([winter, summer, parts]) == original
    area.update(source="puntenbestand", path=extra["path"], layer="doelen")
    analyses["subareas"] = {
        "source": "puntenbestand",
        "path": extra["path"],
        "layer": "doelen",
    }
    execute()
    assert _versions([winter, summer]) == original[:2]
    assert _versions([parts]) != original[2:]


def test_open_model_hergebruikt_alleen_dezelfde_inhoud(tmp_path, monkeypatch):
    model = tmp_path / "model.gpkg"
    with closing(sqlite3.connect(model)) as db, db:
        db.execute("CREATE TABLE metadata (q REAL)")
        db.execute("INSERT INTO metadata VALUES (1)")
    app = Mock()
    identity = drainage_design.model_checksum
    reader = Mock(wraps=identity)
    monkeypatch.setattr(drainage_design, "model_checksum", reader)
    first = drainage_design._preview_model_digest(app, model, None)
    assert drainage_design._preview_model_digest(app, model, first) == first
    assert reader.call_count == 1

    with closing(sqlite3.connect(model)) as db, db:
        db.execute("UPDATE metadata SET q = 2")
    second = drainage_design._preview_model_digest(app, model, first)
    assert second != first
    assert reader.call_count == 2


def test_snelle_waarschuwingen_herhalen_de_volledige_controle(
    analysis_run, monkeypatch
):
    app, form, _, _ = analysis_run
    run = form["run"]
    path = Path(run["basis"])
    digest = drainage_design.model_checksum(path)
    original = drainage_design._review_input
    checked = []

    def trace(values, scenarios, **kwargs):
        checked.extend(scenarios)
        return original(values, scenarios, **kwargs)

    reference = drainage_design._review_model_inputs(path, run)
    assert (
        drainage_design._review_model_inputs(path, run, app=app, digest=digest)
        == reference
    )
    monkeypatch.setattr(drainage_design, "_review_input", trace)
    assert (
        drainage_design._review_model_inputs(path, run, app=app, digest=digest)
        == reference
    )
    assert checked == []

    run["points"][0]["vals"]["winter"]["v"] = 60.0
    fast = drainage_design._review_model_inputs(path, run, app=app, digest=digest)
    assert checked == ["winter"]
    assert fast == drainage_design._review_model_inputs(path, run)


def test_preview_en_starten_controleren_alleen_vervangingen(analysis_run, monkeypatch):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    run = form["run"]
    preview = form | {"managed": True, "review_links": True}
    inputs = []
    scenario_input = drainage_results._scenario_input_digest

    def trace(*args, **kwargs):
        inputs.append(args[2])
        return scenario_input(*args, **kwargs)

    monkeypatch.setattr(drainage_results, "_scenario_input_digest", trace)
    assert (
        drainage_design.dispatch(app, "preview", preview)["replacements"]["bijwerken"]
        == []
    )
    assert inputs == []

    run["points"][0]["vals"]["winter"]["v"] = 60.0
    run["wvSaved"] = False
    expected = ["stationaire_afvoer/winter.gpkg"]
    checked = drainage_design.dispatch(app, "preview", preview)
    assert checked["replacements"]["bijwerken"] == expected
    assert inputs and set(inputs) == {"winter"}
    inputs.clear()
    assert (
        drainage_design.dispatch(app, "preview", preview)["replacements"]
        == checked["replacements"]
    )
    assert inputs == []
    saved = drainage_design.dispatch(app, "save-run", form)
    run.update(saved_at=saved["saved_at"])
    assert saved["analysis_progress"]["bijwerken"] == expected
    before = {f: f.stat().st_mtime_ns for f in _files(folder)}
    args = _prepare(app, form, launcher)
    selected = drainage_results._read_selection(folder)
    original = drainage_results.check_writable_package

    def locked(path, action):
        assert path != _files(folder)[0], "De bereikbaarheid verandert niet"
        if path == _files(folder)[1]:
            raise drainage_results.OpenPackageError(
                f"winter.gpkg is in gebruik. Kies opnieuw {action}."
            )
        original(path, action)

    with monkeypatch.context() as patch:
        patch.setattr(drainage_results, "check_writable_package", locked)
        with pytest.raises(
            drainage_results.OpenPackageError, match="winter.gpkg.*Controle herhalen"
        ):
            drainage_design.dispatch(app, "preview", preview)
        with pytest.raises(drainage_results.OpenPackageError, match="winter.gpkg"):
            run_execution.execute(*args)
        assert selected == drainage_results._read_selection(folder)
    run_execution.execute(*args)
    assert [
        p.relative_to(folder).as_posix()
        for p, stamp in before.items()
        if stamp != p.stat().st_mtime_ns
    ] == expected


def test_preview_wacht_op_eigen_controle_van_hetzelfde_resultaat(
    analysis_run, monkeypatch
):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    run = form["run"]
    run["points"][0]["vals"]["winter"]["v"] = 60.0
    run["wvSaved"] = False
    target = _files(folder)[1]
    reading, allow_close, waiting = Event(), Event(), Event()
    access = drainage_results._result_access
    identity = drainage_results.package_identity
    check_package = drainage_results.check_writable_package

    @contextmanager
    def track_access(path):
        if path == target and reading.is_set() and not allow_close.is_set():
            waiting.set()
        with access(path):
            yield

    def slow_identity(path, *args, **kwargs):
        if path == target and not reading.is_set():
            with closing(
                sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            ) as db:
                db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
                reading.set()
                assert allow_close.wait(15)
        return identity(path, *args, **kwargs)

    def verify_after_reader(path, action):
        assert path != target or allow_close.is_set()
        return check_package(path, action)

    monkeypatch.setattr(drainage_results, "_result_access", track_access)
    monkeypatch.setattr(drainage_results, "package_identity", slow_identity)
    monkeypatch.setattr(drainage_results, "check_writable_package", verify_after_reader)
    with ThreadPoolExecutor(max_workers=2) as workers:
        reader = workers.submit(drainage_results._result_content, target, None, None)
        try:
            assert reading.wait(10)
            preview = workers.submit(
                drainage_design.dispatch,
                app,
                "preview",
                form | {"managed": True, "review_links": True},
            )
            assert waiting.wait(15)
            with pytest.raises(TimeoutError):
                preview.result(timeout=0.25)
        finally:
            allow_close.set()
        assert reader.result(timeout=10)
        assert preview.result(timeout=15)["replacements"]["bijwerken"] == [
            "stationaire_afvoer/winter.gpkg"
        ]


def test_aangepast_resultaat_staat_bij_vervangingen(analysis_run):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    path = _files(folder)[2]
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE aantekeningen (opmerking TEXT)")
        db.execute("INSERT INTO aantekeningen VALUES ('belangrijk')")
        db.commit()
    status = drainage_results.read_selection(folder)
    assert status["status"] == "gewijzigd"
    assert status["bijwerken"] == ["stationaire_afvoer/zomer.gpkg"]


def test_gewijzigde_passage_vervangt_afvoerkaart(analysis_run):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    run = form["run"]
    point = run["points"][0]
    with closing(sqlite3.connect(_files(folder)[1])) as db:
        edge = db.execute(
            "SELECT segment_id, naar_segment FROM koppelingen_waterverdeling WHERE code='S1'"
        ).fetchone()
    assert edge and all(edge)
    point["passage"] = list(edge)
    run["wvSaved"] = False
    saved = drainage_design.dispatch(app, "save-run", form)
    run.update(saved_at=saved["saved_at"])
    path = _files(folder)[1]
    assert (
        path.relative_to(folder).as_posix() in saved["analysis_progress"]["bijwerken"]
    )
    before = path.stat().st_mtime_ns
    run_execution.execute(*_prepare(app, form, launcher))
    assert path.stat().st_mtime_ns != before
    assert drainage_results.read_selection(folder)["status"] == "voltooid"


def test_sluitroute_en_uit_tellen_mee_bij_hergebruik(analysis_run, tmp_path):
    _, form, _, _ = analysis_run
    run = form["run"]
    point = run["points"][0]
    point["klass"] = "inlaat"

    def identity(name, scenario):
        path = tmp_path / f"{name}.gpkg"
        drainage_design._write_distribution(path, run)
        return drainage_results._distribution_identity(path, scenario, fish=False)

    closed = identity("voor", "inlaten_dicht")
    winter = identity("winter", "winter")
    point["sluitroute"] = {"van": "a", "naar": "b"}
    assert identity("na", "inlaten_dicht") != closed
    assert identity("zelfde", "winter") == winter
    del point["sluitroute"]
    point["uit"] = True
    assert identity("uit", "inlaten_dicht") != closed


def test_oude_kaartselectie_krijgt_stempels_en_blijft_actueel(
    analysis_run, monkeypatch
):
    app, form, launcher, folder = analysis_run
    run_execution.execute(*_prepare(app, form, launcher))
    saved = drainage_results._read_selection(folder)
    assert len(saved.pop("vingerafdrukken")) == 3
    drainage_results._write_selection(folder, saved)
    package_identity = Mock(wraps=drainage_results.package_identity)
    monkeypatch.setattr(drainage_results, "package_identity", package_identity)

    assert drainage_results.read_selection(folder)["status"] == "voltooid"
    assert len(drainage_results._read_selection(folder)["vingerafdrukken"]) == 3
    result_paths = set(_files(folder))
    assert {
        call.args[0] for call in package_identity.call_args_list
    } & result_paths == result_paths
    package_identity.reset_mock()
    assert drainage_results.read_selection(folder)["status"] == "voltooid"
    assert not {call.args[0] for call in package_identity.call_args_list} & result_paths
