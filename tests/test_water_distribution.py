"""Toets waterverdeling van het beheerbestand tot kaart, balans en herhaling."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from sqlite3 import connect
from xml.etree import ElementTree
from zipfile import ZipFile

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import pytest
import rasterio
import test_afwateringseenheden_upstream
from afwateringseenheden import source_version
from afwateringseenheden.discharge_rules import prepare_intake_links
from afwateringseenheden.distribution_archive import (
    checksum,
    manifest_hash,
    snapshot_package,
)
from afwateringseenheden.qgis_project import _qgis_command
from afwateringseenheden.specific_discharge import (
    Flow,
    Rule,
    route_discharge,
)
from afwateringseenheden.upstream_network import DrainageNetwork
from afwateringseenheden.water_distribution import (
    apply_water_distribution,
    create_water_distribution,
    read_water_distribution,
)
from rasterio.transform import from_origin
from shapely.geometry import LineString, Point
from test_discharge import (
    CRS,
    DischargeOptions,
    _balance,
    _seasons_run,
    analyse_discharge,
    downstream,
    read_discharge_scenario,
    write_discharge_scenario,
)
from test_discharge import (
    discharge_cli as management_cli,
)

completed_run = test_afwateringseenheden_upstream.completed_run


def _append(path, layer, rows, geometry):
    fields = pyogrio.read_info(path, layer=layer)["fields"]
    frame = gpd.GeoDataFrame(rows, geometry=geometry, crs=CRS)
    frame = frame.reindex(columns=[*fields, "geometry"])
    pyogrio.write_dataframe(frame, path, layer=layer, append=True)


@pytest.fixture
def package(tmp_path):
    path = create_water_distribution(tmp_path / "waterverdeling.gpkg")
    points = {
        "a": (Point(6.5, 2.5), "einde", 20, None),
        "b": (Point(6.5, 2.5), "einde", 30, None),
        "kanaalaflaat": (Point(8, 1), "grens", None, "overig"),
        "schabbert": (Point(6.5, 2.5), "begin", 50, None),
        "rws": (Point(10, 0), "grens", None, "rws"),
    }
    group = Point(7, 0)
    _append(
        path,
        "verdeelpunt",
        [
            {
                "verdeelpuntid": key,
                "aansluiting": end,
                "segment_id": segment,
                "grensbestemming": boundary,
            }
            for key, (_, end, segment, boundary) in points.items()
        ],
        [row[0] for row in points.values()],
    )
    _append(path, "verdeelgroep", [{"verdeelgroepid": "groep", "code": "VG"}], [group])
    relations = {
        "aanvoer_a": ("a", None),
        "aanvoer_b": ("b", None),
        "aflaat": (None, "kanaalaflaat"),
        "schabbert": (None, "schabbert"),
        "rest_rws": (None, "rws"),
    }
    _append(
        path,
        "verdeelrelatie",
        [
            {
                "verdeelrelatieid": key,
                "code": key,
                "vanverdeelpuntid": source,
                "naarverdeelpuntid": target,
                "verdeelgroepid": "groep",
            }
            for key, (source, target) in relations.items()
        ],
        [
            LineString(
                [
                    points[source][0] if source else group,
                    points[target][0] if target else group,
                ]
            )
            for source, target in relations.values()
        ],
    )
    with closing(connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        for code, inflow in (
            ("droog", 5),
            ("laag", 0.8),
            ("nul", 0),
            ("natlaag", 5),
            ("zomer", 20),
            ("winter", 20),
            ("dicht", 5),
        ):
            db.execute(
                "INSERT INTO scenario(scenarioid,code,naam,belastingtype,mm_per_dag) VALUES (?,?,?,?,?)",
                (f"id-{code}", code, code, "constant", inflow * 86_400_000 / 9),
            )
            rules = [
                ("aanvoer_a", "open", None, None, None, None),
                ("aanvoer_b", "open", None, None, None, None),
            ]
            if code in {"zomer", "winter", "natlaag"}:
                rules.extend(
                    [
                        ("aflaat", "dicht", None, None, None, None),
                        (
                            "schabbert",
                            "begrensd",
                            None,
                            None,
                            None,
                            16 if code == "winter" else 12,
                        ),
                        ("rest_rws", "open", "rest", None, None, None),
                    ]
                )
            elif code == "dicht":
                rules.extend(
                    [
                        ("aflaat", "open", "percentage", None, 0, None),
                        ("schabbert", "open", "percentage", None, 0, None),
                    ]
                )
            else:
                rules.extend(
                    [
                        ("aflaat", "open", "debiet", 1, None, None),
                        ("schabbert", "open", "rest", None, None, None),
                    ]
                )
            db.executemany(
                "INSERT INTO verdeelregel(verdeelregelid,scenarioid,verdeelrelatieid,toestand,"
                "soortverdeelregel,debiet,percentage,maximumdebiet) VALUES (?,?,?,?,?,?,?,?)",
                [(f"{code}-{rule[0]}", f"id-{code}", *rule) for rule in rules],
            )
    return path


@pytest.mark.parametrize(
    ("code", "aflaat", "schabbert", "rws", "unallocated"),
    [
        ("droog", 1, 4, 0, 0),
        ("laag", 0.8, 0, 0, 0),
        ("nul", 0, 0, 0, 0),
        ("natlaag", 0, 5, 0, 0),
        ("zomer", 0, 12, 8, 0),
        ("winter", 0, 16, 4, 0),
        ("dicht", 0, 0, 0, 5),
    ],
)
def test_groep_van_beheerbestand_tot_waterbalans(
    package,
    completed_run,
    tmp_path,
    code,
    aflaat,
    schabbert,
    rws,
    unallocated,
):
    options = DischargeOptions(
        completed_run,
        distribution=package,
        selected=code,
        root=tmp_path / "edities",
        name=f"proef-{code}",
    )
    analysis = analyse_discharge(options)
    contributing = analysis.scenario_routing.select(analysis.run.network, [50])
    assert set(contributing) == ({50} if code == "dicht" else {10, 20, 30, 50})
    path = write_discharge_scenario(analysis, tmp_path, confirmed=True)
    control = path / "controle.gpkg"
    relations = pyogrio.read_dataframe(control, layer="verdeelrelaties").set_index(
        "code"
    )
    balance = pyogrio.read_dataframe(control, layer="waterbalans").iloc[0]
    group = pyogrio.read_dataframe(control, layer="verdeelgroepen").iloc[0]
    segments = pyogrio.read_dataframe(
        path / "afvoerkaart.gpkg", layer="debieten"
    ).set_index("segment_id")
    assert pd.isna(relations.at["aanvoer_a", "soortverdeelregel"])
    assert relations.at["aanvoer_a", "rekenwijze"] == "rest"
    if code in {"natlaag", "zomer", "winter"}:
        assert pd.isna(relations.at["aflaat", "soortverdeelregel"])
        assert relations.at["aflaat", "rekenwijze"] == "gesloten"
        links = pyogrio.read_dataframe(control, layer="koppelingen_waterverdeling")
        assert (
            links.loc[links.verdeelpuntid == "kanaalaflaat", "aansluiting"].item()
            == "grens"
        )
    assert relations.at["aflaat", "q_m3s"] == pytest.approx(aflaat)
    assert relations.at["schabbert", "q_m3s"] == pytest.approx(schabbert)
    assert segments.at[50, "q_m3s"] == pytest.approx(
        schabbert + segments.at[50, "q_lokaal_m3s"]
    )
    assert segments.at[60, "q_m3s"] == pytest.approx(
        segments.at[50, "q_m3s"] + segments.at[60, "q_lokaal_m3s"]
    )
    assert balance.q_aanvoer_extern_m3s == 0
    assert balance.q_afgifte_rws_m3s == pytest.approx(rws)
    assert balance.q_afgifte_grens_m3s == pytest.approx(aflaat)
    assert balance.q_onverdeeld_m3s == pytest.approx(unallocated)
    assert balance.balansverschil_m3s == pytest.approx(0, abs=1e-9)
    assert group.balansverschil_m3s == pytest.approx(0, abs=1e-9)
    assert any("blijft onverdeeld" in warning for warning in analysis.warnings) == bool(
        unallocated
    )

    if code == "zomer":
        package.unlink()
        repeated = analyse_discharge(read_discharge_scenario(path))
        assert repeated.result.flows == analysis.result.flows
        metadata = json.loads((path / "scenario.json").read_text(encoding="utf-8"))
        assert metadata["beheerscenario"]["scenarioid"] == "id-zomer"
        assert metadata["basismanifest_sha256"]
        (completed_run / "run.json").write_text("{}", encoding="utf-8")
        with pytest.raises(ValueError, match="basisrun"):
            analyse_discharge(read_discharge_scenario(path))


def test_raster_inclusief_zijbestanden_uit_momentopname(
    package, completed_run, tmp_path
):
    raster = tmp_path / "bron.tif"
    with (
        rasterio.Env(GDAL_TIFF_INTERNAL_MASK=False),
        rasterio.open(
            raster,
            "w",
            driver="GTiff",
            width=11,
            height=5,
            count=1,
            dtype="float64",
            crs=CRS,
            transform=from_origin(0, 5, 1, 1),
        ) as dst,
    ):
        dst.write(np.full((5, 11), 86_400_000.0), 1)
        dst.write_mask(np.full((5, 11), 255, dtype="uint8"))
    auxiliary = tmp_path / "bron.tif.aux.xml"
    auxiliary.write_text("<PAMDataset/>", encoding="utf-8")
    with closing(connect(package)) as db, db:
        db.execute(
            "UPDATE scenario SET belastingtype='raster', mm_per_dag=NULL, rasterpad=?, rasterpercentage=50 WHERE code='droog'",
            (raster.name,),
        )
    options = DischargeOptions(
        completed_run,
        distribution=package,
        selected="id-droog",
        root=tmp_path / "edities",
    )
    from rasterio.shutil import copy as copy_raster

    vrt = tmp_path / "bron.vrt"
    copy_raster(raster, vrt, driver="VRT")
    disguised = tmp_path / "verwijzing.tif"
    disguised.write_bytes(vrt.read_bytes())
    with closing(connect(package)) as db, db:
        db.execute("UPDATE scenario SET rasterpad=? WHERE code='droog'", (vrt.name,))
    with pytest.raises(ValueError, match="GeoTIFF"):
        analyse_discharge(options)
    with pytest.raises(ValueError, match="GeoTIFF"):
        analyse_discharge(DischargeOptions(completed_run, raster=disguised))
    with closing(connect(package)) as db, db:
        db.execute("UPDATE scenario SET rasterpad=? WHERE code='droog'", (raster.name,))
    analysis = analyse_discharge(options)
    raster.unlink()
    auxiliary.unlink()
    path = write_discharge_scenario(analysis, tmp_path, confirmed=True)
    assert (path / "afvoerraster.tif.msk").is_file()
    assert (path / "afvoerraster.tif.aux.xml").read_text(
        encoding="utf-8"
    ) == "<PAMDataset/>"
    path = path.rename(tmp_path / "verplaatst")
    repeated = analyse_discharge(read_discharge_scenario(path))
    assert repeated.result.flows == analysis.result.flows
    (path / "afvoerraster.tif.msk").write_bytes(b"gewijzigd")
    with pytest.raises(ValueError, match="ontbreekt of is gewijzigd"):
        read_discharge_scenario(path)


def test_leeg_schema_en_wal_snapshot(tmp_path, package):
    empty = create_water_distribution(tmp_path / "leeg.gpkg")
    data = read_water_distribution(empty)
    assert data.scenarios.empty
    with pytest.raises(FileExistsError):
        create_water_distribution(empty)

    copy = tmp_path / "archief.gpkg"
    with closing(connect(package)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("UPDATE scenario SET naam='Gewijzigd' WHERE code='droog'")
        writer.commit()
        snapshot_package(package, copy)
        writer.execute("UPDATE scenario SET naam='Daarna' WHERE code='droog'")
        writer.commit()
    assert read_water_distribution(copy).select("droog", copy).name == "Gewijzigd"


def test_onbekend_aanbod_boven_afnamedrempel():
    result = route_discharge(
        {1: {2, 3}, 2: set(), 3: set()},
        {1: Flow(unknown=True)},
        set(),
        {(1, 2): Rule("debiet", 2), (1, 3): Rule("rest", 0)},
        set(),
        set(),
        managed={1},
    )
    assert result.passages[1, 2] == Flow(unknown=True)
    assert result.passages[1, 3] == Flow(known=0, unknown=True)


@pytest.mark.parametrize(
    ("state", "kind", "value", "aanloop", "na_inlaat", "zijtak", "restant"),
    [
        ("open", "debiet", 0.2, 0.05, 0.2, 0.85, 0.0),
        ("open", "debiet", 0.2, 0.3, 0.2, 1.0, 0.1),
        ("open", "percentage", 0.0, 0.02, 0.0, 1.0, 0.02),
        ("dicht", "debiet", 0.0, 0.02, 0.0, 1.0, 0.02),
    ],
)
@pytest.mark.parametrize(
    ("category", "role"), [("inlaat", "inname"), ("doorlaat", "verdeling")]
)
@pytest.mark.parametrize("with_split", [True, False])
def test_geregelde_passage_met_en_zonder_bovenstroomse_splitsing(
    tmp_path,
    state,
    kind,
    value,
    aanloop,
    na_inlaat,
    zijtak,
    restant,
    category,
    role,
    with_split,
):
    path = create_water_distribution(tmp_path / "inlaat.gpkg")
    _append(
        path,
        "verdeelpunt",
        [
            {
                "verdeelpuntid": "p",
                "soortverdeelpunt": category,
                "bronrol": role,
                "aansluiting": "passage",
                "segment_id": 4,
                "naar_segment": 5,
                "bron_id": "aanloop",
                "uit_bron_id": "na-stuw",
            }
        ],
        [Point(3, 0)],
    )
    with closing(connect(path)) as db, db:
        db.execute(
            "INSERT INTO scenario(scenarioid, code, belastingtype, mm_per_dag) "
            "VALUES ('s', 's', 'constant', 1)"
        )
        db.execute(
            "INSERT INTO verdeelregel(verdeelregelid, scenarioid, verdeelpuntid, "
            "toestand, soortverdeelregel, debiet, percentage) VALUES ('r', 's', 'p', ?, ?, ?, ?)",
            (
                state,
                kind,
                value if kind == "debiet" else None,
                value if kind == "percentage" else None,
            ),
        )
    data = read_water_distribution(path)
    run = _seasons_run()
    graph = downstream(run.network)
    if not with_split:
        graph[1].remove(3)
    local = {1: Flow(1.0), 2: Flow(aanloop)}
    blocked = {(4, 5)}
    rules = {}
    managed = apply_water_distribution(
        data,
        data.select("s", path),
        run.network,
        graph,
        blocked,
        rules,
        local_flows=local,
    )
    result = route_discharge(
        graph,
        local,
        blocked,
        rules,
        set(),
        set(),
        intake_remainders=managed.intake_remainders,
        managed=managed.controlled,
    )
    if with_split:
        assert managed.intake_without_split == set()
        assert result.passages[1, 3].value == pytest.approx(zijtak)
    else:
        assert managed.intake_without_split == {4}
        restant = 1.0 + aanloop - na_inlaat
    assert result.flows[5].value == pytest.approx(na_inlaat)
    assert _balance(result, "restant_inlaat") == pytest.approx(restant)
    assert _balance(result, "onverdeeld") == 0


@pytest.mark.parametrize(
    ("cap", "target_b", "rest", "unknown"),
    [
        (None, 8, 0, False),
        (6.0, 6, 2, True),
    ],
)
def test_percentagetak_ontvangt_overschot_aanvrager(cap, target_b, rest, unknown):
    result = route_discharge(
        {1: {2, 3}, 2: set(), 3: set()},
        {1: Flow(10, unknown=True)},
        set(),
        {(1, 2): Rule("debiet", 2), (1, 3): Rule("percentage", 50, cap)},
        set(),
        set(),
        managed={1},
    )
    assert result.passages[1, 2] == Flow(2)
    assert result.passages[1, 3] == Flow(target_b, unknown=not unknown)
    assert _balance(result, "onverdeeld") == rest
    assert any("Restant herverdeeld" in notice.message() for notice in result.notices)


@pytest.mark.parametrize(
    ("role", "connection", "has_rijkswater", "supply", "is_blocked"),
    [
        ("externe bron", None, False, 0, False),
        ("externe bron", "bron", False, 1, False),
        ("rijkswaterinlaat", "bron", False, 0, False),
        ("rijkswaterinlaat", "bron", True, 0, False),
        ("rijkswaterinlaat", "passage", True, 0, False),
    ],
)
def test_externe_aanvoer_vereist_bevestiging_en_komt_eenmaal_in_balans(
    tmp_path, completed_run, role, connection, has_rijkswater, supply, is_blocked
):
    metadata = completed_run / "run.json"
    values = json.loads(metadata.read_text(encoding="utf-8"))
    values["parameters"]["met_rijkswateren"] = has_rijkswater
    metadata.write_text(json.dumps(values), encoding="utf-8")
    package = create_water_distribution(tmp_path / "aanvoer.gpkg")
    _append(
        package,
        "verdeelpunt",
        [
            {
                "verdeelpuntid": "p",
                "code": "P",
                "soortverdeelpunt": "inlaat",
                "bronrol": role,
                "aansluiting": connection,
                "segment_id": 50,
                "naar_segment": 60,
                "bron_id": "bron-50",
                "uit_bron_id": "bron-60",
            }
        ],
        [Point(9.5, 2.5)],
    )
    with closing(connect(package)) as db, db:
        db.execute(
            "INSERT INTO scenario(scenarioid, code, belastingtype, mm_per_dag) "
            "VALUES ('s', 's', 'constant', 86400000)"
        )
        db.execute(
            "INSERT INTO verdeelregel(verdeelregelid, scenarioid, verdeelpuntid, "
            "toestand, soortverdeelregel, debiet) VALUES ('r', 's', 'p', 'open', 'debiet', 1)"
        )
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run,
            distribution=package,
            selected="s",
            root=tmp_path / "edities",
        )
    )
    assert ((50, 60) in analysis.blocked) == is_blocked
    if not connection or role == "rijkswaterinlaat" and connection == "bron":
        assert any("Verdeelpunt P" in warning for warning in analysis.warnings)
    if supply and role == "externe bron":
        assert analysis.result.passages[50, 60].known > 0
    assert sum(analysis.rules.external_supply.values()) == supply
    edition = write_discharge_scenario(analysis, tmp_path, confirmed=True)
    balance = pyogrio.read_dataframe(
        edition / "controle.gpkg", layer="waterbalans"
    ).iloc[0]
    assert balance.q_aanvoer_extern_m3s == supply
    assert balance.balansverschil_m3s == pytest.approx(0, abs=1e-9)


def test_technische_invoer_negeert_ongeldige_regel_buiten_het_gekozen_scenario(package):
    with closing(connect(package)) as db, db:
        db.execute(
            "UPDATE verdeelregel SET toestand='ongeldig' WHERE scenarioid='id-droog'"
        )
    active = read_water_distribution(package, selection="zomer")
    assert set(active.rules.scenarioid) == {"id-zomer"}
    with pytest.raises(ValueError, match="Ongeldige instellingen"):
        read_water_distribution(package, selection="droog")


def test_strijdige_afgeleide_tak_behoudt_twee_fysieke_regels(tmp_path):
    base = _seasons_run().network
    extra_segment = gpd.GeoDataFrame(
        {"segment_id": [6], "bron_id": ["na-gemaal"]},
        geometry=[LineString([(4, 0), (5, 0)])],
        crs=CRS,
    )
    extra_connection = gpd.GeoDataFrame(
        {"van_segment": [5], "naar_segment": [6]},
        geometry=[Point(4, 0)],
        crs=CRS,
    )
    network = DrainageNetwork(
        pd.concat([base.segments, extra_segment], ignore_index=True),
        pd.concat([base.connections, extra_connection], ignore_index=True),
    )
    graph = downstream(network)
    path = create_water_distribution(tmp_path / "inlaten.gpkg")
    _append(
        path,
        "verdeelpunt",
        [
            {
                "verdeelpuntid": "p1",
                "code": "275JD",
                "soortverdeelpunt": "inlaat",
                "aansluiting": "passage",
                "segment_id": 4,
                "naar_segment": 5,
            },
            {
                "verdeelpuntid": "p2",
                "code": "275JF",
                "soortverdeelpunt": "inlaat",
                "aansluiting": "passage",
                "segment_id": 5,
                "naar_segment": 6,
            },
        ],
        [Point(3, 0), Point(4, 0)],
    )
    with closing(connect(path)) as db, db:
        db.execute(
            "INSERT INTO scenario(scenarioid, code, belastingtype, mm_per_dag) VALUES ('s','s','constant',1)"
        )
        db.executemany(
            "INSERT INTO verdeelregel(verdeelregelid, scenarioid, verdeelpuntid, toestand, soortverdeelregel, debiet) "
            "VALUES (?, 's', ?, ?, 'debiet', ?)",
            [("r1", "p1", "open", 0.02), ("r2", "p2", "dicht", 0)],
        )
    data = read_water_distribution(path)
    local = {1: Flow(0.1)}
    blocked = {(5, 6)}
    rules = {}
    routing = apply_water_distribution(
        data,
        data.select("s", path),
        network,
        graph,
        blocked,
        rules,
        local_flows=local,
    )
    assert (1, 2) not in rules
    notices = [link["reden"] for link in routing.links if "reden" in link]
    assert notices and all(
        "275JD" in notice and "275JF" in notice for notice in notices
    )
    assert rules[4, 5] == Rule("debiet", 0.02)
    assert blocked == {(5, 6)}
    result = route_discharge(
        graph,
        local,
        blocked,
        rules,
        set(),
        set(),
        intake_remainders=routing.intake_remainders,
        managed=routing.controlled,
    )
    assert result.passages[1, 2].known == pytest.approx(0.05)
    assert result.passages[4, 5].known == pytest.approx(0.02)
    assert result.flows[6].known == 0
    assert _balance(result, "restant_inlaat") == pytest.approx(0.05)


@pytest.mark.parametrize(("inflow", "uncertain_loop"), [(0.1, False), (0.3, True)])
def test_fysieke_lus_met_interne_capaciteit_en_een_uitgang(inflow, uncertain_loop):
    result = route_discharge(
        {1: {2}, 2: {3, 5}, 3: {4}, 4: {1}, 5: set(), 6: {2}},
        {6: Flow(1), 3: Flow(inflow)},
        set(),
        {(3, 4): Rule("debiet", 0.2)},
        set(),
        set(),
        managed={3},
    )
    assert result.flows[3].unknown
    assert result.flows[5].unknown == uncertain_loop
    if uncertain_loop:
        assert _balance(result, "lusverdeling_onzeker") == pytest.approx(1 + inflow)
        assert any(
            "enige uitgang onzeker" in notice.message() for notice in result.notices
        )
    else:
        assert result.flows[5].known == pytest.approx(1 + inflow)
        assert _balance(result, "lusverdeling_onzeker") == 0


def test_vaste_retourvraag_laat_nettoaanvoer_eenmaal_uitstromen():
    graph = {1: {2}, 2: {3, 5}, 3: {4}, 4: {1}, 5: set()}
    # Na de splitsing komt 0,01 bij: de pomp krijgt precies 0,20.
    result = route_discharge(
        graph,
        {1: Flow(0.29), 3: Flow(0.01), 5: Flow(0.001)},
        set(),
        {(2, 3): Rule("debiet", 0.19), (3, 4): Rule("debiet", 0.2)},
        set(),
        set(),
        managed={2, 3},
    )
    assert result.passages[2, 3].value == pytest.approx(0.19)
    assert result.passages[3, 4].value == pytest.approx(0.20)
    assert result.flows[2].value == pytest.approx(0.49)
    assert result.passages[2, 5].value == pytest.approx(0.30)
    assert result.flows[5].value == pytest.approx(0.301)
    assert _balance(result, "lusverdeling_onzeker") == 0


@pytest.mark.parametrize(
    "extra_rules, uncertain",
    [
        ({(3, 1): Rule("maximum", 0.1)}, set()),
        ({(2, 5): Rule("maximum", 0.1)}, set()),
        ({}, {3}),
    ],
)
def test_retourvraag_heft_andere_beperkingen_niet_op(extra_rules, uncertain):
    result = route_discharge(
        {1: {2}, 2: {3, 5}, 3: {1}, 5: set()},
        {1: Flow(0.3)},
        set(),
        {(2, 3): Rule("debiet", 0.2), **extra_rules},
        uncertain,
        set(),
        managed={2, 3},
    )
    assert result.flows[5].unknown
    assert _balance(result, "lusverdeling_onzeker") == pytest.approx(0.3)


def test_virtuele_terugkoppeling_blijft_ongeldig():
    with pytest.raises(ValueError, match="scenarioafspraken vormen een lus"):
        route_discharge(
            {1: {2}, 2: {3}, 3: {1}},
            {1: Flow(1)},
            set(),
            {},
            set(),
            set(),
            virtual_passages={(3, 1)},
        )


@pytest.mark.parametrize(
    "target_fields",
    [
        {"aansluiting": "begin", "segment_id": 9999},
        {"aansluiting": "grens", "segment_id": 5},
    ],
)
def test_gesloten_relaties_controleren_ook_ongeldige_eindpunten(
    tmp_path, target_fields
):
    path = create_water_distribution(tmp_path / "gesloten.gpkg")
    _append(
        path,
        "verdeelpunt",
        [
            {"verdeelpuntid": "bron", "aansluiting": "einde", "segment_id": 1},
            {"verdeelpuntid": "doel", **target_fields},
        ],
        [Point(1, 0), Point(4, 0)],
    )
    _append(
        path,
        "verdeelrelatie",
        [
            {
                "verdeelrelatieid": "pijl",
                "vanverdeelpuntid": "bron",
                "naarverdeelpuntid": "doel",
            }
        ],
        [LineString([(1, 0), (4, 0)])],
    )
    with closing(connect(path)) as db, db:
        db.execute(
            "INSERT INTO scenario(scenarioid, code, belastingtype, mm_per_dag) VALUES ('s','s','constant',1)"
        )
        db.execute(
            "INSERT INTO verdeelregel(verdeelregelid, scenarioid, verdeelrelatieid, toestand) VALUES ('r','s','pijl','dicht')"
        )
    data = read_water_distribution(path)
    network = _seasons_run().network
    with pytest.raises(ValueError, match="doel"):
        apply_water_distribution(
            data, data.select("s", path), network, downstream(network), set(), {}
        )


def test_dirty_bronbestanden_en_mislukte_gelijktijdige_replays(
    tmp_path,
    completed_run,
    package,
    monkeypatch,
):
    options = DischargeOptions(
        completed_run,
        distribution=package,
        selected="droog",
        root=tmp_path / "edities",
        name="Droog",
    )
    analysis = analyse_discharge(options)
    first = write_discharge_scenario(analysis, tmp_path, confirmed=True)
    metadata = json.loads((first / "scenario.json").read_text(encoding="utf-8"))
    source = metadata["rekenbron"]
    assert metadata["status"] == "compleet"
    assert source["broncode_sha256"] == manifest_hash(source["bestanden"])
    assert (
        checksum(Path(management_cli.__file__))
        == source["bestanden"][
            "packages/afwateringseenheden/src/afwateringseenheden/discharge_cli.py"
        ]
    )
    if source["dirty"]:
        source_file = first / "rekenbron.zip"
        assert checksum(source_file) == metadata["bestanden"]["rekenbron"]["sha256"]
        with ZipFile(source_file) as archive:
            assert set(archive.namelist()) == {
                name
                for name, digest in source["bestanden"].items()
                if digest != "DELETED"
            }
            assert all(
                not name.startswith(("tests/", "docs/", "data/"))
                for name in archive.namelist()
            )
    originals = {item.name: checksum(item) for item in first.iterdir()}
    replay_options = read_discharge_scenario(first)
    changed_source = source["bestanden"] | {
        "packages/afwateringseenheden/src/afwateringseenheden/discharge_cli.py": "gewijzigd"
    }
    with pytest.raises(
        ValueError,
        match=r"bewaar.*rekenversie: packages/afwateringseenheden/src/afwateringseenheden/discharge_cli.py",
    ):
        analyse_discharge(replace(replay_options, expected_software=changed_source))
    replay = analyse_discharge(replay_options)

    def fail(*args, **kwargs):
        raise RuntimeError("Schrijffout in regressie")

    def attempt():
        with pytest.raises(RuntimeError, match="Schrijffout"):
            write_discharge_scenario(replay, tmp_path, confirmed=True)

    with monkeypatch.context() as patch:
        patch.setattr(management_cli, "_write_layers", fail)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: attempt(), range(2)))

    original_replace = Path.replace

    def fail_at_marker(file, target):
        if file.name == "scenario.json":
            raise RuntimeError("Schrijffout in regressie")
        return original_replace(file, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_at_marker)
        attempt()

    assert {item.name: checksum(item) for item in first.iterdir()} == originals
    for name in ("droog-2", "droog-3", "droog-4"):
        failed = first.parent / name
        assert {file.name for file in failed.iterdir()} == {"analyse.log"}
        log = (failed / "analyse.log").read_text(encoding="utf-8")
        assert "Uitvoering mislukt: Schrijffout in regressie" in log
        assert "--opnieuw" not in log
        with pytest.raises(ValueError, match="scenario.json"):
            read_discharge_scenario(failed)


@pytest.mark.skipif(
    sys.platform != "win32", reason="Toets de lokale Windows-installatie van PyQGIS"
)
def test_qgis_toont_scenario_afvoer_richting_en_waterverdeling(
    package, completed_run, tmp_path
):
    try:
        _qgis_command({})
    except RuntimeError as error:
        pytest.skip(str(error))
    name = "Piek na bui: proef"
    with closing(connect(package)) as db, db:
        db.execute("UPDATE scenario SET naam = ? WHERE code = 'zomer'", (name,))
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run,
            distribution=package,
            selected="zomer",
            name="uitvoering-voor-kaart",
            root=tmp_path / "edities",
        )
    )
    edition = write_discharge_scenario(analysis, tmp_path, confirmed=True)
    project = management_cli.create_discharge_project(edition / "afvoerkaart.gpkg")
    with ZipFile(project) as archive:
        definition = next(name for name in archive.namelist() if name.endswith(".qgs"))
        root = ElementTree.fromstring(archive.read(definition))
    assert root.find("./properties/Macros") is None
    transform = root.find("./transformContext/srcDest")
    assert transform is not None
    assert transform.findtext("src/spatialrefsys/authid") == "EPSG:3857"
    assert transform.findtext("dest/spatialrefsys/authid") == "EPSG:28992"
    layers = {
        item.findtext("layername"): item
        for item in root.findall("./projectlayers/maplayer")
    }
    assert {"Verdeelrelaties", "Koppelingen waterverdeling", "Waterbalans"}.isdisjoint(
        layers
    )
    scenario = root.find(
        f"./layer-tree-group/layer-tree-group[@name='01 Afvoerkaarten']/layer-tree-group[@name='{name}']"
    )
    assert scenario is not None
    assert (
        scenario.find("./layer-tree-group[@name='Debiet en stroomrichting']")
        is not None
    )
    assert (
        scenario.find("./layer-tree-group[@name='Aanvoer en waterverdeling']")
        is not None
    )

    sources = [item.findtext("datasource") or "" for item in layers.values()]
    assert all(not uri.startswith("attachment:") for uri in sources)
    group_source = layers["Waterverdeling (m³/s)"].findtext("datasource")
    path, _, table = group_source.partition("|layername=")
    assert path.startswith("./QGIS_hulplagen/") and path.endswith("/kaartlagen.gpkg")
    assert table in {name for name, _ in pyogrio.list_layers(project.parent / path)}

    flow = layers["Totale afvoer (m³/s)"]
    visible_fields = [
        column.get("name")
        for column in flow.findall("./attributetableconfig/columns/column")
        if column.get("type") == "field" and column.get("hidden") == "0"
    ]
    assert visible_fields[:2] == ["weergave_q_m3s", "weergave_q_lokaal_m3s"]
    assert (
        flow.find("./aliases/alias[@field='weergave_q_m3s']").get("name")
        == "Totale afvoer (m³/s)"
    )
    filters = {item.get("filter") for item in flow.findall("./renderer-v2/rules/rule")}
    assert {'"q_m3s" IS NULL', '"q_m3s" = 0', "\"status\" = 'ondergrens'"} <= filters
    assert flow.find(".//layer[@class='MarkerLine']") is None
    arrows = layers["Stroomrichting"]
    rule = arrows.find("./renderer-v2/rules/rule[@label='Richting van de waterloop']")
    assert rule is not None
    assert 'coalesce("q_m3s", 0)' in rule.get("filter")
    assert "@map_scale" in rule.get("filter")
    assert arrows.find(".//layer[@class='MarkerLine']") is not None


def test_bronmanifest_toont_verwijderde_bestanden_en_installatie_zonder_git(
    tmp_path, monkeypatch
):
    checkout = tmp_path / "checkout"
    package = checkout / "packages/waterlagen/src/waterlagen"
    package.mkdir(parents=True)
    package_init = package / "__init__.py"
    package_init.write_text("PACKAGE = 'checkout'", encoding="utf-8")
    (checkout / ".git").mkdir()
    launcher = (
        checkout
        / "packages/afwateringseenheden/src/afwateringseenheden/discharge_cli.py"
    )
    launcher.parent.mkdir(parents=True)
    launcher.write_text("RUNNER = 'checkout'", encoding="utf-8")
    (package / "prive_notities.py").write_text("NOTITIES = 'privé'", encoding="utf-8")
    monkeypatch.setattr(source_version.waterlagen, "__file__", str(package_init))

    def git_stub(root, *command):
        return {
            "rev-parse": "a" * 40,
            "status": " M packages/waterlagen/src/waterlagen/__init__.py",
            "ls-files": "\\0".join(
                (
                    "packages/waterlagen/src/waterlagen/__init__.py",
                    "packages/waterlagen/src/waterlagen/weg.py",
                    "packages/afwateringseenheden/src/afwateringseenheden/discharge_cli.py",
                )
            ),
        }[command[0]].replace("\\0", chr(0))

    monkeypatch.setattr(source_version, "_git", git_stub)
    captured = source_version.capture_source_version(launcher)
    assert captured.metadata["git_commit"] == "a" * 40
    assert captured.metadata["dirty"] is True
    assert (
        captured.metadata["bestanden"]["packages/waterlagen/src/waterlagen/weg.py"]
        == "DELETED"
    )
    assert (
        "packages/waterlagen/src/waterlagen/prive_notities.py" not in captured.contents
    )

    installed = tmp_path / "site-packages/waterlagen/__init__.py"
    installed.parent.mkdir(parents=True)
    installed.write_text("PACKAGE = 'installed'", encoding="utf-8")
    monkeypatch.setattr(source_version.waterlagen, "__file__", str(installed))
    captured = source_version.capture_source_version(launcher)
    assert captured.metadata["git_commit"] is None
    assert captured.metadata["dirty"] is None
    assert captured.metadata["pakketversie"] == source_version.waterlagen.__version__
    assert captured.metadata["bestanden"][
        "packages/waterlagen/src/waterlagen/__init__.py"
    ] == checksum(installed)


def _intake_package(tmp_path, points, values):
    path = create_water_distribution(tmp_path / "innamen.gpkg")
    _append(
        path,
        "verdeelpunt",
        [row for row, _ in points],
        [geometry for _, geometry in points],
    )
    with closing(connect(path)) as db, db:
        db.execute(
            "INSERT INTO scenario(scenarioid, code, belastingtype, mm_per_dag) "
            "VALUES ('s', 's', 'constant', 2880000)"
        )
        db.executemany(
            "INSERT INTO verdeelregel(verdeelregelid, scenarioid, verdeelpuntid, toestand, soortverdeelregel, debiet, percentage) "
            "VALUES (?, 's', ?, 'open', ?, ?, ?)",
            values,
        )
    return path


@pytest.mark.parametrize(("role", "external"), [("externe bron", 0.5), ("inname", 0)])
def test_ouderloos_begin_telt_alleen_expliciete_externe_aanvoer_mee(
    tmp_path, completed_run, role, external
):
    path = _intake_package(
        tmp_path,
        [
            (
                {
                    "verdeelpuntid": "p",
                    "soortverdeelpunt": "inlaat",
                    "bronrol": role,
                    "aansluiting": "begin",
                },
                Point(0, 2.5),
            )
        ],
        [("r", "p", "debiet", 0.5, None)],
    )
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run,
            distribution=path,
            selected="s",
            root=tmp_path / "edities",
        )
    )
    assert analysis.local.flows[10].known == pytest.approx(0.1)
    assert analysis.result.flows[10].known == pytest.approx(0.1 + external)
    assert sum(
        analysis.result.passages[10, target].known for target in (20, 30)
    ) == pytest.approx(0.1 + external)
    assert analysis.managed.external_at_start == ({10: external} if external else {})
    assert not analysis.managed.virtual_passages
    edition = write_discharge_scenario(analysis, tmp_path, confirmed=True)
    control = edition / "controle.gpkg"
    balance = pyogrio.read_dataframe(control, layer="waterbalans").iloc[0]
    assert balance.q_aanvoer_extern_m3s == external
    assert balance.balansverschil_m3s == pytest.approx(0, abs=1e-9)
    link = pyogrio.read_dataframe(control, layer="koppelingen_waterverdeling").iloc[0]
    if external:
        assert link.aansluiting == "begin"
        assert link.q_aangeboden_m3s == link.q_aanvoer_extern_m3s == external
        assert "extern aanbod" in link.bronaanname
    else:
        assert link.aansluiting == "te beoordelen"
        assert "gerichte passage" in link.reden


@pytest.mark.parametrize(
    ("point", "rule", "blocked", "expected", "reason"),
    [
        (Point(0, 0), ("debiet", 0.0, None), set(), {1: 0.0}, None),
        (Point(0, 0), ("percentage", None, 50.0), set(), {}, "vast debiet"),
        (Point(0, 0), None, set(), {}, None),
        (Point(0, 3), ("debiet", 0.5, None), set(), {}, "eenduidig beginsegment"),
        (
            Point(1, 0),
            ("debiet", 0.5, None),
            {(1, 2), (1, 3)},
            {},
            "Meerdere beginsegmenten",
        ),
        (Point(2, 0), ("debiet", 0.5, None), {(2, 4)}, {}, "voedende tak"),
        (Point(2, 0), ("debiet", 0.5, None), set(), {}, "voedende tak"),
    ],
)
def test_inname_zonder_lokale_voedende_tak_toetst_geometrie_en_regel(
    tmp_path,
    point,
    rule,
    blocked,
    expected,
    reason,
):
    path = _intake_package(
        tmp_path,
        [
            (
                {
                    "verdeelpuntid": "p",
                    "soortverdeelpunt": "inlaat",
                    "bronrol": "externe bron",
                    "aansluiting": "begin",
                },
                point,
            )
        ],
        [("r", "p", *rule)] if rule else [],
    )
    data = read_water_distribution(path)
    network = _seasons_run().network
    graph = downstream(network)
    routing = apply_water_distribution(
        data,
        data.select("s", path),
        network,
        graph,
        blocked,
        {},
        local_flows={1: Flow()},
    )
    assert routing.external_at_start == expected
    assert not routing.virtual_passages
    if reason:
        assert reason in routing.links[0]["reden"]
    elif rule is None:
        assert not routing.links


def test_dubbele_inname_op_hetzelfde_bevestigde_begin_voegt_geen_water_toe(tmp_path):
    path = _intake_package(
        tmp_path,
        [
            (
                {
                    "verdeelpuntid": key,
                    "code": key,
                    "bronrol": "externe bron",
                    "aansluiting": "begin",
                    "segment_id": 1,
                    "bron_id": "stroomop",
                },
                Point(0, 2),
            )
            for key in ("eerste", "tweede")
        ],
        [(key, key, "debiet", 0.5, None) for key in ("eerste", "tweede")],
    )
    data = read_water_distribution(path)
    network = _seasons_run().network
    graph = downstream(network)
    routing = apply_water_distribution(
        data, data.select("s", path), network, graph, set(), {}
    )
    assert not routing.external_at_start
    assert len(routing.links) == 2
    assert all("eerste, tweede" in link["reden"] for link in routing.links)
    assert all(link["q_aanvoer_extern_m3s"] == 0 for link in routing.links)


def test_actieve_groepsaanvoer_naar_hetzelfde_ouderloze_begin_blijft_regionaal(
    tmp_path,
    completed_run,
    package,
):
    _append(
        package,
        "verdeelpunt",
        [
            {
                "verdeelpuntid": "begin",
                "aansluiting": "begin",
                "bronrol": "externe bron",
                "segment_id": 10,
            },
        ],
        [Point(0, 2.5)],
    )
    _append(
        package,
        "verdeelrelatie",
        [
            {
                "verdeelrelatieid": "terug",
                "verdeelgroepid": "groep",
                "naarverdeelpuntid": "begin",
            }
        ],
        [LineString([(7, 0), (0, 2.5)])],
    )
    # Geef de groep een ontvanger die in de fysieke basis geen ouders heeft.
    # De expliciete externe opgave conflicteert met die aanvoer.
    with closing(connect(package)) as db, db:
        db.execute(
            "UPDATE verdeelregel SET verdeelrelatieid='terug' WHERE scenarioid='id-droog' AND verdeelrelatieid='schabbert'"
        )
        db.execute(
            "INSERT INTO verdeelregel(verdeelregelid, scenarioid, verdeelpuntid, toestand, soortverdeelregel, debiet) VALUES ('begin', 'id-droog', 'begin', 'open', 'debiet', .5)"
        )
    data = read_water_distribution(package)
    network = management_cli.CompletedRun(completed_run).network
    graph = downstream(network)
    routing = apply_water_distribution(
        data, data.select("droog", package), network, graph, set(), {}
    )
    assert not routing.external_at_start
    assert any(
        "actieve verdeelrelatie" in link.get("reden", "") for link in routing.links
    )
    assert any(edge[1] == 10 for edge in routing.virtual_passages)


def test_meerdere_werkelijke_splitsingen_worden_naast_fysieke_levering_weggeschreven(
    tmp_path,
    completed_run,
):
    system = completed_run / "watersysteem.gpkg"
    nodes = {
        10: ((0, 3), (1, 3)),
        20: ((1, 3), (4, 3)),
        30: ((1, 3), (1, 4)),
        40: ((0, 1), (1, 1)),
        50: ((1, 1), (4, 3)),
        60: ((4, 3), (5, 3)),
        70: ((5, 3), (6, 3)),
        80: ((1, 1), (1, 0)),
    }
    segments = gpd.GeoDataFrame(
        {
            "segment_id": list(nodes),
            "bron_id": [f"bron-{i}" for i in nodes],
            "afwateringsdoel": [True] * len(nodes),
        },
        geometry=[LineString(points) for points in nodes.values()],
        crs=CRS,
    )
    connections = [(10, 20), (10, 30), (40, 50), (40, 80), (20, 60), (50, 60), (60, 70)]
    passages = gpd.GeoDataFrame(
        {
            "van_segment": [a for a, _ in connections],
            "naar_segment": [b for _, b in connections],
            "kunstwerk_bron_id": [None] * len(connections),
        },
        geometry=[Point(nodes[a][-1]) for a, _ in connections],
        crs=CRS,
    )
    pyogrio.write_dataframe(segments, system, layer="hydroobject_segment")
    pyogrio.write_dataframe(passages, system, layer="hydroobject_verbinding")
    path = _intake_package(
        tmp_path,
        [
            (
                {
                    "verdeelpuntid": "inlaat",
                    "code": "V",
                    "soortverdeelpunt": "inlaat",
                    "aansluiting": "passage",
                    "segment_id": 60,
                    "naar_segment": 70,
                },
                Point(5, 3),
            )
        ],
        [("r", "inlaat", "debiet", 0.7, None)],
    )
    with closing(connect(path)) as db, db:
        db.execute("UPDATE scenario SET mm_per_dag=86400000")
    analysis = analyse_discharge(
        DischargeOptions(
            completed_run,
            distribution=path,
            selected="s",
            root=tmp_path / "edities",
        )
    )
    assert analysis.result.passages[60, 70].known == pytest.approx(0.7)
    assert analysis.rules.rules == {
        (10, 20): Rule("debiet", 0),
        (40, 50): Rule("debiet", 0),
        (60, 70): Rule("debiet", 0.7),
    }
    result = write_discharge_scenario(analysis, tmp_path, confirmed=True)
    control = result / "controle.gpkg"
    for layer_name in (
        "koppelingen_waterverdeling",
        "inlaten_ter_controle",
        "meldingen",
        "onverdeelde_afvoer",
    ):
        table = pyogrio.read_dataframe(control, layer=layer_name)
        check = table.loc[table.koppelstatus == "gelijke verdeling aangenomen"].iloc[0]
        assert check.splitsingssegmenten == "10, 40"
        assert check.kandidaattakken == "10 → 20, 40 → 50"
        assert check.reden
    point = pyogrio.read_dataframe(control, layer="verdeelpunten").iloc[0]
    assert point.vraag_m3s == point.q_kunstwerk_m3s == pytest.approx(0.7)
    branches = pyogrio.read_dataframe(control, layer="verdeeltakken")
    assert branches.aandeel_pct.tolist() == [50.0, 50.0]
    assert branches.q_doel_arm_m3s.tolist() == pytest.approx([0.35, 0.35])
    assert (branches.q_lokaal_aanloop_m3s > 0.35).all()
    assert branches.q_deelvraag_m3s.tolist() == [0, 0]
    assert branches.q_ingelaten_m3s.isna().all()
    assert set(zip(branches.van_segment, branches.naar_segment, strict=True)) == {
        (10, 20),
        (40, 50),
    }


def _shared_intake_network(arms):
    graph = {20: {40}, 40: set(), 99: set()}
    for origin in range(1, arms + 1):
        graph[origin] = {10 + origin, origin + 1 if origin < arms else 99}
        graph[10 + origin] = {20}
    segments = gpd.GeoDataFrame(
        {"segment_id": list(graph), "bron_id": [f"b-{i}" for i in graph]},
        geometry=[LineString([(n, 0), (n + 0.5, 0)]) for n in graph],
        crs=CRS,
    )
    connections = gpd.GeoDataFrame(
        {"van_segment": [], "naar_segment": []},
        geometry=[],
        crs=CRS,
    )
    return DrainageNetwork(segments, connections), graph


@pytest.mark.parametrize(
    (
        "arms",
        "provided",
        "arm_locals",
        "shared",
        "requested",
        "actual_arms",
        "intake",
        "rest",
    ),
    [
        (2, 0.9, [0.1, 0.05], 0.06, [0.22, 0.27], [0.35, 0.35], 0.7, 0.0),
        (
            3,
            0.9,
            [0.1, 0.02, 0.07],
            0.03,
            [0.1233333333, 0.2033333333, 0.1533333333],
            [0.7 / 3, 0.7 / 3, 0.7 / 3],
            0.7,
            0.0,
        ),
        (2, 0.05, [0.1, 0.05], 0.06, [0.22, 0.27], [0.18, 0.08], 0.26, 0.0),
        (2, 0.9, [0.5, 0.05], 0.06, [0.0, 0.27], [0.53, 0.35], 0.7, 0.18),
    ],
)
def test_gelijke_vraag_bij_inlaat_compenseert_eigen_en_gedeelde_aanloop(
    arms,
    provided,
    arm_locals,
    shared,
    requested,
    actual_arms,
    intake,
    rest,
):
    network, graph = _shared_intake_network(arms)
    local = {1: Flow(provided), 20: Flow(shared)}
    local.update(
        {11 + position: Flow(amount) for position, amount in enumerate(arm_locals)}
    )
    prepared, shared_splits = prepare_intake_links(
        network,
        graph,
        set(),
        [("in", (20, 40), Rule("debiet", 0.7))],
        local,
    )
    link = prepared[0]
    assert not shared_splits
    assert [arm.fraction for arm in link.arms] == pytest.approx([1 / arms] * arms)
    assert [arm.request.value for arm in link.arms] == pytest.approx(requested)
    assert sum(arm.local.known for arm in link.arms) == pytest.approx(
        sum(arm_locals) + shared
    )
    rules = {arm.edge: arm.request for arm in link.arms} | {(20, 40): link.rule}
    result = route_discharge(
        graph,
        local,
        set(),
        rules,
        set(),
        set(),
        intake_remainders={20},
        managed={1, 2, 3, 20},
    )
    assert [
        result.passages[arm.edge].known + arm.local.known for arm in link.arms
    ] == pytest.approx(actual_arms)
    assert result.passages[20, 40].known == pytest.approx(intake)
    assert _balance(result, "restant_inlaat") == pytest.approx(rest)
    assert sum(row["q_bekend_m3s"] for row in result.balance_rows) == pytest.approx(
        sum(flow.known for flow in local.values())
    )


@pytest.mark.parametrize("bypass", [20, 1])
def test_gelijke_aanvoervraag_vereist_een_echte_uitweg_zonder_omloop(bypass):
    network, graph = _shared_intake_network(2)
    graph[2] = {12, bypass}
    prepared, _ = prepare_intake_links(
        network,
        graph,
        set(),
        [("in", (20, 40), Rule("debiet", 0.7))],
        {1: Flow(1)},
    )
    assert not prepared[0].arms
    assert prepared[0].splits == ((20, 40),)
    assert prepared[0].rule == Rule("debiet", 0.7)
