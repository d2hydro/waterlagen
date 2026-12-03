"""Controleer het zelfstandige commando en de bestanden per scenario."""

import subprocess
import sys
from pathlib import Path

import geopandas as gpd
import pytest
import test_afwateringseenheden_upstream

from waterlagen.afwateringseenheden.upstream_scenario import read_scenario

completed_run = test_afwateringseenheden_upstream.completed_run
PROJECT = Path(__file__).resolve().parents[1]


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
    assert {"afvoergebied", "doelen", "doelcellen"} <= layers
    assert layers.intersection({"waterlopen", "bijdragen"}) == expected
    assert gpd.read_file(directory / "doelen.gpkg", layer="doelen").naam.tolist() == [
        "S1"
    ]
    assert read_scenario(directory)["alle_stuwen"]
    assert "Analyse klaar." in (directory / "analyse.log").read_text(encoding="utf-8")
    script = (directory / "run.bat").read_text(encoding="utf-8")
    assert "--waterdoelen alle-stuwen" in script and "--zonder-inlaten" in script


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
