"""Voer de vier WSWO-opdrachten uit vanuit het vergrendelde proefprofiel."""

import argparse
import hashlib
import json
import logging
import os
import subprocess
import sys
import sysconfig
from importlib.metadata import distribution
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING
from xml.etree.ElementTree import ParseError

import tomllib

if TYPE_CHECKING:
    from waterlagen.areas import ProductionArea
    from waterlagen.datastore import DataStore
    from wswo_lagen.publication_config import Dataset
    from wswo_lagen.publication_trial_profile import PublicationTrial

PROFIEL: Path | None = None


def _controleer_omgeving() -> dict[str, str]:
    prefix = Path(sys.prefix).resolve()
    if (
        PROFIEL is None
        or Path(os.environ.get("PIXI_PROJECT_MANIFEST", "")).resolve() != PROFIEL
        or Path(os.environ.get("CONDA_PREFIX", "")).resolve() != prefix
    ):
        raise ValueError(f"Start de proef met het Pixi-profiel {PROFIEL}.")
    manifest = tomllib.loads(PROFIEL.read_text("utf-8"))
    pins = manifest["pypi-dependencies"] | manifest.get("feature", {}).get(
        "wswo", {}
    ).get("pypi-dependencies", {})
    versions = {}
    for package, modules in (
        ("waterlagen", ("waterlagen", "waterlagen_paths")),
        ("wswo-lagen", ("wswo_lagen", "wswo_lagen_entry")),
    ):
        installed = distribution(package)
        location = Path(str(installed.locate_file(""))).resolve()
        if not location.is_relative_to(prefix):
            raise ValueError(
                f"{package} is buiten het proefprofiel geïnstalleerd: {location}"
            )
        direct_url = json.loads(installed.read_text("direct_url.json") or "{}")
        if "dir_info" in direct_url or installed.read_text("WHEEL") is None:
            raise ValueError(f"{package} moet als wheel zijn geïnstalleerd.")
        if "+" in installed.version or pins[package] != f"=={installed.version}":
            raise ValueError(
                f"{package} {installed.version} wijkt af van {pins[package]}."
            )
        wheel_bestanden = {
            Path(str(installed.locate_file(file))).resolve()
            for file in installed.files or ()
        }
        for module in modules:
            spec = find_spec(module)
            if spec is None or spec.origin is None:
                raise ValueError(f"Module ontbreekt in het proefprofiel: {module}")
            origin = Path(spec.origin).resolve()
            if not origin.is_relative_to(location) or origin not in wheel_bestanden:
                raise ValueError(
                    f"{module} wordt buiten de gekozen wheel geladen: {origin}"
                )
        if package == "wswo-lagen":
            scripts = Path(sysconfig.get_path("scripts"))
            for laag in ("functioneel_landgebruik", "dem", "inwoners", "autos"):
                programma = (scripts / f"{laag}.exe").resolve()
                if programma not in wheel_bestanden or not programma.is_file():
                    raise ValueError(
                        f"Opdracht ontbreekt in de gekozen wheel: {programma}"
                    )
        print(f"{package} {installed.version} ({location})", flush=True)
        versions[package] = installed.version
    return versions


def _verwachte_parameters(
    area: "ProductionArea", landgebruik: Path
) -> dict[str, dict[str, object]]:
    from wswo_lagen.dem import DemConfig
    from wswo_lagen.dem.workflow import dem_parameters
    from wswo_lagen.functioneel_landgebruik import productie

    # De vastgezette wheel bouwt de landgebruik- en CBS-parameters in de CLI-workflows.
    cbs = {
        "area": area.identity,
        "crs": area.crs,
        "cbs_year": 2025,
        "write_geoparquet": True,
    }
    return {
        "functioneel_landgebruik": {
            "area": area.identity,
            "building_ids": True,
            "tile_layout_version": 2,
            "bgt_road_order": "local_id_then_code",
            "building_context_m": 5.0,
            "crs": area.crs,
            "resolution_m": productie.RESOLUTION_M,
            "gap_fill_distance_m": productie.GAP_FILL_DISTANCE_M,
            "tile_size_m": productie.TEGELGROOTTE_M,
            "diagnostics": productie.CONTROLE_OPSLAAN,
            "csv_sha256": hashlib.sha256(
                productie.LANDGEBRUIK_CSV.read_bytes()
            ).hexdigest(),
        },
        "dem": dem_parameters(area, DemConfig(), landgebruik, None, None),
        "inwoners": cbs,
        "autos": cbs,
    }


def _actuele_bronpaden(
    laag: str, store: "DataStore", area: "ProductionArea", landgebruik: Path
) -> dict[str, Path | None]:
    if laag == "dem":
        from wswo_lagen.dem import DemConfig
        from wswo_lagen.dem.inputs import validate_landuse_run
        from wswo_lagen.functioneel_landgebruik.gebouwen import building_paths
        from wswo_lagen.functioneel_landgebruik.paths import source_path

        invoer = validate_landuse_run(
            landgebruik, area, DemConfig().building_max_search_distance_m
        )
        bronnen: dict[str, Path | None] = {
            "tile_index": invoer.path / "tiles.gpkg",
            "mapping": invoer.path / "landgebruik_met_code.csv",
        }
        for nummer, pad in enumerate(invoer.paths):
            bronnen[f"landuse_{nummer}"] = pad
            bronnen[f"sources_{nummer}"] = source_path(pad)
            bronnen[f"ids_{nummer}"], bronnen[f"buildings_{nummer}"] = building_paths(
                pad
            )
        return bronnen

    # Expliciete mappen voorkomen dat de padhelpers standaardmappen aanmaken.
    mappen = (
        ("bgt", "bag", "brp", "top10nl")
        if laag == "functioneel_landgebruik"
        else ("bag", "cbs", "administratieve_gebieden")
    )
    store = store.model_copy(
        update={f"{naam}_data_dir": store.source_folder(naam) for naam in mappen}
    )
    if laag == "functioneel_landgebruik":
        from wswo_lagen.functioneel_landgebruik.landgebruik_berekenen import (
            FunctioneelLandgebruikSources,
        )

        return vars(FunctioneelLandgebruikSources.from_datastore(store))

    from waterlagen.administratieve_gebieden.download import wijk_buurtkaart_2025_path
    from waterlagen.cbs import buurtgegevens_2025_path

    return {
        "bag": store.source_file("bag", "bag-light.gpkg"),
        "buurtkaart": wijk_buurtkaart_2025_path(
            download_dir=store.administratieve_gebieden_dir
        ),
        "cbs": buurtgegevens_2025_path(store.cbs_dir),
    }


def _controleer_bronbestanden(
    manifest: Path,
    inputs: object,
    laag: str,
    store: "DataStore",
    area: "ProductionArea",
    landgebruik: Path,
) -> None:
    from waterlagen._production import _file_identity

    if not isinstance(inputs, dict) or not inputs:
        raise ValueError(
            f"Vastgelegde bronbestanden ontbreken in {manifest}. Kies een nieuwe run-ID."
        )
    try:
        bronnen = _actuele_bronpaden(laag, store, area, landgebruik)
    except (OSError, KeyError, TypeError, RuntimeError, ValueError) as error:
        raise ValueError(
            f"Kan bronkeuze niet controleren: {error}. Kies een nieuwe run-ID."
        ) from error
    if bronnen.keys() != inputs.keys():
        raise ValueError(
            f"De bronkeuze wijkt af in {manifest}. Kies een nieuwe run-ID."
        )
    for naam, pad in bronnen.items():
        try:
            huidig = _file_identity(pad) if pad is not None else None
        except (OSError, ParseError, ValueError) as error:
            raise ValueError(
                f"Kan bronbestand {pad} niet controleren: {error}. Kies een nieuwe run-ID."
            ) from error
        if huidig != inputs[naam]:
            raise ValueError(
                f"Bron {naam} ontbreekt of is gewijzigd: {pad or manifest}. Kies een nieuwe run-ID."
            )


def _controleer_dem_herkomst(
    manifest: Path, data: dict[str, object], landgebruik: Path
) -> None:
    afhankelijkheid = data.get("landuse_dependency")
    if (afhankelijkheid is not None or "inputs" in data) and afhankelijkheid != {
        "path": str(landgebruik.resolve()),
        "created_by_dem": False,
    }:
        raise ValueError(
            f"De landgebruikrun wijkt af in {manifest}. Kies een nieuwe run-ID."
        )
    herkomst = data.get("source_provenance", {})
    if not isinstance(herkomst, dict):
        raise ValueError(
            f"Ongeldige bronherkomst in {manifest}. Kies een nieuwe run-ID."
        )
    if (ahn := herkomst.get("ahn")) is not None:
        from waterlagen.ahn.provenance import AHNSelection

        AHNSelection.model_validate(ahn).check_source_files()


def _lees_manifest(manifest: Path, verwacht: dict[str, object]) -> dict[str, object]:
    data = json.loads(manifest.read_text("utf-8"))
    if not isinstance(data, dict) or any(
        data.get(key) != value for key, value in verwacht.items()
    ):
        raise ValueError(
            f"De instellingen of software wijken af in {manifest}. Kies een nieuwe run-ID."
        )
    status = data.get("status")
    if status not in ("complete", "failed", "running"):
        raise ValueError(f"Onbekende status in {manifest}: {status!r}.")
    return data


def _stappen(
    landgebruik: Path,
) -> tuple[tuple["Dataset", tuple[str, ...], tuple[str, ...]], ...]:
    return (
        (
            "functioneel_landgebruik",
            ("--workers", "8"),
            ("functioneel_landgebruik.tif",),
        ),
        (
            "dem",
            (
                "--ahn-version",
                "latest",
                "--workers",
                "8",
                "--building-workers",
                "4",
                "--landuse-run",
                str(landgebruik),
            ),
            ("dem.tif",),
        ),
        ("inwoners", (), ("inwoners.gpkg", "inwoners.parquet")),
        ("autos", (), ("autos.gpkg", "autos.parquet")),
    )


def _voer_proef_uit(
    bounds: list[str],
    run_id: str,
    versions: dict[str, str],
    *,
    trial: "PublicationTrial | None" = None,
) -> int:
    from waterlagen._crs import same_crs
    from waterlagen._production import validate_run_options, validate_run_target
    from waterlagen.areas import area_from_bounds
    from waterlagen.datastore import DataStore

    if PROFIEL is None:
        raise ValueError("Selecteer eerst een gepubliceerd proefprofiel")
    validate_run_options(run_id, resume=False, overwrite=False)
    area = area_from_bounds([float(value) for value in bounds])
    if not same_crs(area.crs, "EPSG:28992"):
        raise ValueError(
            f"De proef gebruikt RD-grenzen (EPSG:28992). Ingesteld: {area.crs}."
        )
    store = DataStore()
    if trial is not None:
        from wswo_lagen.publication_trial_profile import cache_trial_wheels

        if run_id != trial.run_id:
            raise ValueError(f"Gebruik run-ID {trial.run_id} voor deze releaseproef.")
        cache_trial_wheels(store, trial)
    output = store.processed_data_dir.resolve()
    landgebruik = output / "functioneel_landgebruik" / area.value / run_id
    parameters = _verwachte_parameters(area, landgebruik)
    packages = {
        "producer": {"name": "wswo-lagen", "version": versions["wswo-lagen"]},
        "source_data": {"name": "waterlagen", "version": versions["waterlagen"]},
    }
    pixi: tuple[str, ...] = (
        os.environ["PIXI_EXE"],
        "run",
        "--locked",
        "--manifest-path",
        str(PROFIEL),
    )
    if "wswo" in tomllib.loads(PROFIEL.read_text("utf-8")).get("environments", {}):
        pixi += ("--environment", "wswo")
    scripts = Path(sysconfig.get_path("scripts"))
    gedeeld = ("--bounds", *bounds, "--run-id", run_id)
    runs = {}
    for laag, opties, bestanden in _stappen(landgebruik):
        run = output / laag / area.value / run_id
        manifest = run / "run.json"
        verwacht: dict[str, object] = {
            "dataset": laag,
            "scope": area.value,
            "run_id": run_id,
            "software_version": versions["wswo-lagen"],
            "packages": packages,
            "parameters": parameters[laag],
        }
        try:
            hervatten = run.exists()
            validate_run_target(
                output, laag, area.value, run_id, resume=hervatten, overwrite=False
            )
            data = _lees_manifest(manifest, verwacht) if hervatten else {}
            status = data.get("status")
            if status == "complete" or "inputs" in data:
                _controleer_bronbestanden(
                    manifest, data.get("inputs"), laag, store, area, landgebruik
                )
            if laag == "dem" and hervatten:
                _controleer_dem_herkomst(manifest, data, landgebruik)
            if status == "complete":
                print(f"{laag}: bestaande voltooide run controleren.", flush=True)
            else:
                programma = scripts / f"{laag}.exe"
                if not programma.is_file():
                    raise FileNotFoundError(
                        f"Opdracht ontbreekt in het proefprofiel: {programma}"
                    )
                vervolg = ("--resume",) if hervatten else ()
                print(f"{laag}: {'hervatten' if hervatten else 'starten'}.", flush=True)
                subprocess.run(
                    (*pixi, str(programma), *gedeeld, *opties, *vervolg), check=True
                )
                if _lees_manifest(manifest, verwacht)["status"] != "complete":
                    raise ValueError(f"Status is niet complete in {manifest}.")
            for naam in bestanden:
                if not (run / naam).is_file():
                    raise FileNotFoundError(f"Resultaat ontbreekt: {run / naam}")
            print(f"{laag}: complete ({manifest})", flush=True)
            runs[laag] = run
        except subprocess.CalledProcessError as error:
            print(f"{laag} mislukt (foutcode {error.returncode}).", file=sys.stderr)
            return error.returncode
        except (OSError, ValueError) as error:
            print(f"{laag} mislukt: {error}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            print(f"{laag} onderbroken.", file=sys.stderr)
            return 130
    if trial is not None:
        from wswo_lagen.publication_trial import publish_trial_runs

        logging.basicConfig(level=logging.INFO, format="%(message)s")
        return publish_trial_runs(store, trial, runs)
    return 0


def _laad_proefselectie(profile: Path, versions: dict[str, str]) -> "PublicationTrial":
    try:
        from wswo_lagen.publication_trial import publish_trial_runs
        from wswo_lagen.publication_trial_profile import load_publication_trial
    except ImportError as error:
        raise ValueError(
            "De geselecteerde WSWO-wheels ondersteunen proefpublicatie niet. "
            "Kies een gepubliceerde release met ondersteuning voor proefpublicatie."
        ) from error
    if not callable(publish_trial_runs):
        raise ValueError(
            "De geselecteerde WSWO-release ondersteunt proefpublicatie niet."
        )
    return load_publication_trial(profile, versions)


def main() -> int:
    """Controleer de gepubliceerde wheels en voer de geselecteerde proef uit."""
    global PROFIEL
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--bounds", nargs=4, required=True)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    PROFIEL = args.profile.resolve()
    try:
        versions = _controleer_omgeving()
        trial = _laad_proefselectie(PROFIEL, versions)
        return _voer_proef_uit(args.bounds, args.run_id, versions, trial=trial)
    except (ImportError, OSError, ValueError) as error:
        print(f"Proefproductie kan niet starten: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
