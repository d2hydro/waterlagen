import json
from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from unittest.mock import Mock

import geopandas as gpd
import pytest
from pyproj import Transformer
from shapely.geometry import Point
from test_afwateringseenheden_watersysteem import standalone_model as standalone_model
import test_afwateringseenheden_upstream
from test_drainage_design import app, drainage_design
from test_management_input import _write_points

from afwateringseenheden.management_input import create_management_input
from waterlagen_run_script import build_batch_script, format_command, read_commands

completed_run = test_afwateringseenheden_upstream.completed_run


def test_modelkeuze_hercontroleert_waterverdeling_zonder_uitvoer(
    request, tmp_path, monkeypatch
):
    model = request.getfixturevalue("standalone_model")
    monkeypatch.setattr(
        drainage_design, "DataStore", lambda: Mock(processed_data_dir=tmp_path)
    )
    monkeypatch.setattr(drainage_design, "recent_basis", lambda root: None)
    monkeypatch.setattr(drainage_design, "remember_basis", lambda root, path: None)
    dialogs = Mock(open=Mock(return_value=model))
    browser = app.RunApplication(tmp_path, dialogs)
    review = {
        "points": [
            {
                "id": "P1",
                "code": "P1",
                "xy": Transformer.from_crs(28992, 4326, always_xy=True).transform(0, 0),
                "klass": "doorlaat",
                "functie": "verdelen",
                "eenheid": "%",
                "aansl": "",
                "van": "ontbrekende-waterloop",
                "naar": "",
                "vals": {"winter": {"v": 20}},
            }
        ],
        "groups": [],
        "scenarios": [{"code": "winter", "available": True, "factor": 100}],
        "analyses": {"sets": []},
    }

    checks = browser.dispatch(
        "drainage-design-basis", {"standalone": True, "review": review}
    )["model_checks"]
    assert checks["sets"] == []
    assert len(checks["water"]) == 1
    assert "ontbrekende-waterloop" in checks["water"][0]
    assert list(model.parent.iterdir()) == [model]


def _open_batch(project: Path, arguments: list) -> tuple:
    path = project / "openen.bat"
    content = build_batch_script([format_command(["pixi", "run", *arguments])], project)
    path.write_text(content, encoding="utf-8")
    dialogs = Mock()
    dialogs.open.return_value = path
    dialogs.save.return_value = project / "nieuw.bat"
    return app.RunApplication(project, dialogs), path


def _state(basis: Path, **run_options) -> dict:
    run = {
        "basis": str(basis),
        "name": "toets",
        "groups": [],
        "points": [],
        "analyses": {"upstream": False, "withSub": False, "withLines": True},
        "scenarios": [],
        "discharge": {"replay": [], "qgis": False, "accept": True, "root": ""},
        **run_options,
    }
    return {"run": run, "production": {}, "when": "analyse"}


def test_heropend_afvoerscript_leest_actuele_punten_en_behoudt_belastingkeuze(
    tmp_path, completed_run
):
    source = create_management_input(
        tmp_path / "beheer.gpkg", scenarios=("zomer", "winter")
    )
    _write_points(
        source,
        [
            {
                "code": "IN1",
                "classificatie": "inlaat",
                "functie": "externe aanvoer",
                "eenheid": "m3/s",
                "zomer": 0.1,
                "geometry": Point(9.5, 2.5),
            }
        ],
    )
    application, _ = _open_batch(tmp_path, ["afwateringseenheden", "--run-id", "oud"])
    application.dialogs.open.return_value = application.dialogs.save.return_value
    scenario = {"code": "zomer", "calc": True, "load": {"type": "vast", "mmd": 8.64}}
    winter = {"code": "winter", "calc": True, "load": {"type": "vast", "mmd": 1}}
    form = _state(
        completed_run,
        source=str(source),
        wvSaved=True,
        points=[{"klass": "inlaat", "code": "IN1", "vals": {"zomer": {"v": 0.1}}}],
        scenarios=[scenario, winter],
    )
    drainage_design.dispatch(application, "save", form)
    with closing(connect(source)) as db, db:
        for function in ("ST_IsEmpty", "ST_MinX", "ST_MaxX", "ST_MinY", "ST_MaxY"):
            db.create_function(function, 1, lambda _: 0)
        db.execute("UPDATE inlaten_doorlaten SET zomer=0.4 WHERE code='IN1'")
        db.execute("UPDATE scenario SET afvoerfactor_pct=70 WHERE scenario='zomer'")
        db.execute("DELETE FROM scenario WHERE scenario='winter'")
    data = drainage_design.dispatch(application, "open-script", {})
    assert data["verwijderde_scenarios"] == ["winter"]
    assert data["waterverdeling"]["points"][0]["vals"]["zomer"]["v"] == 0.4
    (current,) = data["waterverdeling"]["scenarios"]
    assert current == scenario | {"original": "zomer", "factor": 70.0}
    assert application.waterverdeling_original == source
    source.unlink()
    with pytest.raises(
        ValueError, match="waterverdelingsbestand uit het runscript ontbreekt"
    ):
        drainage_design.dispatch(application, "open-script", {})


def test_heropend_afvoerscript_behoudt_eigen_rasterfactor(tmp_path):
    source = create_management_input(
        tmp_path / "beheer.gpkg", scenarios=("zomer_droog",)
    )
    application, _ = _open_batch(tmp_path, [])
    load = {"type": "kaart", "mmd": 0.1, "file": "belasting.tif"}
    saved = {
        "code": "zomer_droog",
        "available": False,
        "calc": True,
        "factor": 100,
        "load": load,
    }
    run = {"source": str(source), "scenarios": [saved]}

    result = drainage_design._reopened_distribution(application, run)

    assert result["waterverdeling"]["scenarios"] == [
        saved | {"original": "zomer_droog"}
    ]


def test_open_legacy_productiescript_geeft_rijkswateren(tmp_path):
    application, _ = _open_batch(
        tmp_path,
        [
            "afwateringseenheden",
            "--run-id",
            "oude_proef",
            "--waterbeheercode",
            "38",
            "--met-rijkswateren",
        ],
    )
    data = drainage_design.dispatch(application, "open-script", {})
    assert data["production"]["extra_options"] == [
        {"layer": "afwateringseenheden", "flag": "met-rijkswateren", "value": True},
    ]


def test_voltooide_basisrun_toont_manifest_en_kan_alleen_analyseren(
    tmp_path, completed_run
):
    manifest = completed_run / "run.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["parameters"].update(
        eigen_hydamo=str(completed_run / "hydamo.gpkg"),
        met_rijkswateren=True,
        brandlagen={"lagen": [{"layer": "eigen_duikers"}]},
        dem_resampling="bilinear",
    )
    manifest.write_text(json.dumps(data), encoding="utf-8")
    waters = completed_run / "watersysteem.gpkg"
    layer = "hydroobject_verbinding"
    links = gpd.read_file(waters, layer=layer)
    links["kunstwerk_code"] = [None] * 5 + ["S1"]
    links["objecttype"] = [None] * 5 + ["stuw"]
    links.to_file(waters, layer=layer, index=False)
    application = app.RunApplication(tmp_path, Mock())
    network = drainage_design.dispatch(
        application, "network", {"path": str(completed_run)}
    )
    assert network["basis_settings"]["met_rijkswateren"] is True
    assert network["basis_settings"]["eigen_hydamo"].endswith("hydamo.gpkg")
    assert network["basis_settings"]["brandlagen"]["lagen"] == [
        {"layer": "eigen_duikers"}
    ]
    assert network["basis_settings"]["dem_resampling"] == "bilinear"
    form = _state(completed_run)
    for mode in ("hervatten", "overschrijven"):
        with pytest.raises(ValueError, match="voltooide basisrun alleen voor analyses"):
            drainage_design.dispatch(application, "preview", form | {"when": mode})


def test_legacy_bovenstrooms_script_behoudt_inlaten_uit_basisrun(
    tmp_path, completed_run
):
    application, _ = _open_batch(
        tmp_path,
        [
            "bovenstrooms",
            "--bestaande-run",
            completed_run,
            "--waterdoelen",
            "alle-stuwen",
        ],
    )
    old = drainage_design.dispatch(application, "open-script", {})["upstream"]
    assert old["inlets"] == "inherit"
    form = _state(
        completed_run,
        analyses={
            "upstream": True,
            "upstreamTargets": "alle-stuwen",
            "inlets": old["inlets"],
            "withSub": False,
            "withLines": True,
        },
    )
    command = drainage_design.dispatch(application, "preview", form)["steps"]
    assert "bovenstrooms" in command
    assert "--zonder-inlaten" not in command
    assert "--classificatielaag" not in command
    assert "--inlaten " not in command


def test_algemene_runmaker_heropent_en_bewaart_de_expliciete_puntenlaag(
    tmp_path, completed_run
):
    folder = tmp_path / "andere bronmap"
    folder.mkdir()
    source = folder / "afwateringsdoelen.gpkg"
    gpd.GeoDataFrame(
        {"doel_id": ["niet gebruiken"], "segment_id": [999]},
        geometry=[Point(10.5, 2.5)],
        crs=28992,
    ).to_file(source, layer="afgekeurd")
    gpd.GeoDataFrame(
        {"doel_id": ["eigen doel"], "segment_id": [60]},
        geometry=[Point(10.5, 2.5)],
        crs=28992,
    ).to_file(source, layer="Gekozen doelen")
    application, _ = _open_batch(
        tmp_path,
        [
            "bovenstrooms",
            "--bestaande-run",
            completed_run,
            "--waterdoelen",
            source,
            "--puntenlaag",
            "Gekozen doelen",
        ],
    )
    opened = application.dispatch("run_load", {})["upstream"]
    assert opened["goalLayer"] == "Gekozen doelen"
    assert opened["goals"] == str(source)
    result = application.dispatch("upstream-run-preview", opened)
    (command,) = read_commands(result["command"])
    assert command[command.index("--puntenlaag") + 1] == "Gekozen doelen"
    assert command[command.index("--waterdoelen") + 1] == str(source)


@pytest.mark.parametrize(
    ("points", "message"),
    [
        ([], "puntenlaag is leeg"),
        ([Point(10, 3)], "punt-1: kies de waterloop expliciet"),
        ([Point(9.5, 2.5)], "punt-1: kies de waterloop expliciet"),
        ([Point(10, 2.5)], None),
    ],
)
def test_runmaker_controleert_eigen_punten_op_het_gekozen_netwerk(
    tmp_path, completed_run, points, message
):
    source = tmp_path / "eigen metingen.gpkg"
    gpd.GeoDataFrame(geometry=points, crs=28992).to_file(
        source, layer="meetlocaties", geometry_type="Point"
    )
    application = app.RunApplication(tmp_path, Mock())
    target = tmp_path / "controle.bat"
    application.dialogs.save.return_value = target
    form = _state(
        completed_run,
        analyses={
            "upstream": True,
            "upstreamTargets": str(source),
            "goalLayer": "meetlocaties",
            "withSub": False,
            "withLines": True,
        },
    )
    if message:
        for action in ("preview", "save"):
            with pytest.raises(ValueError, match=message):
                drainage_design.dispatch(application, action, form)
        assert not target.exists()
    else:
        steps = drainage_design.dispatch(application, "preview", form)["steps"]
        assert "--puntenlaag meetlocaties" in steps
