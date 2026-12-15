import json
import sys
from textwrap import dedent
from xml.etree import ElementTree
from zipfile import ZipFile

import geopandas as gpd
import pyogrio
import pytest
from afwateringseenheden import discharge_delivery, qgis_project
from shapely.geometry import LineString


@pytest.fixture
def use_test_writer(monkeypatch):
    run_qgis = qgis_project._run_qgis
    monkeypatch.setattr(
        qgis_project, "_qgis_command", lambda env: [sys.executable, "-"]
    )

    def install(script: str) -> None:
        def run(command, env, directory, _script):
            run_qgis(command, env, directory, dedent(script).encode("utf-8"))

        monkeypatch.setattr(qgis_project, "_run_qgis", run)

    return install


def test_aflever_cli_maakt_project_en_verpakt_de_kaartlagen(
    tmp_path, monkeypatch, use_test_writer
):
    area = tmp_path / "afvoerkaart.gpkg"
    gpd.GeoDataFrame(
        {"segment_id": [7], "debiet_m3s": [0.25]},
        geometry=[LineString([(100, 100), (110, 100)])],
        crs="EPSG:28992",
    ).to_file(area, layer="debieten", index=False)
    overview = tmp_path / "overzicht.qgz"
    package = tmp_path / "ontvanger.zip"
    metadata = tmp_path / "scenario.json"
    metadata.write_text(json.dumps({"scenario": "zomer_hoogwater"}), encoding="utf-8")
    use_test_writer(
        """
        import json
        import os
        from pathlib import Path
        from shutil import copyfile
        from xml.etree import ElementTree
        from zipfile import ZipFile

        project = Path(os.environ["WATERLAGEN_QGIS_PROJECT"])
        layer_source = Path(os.environ["WATERLAGEN_QGIS_LAYERS"])
        config = Path(os.environ["WATERLAGEN_QGIS_OVERVIEW"])
        data = json.loads(config.read_text(encoding="utf-8"))
        scenario, = data["scenarios"]
        copyfile(scenario["area"], layer_source)
        root = ElementTree.Element("qgis")
        ElementTree.SubElement(root, "title").text = data["title"]
        layers = ElementTree.SubElement(root, "projectlayers")
        layer = ElementTree.SubElement(layers, "maplayer")
        relative = layer_source.relative_to(project.parent).as_posix()
        ElementTree.SubElement(layer, "layername").text = scenario["name"]
        ElementTree.SubElement(layer, "datasource").text = f"./{relative}|layername=debieten"
        ElementTree.SubElement(layer, "provider").text = "ogr"
        with ZipFile(project, "w") as archive:
            archive.writestr("overzicht.qgs", ElementTree.tostring(root))
        """
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["afvoerkaart-leveren", str(overview), str(area), "--zip", str(package)],
    )
    discharge_delivery.main()

    with ZipFile(overview) as archive:
        root = ElementTree.fromstring(archive.read("overzicht.qgs"))
    layer = root.find("./projectlayers/maplayer")
    assert layer is not None
    local_source = (tmp_path / layer.findtext("datasource").split("|")[0]).resolve()
    assert root.findtext("title") == "overzicht"
    assert layer.findtext("layername") == "zomer"
    assert local_source.is_file()
    assert local_source != area
    assert not list(tmp_path.glob(".waterlagen-*.qgz"))

    extracted = tmp_path / "ontvanger"
    with ZipFile(package) as archive:
        archive.extractall(extracted)
    with ZipFile(extracted / overview.name) as archive:
        root = ElementTree.fromstring(archive.read("overzicht.qgs"))
    uri = root.findtext("./projectlayers/maplayer/datasource")
    delivered_source = (extracted / uri.split("|")[0]).resolve(strict=True)
    assert delivered_source.is_relative_to(extracted)
    delivered = pyogrio.read_dataframe(delivered_source, layer="debieten")
    assert delivered.segment_id.tolist() == [7]
    assert delivered.debiet_m3s.tolist() == [0.25]

    repacked = tmp_path / "opnieuw.zip"
    monkeypatch.setattr(
        sys, "argv", ["afvoerkaart-leveren", str(overview), "--zip", str(repacked)]
    )
    discharge_delivery.main()
    with ZipFile(repacked) as archive:
        assert set(archive.namelist()) == {
            overview.name,
            "kaartdata/01/kaartlagen.gpkg",
        }


@pytest.mark.parametrize(
    ("arguments", "message", "existing_zip"),
    [
        ([], "Geef afvoerkaarten op", False),
        (["--zip", "kaart.zip", "--invoer", "beheer.gpkg"], "alleen --zip", False),
        (
            ["geen-afvoerkaart.gpkg", "--zip", "kaart.zip"],
            "Het pakket bestaat al",
            True,
        ),
    ],
)
def test_aflever_cli_weigert_ongeldige_aanroep_zonder_project_te_schrijven(
    tmp_path, monkeypatch, capsys, arguments, message, existing_zip
):
    monkeypatch.chdir(tmp_path)
    project = tmp_path / "kaart.qgz"
    package = tmp_path / "kaart.zip"
    if existing_zip:
        package.write_bytes(b"eerder geleverd pakket")
    monkeypatch.setattr(sys, "argv", ["afvoerkaart-leveren", str(project), *arguments])
    with pytest.raises(SystemExit) as error:
        discharge_delivery.main()
    assert error.value.code == 2
    assert message in capsys.readouterr().err
    assert not project.exists()
    if existing_zip:
        assert package.read_bytes() == b"eerder geleverd pakket"
    else:
        assert not package.exists()


@pytest.mark.parametrize(
    ("output", "message"),
    [
        ("raise SystemExit('Schijf is vol')", "Schijf is vol"),
        ("pass", "leverde geen projectbestand op"),
        ("project.write_bytes(b'geen QGZ')", "project is onleesbaar"),
        (
            "with ZipFile(project, 'w') as archive:\n"
            "    archive.writestr('kaart.qgs', '<qgis><projectlayers><maplayer>'\n"
            "        '<datasource>./andere/kaartlagen.gpkg</datasource>'\n"
            "        '</maplayer></projectlayers></qgis>')",
            r"verwijzing naar kaartlaagbestand kaartlagen\.gpkg ontbreekt",
        ),
    ],
)
def test_projectpublicatie_ruimt_tijdelijke_bronnen_op_na_schrijffout(
    tmp_path, use_test_writer, output, message
):
    area = tmp_path / "afvoerkaart.gpkg"
    area.touch()
    output_setup = """
        import os
        from pathlib import Path
        from zipfile import ZipFile

        project = Path(os.environ["WATERLAGEN_QGIS_PROJECT"])
        source = Path(os.environ["WATERLAGEN_QGIS_LAYERS"])
        source.touch()
        source.with_name(source.name + "-wal").touch()
        source.with_name(source.name + "-shm").touch()
    """
    use_test_writer(dedent(output_setup) + output)
    project = tmp_path / "kaart.qgz"
    with pytest.raises(RuntimeError, match=message):
        qgis_project.create_discharge_overview([area], project)
    assert sorted(tmp_path.iterdir()) == [area]


def test_bestaand_project_en_zijn_kaartlagen_blijven_bij_mislukte_herhaling(
    tmp_path, use_test_writer
):
    area = tmp_path / "afvoerkaart.gpkg"
    area.touch()
    project = tmp_path / "kaart.qgz"
    existing_layers = tmp_path / "kaartlagen-oud"
    existing_layers.mkdir()
    existing_source = existing_layers / "kaartlagen.gpkg"
    existing_source.write_bytes(b"oorspronkelijke lagen")
    with ZipFile(project, "w") as archive:
        archive.writestr(
            "kaart.qgs",
            "<qgis><projectlayers><maplayer>"
            "<datasource>./kaartlagen-oud/kaartlagen.gpkg|layername=debieten</datasource>"
            "</maplayer></projectlayers></qgis>",
        )
    initial_project = project.read_bytes()
    use_test_writer("raise SystemExit('Overschrijven is ongewenst')")

    with pytest.raises(FileExistsError, match="project bestaat al"):
        qgis_project.create_discharge_overview([area], project)

    assert project.read_bytes() == initial_project
    assert existing_source.read_bytes() == b"oorspronkelijke lagen"
    assert list(tmp_path.glob("kaartlagen-*")) == [existing_layers]


def test_qgis_weigert_inlatencontrole_van_ander_scenario(tmp_path, use_test_writer):
    area = tmp_path / "afvoergebied.gpkg"
    area.touch()
    use_test_writer(
        """
        import os
        from zipfile import ZipFile

        with ZipFile(os.environ["WATERLAGEN_QGIS_PROJECT"], "w") as archive:
            archive.writestr(
                "kaart.qgs",
                "<qgis><projectlayers><maplayer>"
                "<layername>Inlaten ter controle</layername>"
                "<datasource>../ander/inlaten-en-doorlaten.gpkg|layername=kunstwerkclassificaties</datasource>"
                "</maplayer></projectlayers></qgis>",
            )
        """
    )
    with pytest.raises(
        RuntimeError, match="inlatencontrole verwijst naar een ander GeoPackage"
    ):
        qgis_project.create_qgis_project(area)
    assert sorted(tmp_path.iterdir()) == [area]
