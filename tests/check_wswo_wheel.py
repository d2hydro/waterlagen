"""Toets geinstalleerde WSWO-wheels offline buiten het checkout-importpad."""

import importlib.util
import hashlib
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
from wswo_lagen.autos.productie import main as produce_autos
from wswo_lagen.inwoners.productie import main as produce_inwoners
from wswo_lagen.functioneel_landgebruik import productie as landuse
from wswo_lagen.functioneel_landgebruik.landgebruikstabel import (
    DEFAULT_MAPPING_CSV,
    load_landuse_table,
)

from waterlagen.areas import area_from_bounds
from waterlagen._geopandas import read_file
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
    for name in (
        "dem",
        "functioneel_landgebruik",
        "inwoners",
        "autos",
        "vbo_buurt",
        "_cbs_production",
    ):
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
    assert (
        license_path.read_bytes()
        == (REPOSITORY / "packages/wswo-lagen/LICENSE").read_bytes()
    )
    templates = Path("wswo_lagen/templates/publicatie")
    checkout = REPOSITORY / "packages/wswo-lagen/src" / templates
    installed_templates = Path(product.locate_file(templates))
    assert installed_templates.is_dir() and all(
        (installed_templates / version / "README.md.j2").is_file()
        for version in ("overdracht-v1", "overdracht-v2")
    )
    for template in checkout.rglob("*"):
        if template.is_file():
            assert (
                installed_templates / template.relative_to(checkout)
            ).read_bytes() == template.read_bytes()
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
    if dataset == "dem":
        REFERENCES["assert_dem_run_rasters"](run, expected / dataset)
    else:
        for name in (
            "functioneel_landgebruik.tif",
            "functioneel_landgebruik_bronnen.tif",
        ):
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
        assert "voltooid: identieke GTI/COG-pixels" in dem_log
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

    check_cbs_production(work, source, expected)


def fingerprints(paths: list[Path]) -> dict[Path, tuple[int, str]]:
    """Detecteer herschrijven en inhoudelijke wijzigingen van cachebestanden."""
    return {
        path: (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
        for path in paths
    }


def check_cbs_production(work: Path, source: Path, expected: Path) -> None:
    profile = work / "cbs.datastore"
    profile.write_text(
        "SOURCE_DATA_DIR=brondata\nBAG_FILE=brondata/bag/bag-oud-rochdale.gpkg\n",
        encoding="utf-8",
    )
    store = DataStore(_env_file=profile, processed_data_dir=work / "cbs-python")
    area = area_from_bounds(AREA)
    source_state = fingerprints([path for path in source.rglob("*") if path.is_file()])
    for interface in ("python", "cli"):
        output = work / f"cbs-{interface}"
        prepared_state = None
        for product, produce in (
            ("inwoners", produce_inwoners),
            ("autos", produce_autos),
        ):
            if interface == "python":
                with patch(
                    "requests.sessions.Session.request",
                    side_effect=AssertionError("Netwerk"),
                ):
                    result = produce(
                        store, area=area, run_id="referentie", offline=True
                    )
            else:
                suffix = ".exe" if os.name == "nt" else ""
                executable = Path(sysconfig.get_path("scripts")) / f"{product}{suffix}"
                subprocess.run(
                    [
                        executable,
                        "--datastore",
                        str(profile),
                        "--output-root",
                        str(output),
                        "--bounds",
                        *map(str, AREA),
                        "--run-id",
                        "referentie",
                        "--offline",
                    ],
                    check=True,
                    cwd=work,
                    env=os.environ | {"WATERLAGEN_DATASTORE": "ontbreekt.datastore"},
                )
                result = (
                    output / product / area.value / "referentie" / f"{product}.gpkg"
                )
            check_run(result.parent)
            REFERENCES["assert_layer"](
                result, expected / "cbs" / result.name, product, ["identificatie"]
            )
            preparation = output / "vbo_buurt"
            prepared = [preparation / "bag_vbo.gpkg", preparation / "cbs_buurt.gpkg"]
            if prepared_state is None:
                prepared_state = fingerprints(prepared)
            else:
                assert fingerprints(prepared) == prepared_state
            for path, layer, key in (
                (prepared[0], "bag_vbo", "identificatie"),
                (prepared[1], "cbs_buurt", "buurtcode"),
            ):
                REFERENCES["assert_layer"](
                    path, expected / "cbs" / path.name, layer, [key]
                )
            values = read_file(result, layer=product)
            assert len(values) == 526
            if product == "inwoners":
                assert abs(values.inwoners_obv_woonvbo.sum() - 760) < 1e-8
                assert (
                    abs(values.inwoners_obv_huishoudens.sum() - 526 * 760 / 480) < 1e-8
                )
            else:
                assert abs(values.personenautos.sum() - 322) < 1e-8
            assert result.with_suffix(".parquet").is_file()
            if interface == "cli":
                log = (result.parent / "productie.log").read_text(encoding="utf-8")
                assert "Productie voltooid:" in log
                assert "Productie-uitvoermap:" in log
                assert (
                    "CBS inwoners totaal:" in log
                    if product == "inwoners"
                    else "CBS personenautos totaal:" in log
                )
        assert fingerprints(list(source_state)) == source_state


def main() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary).resolve()
        with chdir(work):
            check_installation()
            check_production(work)
    print(
        "WSWO wheel: vier producten via CLI/Python, referenties, gedeelde cache en hervatten geslaagd"
    )


if __name__ == "__main__":
    main()
