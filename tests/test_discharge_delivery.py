"""Controleer het kaartpakket en de vergelijking van fysieke basisvarianten."""

from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import geopandas as gpd
import pyogrio
import pytest
from afwateringseenheden import discharge_project_data as data
from afwateringseenheden.discharge_delivery import package_project
from shapely.geometry import Point


def write_base(base: Path, x: int = 1, *, network: str = "watersysteem.gpkg") -> None:
    base.mkdir()
    frame = gpd.GeoDataFrame(
        {"segment_id": [3]}, geometry=[Point(x, 2)], crs="EPSG:28992"
    )
    for file, layer in (
        (network, "hydroobject_segment"),
        ("afwateringseenheden.gpkg", "afvoergebiedaanvoergebied"),
    ):
        frame.to_file(base / file, layer=layer)


@pytest.mark.parametrize(
    ("networks", "sources"),
    [
        (
            ("watersysteem.gpkg", "watersysteem.gpkg"),
            "watersysteem.gpkg/hydroobject_segment",
        ),
        (
            ("afwateringseenheden.gpkg", "afwateringseenheden.gpkg"),
            "afwateringseenheden.gpkg/hydroobject_segment",
        ),
        (
            ("watersysteem.gpkg", "afwateringseenheden.gpkg"),
            "afwateringseenheden.gpkg/hydroobject_segment, watersysteem.gpkg/hydroobject_segment",
        ),
    ],
    ids=["historisch", "zelfstandig", "gemengd"],
)
def test_twee_bases_delen_alleen_fysieke_geometrie(
    tmp_path, monkeypatch, networks, sources
):
    bases = [tmp_path / name for name in ("open", "dicht")]
    for base, network in zip(bases, networks, strict=True):
        write_base(base, network=network)

    def read(paths):
        (path,) = paths
        base = path.parent
        name = base.name
        return {
            "base": str(base),
            "goals": {"stuw": [3]},
            "scenarios": [
                {
                    "name": name,
                    "run_identity": name,
                    "parents": {3: [1]} if name == "open" else {},
                    "hectares": {3: 1},
                    "stored_routes": True,
                },
            ],
        }

    monkeypatch.setattr(data, "overview_data", read)
    areas = [b / "afvoerkaart.gpkg" for b in bases]
    merged = data.comparison_data(areas, bases[1])
    assert merged["reference_identity"] == "dicht"
    assert [s["parents"] for s in merged["scenarios"]] == [{3: [1]}, {}]
    wrong = tmp_path / "verschoven"
    write_base(wrong, x=42, network=networks[1])
    with pytest.raises(ValueError, match="fysieke basis") as exc:
        data.comparison_data([areas[0], wrong / "afvoerkaart.gpkg"], bases[0])
    assert str(exc.value) == f"De fysieke basis verschilt in {sources}."


def test_klantzip_verplaatst_bronnen_en_behoudt_feature_ids(tmp_path):
    project = ET.Element("qgis")
    tree = ET.SubElement(project, "layer-tree-group")
    layers = ET.SubElement(project, "projectlayers")
    for i, folder in enumerate(("open", "dicht"), start=1):
        (tmp_path / folder).mkdir()
        path = tmp_path / folder / "resultaat.gpkg"
        frame = gpd.GeoDataFrame(
            {"fid": [41], "q": [i]}, geometry=[Point(i, i)], crs="EPSG:28992"
        )
        frame.to_file(path, layer="debiet")
        frame.to_file(path, layer="niet_nodig")
        uri = f"./{folder}/resultaat.gpkg|layername=debiet"
        ET.SubElement(tree, "layer-tree-layer", source=uri)
        layer = ET.SubElement(layers, "maplayer")
        ET.SubElement(layer, "datasource").text = uri
        ET.SubElement(layer, "provider").text = "ogr"
    qgz = tmp_path / "Kaart.qgz"
    with ZipFile(qgz, "w") as archive:
        archive.writestr("Kaart.qgs", ET.tostring(project))
        archive.writestr("attachments/test.svg", b"<svg/>")
    output = package_project(qgz, tmp_path / "klant.zip")
    dest = tmp_path / "uitgepakt"
    with ZipFile(output) as archive:
        archive.extractall(dest)
    with ZipFile(dest / qgz.name) as archive:
        root = ET.fromstring(archive.read("Kaart.qgs"))
        assert archive.read("attachments/test.svg") == b"<svg/>"
    uris = [n.text for n in root.findall("projectlayers/maplayer/datasource")]
    assert uris == [
        n.get("source") for n in root.findall("layer-tree-group/layer-tree-layer")
    ]
    assert len(set(uris)) == 2
    for i, uri in enumerate(uris, start=1):
        source = (dest / uri.split("|")[0]).resolve(strict=True)
        assert source.is_relative_to(dest)
        assert list(pyogrio.list_layers(source)[:, 0]) == ["debiet"]
        frame = pyogrio.read_dataframe(source, fid_as_index=True)
        assert frame.loc[41, "q"] == i
    with pytest.raises(FileExistsError):
        package_project(qgz, output)


def test_klantzip_levert_alleen_geselecteerde_secundaire_waterlopen(tmp_path):
    source = tmp_path / "watersysteem.gpkg"
    name = "hydroobject_secundair"
    frame = gpd.GeoDataFrame(
        {
            "fid": [21, 33, 54],
            "waterbeheercode": ["38", "38", "9"],
            "bronbestand": ["a", "b", "a"],
        },
        geometry=[Point(1, 1), Point(2, 1), Point(3, 1)],
        crs="EPSG:28992",
    )
    frame.to_file(source, layer=name)
    frame.to_file(source, layer="overig")
    root = ET.Element("qgis")
    layers = ET.SubElement(root, "projectlayers")
    for filename in ("a", "b"):
        layer = ET.SubElement(layers, "maplayer")
        subset = f"""("waterbeheercode" IN ('38')) AND ("bronbestand" = '{filename}')"""
        ET.SubElement(
            layer, "datasource"
        ).text = f"./watersysteem.gpkg|layername={name}|subset={subset}"
        ET.SubElement(layer, "provider").text = "ogr"
    project = tmp_path / "kaart.qgz"
    with ZipFile(project, "w") as archive:
        archive.writestr("kaart.qgs", ET.tostring(root, encoding="utf-8"))
    package = package_project(project, tmp_path / "pakket.zip")
    with ZipFile(package) as archive:
        archive.extractall(tmp_path / "klant")
    (packed,) = (tmp_path / "klant").rglob(source.name)
    assert list(pyogrio.list_layers(packed)[:, 0]) == [name]
    assert set(pyogrio.read_dataframe(packed, layer=name, fid_as_index=True).index) == {
        21,
        33,
    }
    assert len(pyogrio.read_dataframe(source, layer=name)) == 3
