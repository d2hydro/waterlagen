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


def test_runnen_hergebruikt_alleen_het_ongewijzigde_netwerk(request, monkeypatch):
    from types import SimpleNamespace

    model = request.getfixturevalue("standalone_model")
    digest = drainage_design.model_checksum(model)
    browser = SimpleNamespace()
    point = {
        "code": "P1",
        "xy": Transformer.from_crs(28992, 4326, always_xy=True).transform(0, 0),
        "klass": "doorlaat",
        "functie": "verdelen",
        "eenheid": "%",
        "aansl": "",
        "van": "ontbrekende-waterloop",
        "naar": "",
        "vals": {"winter": {"v": 20}, "zomer": {"v": 25}},
    }
    run = {
        "points": [point],
        "groups": [],
        "scenarios": [{"code": code, "factor": 100} for code in ("winter", "zomer")],
    }
    readers = Mock(wraps=drainage_design.read_model)
    builds = Mock(wraps=drainage_design.DrainageNetwork)
    from afwateringseenheden import scenario_routing

    scenarios = Mock(wraps=scenario_routing.prepare_scenario)
    monkeypatch.setattr(drainage_design, "read_model", readers)
    monkeypatch.setattr(drainage_design, "DrainageNetwork", builds)
    monkeypatch.setattr(
        drainage_design,
        "_write_distribution",
        Mock(side_effect=AssertionError("Geen bestand schrijven bij controle")),
    )

    drainage_design._network(model, standalone=True, app=browser, digest=digest)
    drainage_design._review_points(
        browser, {**run, "path": str(model), "scenarios": ["zomer", "winter"]}
    )

    def review():
        return drainage_design._review_model_inputs(
            model, run, app=browser, digest=digest
        )

    monkeypatch.setattr(scenario_routing, "prepare_scenario", scenarios)
    first = review()
    assert len(first["water"]) == 2
    point.update(van="a", naar="c")
    assert review()["water"] == []
    assert readers.call_count == builds.call_count == 1
    assert scenarios.call_count == 4
    assert all(
        call.kwargs["lookup"] is scenarios.call_args.kwargs["lookup"]
        for call in scenarios.call_args_list
    )
    # Ook bij gelijk pad en tijdstempel maakt een gewijzigde checksum de index ongeldig.
    digest = "0" * 64
    review()
    assert readers.call_count == builds.call_count == 2
    point["vals"]["winter"]["v"] = 120
    messages = review()["water"]
    assert len(messages) == 1 and "winter" in messages[0] and "100" in messages[0]
    point["vals"]["winter"]["v"] = 0
    run["groups"] = [
        {"name": "G", "ins": ["P1"], "outs": [], "rules": {"zomer": {"active": True}}}
    ]
    messages = review()["water"]
    assert len(messages) == 1 and "zomer" in messages[0] and "bestemming" in messages[0]


def test_modelkeuze_hercontroleert_waterverdeling_zonder_uitvoer(
    request, tmp_path, monkeypatch
):
    model = request.getfixturevalue("standalone_model")
    monkeypatch.setattr(
        drainage_design, "DataStore", lambda: Mock(processed_data_dir=tmp_path)
    )
    monkeypatch.setattr(drainage_design, "recent_basis", lambda root: None)
    monkeypatch.setattr(drainage_design, "remember_basis", lambda root, path: None)
    config = tmp_path / "run.toml"
    form = {
        "run": {
            "name": "bron",
            "basis": str(model),
            "basis_sha256": drainage_design.model_checksum(model),
        },
        "when": "analyse",
    }
    config.write_bytes(drainage_design.drainage_runfile.encode_form(form))
    dialogs = Mock(open=Mock(return_value=config))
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

    decision = {"code": "P1", "koppelstatus": "te beoordelen", "reden": "Geen passage."}
    other = dict(decision, code="P2")
    routing = Mock(decisions=[decision, decision, other])
    with monkeypatch.context() as patch:
        patch.setattr(drainage_design.PointReview, "route", Mock(return_value=routing))
        checks = drainage_design._review_model_inputs(model, review)
    assert checks["water"] == [
        "winter · P1 · Geen passage.",
        "winter · P2 · Geen passage.",
    ]
    assert list(model.parent.iterdir()) == [model]
    form["run"]["basis_sha256"] = "0" * 64
    config.write_bytes(drainage_design.drainage_runfile.encode_form(form))
    with pytest.raises(ValueError, match="geen bruikbare afwateringseenheden"):
        browser.dispatch("drainage-design-basis", {"standalone": True})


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


def test_runvoorkeur_blijft_in_tijdelijke_testmap(tmp_path, tmp_path_factory):
    from hashlib import sha256
    import os

    key = drainage_design._recent_run_key()
    preferences = Path(os.environ["LOCALAPPDATA"])
    assert preferences.is_relative_to(tmp_path_factory.getbasetemp())
    drainage_design.remember_directory(key, tmp_path)
    name = sha256(key.encode()).hexdigest()[:20] + ".txt"
    assert (preferences / "Waterlagen" / "dialogen" / name).is_file()
    assert drainage_design.last_directory(key) == tmp_path


def test_inlaten_dicht_herkent_doorgaande_stuw_bij_groepsuitgang(tmp_path, request):
    from types import SimpleNamespace
    from afwateringseenheden.scenario_routing import area_scenario

    path = request.getfixturevalue("standalone_model")
    model = drainage_design.CompletedRun(
        path, vector_only=True, keep_endpoint_nodes=False
    )
    browser = SimpleNamespace()
    point = {
        "code": "S1",
        "klass": "inlaat",
        "aansl": "begin",
        "van": "e",
        "naar": "",
        "functie": "verdelen",
        "eenheid": "m3/s",
        "xy": Transformer.from_crs(28992, 4326, always_xy=True).transform(0, 0),
        "vals": {},
    }
    request_data = {"path": str(path), "scenarios": ["inlaten_dicht"]}

    def check(p):
        return drainage_design._review_points(browser, request_data | {"points": [p]})[
            "inlaten_dicht"
        ]

    assert not check(point)
    # Geen willekeurige passage bij twee voedende takken of een onbekend kunstwerk.
    assert "S1" in check(point | {"van": "c"})
    assert "ander" in check(point | {"code": "ander"})
    assert "S1" in check(point | {"van": "ontbreekt"})
    package = tmp_path / "groep.gpkg"
    drainage_design._write_distribution(
        package,
        {
            "points": [point],
            "groups": [],
            "scenarios": [{"code": "zomer", "factor": 100}],
        },
    )

    def route(scenario):
        return area_scenario(
            model.network, model.model.vispassages, scenario, package, model.tolerance
        )

    closed = route("inlaten_dicht")
    assert closed.decisions[0]["koppelstatus"] == "dicht"
    assert closed.blocked == {(4, 5)}
    assert not route("alles_open").blocked
    assert not route("zomer").blocked


def test_puntstatus_heropenen_koppeling_uit_en_bronnotitie(tmp_path, request):
    """Bewaar alleen gebruikerskeuzes. Herbereken de status bij openen."""
    from types import SimpleNamespace
    from afwateringseenheden.scenario_routing import area_scenario

    model = drainage_design.CompletedRun(
        request.getfixturevalue("standalone_model"),
        vector_only=True,
        keep_endpoint_nodes=False,
    )
    to_map = Transformer.from_crs(28992, 4326, always_xy=True).transform
    item = {
        "code": "P",
        "klass": "inlaat",
        "aansl": "te beoordelen",
        "van": "",
        "naar": "",
        "functie": "inlaten",
        "eenheid": "m3/s",
        "xy": to_map(0, 0),
        "vals": {"zomer": {"v": 1.5, "status": "te beoordelen"}},
    }
    other = item | {
        "code": "U",
        "aansl": "begin",
        "uit": True,
        "functie": "aanvullen",
        "naar": "a",
    }
    run = {
        "points": [item, other],
        "groups": [],
        "scenarios": [{"code": "zomer", "factor": 100}],
    }
    app = SimpleNamespace()

    def check(points):
        return drainage_design._review_points(
            app,
            dict(
                points=points,
                scenarios=["zomer", "inlaten_dicht"],
                path=str(request.getfixturevalue("standalone_model")),
            ),
        )

    report = check(run["points"])
    choice = report["zomer"]["P"]
    assert choice["status"] == "kies waterloop"
    assert "U" not in report["zomer"] and "U" not in report["inlaten_dicht"]
    edge = next(e for e in choice["candidates"] if e["van"] == "a")
    item.update(
        van=edge["van"], naar=edge["naar"], passage=[edge["source"], edge["target"]]
    )
    item["vals"]["zomer"]["v"] = 2
    path = tmp_path / "proef.gpkg"
    drainage_design._write_distribution(path, run)
    saved = drainage_design.drainage_input.read_input(path)
    points = {p["code"]: p for p in saved["points"]}
    assert points["P"]["bronnotities"] == {"zomer": ""}
    assert points["P"]["aansl"] == ""
    assert points["P"]["vals"]["zomer"]["v"] == 2
    assert points["P"]["passage"] == item["passage"]
    assert points["U"]["uit"] and points["U"]["aansl"] == "begin"
    # De referentiesluiting heeft geen invloed op het begin van de groepsuitgang.
    start = item | {"aansl": "begin", "van": "", "naar": "a", "vals": {}}
    start.pop("passage")
    assert "P" in check([start])["inlaten_dicht"]
    start["sluitroute"] = {
        "van": edge["van"],
        "naar": edge["naar"],
        "passage": item["passage"],
    }
    ref = tmp_path / "referentie.gpkg"
    drainage_design._write_distribution(ref, run | {"points": [start]})
    reopened = drainage_design.drainage_input.read_input(ref)["points"]
    assert reopened[0]["aansl"] == "begin" and reopened[0]["naar"] == "a"
    assert not check(reopened)["inlaten_dicht"]
    reference = area_scenario(
        model.network, model.model.vispassages, "inlaten_dicht", ref, model.tolerance
    )
    assert reference.decisions[0]["koppelstatus"] == "dicht"
    # Bij Alles open mag de sluitroute geen vispassage beïnvloeden.
    from afwateringseenheden.management_input import managed_input
    from afwateringseenheden.management_link import management_point_passages
    from afwateringseenheden.specific_discharge import downstream

    network = model.network
    opened = management_point_passages(
        managed_input(ref, selection="alles_open"),
        network,
        downstream(network),
        model.tolerance,
        "alles_open",
    )
    assert opened[0][2] == set()
    assert not check(saved["points"])["zomer"]
    route = area_scenario(
        model.network, model.model.vispassages, "zomer", path, model.tolerance
    )
    assert [
        (row["segment_id"], row["naar_segment"])
        for row in route.decisions
        if row["code"] == "P"
    ] == [tuple(item["passage"])]
    assert not any(row["code"] == "U" for row in route.decisions)
    points["U"].pop("uit")
    assert not check(saved["points"])["zomer"]


def test_lozing_midden_op_waterloop_zonder_kunstwerk(tmp_path, request):
    from afwateringseenheden.scenario_routing import area_scenario

    model = drainage_design.CompletedRun(
        request.getfixturevalue("standalone_model"),
        vector_only=True,
        keep_endpoint_nodes=False,
    )
    to_map = Transformer.from_crs(28992, 4326, always_xy=True).transform
    point = {
        "code": "RW",
        "klass": "inlaat",
        "aansl": "te beoordelen",
        "van": "",
        "naar": "",
        "functie": "externe aanvoer",
        "bronfunctie": "RWZI",
        "eenheid": "m3/s",
        "xy": to_map(1.5, 0),
        "vals": {"zomer": {"v": 1.5, "status": "te beoordelen"}},
    }
    run = {
        "points": [point],
        "groups": [],
        "scenarios": [{"code": "zomer", "factor": 100}],
    }
    path = tmp_path / "lozing.gpkg"
    drainage_design._write_distribution(path, run)
    saved = drainage_design.drainage_input.read_input(path)
    assert saved["points"][0]["klass"] == "lozing"
    route = area_scenario(
        model.network, model.model.vispassages, "zomer", path, model.tolerance
    )
    assert not route.blocked
    assert sum(route.managed.external_at_start.values()) + sum(
        route.managed.external_supply.values()
    ) == pytest.approx(1.5)
    assert len(route.decisions) == 1

    from afwateringseenheden.scenario_routing import PointReview

    review = PointReview(model.network, model.tolerance)

    def check(location, target=""):
        raw = saved["points"][0] | {"xy": to_map(*location), "naar": target}
        data = drainage_design._review_input({"points": [raw]}, ["zomer"])
        return review.check(data, ["zomer"])["zomer"]

    assert not check((1.5, 0))
    missing = check((1000, 1000))["RW"]
    assert missing["status"] == "geen waterloop"
    assert missing["selectable"] and "issue" not in missing
    assert "binnen" in missing["reden"]
    assert not check((1000, 1000), "c")
    stale = check((1.5, 0), "verdwenen")["RW"]
    assert "ontbreekt" in stale["reden"]


def test_import_rechthoek_controleert_naam_in_het_juiste_gebied(tmp_path, monkeypatch):
    monkeypatch.setattr(
        drainage_design, "_product_run_root", lambda: tmp_path / "actief"
    )
    production = {"mode": "bounds", "bounds": [100000, 400000, 102000, 402000]}
    form = {"run": {"name": "proef"}, "production": production}
    result = drainage_design._import_run(form, tmp_path / "elders" / "run.toml", None)
    assert result["imported_area_key"] == drainage_design._scope(
        drainage_design.area_arguments(production)
    )
    assert result["when"] == "hervatten"


@pytest.mark.parametrize(
    ("side", "explanation"), [("begin", "van P af"), ("eind", "naar P toe")]
)
def test_geen_kaartkeuze_bij_tegenstrijdige_richting(side, explanation):
    from types import SimpleNamespace
    from afwateringseenheden.scenario_routing import PointReview

    point = gpd.GeoDataFrame({"code": ["P"]}, geometry=[Point(0, 0)]).iloc[0]
    connections = gpd.GeoDataFrame(
        {
            "kunstwerk_code": ["P"],
            "van_segment": [1],
            "naar_segment": [2],
            "van_eindzijde": [side],
            "naar_eindzijde": [side],
        },
        geometry=[point.geometry],
    )
    review = PointReview.__new__(PointReview)
    review.network = SimpleNamespace(connections=connections, segments=connections)
    review.lookup = SimpleNamespace(tolerance=2.83)
    reason, clickable = review._explain_passages(point, set(), "verdelen")
    assert explanation in reason and "bron" in reason and not clickable
    point.geometry = Point(20, 0)
    reason, clickable = review._explain_passages(point, set(), "verdelen")
    assert not clickable and "2,83 m" in reason and "locatie" in reason
    assert review._explain_passages(point, set(), "inlaten")[1]
    assert review._explain_passages(point, {(1, 2), (1, 3)}, "verdelen")[1]


@pytest.mark.parametrize("begin", [False, True])
def test_extern_na_omzetten_en_opslaan_behoudt_het_debiet(
    tmp_path, completed_run, begin
):
    from test_water_distribution import DischargeOptions, analyse_discharge

    old = create_management_input(tmp_path / "oud.gpkg")
    new = tmp_path / "nieuw.gpkg"
    _write_points(
        old,
        [
            {
                "code": "X",
                "functie": "externe aanvoer",
                "classificatie": "inlaat",
                "aansluiting": "begin" if begin else "passage",
                "eenheid": "m³/s",
                "zomer": 0.4,
                "van_waterloop": "" if begin else "bron-50",
                "naar_waterloop": "bron-10" if begin else "bron-60",
                "geometry": Point(0, 2.5) if begin else Point(9.5, 2.5),
            }
        ],
    )

    def flows(path):
        result = analyse_discharge(
            DischargeOptions(
                completed_run, distribution=path, selected="zomer", constant=8.64
            )
        )
        (item,) = result.managed.links
        assert item["q_aanvoer_extern_m3s"] == pytest.approx(0.4)
        return {key: flow.known for key, flow in result.result.flows.items()}

    before = flows(old)
    original = old.read_bytes()
    run = drainage_design.drainage_input.read_input(old)
    assert run["points"][0]["klass"] == "inlaat"
    drainage_design._write_distribution(new, run)
    (point,) = drainage_design.drainage_input.read_input(new)["points"]
    assert point["klass"] == ("inlaat" if begin else "lozing")
    assert point["functie"] == ("aanvullen" if begin else "externe aanvoer")
    assert old.read_bytes() == original
    assert flows(new) == pytest.approx(before)


def test_strijdige_regels_een_keer_per_punt():
    from afwateringseenheden.scenario_routing import _rule_problems

    conflicts = [
        "Werkt niet: de regels van A, B kunnen bij splitsing 1 niet samen. De splitsing blijft vrij.",
        "Afgeleide tak 1 → 2 blijft vrij van afgeleide regels. Strijdige regels van A, B.",
        "Werkt niet: de regels van A, C kunnen bij splitsing 2 niet samen. De splitsing blijft vrij.",
    ]
    assert _rule_problems("A", conflicts) == [
        "Regel vervalt waar die botst met B en C."
    ]
