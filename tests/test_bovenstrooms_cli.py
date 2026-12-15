"""Controleer het zelfstandige commando en de bestanden per scenario."""

import subprocess
import sys
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
import pytest
import test_afwateringseenheden_upstream
from afwateringseenheden.upstream import read_analysis_classifications
from afwateringseenheden.upstream_network import CompletedRun
from afwateringseenheden.upstream_scenario import (
    CONTROL_FILE,
    CONTROL_TABLE,
    read_scenario,
    scenario_output,
    scenario_preview,
)
from shapely.geometry import Point, box

completed_run = test_afwateringseenheden_upstream.completed_run
PROJECT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.parametrize(
    ("module", "options", "status"),
    [
        ("tools.runscript_maken.upstream_cli", ["--waterdoelen", "alle-stuwen"], 1),
        ("afwateringseenheden.discharge_cli", ["--mm-per-dag", "6"], 2),
    ],
)
def test_oud_vlakbestand_vraagt_nieuwe_basisberekening(
    tmp_path, directory, module, options, status
):
    model = tmp_path / "afwateringseenheden.gpkg"
    gpd.GeoDataFrame(
        {"segment_id": [1]}, geometry=[box(0, 0, 1, 1)], crs=28992
    ).to_file(model, layer="afvoergebiedaanvoergebied")
    result = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            "-m",
            module,
            "--bestaande-run",
            str(tmp_path if directory else model),
            *options,
        ],
        cwd=PROJECT,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert result.returncode == status
    assert "Dit vlakbestand mist het netwerk" in result.stderr
    assert "Voer een nieuwe basisberekening uit" in result.stderr
    assert list(tmp_path.iterdir()) == [model]


@pytest.mark.parametrize(
    ("details", "expected"),
    [
        ([], set()),
        (["--met-waterlopen"], {"waterlopen"}),
        (["--met-deelvlakken"], {"bijdragen"}),
        (["--met-waterlopen", "--met-deelvlakken"], {"waterlopen", "bijdragen"}),
    ],
)
def test_bovenstrooms_alle_stuwen_bewaart_scenario(completed_run, details, expected):
    command = [
        sys.executable,
        "-m",
        "tools.runscript_maken.upstream_cli",
        "--bestaande-run",
        str(completed_run),
        "--waterdoelen",
        "alle-stuwen",
        "--zonder-inlaten",
        *details,
    ]
    result = subprocess.run(
        command, cwd=PROJECT, capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    directory = completed_run / "bovenstrooms" / "scenario-1"
    output = directory / "afvoergebied.gpkg"
    layers = set(gpd.list_layers(output)["name"])
    assert layers - {"dekkingsgrens"} == {"afvoergebied", "doelen"} | expected
    for layer in ("afvoergebied", "doelen"):
        features = gpd.read_file(output, layer=layer)
        assert features.kunstwerkcode.tolist() == ["S1"]
        assert features.nen3610id.tolist() == ["NL.WBHCODE.38.Stuw.1"]
    cells = gpd.read_file(directory / CONTROL_FILE, layer="rasterpunten_bij_doelen")
    assert cells.kunstwerkcode.tolist() == ["S1"]
    assert cells.geometry.tolist() == [Point(9.5, 2.5)]
    assert gpd.read_file(directory / "doelen.gpkg", layer="doelen").naam.tolist() == [
        "S1"
    ]
    assert read_scenario(directory)["alle_stuwen"]
    assert "Analyse klaar." in (directory / "analyse.log").read_text(encoding="utf-8")
    script = (directory / "run.bat").read_text(encoding="utf-8")
    assert "--waterdoelen alle-stuwen" in script and "--zonder-inlaten" in script


@pytest.mark.parametrize("meerdere_lagen", [False, True])
def test_bovenstrooms_met_eigen_puntenlaag(
    completed_run, tmp_path, meerdere_lagen, monkeypatch
):
    from afwateringseenheden.upstream_files import analysis_arguments
    from afwateringseenheden.upstream_cli import cli

    bestand = tmp_path / "locaties.gpkg"
    if meerdere_lagen:
        test_afwateringseenheden_upstream._write(
            bestand, "andere_punten", {"naam": ["Ander punt"]}, [Point(1.5, 2.5)]
        )
    test_afwateringseenheden_upstream._write(
        bestand, "meetlocaties", {"naam": ["Meetpunt"]}, [Point(8.5, 2.5)]
    )
    args = analysis_arguments(
        completed_run, bestand, goal_layer="meetlocaties" if meerdere_lagen else None
    )
    monkeypatch.setattr(sys, "argv", [str(arg) for arg in args])
    cli()
    resultaat = completed_run / "bovenstrooms" / "scenario-1" / "afvoergebied.gpkg"
    doelen = gpd.read_file(resultaat, layer="doelen")
    assert doelen.naam.tolist() == ["Meetpunt"]
    assert doelen.doel_id.tolist() == ["punt-1"]
    assert doelen.segment_id.tolist() == [50]


def test_bovenstrooms_accepteert_eigen_uitvoer_zonder_bestaand_resultaat_te_wissen(
    completed_run, tmp_path
):
    goals = tmp_path / "doelen.gpkg"
    test_afwateringseenheden_upstream._write(
        goals, "doelen", {"doel_id": ["stuw"], "segment_id": [50]}, [None]
    )
    output = tmp_path / "eigen-scenario" / "gebied.gpkg"
    command = [
        sys.executable,
        "-m",
        "tools.runscript_maken.upstream_cli",
        "--bestaande-run",
        str(completed_run),
        "--waterdoelen",
        str(goals),
        "--uitvoer",
        str(output),
    ]
    first = subprocess.run(
        command, cwd=PROJECT, capture_output=True, text=True, timeout=60, check=False
    )
    assert first.returncode == 0, first.stdout + first.stderr
    assert read_scenario(output.parent)["uitvoerbestand"] == "gebied.gpkg"
    present = output.read_bytes()
    again = subprocess.run(
        command, cwd=PROJECT, capture_output=True, text=True, timeout=60, check=False
    )
    assert again.returncode == 1
    assert "Kies een nieuw uitvoer-GeoPackage" in again.stderr
    assert output.read_bytes() == present


@pytest.mark.parametrize("problem", ["ontbrekende-doelen", "andere-inlatenlaag"])
def test_verkeerde_invoer_maakt_geen_scenariomap(completed_run, tmp_path, problem):
    command = [
        sys.executable,
        "-m",
        "tools.runscript_maken.upstream_cli",
        "--bestaande-run",
        str(completed_run),
    ]
    if problem == "ontbrekende-doelen":
        command.extend(["--waterdoelen", str(tmp_path / "bestaat-niet.gpkg")])
        expected = "Het waterdoelenbestand bestaat niet"
    else:
        classes = tmp_path / "inlaten.gpkg"
        test_afwateringseenheden_upstream._write(
            classes, "punten", {"classificatie": ["Inlaat"]}, [Point(9.5, 2.5)]
        )
        command.extend(["--waterdoelen", "alle-stuwen", "--inlaten", str(classes)])
        expected = (
            "Beschikbare puntenlagen: punten. Kies een laag met --classificatielaag."
        )
    result = subprocess.run(
        command, cwd=PROJECT, capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 1
    assert expected in result.stderr
    assert not (completed_run / "bovenstrooms").exists()


def test_scenario_met_meerdere_metadatarijen_wordt_geweigerd(tmp_path):
    control = tmp_path / CONTROL_FILE
    pyogrio.write_dataframe(
        pd.DataFrame({"scenario": ["Eerste", "Tweede"]}),
        control,
        layer=CONTROL_TABLE,
        driver="GPKG",
    )

    with pytest.raises(ValueError, match="geen eenduidig scenario"):
        read_scenario(tmp_path)


@pytest.mark.parametrize("filename", ["../afvoergebied.gpkg", "gebied.tif"])
def test_scenario_verwijst_alleen_naar_een_eigen_geopackage(tmp_path, filename):
    with pytest.raises(ValueError, match="Ongeldige uitvoernaam"):
        scenario_output(tmp_path, {"uitvoerbestand": filename})


def test_scenariomap_wordt_niet_over_een_bestaand_bestand_geschreven(tmp_path):
    existing = tmp_path / "scenario-1"
    existing.write_text("bestaande invoer", encoding="utf-8")

    assert Path(scenario_preview(tmp_path)["path"]) == tmp_path / "scenario-2"
    with pytest.raises(ValueError, match="scenariomap is al in gebruik"):
        scenario_preview(tmp_path, "Scenario 1")
    assert existing.read_text(encoding="utf-8") == "bestaande invoer"


def test_inlaatimport_gebruikt_broncode_ook_met_standaardopties(
    completed_run, tmp_path
):
    extra = gpd.GeoDataFrame(
        {"nen3610id": ["NL.WBHCODE.38.Stuw.2"], "code": ["S2"]},
        geometry=[Point(9.5, 2.5)],
        crs=test_afwateringseenheden_upstream.CRS,
    )
    extra.to_file(completed_run / "hydamo.gpkg", layer="stuw", mode="a")
    source = tmp_path / "inlaten.gpkg"
    test_afwateringseenheden_upstream._write(
        source,
        "kunstwerkclassificaties",
        {"classificatie": ["iNlAaT"], "OBJECT": ["Punt"], "CODE_1": ["S1"]},
        [Point(9.5, 2.5)],
    )
    run = CompletedRun(completed_run)

    _, implicit = read_analysis_classifications(run, source)
    _, explicit = read_analysis_classifications(
        run, source, layer="kunstwerkclassificaties", field="classificatie"
    )

    assert implicit == explicit == {(50, 60)}


def test_inlaatimport_accepteert_punten_in_een_generieke_geometrie_laag(
    completed_run, tmp_path
):
    source = tmp_path / "inlaten.gpkg"
    pyogrio.write_dataframe(
        gpd.GeoDataFrame(
            {"classificatie": ["Inlaat"], "nen3610id": ["NL.WBHCODE.38.Stuw.1"]},
            geometry=[Point(9.5, 2.5)],
            crs=test_afwateringseenheden_upstream.CRS,
        ),
        source,
        layer="inlaatpunten",
        geometry_type="Unknown",
        driver="GPKG",
    )

    run = CompletedRun(completed_run)
    with pytest.raises(ValueError, match="Beschikbare puntenlagen: inlaatpunten"):
        read_analysis_classifications(run, source)
    points, blocked = read_analysis_classifications(run, source, layer="inlaatpunten")

    assert points.geom_type.tolist() == ["Point"]
    assert blocked == {(50, 60)}


@pytest.mark.parametrize(
    ("requested", "available"),
    [(False, False), (True, False), (True, True)],
)
def test_qgis_project_is_opt_in_en_behoudt_het_afvoergebied(
    completed_run, tmp_path, monkeypatch, requested, available
):
    monkeypatch.syspath_prepend(str(PROJECT))
    from afwateringseenheden import upstream_cli

    output = tmp_path / "scenario" / "gebied.gpkg"
    project = output.with_suffix(".qgz")
    calls = []

    def make_project(area):
        calls.append(area)
        assert area == output and area.is_file()
        if not available:
            raise RuntimeError("Geen QGIS-installatie met PyQGIS gevonden.")
        project.write_bytes(b"voorbeeldproject")
        return project

    monkeypatch.setattr(upstream_cli, "create_qgis_project", make_project)
    options = [
        "--bestaande-run",
        str(completed_run),
        "--waterdoelen",
        "alle-stuwen",
        "--zonder-inlaten",
        "--uitvoer",
        str(output),
    ]
    if requested:
        options.append("--qgis-project")
    with upstream_cli.production_logging(namespaces=("afwateringseenheden",)):
        assert upstream_cli._run(upstream_cli._parser().parse_args(options)) == output
    assert output.is_file()
    assert calls == ([output] if requested else [])
    assert project.exists() == (requested and available)
    assert bool(read_scenario(output.parent)["qgis_project"]) == requested
    script = (output.parent / "run.bat").read_text(encoding="utf-8")
    assert ("--qgis-project" in script) == requested
    log = (output.parent / "analyse.log").read_text(encoding="utf-8")
    assert ("QGIS-project niet gemaakt" in log) == (requested and not available)


@pytest.mark.parametrize(
    "defect", ["zip", "zip-deflate", "xml", "geen-qgs", "twee-qgs", "timeout"]
)
def test_qgis_fout_behoudt_geslaagde_cli_analyse(
    completed_run, tmp_path, monkeypatch, capsys, defect
):
    monkeypatch.syspath_prepend(str(PROJECT))
    from afwateringseenheden import qgis_project, upstream_cli

    # Exercise the actual subprocess, archive verification, cleanup and CLI exit.
    writer = """
import os, sys, time
from pathlib import Path
from struct import unpack_from
from zipfile import ZIP_DEFLATED, ZipFile
target = Path(os.environ["WATERLAGEN_QGIS_PROJECT"])
defect = sys.argv[1]
if defect == "timeout":
    time.sleep(5)
elif defect == "zip":
    target.write_bytes(b"geen zip")
elif defect == "zip-deflate":
    with ZipFile(target, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("a.qgs", "<qgis>" + "<item/>" * 100 + "</qgis>")
    data = bytearray(target.read_bytes())
    name_size, extra_size = unpack_from("<HH", data, 26)
    data[30 + name_size + extra_size] = 7  # Reserved DEFLATE block type.
    target.write_bytes(data)
else:
    with ZipFile(target, "w") as archive:
        if defect == "xml":
            archive.writestr("a.qgs", "<qgis>")
        elif defect == "twee-qgs":
            archive.writestr("a.qgs", "<qgis/>")
            archive.writestr("b.qgs", "<qgis/>")
"""
    monkeypatch.setattr(
        qgis_project,
        "_qgis_command",
        lambda env: [sys.executable, "-c", writer, defect],
    )
    if defect == "timeout":
        assert qgis_project._QGIS_TIMEOUT_SECONDS == 300
        monkeypatch.setattr(qgis_project, "_QGIS_TIMEOUT_SECONDS", 0.1)
    output = tmp_path / "scenario" / "gebied.gpkg"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bovenstrooms",
            "--bestaande-run",
            str(completed_run),
            "--waterdoelen",
            "alle-stuwen",
            "--zonder-inlaten",
            "--uitvoer",
            str(output),
            "--qgis-project",
        ],
    )
    upstream_cli.cli()
    assert str(output) in capsys.readouterr().out
    assert not gpd.read_file(output, layer="afvoergebied").empty
    assert not output.with_suffix(".qgz").exists()
    assert not list(output.parent.glob(".waterlagen-*.qgz"))
    log = (output.parent / "analyse.log").read_text(encoding="utf-8")
    assert "QGIS-project niet gemaakt" in log
    assert "Analyse gestopt" not in log


@pytest.mark.parametrize("alle_stuwen", [False, True])
def test_scenario_blijft_gekoppeld_na_onderbreking(
    completed_run, tmp_path, monkeypatch, alle_stuwen
):
    monkeypatch.syspath_prepend(str(PROJECT))
    from afwateringseenheden import upstream_cli

    source = tmp_path / "waterdoelen.gpkg"
    test_afwateringseenheden_upstream._write(
        source, "doelen", {"doel_id": ["beneden"], "segment_id": [60]}, [None]
    )
    options = [
        "--bestaande-run",
        str(completed_run),
        "--waterdoelen",
        "alle-stuwen" if alle_stuwen else str(source),
        "--zonder-inlaten",
    ]
    parser = upstream_cli._parser()

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as draft:
        draft.setattr(upstream_cli, "calculate_areas", interrupt)
        with pytest.raises(KeyboardInterrupt):
            upstream_cli._run(parser.parse_args(options))

    directory = completed_run / "bovenstrooms" / "scenario-1"
    output = directory / "afvoergebied.gpkg"
    prepared = gpd.read_file(directory / "doelen.gpkg", layer="doelen")
    assert not output.exists()
    assert prepared.bronrun.eq(CompletedRun(completed_run).identity).all()
    assert prepared.geometry.notna().all()

    upstream_cli._run(parser.parse_args([*options, "--uitvoer", str(output)]))
    calculated = gpd.read_file(output, layer="doelen")
    assert prepared.doel_id.tolist() == calculated.doel_id.tolist()
    assert prepared.segment_id.tolist() == calculated.segment_id.tolist()
