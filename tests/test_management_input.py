"""Toets het beheerbestand via het normale afvoerkaartpad."""

import json
from contextlib import closing
from sqlite3 import connect

import geopandas as gpd
import pyogrio
import pytest
import test_afwateringseenheden_upstream
from afwateringseenheden.discharge_cli import _record_point_discharge
from afwateringseenheden.discharge_supply import measure_supply
from afwateringseenheden.management_input import (
    POINTS,
    RUN_SCENARIOS,
    create_management_input,
    default_scenario_load,
    managed_input,
)
from afwateringseenheden.specific_discharge import (
    DischargeResult,
    Flow,
    route_discharge,
)
from shapely.geometry import LineString, Point, box
from test_discharge import _raster
from test_water_distribution import CRS, DischargeOptions, analyse_discharge

completed_run = test_afwateringseenheden_upstream.completed_run


def test_standaardbelasting_per_scenario_en_twee_droge_zomerbelastingen(tmp_path):
    expected = [
        ("alles_open", "Alles open", 6, 100),
        ("inlaten_dicht", "Inlaten dicht", 6, 100),
        ("winter", "Winter", 6, 100),
        ("zomer", "Zomer", 1, 16.67),
        ("zomer_droog", "Zomer droog", 0.1, 5),
    ]
    assert [(code, *defaults) for code, defaults in RUN_SCENARIOS.items()] == expected
    assert default_scenario_load("eigen") == (6, 100)
    codes = tuple(item[0] for item in expected)
    path = create_management_input(
        tmp_path / "waterverdeling.gpkg", scenarios=(*codes, "eigen")
    )
    data = managed_input(path)
    assert list(data.scenarios.afvoerfactor_pct) == [100, 100, 100, 16.67, 5, 100]
    units = gpd.GeoDataFrame(
        {"segment_id": [1]}, geometry=[box(0, 0, 1000, 1000)], crs=CRS
    )
    raster = _raster(tmp_path / "belasting.tif", [[6, 6], [6, 6]])
    constant = data.select("zomer_droog", path, constant=0.1)
    variable = data.select("zomer_droog", path, raster=raster)
    for selected, depth in ((constant, 0.1), (variable, 0.3)):
        supply = measure_supply(
            units,
            selected.constant,
            selected.raster,
            raster_percentage=selected.raster_percentage,
        )
        assert supply.flows[1].value == pytest.approx(depth * 1_000_000 / 86_400_000)


def _write_points(path, points):
    fields = pyogrio.read_info(path, layer=POINTS)["fields"]
    extras = set().union(*(point.keys() for point in points)) - {*fields, "geometry"}
    with closing(connect(path)) as db, db:
        for field in sorted(extras):
            db.execute(f'ALTER TABLE {POINTS} ADD COLUMN "{field}" TEXT')
    fields = pyogrio.read_info(path, layer=POINTS)["fields"]
    frame = gpd.GeoDataFrame(points, crs=CRS)
    pyogrio.write_dataframe(
        frame.reindex(columns=[*fields, "geometry"]), path, layer=POINTS, append=True
    )


def test_beheerlagen_nul_leeg_en_onbekend_en_eenheidswissel(tmp_path, completed_run):
    path = create_management_input(tmp_path / "waterverdeling.gpkg")
    with closing(connect(path)) as db, db:
        db.execute("ALTER TABLE inlaten_doorlaten ADD COLUMN zomer_status TEXT")
        db.execute("ALTER TABLE inlaten_doorlaten ADD COLUMN winter_functie TEXT")
        db.execute("ALTER TABLE inlaten_doorlaten ADD COLUMN winter_eenheid TEXT")
    _write_points(
        path,
        [
            {
                "code": "S1",
                "functie": "verdelen",
                "eenheid": "%",
                "zomer_droog": 0.0,
                "zomer_status": "onbekend",
                "winter_functie": "externe aanvoer",
                "winter_eenheid": "m3/s",
                "winter": 0.5,
                "van_waterloop": "bron-50",
                "naar_waterloop": "bron-60",
                "geometry": Point(9.5, 2.5),
            },
            {
                "code": "Leeg",
                "functie": "verdelen",
                "eenheid": "%",
                "geometry": Point(2.5, 2.5),
            },
        ],
    )
    assert {row[0] for row in pyogrio.list_layers(path)} == {
        "scenario",
        "inlaten_doorlaten",
        "verdeelgroepen",
    }
    data = managed_input(path)
    assert len(data.point_rules) == 3
    assert data.select("zomer_droog", path, constant=8640000).constant == 8640000
    dry, summer, winter = [
        analyse_discharge(
            DischargeOptions(
                completed_run, distribution=path, selected=code, constant=8640000
            )
        )
        for code in ("zomer_droog", "zomer", "winter")
    ]
    assert (50, 60) in dry.blocked
    assert (
        dry.result.flows[60].known > 0
    )  # lokale afvoer blijft aanwezig aan de andere kant
    assert summer.result.flows[60].unknown
    assert summer.result.flows[60].known < winter.result.flows[60].known
    assert winter.rules.external_supply == {(50, 60): 0.5}
    assert not winter.blocked


@pytest.mark.parametrize(
    ("inflow", "schabbert", "rws"), [(5, 5, 0), (22.03, 12, 10.03)]
)
def test_verdeelgroepen_behouden_maximum_en_grensafgifte(
    tmp_path, completed_run, inflow, schabbert, rws
):
    path = create_management_input(tmp_path / "waterverdeling.gpkg")
    with closing(connect(path)) as db, db:
        db.executemany(
            "INSERT INTO verdeelgroepen (groep, scenario, aansluiting, richting, regel, waarde) VALUES ('Grote Pand', 'zomer', ?, ?, ?, ?)",
            [
                ("Vossenbeemd A", "In", None, None),
                ("Bakelse Aa B", "In", None, None),
                ("extern: kanaalaflaat", "Uit", "m³/s", 0),
                ("Schabbert S", "Uit", "m³/s", 12),
                ("RWS", "Uit", "Restant", None),
            ],
        )
    _write_points(
        path,
        [
            {
                "code": code,
                "functie": "externe aanvoer",
                "eenheid": "m3/s",
                "van_waterloop": selector,
                "geometry": Point(6.5, 2.5),
            }
            for code, selector in [("A", "bron-20"), ("B", "bron-30"), ("S", "bron-50")]
        ],
    )
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run,
            distribution=path,
            selected="zomer",
            constant=inflow * 86400000 / 9,
        )
    )
    relations = {relation.code: relation for relation in analysis.managed.relations}
    assert analysis.result.passages[
        relations["Schabbert S"].edge
    ].known == pytest.approx(schabbert)
    assert analysis.result.passages[relations["RWS"].edge].known == pytest.approx(rws)
    assert relations["extern: kanaalaflaat"].edge is None
    assert not analysis.rules.external_supply
    assert analysis.managed.virtual_passages
    assert {edge for edge in analysis.blocked if edge[0] in {20, 30}} == {
        (20, 40),
        (20, 50),
        (30, 40),
        (30, 50),
    }


def test_punt_met_meerdere_passages_sluit_alleen_de_gekozen_waterlopen(
    tmp_path, completed_run
):
    path = create_management_input(tmp_path / "waterverdeling.gpkg")
    with closing(connect(path)) as db, db:
        db.execute("ALTER TABLE inlaten_doorlaten ADD COLUMN winter_van_waterloop TEXT")
    _write_points(
        path,
        [
            {
                "code": "Schuif",
                "functie": "verdelen",
                "eenheid": "%",
                "zomer": 0.0,
                "winter": 0.0,
                "van_waterloop": "bron-20; bron-30",
                "winter_van_waterloop": "bron-20",
                "naar_waterloop": "bron-50",
                "geometry": Point(6.5, 2.5),
            }
        ],
    )
    summer = analyse_discharge(
        DischargeOptions(
            completed_run, distribution=path, selected="zomer", constant=8.64
        )
    )
    winter = analyse_discharge(
        DischargeOptions(
            completed_run, distribution=path, selected="winter", constant=8.64
        )
    )
    assert summer.blocked == {(20, 50), (30, 50)}
    assert winter.blocked == {(20, 50)}
    assert all(
        link["q_kunstwerk_m3s"] == 0.0
        for link in summer.managed.links
        if link["aansluiting"] == "passage"
    )
    assert winter.managed.links[0]["q_kunstwerk_m3s"] == 0.0


@pytest.mark.parametrize(("unit", "value"), [("m³/s", 1.0), ("%", 50.0)])
def test_punt_toont_berekende_doorvoer_in_plaats_van_de_vraag(
    tmp_path, completed_run, unit, value
):
    path = create_management_input(tmp_path / "waterverdeling.gpkg")
    _write_points(
        path,
        [
            {
                "code": "Stuw A",
                "functie": "verdelen",
                "eenheid": unit,
                "zomer": value,
                "van_waterloop": "bron-20",
                "naar_waterloop": "bron-50",
                "geometry": Point(6.5, 2.5),
            }
        ],
    )
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run, distribution=path, selected="zomer", constant=8.64
        )
    )
    (link,) = analysis.managed.links
    actual = analysis.result.passages[(20, 50)].value
    assert 0 < actual < 1.0
    assert link["q_kunstwerk_m3s"] == actual


def test_doorlaat_krijgt_geen_externe_aanvulling_bij_nabij_extern_water(
    tmp_path, completed_run
):
    watersysteem = completed_run / "watersysteem.gpkg"
    segments = pyogrio.read_dataframe(watersysteem, layer="hydroobject_segment")
    segments["waterbeheercode"] = "38"
    segments.to_file(watersysteem, layer="hydroobject_segment")
    connections = pyogrio.read_dataframe(watersysteem, layer="hydroobject_verbinding")
    connection = connections[connections.kunstwerk_bron_id.notna()].copy()
    connection[["van_segment", "naar_segment"]] = (50, 60)
    connection.to_file(watersysteem, layer="hydroobject_verbinding")
    gpd.GeoDataFrame(
        {"naam": ["Extern kanaal"], "waterbeheercode": ["60"]},
        geometry=[LineString([(6.5, 1.5), (6.5, 3.5)])],
        crs=segments.crs,
    ).to_file(watersysteem, layer="hydroobject_primair")
    path = create_management_input(tmp_path / "waterverdeling.gpkg")
    _write_points(
        path,
        [
            {
                "code": "S1",
                "functie": "verdelen",
                "classificatie": "doorlaat",
                "eenheid": "m³/s",
                "zomer": 0.075,
                "van_waterloop": "bron-50",
                "naar_waterloop": "bron-60",
                "geometry": Point(9.5, 2.5),
            }
        ],
    )
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run, distribution=path, selected="zomer", constant=8.64
        )
    )
    (link,) = analysis.managed.links
    local = analysis.result.flows[50].known
    assert 0 < local < 0.075
    assert link["q_kunstwerk_m3s"] == pytest.approx(local)
    assert not link.get("q_aanvoer_extern_m3s")
    assert not analysis.rules.external_supply
    assert link["q_tekort_inlaat_m3s"] == pytest.approx(0.075 - local)
    assert link["q_totaal_m3s"] == pytest.approx(local)
    assert not link["q_totaal_onzeker"]


def test_externe_aanvoer_met_onbekende_regionale_doorvoer_is_een_ondergrens():
    link = {
        "aansluiting": "bron",
        "segment_id": 1,
        "naar_segment": 2,
        "q_aanvoer_extern_m3s": 0.4,
    }
    result = DischargeResult(passages={(1, 2): Flow(0.1, unknown=True)})
    _record_point_discharge(link, result, set())
    assert link["q_totaal_m3s"] == pytest.approx(0.5)
    assert link["q_totaal_onzeker"]


@pytest.mark.parametrize(
    "function, classification, target",
    [
        ("aanvullen", "doorlaat", 1.2),
        ("aanvullen", "inlaat", 1e-10),
        ("externe aanvoer", "lozing", 0.4),
    ],
)
def test_debiet_bij_kunstwerk_of_lozing(
    tmp_path, completed_run, function, classification, target
):
    path = create_management_input(tmp_path / "regel.gpkg")
    _write_points(
        path,
        [
            {
                "code": "S1",
                "functie": function,
                "classificatie": classification,
                "eenheid": "m³/s",
                "zomer": target,
                "van_waterloop": "bron-50",
                "naar_waterloop": "bron-60",
                "geometry": Point(9.5, 2.5),
            }
        ],
    )
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run, distribution=path, selected="zomer", constant=8.64
        )
    )
    (link,) = analysis.managed.links
    upstream = analysis.result.passages[50, 60].value
    assert upstream > 0
    extra = target if classification == "lozing" else max(0, target - upstream)
    assert link["q_bovenstrooms_m3s"] == pytest.approx(upstream)
    assert link["q_aanvoer_extern_m3s"] == pytest.approx(extra)
    assert link["q_totaal_m3s"] == pytest.approx(upstream + extra)
    assert analysis.result.flows[60].known == pytest.approx(
        upstream + extra + analysis.local.flows[60].known
    )
    assert analysis.managed.external_supply[50, 60] == pytest.approx(extra)
    assert 50 in analysis.scenario_routing.area_parents[60]
    if function == "aanvullen":
        from afwateringseenheden.discharge_cli import _write_managed_controls
        from tools.runscript_maken.drainage_results import _topup_results

        output = tmp_path / "stationaire_afvoer" / "zomer.gpkg"
        output.parent.mkdir()
        _write_managed_controls(output, analysis)
        result = _topup_results(tmp_path, [str(output.relative_to(tmp_path))])["zomer"][
            "S1"
        ]
        assert result == pytest.approx(
            dict(upstream=upstream, target=target, extra=extra)
        )
    if target < upstream:
        assert "niets opgeplust" in link["reden"]


@pytest.mark.parametrize("function", ["aanvullen", "externe aanvoer"])
def test_beginpunt_krijgt_hele_debiet(tmp_path, completed_run, function):
    path = create_management_input(tmp_path / "begin.gpkg")
    _write_points(
        path,
        [
            {
                "code": "B1",
                "functie": function,
                "classificatie": "inlaat",
                "aansluiting": "begin",
                "eenheid": "m³/s",
                "zomer": 0.5,
                "naar_waterloop": "bron-10",
                "geometry": Point(0, 2.5),
            }
        ],
    )
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run, distribution=path, selected="zomer", constant=8.64
        )
    )
    (link,) = analysis.managed.links
    assert link["q_bovenstrooms_m3s"] == 0
    assert link["q_aanvoer_extern_m3s"] == link["q_totaal_m3s"] == 0.5


def test_aanvullen_in_stroomvolgorde_en_geen_gok_bij_lus():
    result = route_discharge(
        {1: {2}, 2: {3}, 3: set()},
        {1: Flow(0.4)},
        set(),
        {},
        set(),
        set(),
        minimum_flows={(2, 3): ("B", 1.3), (1, 2): ("A", 1.2)},
    )
    assert result.topups == pytest.approx({(1, 2): 0.8, (2, 3): 0.1})
    assert result.flows[3].known == pytest.approx(1.3)
    with pytest.raises(ValueError, match="A: .*lus"):
        route_discharge(
            {1: {2}, 2: {1}},
            {1: Flow(0.4)},
            set(),
            {},
            set(),
            set(),
            minimum_flows={(1, 2): ("A", 1.2)},
        )
    with pytest.raises(ValueError, match="A: .*onbekend"):
        route_discharge(
            {1: {2}, 2: set()},
            {1: Flow(unknown=True)},
            set(),
            {},
            set(),
            set(),
            minimum_flows={(1, 2): ("A", 1.2)},
        )


def test_externe_bron_telt_regionale_doorvoer_en_eigen_aanvoer_op(
    tmp_path, completed_run
):
    path = create_management_input(tmp_path / "waterverdeling.gpkg")
    _write_points(
        path,
        [
            {
                "code": "S1",
                "functie": "externe aanvoer",
                "classificatie": "inlaat",
                "eenheid": "m³/s",
                "zomer": 0.4,
                "van_waterloop": "bron-50",
                "naar_waterloop": "bron-60",
                "geometry": Point(9.5, 2.5),
            }
        ],
    )
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run, distribution=path, selected="zomer", constant=8.64
        )
    )
    (link,) = analysis.managed.links
    local = analysis.result.passages[50, 60].value
    assert local > 0
    assert link["q_aanvoer_extern_m3s"] == pytest.approx(0.4)
    assert link["q_totaal_m3s"] == pytest.approx(local + 0.4)
    assert not link["q_totaal_onzeker"]


@pytest.mark.parametrize(
    "problem", ["dubbel", "percentage", "tekst", "dubbel restant", "ontbrekend"]
)
def test_beheer_ongeldige_regels_geven_herstelbare_melding(tmp_path, problem):
    path = create_management_input(tmp_path / "waterverdeling.gpkg")
    point = {
        "code": "Stuw 1",
        "functie": "verdelen",
        "eenheid": "%",
        "geometry": Point(0, 0),
    }
    if problem == "dubbel":
        _write_points(path, [point, point])
        message = "Kunstwerkcode dubbel: Stuw 1"
    elif problem == "percentage":
        _write_points(path, [point | {"winter": 101.0}])
        message = "Stuw 1, scenario winter.*0 en 100"
    elif problem == "tekst":
        # Schrijf afwijkende tekst zoals SQLite die in een REAL-kolom accepteert.
        with closing(connect(path)) as db, db:
            db.create_function("ST_IsEmpty", 1, lambda _: 1)
            for function in ("ST_MinX", "ST_MaxX", "ST_MinY", "ST_MaxY"):
                db.create_function(function, 1, lambda _: 0)
            db.execute(
                "INSERT INTO inlaten_doorlaten (code, winter) VALUES ('Stuw 1', 'Max. 12')"
            )
        message = "Stuw 1, scenario winter.*numerieke waarde"
    else:
        _write_points(path, [point])
        with closing(connect(path)) as db, db:
            db.execute(
                "INSERT INTO verdeelgroepen (groep, scenario, aansluiting, richting) VALUES ('Pand', 'winter', 'Aanvoer Stuw 1', 'In')"
            )
            if problem == "dubbel restant":
                db.executemany(
                    "INSERT INTO verdeelgroepen (groep, scenario, aansluiting, richting, regel) VALUES ('Pand', 'winter', ?, 'Uit', 'Restant')",
                    [("RWS",), ("extern: tweede grens",)],
                )
                message = "Pand, scenario winter.*meerdere bestemmingen voor Restant"
            else:
                db.execute(
                    "INSERT INTO verdeelgroepen (groep, scenario, aansluiting, richting, regel, waarde) VALUES ('Pand', 'winter', 'Ander punt', 'Uit', 'm³/s', 12)"
                )
                message = "Ander punt.*ontbreekt"
    with pytest.raises(ValueError, match=message):
        managed_input(path)


@pytest.mark.parametrize(
    ("direction", "connection", "rule", "message"),
    [
        ("Uit", "RWS", "Restant", "er is geen aanvoer"),
        ("In", "Stuw 1", None, "er is geen bestemming"),
    ],
)
def test_verdeelgroep_zonder_aansluiting_noemt_de_ontbrekende_richting(
    tmp_path, direction, connection, rule, message
):
    path = create_management_input(tmp_path / "waterverdeling.gpkg")
    _write_points(
        path, [{"code": "Stuw 1", "functie": "verdelen", "geometry": Point(0, 0)}]
    )
    with closing(connect(path)) as db, db:
        db.execute(
            "INSERT INTO verdeelgroepen (groep, scenario, aansluiting, richting, regel) "
            "VALUES ('Pand', 'winter', ?, ?, ?)",
            (connection, direction, rule),
        )
    with pytest.raises(ValueError, match=f"Groep Pand, scenario winter: {message}"):
        managed_input(path)


def test_herhaling_gebruikt_ongewijzigde_vaste_belasting(tmp_path, completed_run):
    from afwateringseenheden.discharge_cli import (
        read_discharge_scenario,
        write_discharge_scenario,
    )

    package = create_management_input(tmp_path / "waterverdeling.gpkg")
    options = DischargeOptions(
        completed_run, distribution=package, selected="zomer_droog", constant=8.64
    )
    result = analyse_discharge(options)
    edition = write_discharge_scenario(result, tmp_path, confirmed=True)
    with closing(connect(package)) as db, db:
        db.execute(
            "UPDATE scenario SET afvoerfactor_pct = 100 WHERE scenario = 'zomer_droog'"
        )
    repeated = analyse_discharge(read_discharge_scenario(edition))
    assert repeated.options.constant == pytest.approx(8.64)
    assert repeated.result.flows == result.result.flows
    assert repeated.result.balance_rows == result.result.balance_rows


@pytest.mark.parametrize("override, percentage", [(None, 5), (0, 0), (100, 100)])
def test_beheerraster_bewaart_de_uitgevoerde_factor(
    tmp_path, completed_run, monkeypatch, override, percentage
):
    from afwateringseenheden import discharge_cli
    from tools.runscript_maken.drainage_reuse import ScenarioReuse

    package = create_management_input(tmp_path / "waterverdeling.gpkg")
    raster = _raster(tmp_path / "belasting.tif", [[6, 6], [6, 6]])
    argv = [
        "afvoerkaart",
        "--bestaande-run",
        str(completed_run),
        "--waterverdeling",
        str(package),
        "--afvoerraster",
        str(raster),
        "--scenario",
        "zomer_droog",
        "--accepteer-waarschuwingen",
    ]
    if override is not None:
        argv.extend(["--rasterpercentage", str(override)])
    monkeypatch.setattr("sys.argv", argv)
    discharge_cli.main()

    root = completed_run / "afvoerkaart"
    edition = root / "zomer_droog"
    manifest_path = edition / "scenario.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["rasterpercentage"] == percentage
    assert manifest["beheerscenario"]["rasterpercentage"] == percentage
    copied = managed_input(edition / "waterverdeling.gpkg")
    assert copied.scenarios.at["zomer_droog", "afvoerfactor_pct"] == 5

    volume = 6 * percentage / 100 / 86_400_000
    result = pyogrio.read_dataframe(edition / "afvoerkaart.gpkg", layer="debieten")
    repeated = analyse_discharge(discharge_cli.read_discharge_scenario(edition))
    assert repeated.options.raster_percentage == percentage
    assert repeated.local.flows[10].value == pytest.approx(
        repeated.local.area[10] * volume
    )
    assert result.set_index("segment_id").at[10, "q_lokaal_m3s"] == pytest.approx(
        repeated.local.flows[10].value
    )

    maps = ScenarioReuse(completed_run, root, package)
    scenario = {
        "code": "zomer_droog",
        "load": {"type": "kaart", "file": str(raster)},
        "factor": percentage,
    }
    assert maps.find(scenario, {}) == edition / "afvoerkaart.gpkg"
    assert maps.find(scenario | {"factor": percentage + 1}, {}) is None

    del manifest["rasterpercentage"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    legacy = analyse_discharge(discharge_cli.read_discharge_scenario(edition))
    assert legacy.options.raster_percentage == 5
    assert maps.find(scenario | {"factor": 5}, {}) == edition / "afvoerkaart.gpkg"
    assert maps.find(scenario | {"factor": 100}, {}) is None


def test_koppelmeldingen_onderscheiden_status_bronreden_en_netwerk(
    tmp_path, completed_run
):
    from afwateringseenheden.management_link import link_management
    from afwateringseenheden.specific_discharge import downstream
    from afwateringseenheden.upstream_network import CompletedRun

    path = create_management_input(tmp_path / "beheer.gpkg")
    review = {"zomer_status": "te beoordelen"}
    inlet = {"functie": "inlaten", "aansluiting": "begin"}
    junction = Point(2.5, 2.5)
    remote = Point(150, 150)
    settings = {
        "104FCW": review,
        "Buurgemaal": review,
        "Buiten": {"aansluiting": "te beoordelen"},
        "Ambigu": review,
        "Waterloopcode": {"naar_waterloop": "GEEN-123"},
        "Richting": {"van_waterloop": "bron-50", "naar_waterloop": "bron-10"},
        "Ver": {"geometry": remote},
        "Splitsing": {},
        "MeerBegintakken": inlet,
        "BestaandeAanvoer": inlet | {"naar_waterloop": "bron-20"},
        "GeenBegin": inlet | {"geometry": remote},
        "VerkeerdBegin": {"aansluiting": "begin"},
    }
    _write_points(
        path,
        [
            {
                "code": code,
                "functie": "verdelen",
                "eenheid": "m3/s",
                "zomer": 0.1,
                "geometry": junction,
            }
            | extra
            for code, extra in settings.items()
        ],
    )
    base = gpd.GeoDataFrame(
        {
            "kunstwerkcode": ["104FCW", "Buurgemaal", "Buiten", "Ambigu", "Ambigu"],
            "koppelstatus": ["te beoordelen"] * 5,
            "beoordelingsreden": [
                "Waterscheiding.",
                "Ander kunstwerk.",
                "",
                "Reden A.",
                "Reden B.",
            ],
            "bronmelding": ["", "", "Buiten de dekking.", "", ""],
        },
        geometry=[junction, remote, junction, junction, junction],
        crs=CRS,
    )
    network = CompletedRun(completed_run).network
    data = managed_input(path)
    linked = link_management(
        data,
        data.select("zomer", path, constant=8.64),
        network,
        downstream(network),
        base,
        1,
    )
    reasons = {row["code"]: row["reden"] for row in linked.notices}
    assert set(reasons) == set(settings)
    assert "Waterscheiding." in reasons["104FCW"]
    assert "Buiten de dekking." in reasons["Buiten"]
    assert "nadere reden is niet vastgelegd" in reasons["Buurgemaal"]
    assert "nadere reden is niet vastgelegd" in reasons["Ambigu"]
    assert "ontbreken in het rekennetwerk (GEEN-123)" in reasons["Waterloopcode"]
    assert "van bron-50 naar bron-10" in reasons["Richting"]
    assert "Binnen 1 m" in reasons["Ver"]
    assert "2 passende passages" in reasons["Splitsing"]
    assert (
        "beginsegmenten" in reasons["MeerBegintakken"]
        and "(20, 30)" in reasons["MeerBegintakken"]
    )
    assert "beginsegment 20 ontvangt al water" in reasons["BestaandeAanvoer"]
    assert "geen beginsegment gevonden" in reasons["GeenBegin"]
    assert (
        "De functie ‘verdelen’ vereist hier een gerichte passage"
        in reasons["VerkeerdBegin"]
    )
    assert linked.distribution.rules.empty
    assert not linked.uncertain and not linked.uncertain_supply


def test_migreer_en_hernoem_scenario_met_hetzelfde_id(tmp_path):
    from afwateringseenheden.distribution_cli import create_example_distribution
    from afwateringseenheden.management_migration import (
        migrate_management_input,
    )
    from afwateringseenheden.water_distribution import (
        append_distribution_points,
    )

    old = create_example_distribution(tmp_path / "oud.gpkg")
    append_distribution_points(
        old,
        gpd.GeoDataFrame(
            [
                {
                    "verdeelpuntid": "punt-2",
                    "code": "WSD-WK",
                    "geometry": Point(150001, 400000),
                }
            ],
            crs=CRS,
        ),
    )
    with closing(connect(old)) as db, db:
        db.execute(
            "CREATE TABLE broncontrole_chris (code TEXT, scenario TEXT, bronattributen TEXT, status TEXT, bronwaarde TEXT, reden TEXT)"
        )
        db.execute(
            "INSERT INTO gpkg_contents (table_name, data_type, identifier) VALUES ('broncontrole_chris', 'attributes', 'broncontrole_chris')"
        )
        db.execute(
            "INSERT INTO broncontrole_chris VALUES ('WSD-WK', 'zomer_droog', '{}', 'te beoordelen', '-0,86', 'Ongeldige bronwaarde.')"
        )
        db.execute(
            "CREATE TABLE afsprakencontrole (code TEXT, scenario TEXT, bronpuntid TEXT, soort TEXT, waarde TEXT, status TEXT, reden TEXT)"
        )
        db.execute(
            "INSERT INTO gpkg_contents (table_name, data_type, identifier) VALUES ('afsprakencontrole', 'attributes', 'afsprakencontrole')"
        )
        db.executemany(
            "INSERT INTO afsprakencontrole VALUES ('P1', ?, ?, 'debiet', ?, 'te beoordelen', ?)",
            [
                ("dicht", "punt-1", 0.0, "De lozingsroute is onzeker."),
                ("ander", "punt-1", 0.0, "Ander scenario."),
                ("dicht", "ander-punt", 0.0, "Ander punt."),
                ("dicht", "punt-1", 1.0, "Andere waarde."),
            ],
        )
    package, audit = migrate_management_input(
        old, tmp_path / "nieuw.gpkg", {"dicht": "zomer_droog"}
    )
    data = managed_input(package)
    assert data.scenarios.at["zomer_droog", "scenarioid"] == "scenario-1"
    assert data.point_rules[0].state == "te beoordelen"
    assert data.point_rules[0].value == 0
    assert data.points.at["WSD-WK", "eenheid"] == "m³/s"
    unknown = next(rule for rule in data.point_rules if rule.code == "WSD-WK")
    assert unknown.value is None and unknown.state == "te beoordelen"
    assert unknown.review_reason == "Bronwaarde -0,86. Ongeldige bronwaarde."
    assert data.point_rules[0].review_reason == "De lozingsroute is onzeker."
    assert audit.is_file()
    with closing(connect(package)) as db, db:
        db.execute("ALTER TABLE inlaten_doorlaten RENAME COLUMN zomer_droog TO droog")
        db.execute(
            "UPDATE scenario SET scenario = 'droog' WHERE scenario = 'zomer_droog'"
        )
    renamed = managed_input(package)
    assert renamed.select("scenario-1", package, constant=8.64).code == "droog"
    assert renamed.point_rules[0].state == data.point_rules[0].state
    assert renamed.point_rules[0].review_reason == data.point_rules[0].review_reason
    with closing(connect(package)) as db, db:
        for function in ("ST_IsEmpty", "ST_MinX", "ST_MaxX", "ST_MinY", "ST_MaxY"):
            db.create_function(function, 1, lambda _: 0)
        db.execute("UPDATE inlaten_doorlaten SET functie = 'inlaten' WHERE code = 'P1'")
        db.execute("UPDATE inlaten_doorlaten SET droog = 0.5 WHERE code = 'WSD-WK'")
    assert all(not rule.review_reason for rule in managed_input(package).point_rules)


@pytest.mark.parametrize("error_type", [KeyboardInterrupt, KeyError])
def test_qgis_fout_na_publicatie_bewaart_complete_editie(
    tmp_path, completed_run, monkeypatch, error_type
):
    from afwateringseenheden import discharge_cli

    root = tmp_path / "edities"
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run, constant=8.64, root=root, name="qgis-fout", qgis_project=True
        )
    )

    def fail(*args, **kwargs):
        raise error_type("Onderbroken QGIS-proef")

    monkeypatch.setattr(discharge_cli, "create_discharge_project", fail)
    if error_type is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            discharge_cli.write_discharge_scenario(analysis, tmp_path, confirmed=True)
    else:
        discharge_cli.write_discharge_scenario(analysis, tmp_path, confirmed=True)
    edition = root / "qgis-fout"
    assert (edition / "afvoerkaart.gpkg").is_file()
    assert (edition / "controle.gpkg").is_file()
    assert discharge_cli.read_discharge_scenario(edition).constant == 8.64
    log = (edition / "analyse.log").read_text(encoding="utf-8")
    assert "QGIS-project" in log
    assert "Uitvoering mislukt" not in log


def _dry_group(tmp_path, *, closed, point_value=None):
    path = create_management_input(tmp_path / "waterverdeling.gpkg")
    first_exit = 0.0 if closed else 1.0
    second_rule, second_exit = ("m³/s", 0.0) if closed else ("Restant", None)
    with closing(connect(path)) as db, db:
        db.executemany(
            "INSERT INTO verdeelgroepen (groep, scenario, aansluiting, richting, regel, waarde) VALUES ('Grote Pand', 'zomer_droog', ?, ?, ?, ?)",
            [
                ("Vossenbeemd A", "In", None, None),
                ("Bakelse Aa B", "In", None, None),
                ("Kanaalaflaat 201K", "Uit", "m³/s", first_exit),
                ("Schabbert 257IA", "Uit", second_rule, second_exit),
                ("RWS", "Uit", "m³/s", 0.0),
            ],
        )
    _write_points(
        path,
        [
            {
                "code": code,
                "functie": "verdelen",
                "van_waterloop": waterloop,
                "eenheid": "m³/s",
                "zomer_droog": point_value if code == "201K" else None,
                "geometry": Point(6.5, 2.5),
            }
            for code, waterloop in [
                ("A", "bron-20"),
                ("B", "bron-30"),
                ("201K", "bron-40"),
                ("257IA", "bron-50"),
            ]
        ],
    )
    return path


@pytest.mark.parametrize(
    ("physical", "expected_physical", "expected_residue"),
    [
        ([], {(10, 20): 2.5, (10, 30): 2.5}, 0),
        ([(60, 40)], {(10, 20): 3, (10, 30): 2}, 0),
        ([(0, None)], {(10, 30): 5}, 0),
        ([(0, 0)], {}, 5),
    ],
)
def test_gedeeltelijke_inname_volgt_fysieke_vervolgroutes(
    tmp_path, completed_run, physical, expected_physical, expected_residue
):
    path = create_management_input(
        tmp_path / "waterverdeling.gpkg", scenarios=("proef",)
    )
    rows = [
        ("groep", "proef", "Beek", "In", "%", 50),
        ("groep", "proef", "extern: A", "Uit", "max m³/s", 2),
        ("groep", "proef", "extern: B", "Uit", "Restant", None),
    ]
    with closing(connect(path)) as db, db:
        db.executemany(
            "INSERT INTO verdeelgroepen (groep, scenario, aansluiting, richting, regel, waarde) VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
    points = [
        {
            "code": "Beek",
            "functie": "verdelen",
            "eenheid": "%",
            "van_waterloop": "bron-10",
            "geometry": Point(2.5, 2.5),
        }
    ]
    for segment, value in zip(
        (20, 30), physical[0] if physical else (None, None), strict=True
    ):
        if value is not None:
            points.append(
                points[0]
                | {
                    "code": str(segment),
                    "classificatie": "uitlaat",
                    "naar_waterloop": f"bron-{segment}",
                    "proef": value,
                }
            )
    _write_points(path, points)
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run,
            constant=10 * 86400000 / 3,
            distribution=path,
            selected="proef",
        )
    )
    relations = {row.code: row.edge for row in analysis.managed.relations}
    for code, expected in (("Beek", 5), ("extern: A", 2), ("extern: B", 3)):
        assert analysis.result.passages[relations[code]].known == pytest.approx(
            expected
        )
    actual_physical = {
        edge: flow.known
        for edge, flow in analysis.result.passages.items()
        if edge in {(10, 20), (10, 30)}
    }
    assert actual_physical == pytest.approx(expected_physical)
    residue = sum(
        row["q_bekend_m3s"]
        for row in analysis.result.balance_rows
        if row["segment_id"] == 10 and row["bestemming"] == "onverdeeld"
    )
    assert residue == pytest.approx(expected_residue)
    assert any("na de groepsinname" in note for note in analysis.warnings) == bool(
        expected_residue
    )
    assert not analysis.rules.external_supply
    assert sum(
        row["q_bekend_m3s"] for row in analysis.result.balance_rows
    ) == pytest.approx(sum(flow.known for flow in analysis.local.flows.values()))


@pytest.mark.parametrize(
    ("available", "exit_rules", "expected", "residue"),
    [
        (2, [("m³/s", 2, 4), ("max m³/s", 2, 0)], [2, 0], 0),
        (2, [("max m³/s", 1, None), ("max m³/s", 3, None)], [0.5, 1.5], 0),
        (5, [("max m³/s", 2, None)], [2], 3),
        (5, [(None, None, None)], [5], 0),
    ],
)
def test_volgorde_groepsuitgangen(
    tmp_path, completed_run, available, exit_rules, expected, residue
):
    path = create_management_input(
        tmp_path / "waterverdeling.gpkg", scenarios=("proef",)
    )
    _write_points(
        path,
        [
            {
                "code": "Beek",
                "functie": "verdelen",
                "eenheid": "%",
                "van_waterloop": "bron-10",
                "geometry": Point(2.5, 2.5),
            },
        ],
    )
    names = [f"extern: {label}" for label in ("A", "B")[: len(exit_rules)]]
    with closing(connect(path)) as db, db:
        db.executemany(
            "INSERT INTO verdeelgroepen (groep, scenario, aansluiting, richting, regel, waarde, prioriteit) VALUES ('groep', 'proef', ?, ?, ?, ?, ?)",
            [
                ("Beek", "In", None, None, None),
                *(
                    (name, "Uit", *rule)
                    for name, rule in zip(names, exit_rules, strict=True)
                ),
            ],
        )
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run,
            constant=available * 86400000 / 3,
            distribution=path,
            selected="proef",
        )
    )
    (node,) = analysis.managed.groups.values()
    relations = {row.code: row.edge for row in analysis.managed.relations}
    assert [
        analysis.result.passages[relations[name]].known for name in names
    ] == pytest.approx(expected)
    assert sum(
        row["q_bekend_m3s"]
        for row in analysis.result.balance_rows
        if row["segment_id"] == node and row["bestemming"] == "onverdeeld"
    ) == pytest.approx(residue)
    assert any(
        "Groep groep, scenario proef:" in note for note in analysis.warnings
    ) == bool(residue)


@pytest.mark.parametrize(
    ("available", "priorities", "expected"),
    [
        (0.25, (1, 2), (0.25, 0.0, 0.0)),
        (1.25, (1, 2), (0.5, 0.75, 0.0)),
        (14.0, (1, 2), (0.5, 12.0, 1.5)),
        (1.25, (2, 1), (0.0, 1.25, 0.0)),
        (1.25, (1, 1), (0.05, 1.2, 0.0)),
        (1.25, (None, None), (0.05, 1.2, 0.0)),
    ],
)
def test_prioriteit_per_groepsuitgang(
    tmp_path, completed_run, available, priorities, expected
):
    package = _dry_group(tmp_path, closed=False)
    codes = ("Kanaalaflaat 201K", "Schabbert 257IA", "RWS")
    with closing(connect(package)) as db, db:
        db.executemany(
            "UPDATE verdeelgroepen SET regel=?, waarde=?, prioriteit=? WHERE aansluiting=?",
            [
                ("m³/s", 0.5, priorities[0], codes[0]),
                ("m³/s", 12.0, priorities[1], codes[1]),
                ("Restant", None, None, codes[2]),
            ],
        )
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run,
            constant=available * 86400000 / 9,
            distribution=package,
            selected="zomer_droog",
        )
    )
    relations = {row.code: row for row in analysis.managed.relations}
    delivered = [analysis.result.passages[relations[code].edge].known for code in codes]
    assert delivered == pytest.approx(expected)
    assert sum(delivered) == pytest.approx(available)


@pytest.mark.parametrize(
    ("code", "priority"), [("201K", -1), ("201K", 1.5), ("A", 1), ("257IA", 1)]
)
def test_prioriteit_vereist_geheel_getal_en_debietvraag(tmp_path, code, priority):
    package = _dry_group(tmp_path, closed=False)
    with closing(connect(package)) as db, db:
        assert (
            db.execute(
                "UPDATE verdeelgroepen SET prioriteit=? WHERE aansluiting LIKE ?",
                (priority, "% " + code),
            ).rowcount
            == 1
        )
    with pytest.raises(ValueError, match="prioriteit"):
        managed_input(package)


def test_bestaande_beheertabel_zonder_prioriteitskolom(tmp_path):
    package = _dry_group(tmp_path, closed=False)
    with closing(connect(package)) as db, db:
        db.execute("ALTER TABLE verdeelgroepen DROP COLUMN prioriteit")
    assert all(rule.priority is None for rule in managed_input(package).group_rules)


def test_groep_met_bewust_alle_takken_dicht_boekt_onverdeelde_afvoer(
    tmp_path, completed_run
):
    package = _dry_group(tmp_path, closed=True)
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run,
            constant=2 * 86400000 / 9,
            distribution=package,
            selected="zomer_droog",
        )
    )
    (node,) = analysis.managed.groups.values()
    rows = [row for row in analysis.result.balance_rows if row["segment_id"] == node]
    assert len(rows) == 1 and rows[0]["bestemming"] == "onverdeeld"
    assert rows[0]["q_bekend_m3s"] == pytest.approx(2)
    assert any(
        "Grote Pand" in message and "onverdeeld" in message
        for message in analysis.warnings
    )


@pytest.mark.parametrize(("inflow", "delivery", "rest"), [(5, 1, 4), (0.8, 0.8, 0)])
def test_droog_kanaalaflaat_201k_en_hernoemen_behouden_regel_id(
    tmp_path, completed_run, inflow, delivery, rest
):
    from dataclasses import replace

    package = _dry_group(tmp_path, closed=False)
    options = DischargeOptions(
        completed_run,
        constant=inflow * 86400000 / 9,
        distribution=package,
        selected="zomer_droog",
    )
    before = analyse_discharge(options)
    links = {relation.code: relation for relation in before.managed.relations}
    assert links["Kanaalaflaat 201K"].edge[1] == 40
    assert before.result.passages[
        links["Kanaalaflaat 201K"].edge
    ].known == pytest.approx(delivery)
    assert before.result.passages[links["Schabbert 257IA"].edge].known == pytest.approx(
        rest
    )
    with closing(connect(package)) as db, db:
        db.execute("ALTER TABLE inlaten_doorlaten RENAME COLUMN zomer_droog TO droog")
        db.execute(
            "UPDATE scenario SET scenario = 'droog' WHERE scenario = 'zomer_droog'"
        )
        db.execute(
            "UPDATE verdeelgroepen SET scenario = 'droog' WHERE scenario = 'zomer_droog'"
        )
    after = analyse_discharge(replace(options, selected="droog"))
    assert {
        relation.code: relation.rule_id for relation in after.managed.relations
    } == {code: relation.rule_id for code, relation in links.items()}


def test_migratie_rapporteert_oude_belasting_en_behoudt_sluiting_zonder_regelsoort(
    tmp_path,
):
    import json

    from afwateringseenheden.distribution_cli import create_example_distribution
    from afwateringseenheden.management_migration import (
        migrate_management_input,
    )

    original = create_example_distribution(tmp_path / "historisch.gpkg")
    with closing(connect(original)) as db, db:
        for function in ("ST_IsEmpty", "ST_MinX", "ST_MaxX", "ST_MinY", "ST_MaxY"):
            db.create_function(function, 1, lambda _: 0)
        db.execute("UPDATE verdeelpunt SET aansluiting = 'passage'")
        db.execute(
            "UPDATE verdeelregel SET debiet = NULL, soortverdeelregel = NULL WHERE verdeelregelid = 'regel-1'"
        )
        db.execute(
            "UPDATE scenario SET belastingtype = 'raster', mm_per_dag = NULL, rasterpad = 'belasting.tif' WHERE code = 'half'"
        )
    package, audit = migrate_management_input(
        original, tmp_path / "beheer.gpkg", {"dicht": "zomer_droog", "half": "zomer"}
    )
    info = json.loads(audit.read_text(encoding="utf-8"))["belasting"]
    assert info["gedeeld"] is None
    assert info["per_scenario"]["zomer_droog"] == {
        "afvoerfactor_pct": 100,
        "optie": "--mm-per-dag",
        "waarde": 8.64,
    }
    assert info["per_scenario"]["zomer"] == {
        "afvoerfactor_pct": 100,
        "optie": "--afvoerraster",
        "waarde": str(tmp_path / "belasting.tif"),
    }
    result = managed_input(package)
    explicit = next(
        rule for rule in result.point_rules if rule.scenario == "zomer_droog"
    )
    assert explicit.state == "dicht" and explicit.value == 0
    assert result.select("zomer_droog", package, constant=8.64).constant == 8.64


@pytest.mark.parametrize("value", [0.0, 0.5, None])
def test_puntwaarde_conflicteert_met_groep_ook_bij_nul(tmp_path, value):
    path = _dry_group(tmp_path, closed=False, point_value=value)
    if value is None:
        data = managed_input(path)
        assert all(rule.code != "201K" for rule in data.point_rules)
    else:
        with pytest.raises(
            ValueError,
            match="201K, groep Grote Pand, scenario zomer_droog.*Maak het puntveld leeg",
        ):
            managed_input(path)


@pytest.mark.parametrize(
    ("inflow", "shares", "unallocated"), [(10, (4, 1, 2), 3), (5, (2, 1, 2), 0)]
)
def test_wv05_groep_zonder_restant_herverdeelt_overschot_niet(
    tmp_path, completed_run, inflow, shares, unallocated
):
    package = _dry_group(tmp_path, closed=False)
    with closing(connect(package)) as db, db:
        db.execute("DELETE FROM verdeelgroepen WHERE richting = 'Uit'")
        db.executemany(
            "INSERT INTO verdeelgroepen (groep, scenario, aansluiting, richting, regel, waarde) VALUES ('Grote Pand', 'zomer_droog', ?, 'Uit', ?, ?)",
            [
                ("Kanaalaflaat 201K", "%", 40),
                ("Schabbert 257IA", "m³/s", 1),
                ("RWS", "m³/s", 2),
            ],
        )
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run,
            constant=inflow * 86400000 / 9,
            distribution=package,
            selected="zomer_droog",
        )
    )
    rows = {relation.code: relation.edge for relation in analysis.managed.relations}
    edges = [rows[name] for name in ("Kanaalaflaat 201K", "Schabbert 257IA", "RWS")]
    assert tuple(
        analysis.result.passages[edge].known for edge in edges
    ) == pytest.approx(shares)
    (node,) = analysis.managed.groups.values()
    rest = [
        row
        for row in analysis.result.balance_rows
        if row["segment_id"] == node and row["bestemming"] == "onverdeeld"
    ]
    messages = [message for message in analysis.warnings if "Grote Pand" in message]
    if unallocated:
        assert [row["q_bekend_m3s"] for row in rest] == pytest.approx([unallocated])
        assert len(messages) == 1
        assert (
            "scenario zomer_droog: aanvoer 10 m³/s, verdeeld 7 m³/s, onverdeeld 3 m³/s"
            in messages[0]
        )
    else:
        assert not rest and not messages
    assert not any("herverdeeld" in message for message in analysis.warnings)


def test_gesloten_kanaalaflaat_onderbreekt_alleen_de_groepsroute(
    tmp_path, completed_run
):
    package = _dry_group(tmp_path, closed=False)
    with closing(connect(package)) as db, db:
        db.execute(
            "UPDATE verdeelgroepen SET waarde = 0 WHERE aansluiting = 'Kanaalaflaat 201K'"
        )
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run,
            constant=2 * 86400000 / 9,
            distribution=package,
            selected="zomer_droog",
        )
    )
    route = next(
        relation
        for relation in analysis.managed.relations
        if relation.code == "Kanaalaflaat 201K"
    )
    assert route.state == "dicht" and route.edge is None
    assert analysis.local.flows[40].known > 0
    assert analysis.result.flows[40] == analysis.local.flows[40]


def test_migratie_eist_bewuste_vervanging_en_bewaart_de_oude_nulregel(tmp_path):
    import json

    from afwateringseenheden.management_migration import (
        migrate_management_input,
    )
    from afwateringseenheden.water_distribution import (
        create_water_distribution,
    )
    from shapely.geometry import LineString
    from test_water_distribution import _append

    source = create_water_distribution(tmp_path / "oud.gpkg")
    inlet, group, outlet = Point(0, 0), Point(1, 0), Point(2, 0)
    _append(
        source,
        "verdeelpunt",
        [
            {"verdeelpuntid": "up", "code": "A", "aansluiting": "einde"},
            {"verdeelpuntid": "down", "code": "B", "aansluiting": "begin"},
        ],
        [inlet, outlet],
    )
    _append(
        source,
        "verdeelgroep",
        [{"verdeelgroepid": "g", "code": "g", "naam": "Pand"}],
        [group],
    )
    _append(
        source,
        "verdeelrelatie",
        [
            {
                "verdeelrelatieid": "in",
                "code": "In",
                "vanverdeelpuntid": "up",
                "verdeelgroepid": "g",
            },
            {
                "verdeelrelatieid": "uit",
                "code": "Uit",
                "naarverdeelpuntid": "down",
                "verdeelgroepid": "g",
            },
        ],
        [LineString([inlet, group]), LineString([group, outlet])],
    )
    with closing(connect(source)) as db, db:
        db.execute("INSERT INTO scenario (scenarioid, code) VALUES ('s', 'zomer')")
        db.executemany(
            "INSERT INTO verdeelregel (scenarioid, verdeelregelid, verdeelpuntid, verdeelrelatieid, toestand, soortverdeelregel, debiet) VALUES ('s', ?, ?, ?, ?, ?, ?)",
            [
                ("regel-in", None, "in", "open", None, None),
                ("regel-uit", None, "uit", "open", "debiet", 12.0),
                ("regel-nul", "down", None, "dicht", "debiet", 0.0),
            ],
        )
        db.execute(
            "UPDATE verdeelregel SET prioriteit=2 WHERE verdeelregelid='regel-uit'"
        )
    new = tmp_path / "waterverdeling.gpkg"
    with pytest.raises(
        ValueError, match="B, groep Pand, scenario zomer.*vervang-puntregel"
    ):
        migrate_management_input(source, new)
    assert not new.exists()
    package, audit = migrate_management_input(
        source, new, replace_point_rules={"B": "De groep beheert deze tak."}
    )
    info = json.loads(audit.read_text(encoding="utf-8"))["vervallen_puntafspraken"]
    assert (
        len(info) == 1
        and info[0]["code"] == "B"
        and info[0]["reden"] == "De groep beheert deze tak."
    )
    assert info[0]["historische_regels"][0]["toestand"] == "dicht"
    assert info[0]["historische_regels"][0]["debiet"] == 0
    data = managed_input(package)
    assert not data.point_rules
    assert any(
        rule.code == "B" and rule.value == 12 and rule.priority == 2
        for rule in data.group_rules
    )


def test_leeg_scenario_neemt_geen_sluiting_uit_ander_scenario_over(
    tmp_path, completed_run
):
    path = create_management_input(tmp_path / "waterverdeling.gpkg")
    _write_points(
        path,
        [
            {
                "code": "S1",
                "functie": "inlaten",
                "classificatie": "inlaat",
                "kunstwerktype": "stuw",
                "eenheid": "m3/s",
                "zomer": 0.0,
                "van_waterloop": "bron-50",
                "naar_waterloop": "bron-60",
                "geometry": Point(9.5, 2.5),
            }
        ],
    )

    def scenario(name):
        return analyse_discharge(
            DischargeOptions(
                completed_run, distribution=path, selected=name, constant=2.0
            )
        )

    assert scenario("zomer").result.passages[50, 60].known == 0
    winter = scenario("winter")
    assert (50, 60) not in winter.blocked
    assert winter.result.passages[50, 60].known > 0


def test_aanvulling_dicht_zonder_getal_laat_water_door(tmp_path, completed_run):
    path = create_management_input(tmp_path / "gesloten.gpkg")
    _write_points(
        path,
        [
            {
                "code": "S1",
                "functie": "aanvullen",
                "classificatie": "inlaat",
                "eenheid": "m³/s",
                "zomer_status": "dicht",
                "van_waterloop": "bron-50",
                "naar_waterloop": "bron-60",
                "geometry": Point(9.5, 2.5),
            }
        ],
    )
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run, distribution=path, selected="zomer", constant=8.64
        )
    )
    (link,) = analysis.managed.links
    assert link["q_aanvoer_extern_m3s"] == 0
    assert link["q_totaal_m3s"] == link["q_bovenstrooms_m3s"] > 0
