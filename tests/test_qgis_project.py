"""Controleer het QGIS-project met een lokale PyQGIS-installatie."""

import importlib.util
import os
import shutil
import sqlite3
import subprocess
import sys
from base64 import b64decode
from contextlib import closing
from pathlib import Path
from time import monotonic
from xml.etree import ElementTree
from zipfile import ZipFile

import geopandas as gpd
import pytest
from afwateringseenheden import qgis_project
from afwateringseenheden.classificatiebron import lees_classificaties
from shapely.geometry import LineString, Point, box
from waterlagen._geopandas import read_file


def _write(path: Path, name: str, geometry: list, **columns: list) -> None:
    gpd.GeoDataFrame(columns, geometry=geometry, crs="EPSG:28992").to_file(
        path, layer=name, driver="GPKG", index=False
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows QGIS-launcher")
def test_qgis_timeout_stopt_ook_het_kindproces(tmp_path, monkeypatch):
    launcher = tmp_path / "python-qgis.bat"
    launcher.write_text('@echo off\n"%WATERLAGEN_TEST_PYTHON%" %*\n', encoding="ascii")
    monkeypatch.setenv("WATERLAGEN_TEST_PYTHON", sys.executable)
    monkeypatch.setattr(qgis_project, "_windows_launcher", lambda: launcher)
    monkeypatch.setattr(qgis_project, "_QGIS_TIMEOUT_SECONDS", 1)
    writer = b"""
import importlib.util
import os
import shutil
from pathlib import Path
from time import sleep

project = Path(os.environ["WATERLAGEN_QGIS_PROJECT"])
# Windows cannot rename this marker while the writer keeps it open.
with (project.parent / "writer-started").open("w"):
    sleep(5)
    project.touch()
"""
    monkeypatch.setattr(Path, "read_bytes", lambda self: writer)

    area = tmp_path / "afvoergebied.gpkg"
    start = monotonic()
    with pytest.raises(RuntimeError, match="duurde langer dan 1 seconden"):
        qgis_project.create_qgis_project(area)
    assert monotonic() - start < 4
    (tmp_path / "writer-started").rename(tmp_path / "writer-stopped")
    assert not list(tmp_path.glob("*.qgz"))


def _record_writer_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Voeg de meting van de externe PyQGIS-interpreter toe aan pytest-cov."""
    if importlib.util.find_spec("coverage") is None:
        return
    import coverage

    active = coverage.Coverage.current()
    if active is None:
        return

    writer = Path(qgis_project.__file__).with_name("_qgis_project_writer.py").resolve()
    library = tmp_path / "trace-library"
    # De QGIS-interpreter kan een andere Python-versie hebben dan pytest.
    shutil.copytree(
        Path(coverage.__file__).parent,
        library / "coverage",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyd", "*.so"),
    )
    trace_file = tmp_path / ".coverage.qgis"
    root = Path(__file__).resolve().parents[1]
    launch = qgis_project._run_qgis

    def trace(
        command: str | list[str], env: dict[str, str], directory: Path, script: bytes
    ) -> None:
        wrapper = f"""
import sys
sys.path.insert(0, {str(library)!r})
from coverage import Coverage
coverage = Coverage(
    data_file={str(trace_file)!r},
    config_file=False,
    include=[{str(writer)!r}],
    timid=True,
    branch={active.config.branch!r},
)
coverage.start()
try:
    exec(compile({script!r}, {str(writer)!r}, "exec"), {{"__name__": "__main__"}})
finally:
    coverage.stop()
    coverage.save()
"""
        launch(command, env, directory, wrapper.encode("utf-8"))
        qgis_data = coverage.CoverageData(trace_file)
        qgis_data.read()
        assert qgis_data.lines(str(writer)), "De QGIS-schrijver is niet gemeten"
        active.get_data().update(
            qgis_data, map_path=lambda name: os.path.relpath(name, root)
        )

    monkeypatch.setattr(qgis_project, "_run_qgis", trace)


@pytest.mark.parametrize("multiple_source_layers", [False, True])
def test_qgis_project_contains_only_linked_structures_and_quiet_basemaps(
    tmp_path, monkeypatch, multiple_source_layers
):
    env = os.environ.copy()
    require_qgis = os.environ.get("WATERLAGEN_REQUIRE_PYQGIS") == "1"
    try:
        command = qgis_project._qgis_command(env)
    except RuntimeError as error:
        if require_qgis:
            pytest.fail(str(error))
        pytest.skip(str(error))
    pyqgis = subprocess.run(
        command,
        input=(
            b"from qgis.core import QgsApplication, QgsField\n"
            b"from qgis.PyQt.QtCore import QMetaType\n"
            b"QgsField('test', QMetaType.Type.QString)\n"
        ),
        env=env,
        cwd=tmp_path,
        capture_output=True,
        check=False,
        timeout=15,
    )
    if pyqgis.returncode:
        if require_qgis:
            pytest.fail(pyqgis.stderr.decode("utf-8", errors="replace"))
        pytest.skip("Geen bruikbare lokale PyQGIS-installatie.")

    start = Point(175_000, 410_000)
    end = Point(175_020, 410_000)
    line = LineString([start, end])
    base = tmp_path / "basis"
    scenario = base / "bovenstrooms" / "test"
    scenario.mkdir(parents=True)
    source = scenario / "afvoergebied.gpkg"
    _write(
        source,
        "doelen",
        [start],
        doel_id=["1"],
        kunstwerkcode=["108TDE"],
        nen3610id=["NL.WBHCODE.38.Stuw.108TDE"],
        kunstwerktype=["stuw"],
        naam=["Stuw 108TDE"],
    )
    _write(
        source, "afvoergebied", [box(174_990, 409_990, 175_010, 410_010)], doel_id=["1"]
    )
    _write(
        base / "afwateringseenheden.gpkg",
        "afvoergebiedaanvoergebied",
        [box(174_970, 409_970, 175_035, 410_020)],
        segment_id=[1],
    )
    _write(
        source,
        "toegepaste_inlaten",
        [start, end],
        kunstwerktype=["stuw", "stuw"],
        punt_id=["toegepast", "ander"],
        kunstwerkcode=["108TDE", "108TDE"],
        nen3610id=["nl.wbhcode.38.stuw.108tde", "NL.WBHCODE.12.Stuw.108TDE"],
    )
    original = tmp_path / "bron-chris.gpkg"
    _write(
        original,
        "Wateraanvoersysteem",
        [start, end, end],
        CODE_1=["108TDE", "254B", "TEST"],
        RIBASIM=["Inlaat", "Inlaat", "Doorlaat"],
    )
    provenance = {"bronbestand": [str(original)] * 3}
    if multiple_source_layers:
        _write(original, "Andere punten", [end], RIBASIM=["Uitlaat"])
        imported = lees_classificaties(original, "Wateraanvoersysteem", "RIBASIM")
        provenance["bronlaag"] = imported.bronlaag.tolist()
    _write(
        scenario / "inlaten-en-doorlaten.gpkg",
        "kunstwerkclassificaties",
        [start, end, end],
        punt_id=["toegepast", "twijfel", "open"],
        classificatie=["Inlaat", "Inlaat", "Doorlaat"],
        kunstwerktype=["stuw", "stuw", "stuw"],
        kunstwerkcode=["108TDE", "254B", "TEST"],
        beoordelingsreden=["", "", ""],
        OBJECT=["Stuw", "Stuw", "Stuw"],
        CODE_1=["108TDE", "254B", "TEST"],
        FUNCTIE=["", "", ""],
        WATERLOOP=["", "", ""],
        OPMERKING=["", "", ""],
        ZOMER=["", "", ""],
        ZOMER_DROOG=["", "", ""],
        WINTER=["", "", ""],
        bronmelding=["", "Geen kunstwerk binnen 2,83 m.", ""],
        **provenance,
    )
    waters = base / "watersysteem.gpkg"
    culvert = "duikersifonhevel:38.Duikersifonhevel.123"
    _write(
        waters,
        "hydroobject_segment",
        [line],
        segment_id=[1],
        duiker_ids=['["' + culvert + '"]'],
        aansluit_duiker_ids=['["bgt:456"]'],
    )
    stuw = "stuw:38.Stuw.108TDE"
    gemaal = "gemaal:38.Gemaal.01"
    _write(
        waters,
        "hydroobject_verbinding",
        [start, start, end, end],
        kunstwerk_bron_id=[stuw, stuw, gemaal, None],
        kunstwerk_code=["108TDE", "108TDE", "01", None],
        objecttype=["stuw", "stuw", "gemaal", None],
    )
    _write(
        base / "brandlagen.gpkg",
        "hydamo_duikers",
        [line],
        bron_id=[culvert],
        code=["123"],
    )
    control = base / "controle.gpkg"
    _write(
        control,
        "duikers_waternet",
        [line, line, line],
        bron_id=[culvert, "bgt:456", "los"],
        bron=["hydamo", "bgt", "hydamo"],
    )
    with closing(sqlite3.connect(scenario / "controle.gpkg")) as db, db:
        db.execute("CREATE TABLE scenario (basisrun TEXT NOT NULL)")
        db.execute("INSERT INTO scenario VALUES (?)", (str(base),))

    monkeypatch.chdir(tmp_path)
    _write(
        tmp_path / "inlaten-en-doorlaten.gpkg",
        "kunstwerkclassificaties",
        [start],
        classificatie=["Inlaat"],
    )
    if multiple_source_layers:
        _write(
            base / "inlaten-en-doorlaten.gpkg",
            "kunstwerkclassificaties",
            [start, end, end],
            classificatie=["Inlaat", "Inlaat", "Inlaat"],
            koppelstatus=["gekoppeld", "gekoppeld", "te beoordelen"],
            nen3610id=[
                "NL.WBHCODE.38.Stuw.108TDE",
                "NL.WBHCODE.38.Gemaal.01",
                "NL.WBHCODE.12.Stuw.108TDE",
            ],
        )
    _record_writer_coverage(tmp_path, monkeypatch)
    project = qgis_project.create_qgis_project(source)
    model = scenario / "modelwaterlopen.gpkg"
    structures = read_file(model, layer="kunstwerken").set_index("bron_id")
    assert set(structures.index) == {stuw, gemaal, culvert, "bgt:456"}
    assert structures.index.is_unique
    assert structures.loc[stuw, "geometry"].equals(start)
    assert structures.loc[culvert, "geometry"].equals(
        line.interpolate(0.5, normalized=True)
    )
    assert structures.loc[culvert, "kunstwerkcode"] == "123"
    assert structures.loc["bgt:456", "bron"] == "BGT"
    assert read_file(model, layer="modelwaterlopen").segment_id.tolist() == [1]

    with ZipFile(project) as archive:
        (qgs,) = (name for name in archive.namelist() if name.endswith(".qgs"))
        root = ElementTree.fromstring(archive.read(qgs))
    node = root.find(".//layer-tree-layer[@name='Kunstwerken in het model']")
    assert node is not None
    assert node.get("checked") == "Qt::Checked"
    group = root.find(".//layer-tree-group[@name='Bovenstrooms afvoergebied']")
    assert group is not None
    assert [item.get("name") for item in group.findall("layer-tree-layer")] == [
        "Afwateringsdoelen",
        "Afvoergebied bij gekozen doel",
    ]
    units = root.find(
        "./layer-tree-group/layer-tree-layer[@name='Afwateringseenheden (hele gebied)']"
    )
    assert units is not None
    assert units.get("checked") == "Qt::Unchecked"
    assert (
        units.get("source")
        == "../../afwateringseenheden.gpkg|layername=afvoergebiedaanvoergebied"
    )

    root_order = root.find("./layer-tree-group/custom-order")
    assert root_order is not None
    assert root_order.get("enabled") == "1"
    order = [item.text for item in root_order.findall("item")]
    inlets = root.find(
        "./layer-tree-group/layer-tree-layer[@name='Toegepaste inlaten']"
    )
    assert inlets is not None
    assert order[0] == inlets.get("id")
    goal_node = group.find("./layer-tree-layer[@name='Afwateringsdoelen']")
    assert goal_node is not None
    assert order[1] == goal_node.get("id")
    inlet_renderer = root.find(
        "./projectlayers/maplayer[layername='Toegepaste inlaten']/renderer-v2"
    )
    assert inlet_renderer is not None
    assert [
        category.get("label")
        for category in inlet_renderer.findall("categories/category")
    ] == ["Stuw · ook afwateringsdoel", "Stuw"]
    assert "nl.wbhcode.38.stuw.108tde" in inlet_renderer.attrib["attr"]
    assert "nl.wbhcode.12.stuw.108tde" not in inlet_renderer.attrib["attr"]
    model_renderer = root.find(
        "./projectlayers/maplayer[layername='Kunstwerken in het model']/renderer-v2"
    )
    assert model_renderer is not None
    labels = [c.get("label") for c in model_renderer.findall("categories/category")]
    assert labels[:3] == ["Gemaal", "Stuw", "Duiker/sifon/hevel"]
    assert labels[3:] == (
        ["Gemaal als inlaat", "Stuw als inlaat"] if multiple_source_layers else []
    )
    if multiple_source_layers:
        goals = root.find(
            "./projectlayers/maplayer[layername='Afwateringsdoelen']/renderer-v2"
        )
        assert goals is not None
        assert goals.find("categories/category[@value='stuw|inlaat']") is not None
        assert "12.stuw.108tde" not in model_renderer.attrib["attr"]
        for kind, minimum, shape in (
            ("stuw", "4.65", "circle"),
            ("gemaal", "5.1", "path"),
        ):
            category = model_renderer.find(
                f"categories/category[@value='{kind}|inlaat']"
            )
            assert category is not None
            svg_layer = model_renderer.find(
                f"symbols/symbol[@name='{category.get('symbol')}']/layer"
            )
            assert svg_layer is not None and svg_layer.get("class") == "SvgMarker"
            svg = svg_layer.find("Option/Option[@name='name']")
            assert svg is not None
            root_svg = ElementTree.fromstring(
                b64decode(svg.attrib["value"].removeprefix("base64:"))
            )
            assert root_svg[0].tag.endswith("}" + shape)
            assert root_svg[0].get("fill") == "#FFD253"
            size = svg_layer.find(".//Option[@name='size']/Option[@name='expression']")
            assert size is not None
            assert size.attrib["value"] == (
                f"scale_exp(clamp(26000,@map_scale,250000),26000,250000,7.7,{minimum},0.42)"
            )
    area = group.find("./layer-tree-layer[@name='Afvoergebied bij gekozen doel']")
    waterways = root.find(
        "./layer-tree-group/layer-tree-layer[@name='Waterlopen in het model']"
    )
    assert area is not None and waterways is not None
    assert (
        order.index(waterways.get("id"))
        < order.index(area.get("id"))
        < order.index(units.get("id"))
    )
    for title in (
        "Afwateringsdoelen",
        "Kunstwerken in het model",
        "Toegepaste inlaten",
    ):
        markers = root.find(
            f"./projectlayers/maplayer[layername='{title}']/renderer-v2/symbols"
        )
        assert markers is not None
        for symbol in markers.findall("symbol"):
            scale = symbol.find(
                ".//data_defined_properties//Option[@name='size']/Option[@name='expression']"
            )
            assert scale is not None and "@map_scale" in scale.attrib["value"]
    review = root.find(
        "./layer-tree-group/layer-tree-layer[@name='Inlaten ter controle']"
    )
    assert review is not None
    assert review.get("checked") == "Qt::Unchecked"
    layer_list = root.findall("./layer-tree-group/layer-tree-layer")
    assert layer_list.index(review) == layer_list.index(inlets) + 1
    original_node = root.find(
        "./layer-tree-group/layer-tree-layer[@name='Oorspronkelijke levering inlaten en doorlaten']"
    )
    assert original_node is not None
    assert original_node.get("checked") == "Qt::Unchecked"
    assert layer_list.index(original_node) == layer_list.index(review) + 1
    source_uri = "./bronleveringen/bron-chris.gpkg|layername=Wateraanvoersysteem"
    assert original_node.attrib["source"] == source_uri
    original_layer = root.find(
        "./projectlayers/maplayer[layername='Oorspronkelijke levering inlaten en doorlaten']"
    )
    assert original_layer is not None
    assert original_layer.findtext("datasource") == source_uri

    assert "classificatie = 'Inlaat'" in review.attrib["source"]
    assert "toegepast" in review.attrib["source"]
    review_layer = root.find(
        "./projectlayers/maplayer[layername='Inlaten ter controle']"
    )
    assert review_layer is not None
    assert (
        review_layer.findtext("datasource").split("|")[0]
        == "./inlaten-en-doorlaten.gpkg"
    )
    assert "beoordelingsreden" in ElementTree.tostring(review_layer, encoding="unicode")
    columns = review_layer.findall("attributetableconfig/columns/column")
    assert [
        column.get("name") for column in columns if column.get("hidden") == "0"
    ] == [
        "OBJECT",
        "CODE_1",
        "controle_beoordelingsreden",
        "classificatie",
        "FUNCTIE",
        "WATERLOOP",
        "OPMERKING",
    ]

    raster_layers = root.findall("./projectlayers/maplayer[@type='raster']")
    assert {layer.findtext("layername") for layer in raster_layers} == {
        "OpenStreetMap",
        "PDOK-luchtfoto",
    }
    operations = root.findall("./transformContext/srcDest")
    assert {
        (
            item.findtext("src/spatialrefsys/authid"),
            item.findtext("dest/spatialrefsys/authid"),
        )
        for item in operations
    } == {
        ("EPSG:3857", "EPSG:28992"),
    }
    assert all(
        "+proj=helmert" in item.attrib["coordinateOp"]
        and "+proj=webmerc" in item.attrib["coordinateOp"]
        and item.get("allowFallback") == "0"
        for item in operations
    )

    for raster in raster_layers:
        renderer = raster.find(".//rasterrenderer")
        assert renderer is not None
        assert float(renderer.attrib["opacity"]) == pytest.approx(0.65)

    relocated = base.rename(tmp_path / "verplaatste-basis")
    relocated_project = relocated / "bovenstrooms" / "test" / project.name
    copied_source = relocated_project.parent / source_uri.partition("|")[0]
    assert original.is_file()
    assert read_file(copied_source, layer="Wateraanvoersysteem").CODE_1.tolist() == [
        "108TDE",
        "254B",
        "TEST",
    ]
