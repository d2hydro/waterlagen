"""Controleer de geinstalleerde productwheel buiten de checkout."""

import importlib.util
import json
import os
import runpy
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from contextlib import chdir
from importlib.metadata import distribution
from pathlib import Path
from unittest.mock import patch

import rasterio
from afwateringseenheden import productie
from afwateringseenheden.area_sets import calculate_area_set
from afwateringseenheden.brand_sources import _save_manifest
from afwateringseenheden.pcraster import require_pcraster
from afwateringseenheden.upstream import analyze
from afwateringseenheden.upstream_network import CompletedRun
from geopandas import GeoDataFrame
from pandas.testing import assert_frame_equal
from pyogrio import list_layers, read_dataframe

from waterlagen._geopandas import read_file
from waterlagen.ahn.productie import prepare_ahn
from waterlagen.areas import area_from_bounds
from waterlagen.datastore import DataStore

REPOSITORY = Path(__file__).resolve().parents[1]
REFERENCES = runpy.run_path(str(Path(__file__).with_name("productiereferenties.py")))
OVERDRACHT = runpy.run_path(str(Path(__file__).with_name("check_model_overdracht.py")))
AREA = REFERENCES["DRAINAGE_AREA"]
SEGMENT_ID = 2


def check_installation() -> None:
    for entry in sys.path:
        path = Path(entry).resolve()
        if path.is_relative_to(REPOSITORY):
            assert path.is_relative_to(Path(sys.prefix).resolve()), entry
    assert importlib.util.find_spec("wswo_lagen") is None
    for module in (
        "afwateringseenheden",
        "autos",
        "dem",
        "functioneel_landgebruik",
        "inwoners",
    ):
        assert importlib.util.find_spec(f"waterlagen.{module}") is None, module

    for name in ("waterlagen", "afwateringseenheden"):
        installed = distribution(name)
        direct_url = json.loads(installed.read_text("direct_url.json") or "{}")
        assert direct_url["url"].endswith(".whl")
        assert "archive_info" in direct_url

    product = distribution("afwateringseenheden")
    assert product.metadata["License-Expression"] == "MIT"
    assert product.files is not None
    for path in product.files:
        assert path.parts[0] != "waterlagen"
    for filename in ("_qgis_project_writer.py", "upstream_cli.py"):
        assert product.locate_file(Path("afwateringseenheden") / filename).is_file()
    license_path = product.locate_file(
        next(path for path in product.files if path.name == "LICENSE")
    )
    assert (
        license_path.read_bytes()
        == (REPOSITORY / "packages/afwateringseenheden/LICENSE").read_bytes()
    )
    assert productie.prepare_ahn is prepare_ahn
    require_pcraster()


def executable(command: str) -> Path:
    suffix = ".exe" if os.name == "nt" else ""
    return Path(sysconfig.get_path("scripts")) / f"{command}{suffix}"


def check_production(work: Path) -> Path:
    source, expected = REFERENCES["unpack_reference"](work)
    area = area_from_bounds(AREA)
    profile = work / "bestaand.datastore"
    profile.write_text("SOURCE_DATA_DIR=brondata\n", encoding="utf-8")
    store = DataStore(_env_file=profile)
    assert store.source_data_dir == source
    archive = store.bgt_dir / area.value / "bgt_kunstwerkdeel.zip"
    archive.parent.mkdir(parents=True)
    shutil.copyfile(source / "bgt" / "regio-kunstwerkdeel.zip", archive)
    _save_manifest(
        archive, "bgt_kunstwerkdeel_archive", REFERENCES["DRAINAGE_COVERAGE"]
    )

    python_output = work / "python"
    cli_output = work / "cli"
    store.processed_data_dir = python_output
    arguments = [
        "afwateringseenheden",
        "--datastore",
        str(profile),
        "--output-root",
        str(cli_output),
        "--bounds",
        *map(str, AREA),
        "--workers",
        "1",
        "--run-id",
        "referentie",
        "--ahn-version",
        "4",
        "--offline",
    ]
    entry = distribution("afwateringseenheden").entry_points["afwateringseenheden"]
    with (
        patch(
            "requests.sessions.Session.request",
            side_effect=AssertionError("Netwerkverzoek"),
        ),
        patch.object(productie, "DEFAULT_TILE_SIZE_M", 200),
        patch.object(productie, "_DEFAULT_TILE_BUFFER_M", 40),
        patch.object(sys, "argv", arguments),
        patch.dict(os.environ),
    ):
        result = productie.main(
            store,
            area=area,
            workers=1,
            run_id="referentie",
            offline=True,
            ahn_version=4,
        )
        # Gebruik dezelfde console-ingang als de wheel, met uitsluitend de testmaten.
        entry.load()()

    subprocess.run(
        [executable("afwateringseenheden"), "--datastore", str(profile), "--help"],
        env=os.environ | {"WATERLAGEN_DATASTORE": "onjuist.datastore"},
        check=True,
        stdout=subprocess.DEVNULL,
    )
    runs = [result.parent, cli_output / result.parent.relative_to(python_output)]
    for run in runs:
        REFERENCES["assert_drainage_run"](run, expected)
        index = run / "berekening" / "ahn" / "ahn.gti.gpkg"
        with rasterio.open(index) as terrain:
            assert terrain.driver == "GTI"
        REFERENCES["assert_raster"](
            index,
            store.ahn_tiles(4) / "M_19BZ1.tif",
        )
        manifest = json.loads((run / "run.json").read_text(encoding="utf-8"))
        assert manifest["parameters"]["ahn_version"] == 4
        assert manifest["packages"] == {
            role: {"name": name, "version": distribution(name).version}
            for role, name in (
                ("producer", "afwateringseenheden"),
                ("source_data", "waterlagen"),
            )
        }
    assert "Productie voltooid:" in (runs[1] / "productie.log").read_text(
        encoding="utf-8"
    )
    return result.parent


def check_analysis(run: Path, work: Path) -> None:
    model = CompletedRun(run)
    goals = work / "doelen.gpkg"
    if not goals.exists():
        points = GeoDataFrame(
            {"doel_id": ["referentie"], "segment_id": [SEGMENT_ID]},
            geometry=[None],
            crs=model.network.crs,
        )
        points.to_file(goals, layer="doelen", index=False)
    suffix = (
        "oud"
        if model.metadata["packages"]["producer"]["name"] == "waterlagen"
        else "nieuw"
    )
    by_python = analyze(run, goals, output=work / f"python-{suffix}.gpkg")
    by_cli = work / f"scenario-{suffix}" / "afvoergebied.gpkg"
    subprocess.run(
        [
            executable("bovenstrooms"),
            "--bestaande-run",
            str(run),
            "--waterdoelen",
            str(goals),
            "--uitvoer",
            str(by_cli),
        ],
        check=True,
        cwd=work,
    )
    REFERENCES["assert_layer"](by_cli, by_python, "afvoergebied", ["doel_id"])
    REFERENCES["assert_layer"](by_cli, by_python, "doelen", ["doel_id"])
    result = read_file(by_cli, layer="afvoergebied")
    assert result.doel_id.tolist() == ["referentie"]
    assert result.geometry.area.gt(0).all()
    assert "Analyse klaar." in (by_cli.parent / "analyse.log").read_text(
        encoding="utf-8"
    )
    assert "\nbovenstrooms --bestaande-run" in (by_cli.parent / "run.bat").read_text(
        encoding="utf-8"
    )


def check_area_set(run: Path, work: Path) -> None:
    model = CompletedRun(run, vector_only=True)
    goal = model.network.segments.geometry.loc[SEGMENT_ID].boundary.geoms[-1]
    goals = work / "Eigen doelen.gpkg"
    GeoDataFrame(geometry=[goal], crs=model.network.crs).to_file(goals, layer="doelen")
    by_python = calculate_area_set(
        run, goals, "alles_open", "python", output=work / "python.gpkg"
    )
    isolated = work / "modelkopie"
    isolated.mkdir()
    copied_model = Path(
        shutil.copyfile(
            run / "afwateringseenheden.gpkg", isolated / "afwateringseenheden.gpkg"
        )
    )
    env = os.environ | {"PYTHONUTF8": "1"}
    for basis, root in ((run, run), (copied_model, isolated)):
        OVERDRACHT["run"](
            "bovenstrooms",
            "--bestaande-run",
            basis,
            "--waterdoelen",
            goals,
            cwd=work,
            env=env,
        )
        OVERDRACHT["run"](
            "afvoerkaart",
            "--bestaande-run",
            basis,
            "--mm-per-dag",
            "8.64",
            "--accepteer-waarschuwingen",
            cwd=work,
            env=env,
        )
        by_cli = root / "afwateringsgebieden" / "eigen_doelen-alles_open.gpkg"
        REFERENCES["assert_layer"](by_cli, by_python, "afvoergebied", ["doel_id"])
        REFERENCES["assert_layer"](by_cli, by_python, "doelen", ["doel_id"])
    for layer in ("debieten", "waterbalans"):
        filename = "stationaire_afvoer/alles_open.gpkg"
        assert_frame_equal(
            read_dataframe(isolated / filename, layer=layer),
            read_dataframe(run / filename, layer=layer),
            atol=1e-10,
            rtol=0,
        )
    areas = read_file(by_cli, layer="afvoergebied")
    assert areas.doel_id.tolist() == ["punt-1"]
    assert areas.geometry.area.gt(0).all()
    assert "controle" in {name for name, _ in list_layers(by_cli)}


def main() -> None:
    legacy = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else None
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary).resolve()
        with chdir(work):
            check_installation()
            run = check_production(work)
            check_area_set(run, work)
            OVERDRACHT["check_overdracht"](work / "modeloverdracht")
            if legacy is not None:
                check_analysis(legacy, work)
    print(
        "Productwheel, gedeeld AHN en afwatering inclusief bovenstroomse analyse gecontroleerd"
    )


if __name__ == "__main__":
    main()
