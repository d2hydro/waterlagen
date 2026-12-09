"""Toets geinstalleerde WSWO-wheels offline buiten het checkout-importpad."""

import importlib.util
import json
import os
import runpy
import subprocess
import sys
import sysconfig
import tempfile
from contextlib import chdir
from importlib.metadata import distribution
from pathlib import Path
from unittest.mock import patch

from wswo_lagen.dem import inputs, workflow
from wswo_lagen.functioneel_landgebruik import productie as landuse
from wswo_lagen.functioneel_landgebruik.landgebruikstabel import (
    DEFAULT_MAPPING_CSV,
    load_landuse_table,
)

from waterlagen.areas import area_from_bounds
from waterlagen.datastore import DataStore

REPOSITORY = Path(__file__).resolve().parents[1]
REFERENCES = runpy.run_path(str(Path(__file__).with_name("productiereferenties.py")))
AREA = (111420, 515250, 111560, 515360)


def manifest(run: Path) -> dict:
    return json.loads((run / "run.json").read_text(encoding="utf-8"))


def check_installation() -> None:
    for entry in sys.path:
        path = Path(entry).resolve()
        if path.is_relative_to(REPOSITORY):
            assert path.is_relative_to(Path(sys.prefix).resolve()), entry
    for name in ("pcraster", "afwateringseenheden"):
        assert importlib.util.find_spec(name) is None
    for name in ("dem", "functioneel_landgebruik", "inwoners", "autos"):
        assert importlib.util.find_spec(f"waterlagen.{name}") is None
    for name in ("waterlagen", "wswo-lagen"):
        installed = distribution(name)
        direct_url = json.loads(installed.read_text("direct_url.json") or "{}")
        assert direct_url["url"].endswith(".whl")
        assert "archive_info" in direct_url
    product = distribution("wswo-lagen")
    assert product.metadata["License-Expression"] == "MIT"
    assert product.files is not None
    assert all(path.parts[0] != "waterlagen" for path in product.files)
    license_path = product.locate_file(
        next(path for path in product.files if path.name == "LICENSE")
    )
    assert license_path.read_bytes() == (REPOSITORY / "LICENSE").read_bytes()
    assert DEFAULT_MAPPING_CSV.is_file()
    load_landuse_table(DEFAULT_MAPPING_CSV)


def check_run(run: Path) -> None:
    metadata = manifest(run)
    assert metadata["status"] == "complete"
    assert metadata["packages"] == {
        role: {"name": name, "version": distribution(name).version}
        for role, name in (("producer", "wswo-lagen"), ("source_data", "waterlagen"))
    }


def check_rasters(run: Path, expected: Path, dataset: str) -> None:
    names = (
        ("functioneel_landgebruik.tif", "functioneel_landgebruik_bronnen.tif")
        if dataset == "landgebruik"
        else ("ahn_bron.tif", "dem_bron.tif", "dem.tif", "dem_float.tif")
    )
    for name in names:
        REFERENCES["assert_raster"](run / name, expected / dataset / name)
    check_run(run)


def call_cli(product: str, profile: Path, output: Path, *extra: str) -> None:
    arguments = [
        product,
        "--datastore",
        str(profile),
        "--output-root",
        str(output),
        "--bounds",
        *map(str, AREA),
        "--workers",
        "1",
        "--run-id",
        "referentie",
        "--offline",
        *extra,
    ]
    entry = distribution("wswo-lagen").entry_points[product]
    with patch.object(sys, "argv", arguments), patch.dict(os.environ):
        entry.load()()


def check_production(work: Path) -> None:
    source, expected = REFERENCES["unpack_reference"](work)
    area = area_from_bounds(AREA)
    profile = work / "team.datastore"
    profile.write_text("SOURCE_DATA_DIR=brondata\n", encoding="utf-8")
    store = DataStore(_env_file=profile, processed_data_dir=work / "python")
    assert store.source_data_dir == source
    terrain = source / "ahn" / "dtm_05" / "M_19BZ1.tif"
    options = dict(
        data_store=store,
        area=area,
        workers=1,
        building_workers=1,
        ahn_vrt=terrain,
        run_id="referentie",
        offline=True,
    )
    with (
        patch(
            "requests.sessions.Session.request", side_effect=AssertionError("Netwerk")
        ),
        patch.object(landuse, "TEGELGROOTTE_M", 200),
    ):
        # Python: een expliciete landgebruikrun koppelen en dezelfde run hergebruiken.
        result = landuse.main(
            store, area=area, workers=1, run_id="referentie", offline=True
        )
        check_rasters(result.parent, expected, "landgebruik")
        dem = workflow.main(**options, landuse_run=result.parent)
        dependency = manifest(dem.parent)["landuse_dependency"]
        assert dependency == {
            "path": str(result.parent.resolve()),
            "created_by_dem": False,
        }
        check_rasters(dem.parent, expected, "dem")
        workflow.main(**options, landuse_run=result.parent, resume=True)
        assert manifest(dem.parent)["landuse_dependency"] == dependency

        # CLI: beide productie-ingangen, met automatische selectie van afgerond landgebruik.
        output = work / "cli"
        call_cli("functioneel_landgebruik", profile, output)
        call_cli(
            "dem", profile, output, "--ahn-vrt", str(terrain), "--building-workers", "1"
        )
        cli_landuse = output / "functioneel_landgebruik" / area.value / "referentie"
        cli_dem = output / "dem" / area.value / "referentie"
        check_rasters(cli_landuse, expected, "landgebruik")
        check_rasters(cli_dem, expected, "dem")
        assert manifest(cli_dem)["landuse_dependency"] == {
            "path": str(cli_landuse.resolve()),
            "created_by_dem": False,
        }
        landuse_log = (cli_landuse / "productie.log").read_text(encoding="utf-8")
        dem_log = (cli_dem / "productie.log").read_text(encoding="utf-8")
        assert "Productie-uitvoermap:" in landuse_log
        assert "voltooid: identieke VRT/COG-pixels" in dem_log
        for log in (landuse_log, dem_log):
            assert "Productie voltooid:" in log

        # Ontbrekende invoer: onderbreek de nieuwe landgebruikproductie en hervat dezelfde koppeling.
        store.processed_data_dir = work / "automatisch"
        with patch.object(landuse, "_produce", side_effect=RuntimeError("onderbroken")):
            try:
                workflow.main(**options)
            except RuntimeError as error:
                assert str(error) == "onderbroken"
            else:
                raise AssertionError("Productie werd niet onderbroken")
        run = store.processed_data_dir / "dem" / area.value / "referentie"
        pinned = manifest(run)["landuse_dependency"]
        assert pinned["created_by_dem"] is True
        assert manifest(Path(pinned["path"]))["status"] != "complete"
        with patch.object(
            inputs, "find_landuse_input", side_effect=AssertionError("Herselectie")
        ):
            resumed = workflow.main(**options, resume=True)
        assert manifest(run)["landuse_dependency"] == pinned
        check_rasters(Path(pinned["path"]), expected, "landgebruik")
        check_rasters(resumed.parent, expected, "dem")

    for command in ("dem", "functioneel_landgebruik"):
        suffix = ".exe" if os.name == "nt" else ""
        executable = Path(sysconfig.get_path("scripts")) / f"{command}{suffix}"
        subprocess.run(
            [executable, "--datastore", str(profile), "--help"],
            check=True,
            env=os.environ | {"WATERLAGEN_DATASTORE": "ontbreekt.datastore"},
            stdout=subprocess.DEVNULL,
            cwd=work,
        )


def main() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary).resolve()
        with chdir(work):
            check_installation()
            check_production(work)
    print("WSWO wheel: CLI, Python, referenties, hergebruik en hervatten geslaagd")


if __name__ == "__main__":
    main()
