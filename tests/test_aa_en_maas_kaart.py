"""Controleer een opnieuw gegenereerde QGIS-kaart voor de Aa en Maas-referentierun."""

import json
import os
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import pyogrio
import pytest
from afwateringseenheden.discharge_cli import (
    analyse_discharge,
    read_discharge_scenario,
    write_discharge_scenario,
)


@pytest.fixture(scope="module")
def kaart():
    source = os.environ.get("WATERLAGEN_AA_MAAS_QGZ")
    if not source:
        pytest.skip("Geef de referentiekaart op via WATERLAGEN_AA_MAAS_QGZ.")
    project = Path(source).resolve(strict=True)
    with ZipFile(project) as archive:
        (qgs,) = [name for name in archive.namelist() if name.endswith(".qgs")]
        root = ElementTree.fromstring(archive.read(qgs))
    models = {
        layer.findtext("id"): layer
        for layer in root.findall("./projectlayers/maplayer")
    }
    tree = _scenario_groups(root)
    return project.parent, models, tree


def _scenario_groups(root):
    (group,) = [
        group
        for group in root.findall("./layer-tree-group/layer-tree-group")
        if group.get("name", "").partition(" ")[2] == "Afvoerkaarten"
    ]
    return group


def _records(directory, layer):
    path, *options = layer.findtext("datasource").split("|")
    for option in options:
        key, _, value = option.partition("=")
        if key == "layername":
            return pyogrio.read_dataframe(directory / path, layer=value)
        if key == "layerid":
            return pyogrio.read_dataframe(directory / path, layer=int(value))
    return pyogrio.read_dataframe(directory / path, layer=0)


@pytest.mark.parametrize(
    ("scenario", "ad", "stg", "pct", "checks"),
    [
        ("zomer_droog", 0.0677629808126639, 0.01080934576633752, 60, 21),
        ("zomer", 0.04, 0.05, 60, 21),
        ("winter", 0.0, 0.0, 90, 17),
    ],
)
def test_aa_en_maas_kaart_per_scenario(kaart, scenario, ad, stg, pct, checks):
    directory, models, tree = kaart
    group = tree.find(f"./layer-tree-group[@name='{scenario}']")
    assert group is not None
    layers = {
        node.get("name"): models[node.get("id")]
        for node in group.iter("layer-tree-layer")
    }

    flow = layers["Totale afvoer (m³/s)"]
    visible = [
        f.get("name")
        for f in flow.findall("./fieldConfiguration/field")
        if f.find("editWidget").get("type") != "Hidden"
    ]
    assert visible[:2] == ["q_m3s", "q_lokaal_m3s"]
    assert "q_lokaal_bekend_m3s" not in visible

    source = layers["Opgegeven debieten en percentages"]
    result = layers["Aanvoer en doorvoer bij opgegeven punten (m³/s)"]
    assert source.findtext("datasource") == result.findtext("datasource")
    for layer in (source, result):
        assert "q_doorvoer_m3s" in layer.findtext("mapTip")
    points = _records(directory, source).set_index("code")
    for code, actual in (("204AD", ad), ("217STG", stg)):
        assert points.at[code, "q_doorvoer_m3s"] == pytest.approx(actual)
        assert points.at[code, "debietstatus"] == "Berekend"
    assert points.at["217STG", "waarde"] == (0 if scenario == "winter" else 0.05)
    assert points.at["108TDE", "eenheid"] == "%"
    assert points.at["108TDE", "waarde"] == pct
    expected_percentage_flow = {
        "zomer_droog": 0.049147629448452225,
        "zomer": 0.5749525889690441,
        "winter": 0.8177320249358248,
    }
    assert points.at["108TDE", "q_doorvoer_m3s"] == pytest.approx(
        expected_percentage_flow[scenario]
    )
    if scenario != "winter":
        for code, loop in (("204GRW", 12956), ("114WRD", 29588), ("114MAS", 29619)):
            assert points.at[code, "debietstatus"] == "Onbekend"
            assert f"lus {loop}" in points.at[code, "debietreden"]

    # Kaart v14 en de RWS-hartlijn van hydroobject NL.WBHCODE.80.Hydroobject.2143.
    anchor = (174545.80119996355, 390821.33676818496)
    lines = _records(directory, layers["Waterverdeling (m³/s)"])
    assert Counter(lines.richting) == {"In": 2, "Uit": 2}
    assert set(lines.code) == {"201K", "257IA", "EX121", "EX122"}
    for line in lines.itertuples():
        xy = line.geometry.coords[-1 if line.richting == "In" else 0]
        assert xy == pytest.approx(anchor, abs=1e-6, rel=0)

    issues = _records(directory, layers["Inlaten en lozingen controleren"]).set_index(
        "code"
    )
    assert len(issues) == checks
    assert "waterscheiding" in issues.at["104FCW", "reden"].lower()
    assert "stroompijlen" in issues.at["104FCW", "controlevraag"].lower()
    assert "114P18" not in issues.index
    if scenario != "winter":
        assert issues.at["1", "soort"] == "Ligging"
        assert (
            issues.at["1", "reden"]
            == "Geen kunstwerk binnen 2,83 m gevonden in HyDAMO of BGT."
        )
    for code, expected in {
        "211ED": 0.1 if scenario == "zomer_droog" else 0.0,
        "227AA": 0.3 if scenario == "zomer_droog" else 0.4,
    }.items():
        assert issues.at[code, "soort"] == "Mogelijke dubbeltelling"
        assert points.at[code, "q_uitwisseling_m3s"] == pytest.approx(expected)
    assert points.at["AKW787", "stand"] == "ontbreekt"
    stops = _records(directory, layers["Onverdeelde afvoer en onbekende bestemming"])
    for code, start, end, throughflow in (
        (
            "257IA",
            15876,
            15843,
            {"zomer_droog": 0.262424483, "zomer": 12, "winter": 16},
        ),
        ("201K", 8060, 8057, {"zomer_droog": 1, "zomer": 0, "winter": 0}),
    ):
        assert stops.loc[stops.code == code].empty
        assert code not in issues.index
        area = directory / flow.findtext("datasource").split("|", 1)[0]
        with sqlite3.connect(
            area.with_name("controle.gpkg").resolve().as_uri() + "?mode=ro", uri=True
        ) as db:
            (remainder,) = db.execute(
                "select q_onverdeeld_m3s from onverdeelde_afvoer where kunstwerkcode=? and segment_id=?",
                (code, start),
            ).fetchone()
            assert remainder > 0
            assert db.execute(
                "select 1 from geblokkeerde_passages where van_segment=? and naar_segment=?",
                (start, end),
            ).fetchone()
        (relation,) = lines.loc[lines.code == code].itertuples()
        assert relation.q_m3s == pytest.approx(throughflow[scenario])

    empel = stops.loc[stops.code == "AKW787"]
    assert set(empel.reden) == {
        "De basisrun sluit beide uitgaande waterlopen bij dit gemaal omdat het als inlaat is ingesteld "
        "en voor dit scenario geen debiet is opgegeven."
    }
    passages = " ".join(empel.passages)
    for start in (31868, 31871):
        for end in (32726, 32728):
            assert f"{start} → {end}" in passages
    for code in ("1", "9"):
        if code in issues.index:
            assert (
                issues.at[code, "reden"]
                == "Geen kunstwerk binnen 2,83 m gevonden in HyDAMO of BGT."
            )


@pytest.mark.parametrize(
    ("scenario", "expected_remainder"),
    [
        ("zomer_droog", 0.0000007303454707618113),
        ("zomer", 0.0),
        ("winter", 0.0),
    ],
)
def test_doorlaat_met_verdeelfunctie(kaart, scenario, expected_remainder):
    """Toets het werkelijk achterblijvende debiet bij de stuw op de Strijpse Beek."""
    directory, models, tree = kaart
    group = tree.find(f"./layer-tree-group[@name='{scenario}']")
    layer = next(
        node
        for node in group.iter("layer-tree-layer")
        if node.get("name") == "Totale afvoer (m³/s)"
    )
    area = directory / models[layer.get("id")].findtext("datasource").split("|", 1)[0]
    control = area.with_name("controle.gpkg").resolve(strict=True)
    with sqlite3.connect(control.as_uri() + "?mode=ro", uri=True) as db:
        remainder = db.execute(
            "SELECT bestemming, q_bekend_m3s FROM balansposten "
            "WHERE segment_id = 7538 AND bestemming IN ('restant_inlaat', 'onverdeeld')"
        ).fetchall()
        if scenario == "zomer_droog":
            assert not remainder
        else:
            assert len(remainder) == 1
            bestemming, debiet = remainder[0]
            assert bestemming == "restant_inlaat"
            assert debiet == pytest.approx(
                0.1754239984 if scenario == "zomer" else 0.2504239984
            )
            (reden,) = db.execute(
                "SELECT reden FROM onverdeelde_afvoer "
                "WHERE kunstwerkcode = '114LAC' AND segment_id = 7538"
            ).fetchone()
            assert "geen bruikbare splitsing bovenstrooms" in reden
        rows = db.execute(
            "SELECT q_kunstwerk_m3s FROM koppelingen_waterverdeling WHERE code = '114CHS' AND segment_id = 7528 AND naar_segment = 7529"
        ).fetchall()
        assert rows == [
            ({"zomer_droog": 0.0, "zomer": 0.1, "winter": 0.175}[scenario],)
        ]
        actual = db.execute(
            "SELECT COALESCE(SUM(q_bekend_m3s),0) FROM balansposten WHERE segment_id = 7528 AND bestemming IN ('onverdeeld','restant_inlaat')"
        ).fetchone()[0]
        blocked = set(
            db.execute("SELECT van_segment, naar_segment FROM geblokkeerde_passages")
        )
        assert ((6042, 6037) in blocked) == (scenario != "winter")
        assert (24969, 24970) in blocked

    assert actual == pytest.approx(expected_remainder, abs=1e-10)
    flow = pyogrio.read_dataframe(
        area, layer="debieten", read_geometry=False
    ).set_index("segment_id")

    def net(segment):
        return flow.at[segment, "q_m3s"] - flow.at[segment, "q_lokaal_m3s"]

    # 107EBS is altijd dicht. Het water van 24275 moet via 24968.
    assert net(24969) == pytest.approx(0.0, abs=1e-10)
    assert net(24968) == pytest.approx(flow.at[24275, "q_m3s"], abs=1e-10)
    if scenario != "winter":
        # 251LAA heeft twee aanvoerende splitsingen met dezelfde open uitweg.
        assert net(6040) == pytest.approx(0.0, abs=1e-10)
        assert net(6134) == pytest.approx(
            flow.at[6045, "q_m3s"] + flow.at[6047, "q_m3s"], abs=1e-10
        )
        assert flow.at[6042, "q_m3s"] == pytest.approx(
            sum(flow.at[s, "q_lokaal_m3s"] for s in [6040, 6041, 6042]), abs=1e-10
        )


@pytest.mark.skipif(
    not os.environ.get("WATERLAGEN_AA_MAAS_KLANTZIP"),
    reason="Geef de tweescenario-levering op met WATERLAGEN_AA_MAAS_KLANTZIP.",
)
def test_klantlevering_maatgevend_en_zomer(tmp_path):
    with ZipFile(os.environ["WATERLAGEN_AA_MAAS_KLANTZIP"]) as archive:
        archive.extractall(tmp_path)
    (project,) = tmp_path.glob("*.qgz")
    with ZipFile(project) as archive:
        (name,) = [name for name in archive.namelist() if name.endswith(".qgs")]
        root = ElementTree.fromstring(archive.read(name))
    models = {
        layer.findtext("id"): layer
        for layer in root.findall("./projectlayers/maplayer")
    }
    for layer in models.values():
        uri = layer.findtext("datasource") or ""
        if layer.findtext("provider") == "wms" and uri.startswith("type=xyz"):
            continue
        path = (tmp_path / uri.partition("|")[0]).resolve(strict=True)
        assert path.is_relative_to(tmp_path)
    groups = _scenario_groups(root).findall("./layer-tree-group")
    assert [g.get("name") for g in groups] == ["maatgevend", "zomer"]
    assert (
        root.find(
            "./layer-tree-group/layer-tree-group[@name='05 Invoer voor volgende berekening']"
        )
        is not None
    )
    (management,) = [
        layer
        for layer in models.values()
        if layer.findtext("layername") == "Scenario’s"
    ]
    factors = _records(tmp_path, management).set_index("scenario")["afvoerfactor_pct"]
    assert factors.to_dict() == {"maatgevend": 100.0, "zomer": 5.0}
    for group, expected in zip(
        groups, [(16, 6.24193195), (0.77436248, 0)], strict=True
    ):
        layers = {
            n.get("name"): models[n.get("id")] for n in group.iter("layer-tree-layer")
        }
        points = _records(tmp_path, layers["Locatie Grote Pand"])
        assert len(points) == 1 and points.iloc[0]["naam"] == "Grote Pand"
        assert points.geometry.iloc[0].coords[0] == pytest.approx(
            (174545.8012, 390821.3368), abs=1e-4, rel=0
        )
        lines = _records(tmp_path, layers["Waterverdeling (m³/s)"])
        assert Counter(lines.richting) == {"In": 2, "Uit": 2}
        q = lines.set_index("code").q_m3s
        assert q["201K"] == pytest.approx(0.5)
        assert q["257IA"] == pytest.approx(expected[0])
        assert lines.loc[lines.richting == "In", "q_m3s"].sum() - q["201K"] - q[
            "257IA"
        ] == pytest.approx(expected[1], abs=1e-6)
        flow_uri = layers["Totale afvoer (m³/s)"].findtext("datasource")
        flow_path = (tmp_path / flow_uri.partition("|")[0]).resolve(strict=True)
        with closing(sqlite3.connect(flow_path.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(
                "SELECT segment_id, q_lokaal_m3s, q_m3s, status "
                "FROM debieten ORDER BY segment_id"
            ).fetchall()
        assert len(rows) == 33606
        # Vastgesteld op de klantuitvoer en op de onafhankelijke herberekening.
        expected_hash = {
            "maatgevend": "15aac3d2e5731afff40a8b62ace6a86fd061c2b26895ebdd252c50f3eb3f9d67",
            "zomer": "d34132c0b666a824de8f7e015e16107ec1cf5a828a419ad86ff1c27b72d1ad0c",
        }[group.get("name")]
        values = json.dumps(rows, allow_nan=False, separators=(",", ":")).encode(
            "utf-8"
        )
        assert sha256(values).hexdigest() == expected_hash


def _control_rows(directory: Path, table: str) -> tuple[list[str], list[tuple]]:
    control = directory / "controle.gpkg"
    with closing(sqlite3.connect(control.as_uri() + "?mode=ro", uri=True)) as db:
        fields = [
            column[0]
            for column in db.execute("SELECT name FROM pragma_table_info(?)", (table,))
            if column[0] not in {"fid", "geom"}
        ]
        assert fields
        columns = ", ".join(f'"{field}"' for field in fields)
        rows = db.execute(
            f'SELECT {columns} FROM "{table}" ORDER BY {columns}'
        ).fetchall()
    return fields, rows


@pytest.mark.skipif(
    not os.environ.get("WATERLAGEN_AA_MAAS_SCENARIOS"),
    reason="Geef de twee opgeslagen klantberekeningen op met WATERLAGEN_AA_MAAS_SCENARIOS.",
)
@pytest.mark.parametrize("scenario", ["maatgevend", "zomer"])
def test_klantscenario_herberekenen(scenario, tmp_path):
    original = (Path(os.environ["WATERLAGEN_AA_MAAS_SCENARIOS"]) / scenario).resolve()
    # Read the frozen inputs and keep the original base manifest. Recalculate
    # with the current package instead of demanding the original source hash.
    settings = replace(
        read_discharge_scenario(original),
        expected_software=None,
        root=tmp_path,
        qgis_project=False,
    )
    analysis = analyse_discharge(settings)
    recalculated = write_discharge_scenario(analysis, Path.cwd(), confirmed=True)
    records = []
    for case in (recalculated, original):
        flow = (case / "afvoerkaart.gpkg").resolve(strict=True)
        with closing(sqlite3.connect(flow.as_uri() + "?mode=ro", uri=True)) as db:
            records.append(
                db.execute(
                    "SELECT segment_id, q_lokaal_m3s, q_m3s, status "
                    "FROM debieten ORDER BY segment_id"
                ).fetchall()
            )
    assert len(records[0]) == 33_606
    assert records[0] == records[1]
    for table in ("waterbalans", "verdeelrelaties", "verdeelgroepen"):
        assert _control_rows(recalculated, table) == _control_rows(original, table), (
            table
        )
