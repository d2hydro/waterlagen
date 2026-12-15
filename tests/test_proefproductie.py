import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from waterlagen._production import _file_identity
from waterlagen.ahn.provenance import AHNPublicationSelection, AHNSelection, AHNSheet
from waterlagen.areas import area_from_bounds
from waterlagen.datastore import DataStore
from wswo_lagen.dem import inputs as dem_inputs
from wswo_lagen.functioneel_landgebruik.gebouwen import building_paths
from wswo_lagen.functioneel_landgebruik.landgebruik_berekenen import (
    FunctioneelLandgebruikSources,
)
from wswo_lagen.functioneel_landgebruik.paths import source_path
from wswo_lagen.publication_trial_profile import PublicationTrial

spec = importlib.util.spec_from_file_location(
    "proefproductie",
    Path(__file__).resolve().parents[1] / "production/proefproductie.py",
)
assert spec is not None and spec.loader is not None
proefproductie = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proefproductie)

BOUNDS = ["101000", "425000", "109000", "430000"]
RUN_ID = "wswo-dordrecht-proef"
VERSIES = {"waterlagen": "2026.12.2", "wswo-lagen": "2026.12.2.dev1"}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-proefstartbestand")
@pytest.mark.parametrize("configured_store", [True, False])
def test_batch_kiest_proefprofiel_vanuit_andere_map(tmp_path, configured_store):
    repo = tmp_path / "checkout met spatie"
    repo.mkdir()
    launcher = repo / "test-productie.bat"
    shutil.copyfile(Path(proefproductie.__file__).parents[1] / launcher.name, launcher)
    if configured_store:
        (repo / ".datastore").touch()
    dev = tmp_path / "dev-env"
    stub = tmp_path / "pixi.cmd"
    stub.write_text(
        "@echo off\n"
        "echo args=%*\n"
        "echo werkmap=%CD%\n"
        "echo datastore=%WATERLAGEN_DATASTORE%\n"
        "if defined CONDA_PREFIX echo ontwikkelprofiel-geerfd\n"
        "if defined PYTHONPATH echo pythonpad-geerfd\n"
        "exit /b 37\n",
        encoding="ascii",
    )
    env = os.environ | {
        "PATH": os.pathsep.join(
            (str(tmp_path), str(dev / "Scripts"), os.environ["PATH"])
        ),
        "WATERLAGEN_DATASTORE": str(tmp_path / "verkeerde.datastore"),
        "CONDA_PREFIX": str(dev),
        "PYTHONPATH": str(dev),
    }

    result = subprocess.run(
        ["cmd", "/d", "/c", str(launcher), "2026.12.3rc1"],
        cwd=tmp_path,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 37, result.stderr
    assert result.stdout.splitlines() == [
        "args=exec --spec python=3.13 -- python -I production/select_trial.py 2026.12.3rc1",
        f"werkmap={repo}",
        "datastore=" + (str(repo / ".datastore") if configured_store else ""),
    ]


@pytest.mark.parametrize(
    ("afwijking", "melding"),
    [
        ("versie", "wijkt af van"),
        ("broncode", "moet als wheel zijn geïnstalleerd"),
        ("module", "buiten de gekozen wheel"),
        ("cli", "Opdracht ontbreekt in de gekozen wheel"),
    ],
)
def test_rc_proef_stopt_voor_productie_bij_afwijkende_installatie(
    tmp_path, monkeypatch, capsys, afwijking, melding
):
    profiel = tmp_path / "pixi.toml"
    profiel.write_text(
        '[pypi-dependencies]\nwaterlagen = "==2027.1.0rc1"\nwswo-lagen = "==2027.1.1rc2"\n',
        encoding="utf-8",
    )
    omgeving = tmp_path / "omgeving"
    scripts = omgeving / "Scripts"
    scripts.mkdir(parents=True)
    locatie = omgeving / "site-packages"
    locatie.mkdir()
    monkeypatch.setattr(proefproductie, "PROFIEL", profiel)
    monkeypatch.setattr(proefproductie.sys, "prefix", str(omgeving))
    monkeypatch.setenv("PIXI_PROJECT_MANIFEST", str(profiel))
    monkeypatch.setenv("CONDA_PREFIX", str(omgeving))
    monkeypatch.setattr(proefproductie.sysconfig, "get_path", lambda name: str(scripts))
    monkeypatch.setattr(
        proefproductie.sys,
        "argv",
        [
            "proefproductie.py",
            "--profile",
            str(profiel),
            "--bounds",
            *BOUNDS,
            "--run-id",
            "rc-proef",
        ],
    )
    versies = {"waterlagen": "2027.1.0rc1", "wswo-lagen": "2027.1.1rc2"}
    cli = [scripts / f"{laag}.exe" for laag, *_ in proefproductie._stappen(tmp_path)]
    for programma in cli:
        programma.touch()
    modules = {
        "waterlagen": ("waterlagen/__init__.py", "waterlagen_paths.py"),
        "wswo-lagen": ("wswo_lagen/__init__.py", "wswo_lagen_entry.py"),
    }

    def distribution(package):
        files = [locatie / path for path in modules[package]]
        if package == "wswo-lagen":
            files.extend(cli[:-1] if afwijking == "cli" else cli)
        return SimpleNamespace(
            version=versies[package] + "+local"
            if afwijking == "versie"
            else versies[package],
            files=files,
            locate_file=lambda path: path or locatie,
            read_text=lambda name: (
                "Wheel-Version: 1.0"
                if name == "WHEEL"
                else '{"dir_info": {"editable": true}}'
                if afwijking == "broncode"
                else None
            ),
        )

    def find_spec(module):
        pad = next(
            path
            for package in modules.values()
            for path in package
            if path.split("/")[0].removesuffix(".py") == module
        )
        return SimpleNamespace(
            origin=locatie / ("andere" if afwijking == "module" else "") / pad
        )

    def produceer(*args):
        pytest.fail("De proef startte met een afwijkende installatie.")

    monkeypatch.setattr(proefproductie, "distribution", distribution)
    monkeypatch.setattr(proefproductie, "find_spec", find_spec)
    monkeypatch.setattr(proefproductie, "_voer_proef_uit", produceer)
    assert proefproductie.main() == 1
    assert melding in capsys.readouterr().err


@pytest.fixture
def proefmap(tmp_path, monkeypatch):
    pixi = tmp_path / "pixi.toml"
    pixi.write_text("[workspace]\n", encoding="utf-8")
    monkeypatch.setattr(proefproductie, "PROFIEL", pixi)
    profile = tmp_path / ".datastore"
    profile.write_text(
        "DATA_DIR=./data\nPROCESSED_DATA_DIR=./resultaten\n", encoding="utf-8"
    )
    monkeypatch.setenv("WATERLAGEN_DATASTORE", str(profile))
    monkeypatch.setenv("PIXI_EXE", "pixi.exe")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for laag in ("functioneel_landgebruik", "dem", "inwoners", "autos"):
        (scripts / f"{laag}.exe").touch()
    monkeypatch.setattr(proefproductie.sysconfig, "get_path", lambda name: str(scripts))
    area = area_from_bounds([float(value) for value in BOUNDS])
    return tmp_path / "resultaten", area, scripts


def _schrijf_manifest(run, laag, area, parameters, status, **metadata):
    run.mkdir(parents=True, exist_ok=True)
    manifest = run / "run.json"
    manifest.write_text(
        json.dumps(
            {
                "dataset": laag,
                "scope": area.value,
                "run_id": RUN_ID,
                "software_version": VERSIES["wswo-lagen"],
                "packages": {
                    "producer": {
                        "name": "wswo-lagen",
                        "version": VERSIES["wswo-lagen"],
                    },
                    "source_data": {
                        "name": "waterlagen",
                        "version": VERSIES["waterlagen"],
                    },
                },
                "parameters": parameters,
                "status": status,
                **metadata,
            }
        ),
        encoding="utf-8",
    )
    return manifest


def _kies_bag(output, bestandsnaam):
    (output.parent / ".datastore").write_text(
        "DATA_DIR=./data\nPROCESSED_DATA_DIR=./resultaten\n"
        f"BAG_FILE=./{bestandsnaam}\n",
        encoding="utf-8",
    )


def _landgebruik_inputs():
    bronnen = FunctioneelLandgebruikSources.from_datastore(DataStore())
    for naam, pad in vars(bronnen).items():
        if pad is not None and naam != "bag_index_cache" and not pad.exists():
            pad.parent.mkdir(parents=True, exist_ok=True)
            pad.write_bytes(b"vastgelegde invoer")
    return {
        naam: _file_identity(pad) if pad is not None else None
        for naam, pad in vars(bronnen).items()
    }


def test_hervat_onderbroken_dem_en_behoudt_landgebruik(proefmap, monkeypatch, capsys):
    from wswo_lagen import publication_trial, publication_trial_profile

    trial = PublicationTrial(
        tag="2026.12.3rc1",
        profile_sha256="a" * 64,
        lock_sha256="b" * 64,
        versions={"waterlagen": "2026.12.2", "wswo-lagen": "2026.12.3rc1"},
    )
    monkeypatch.setitem(globals(), "RUN_ID", trial.run_id)
    monkeypatch.setitem(globals(), "VERSIES", trial.versions)
    output, area, scripts = proefmap
    landgebruik = output / "functioneel_landgebruik" / area.value / RUN_ID
    parameters = proefproductie._verwachte_parameters(area, landgebruik)
    bron = output.parent / "bron.gpkg"
    bron.write_bytes(b"ongewijzigde bron")
    _kies_bag(output, bron.name)
    cachemap = DataStore().source_data_dir / "bag_zoekindex"
    cachemap.mkdir(parents=True)
    inputs = _landgebruik_inputs()
    calls = []
    cached = []
    published = []

    def cache(store, selection):
        assert selection == trial
        assert store.processed_data_dir == output
        cached.append(selection)

    def publish(store, selection, runs):
        assert selection == trial
        assert store.processed_data_dir == output
        assert runs == {
            layer: output / layer / area.value / RUN_ID
            for layer, *_ in proefproductie._stappen(landgebruik)
        }
        assert all(
            json.loads((run / "run.json").read_bytes())["status"] == "complete"
            for run in runs.values()
        )
        published.append(runs)
        return 9

    monkeypatch.setattr(publication_trial_profile, "cache_trial_wheels", cache)
    monkeypatch.setattr(publication_trial, "publish_trial_runs", publish)

    def run(command, *, check):
        assert check is True
        assert cached
        prefix = (
            "pixi.exe",
            "run",
            "--locked",
            "--manifest-path",
            str(proefproductie.PROFIEL),
        )
        assert command[:5] == prefix
        executable = Path(command[5])
        assert executable.parent == scripts
        laag = executable.stem
        assert command[6:13] == ("--bounds", *BOUNDS, "--run-id", RUN_ID)
        opties = command[13:]
        calls.append((laag, opties))
        folder = output / laag / area.value / RUN_ID
        is_onderbroken = laag == "dem" and "--resume" not in opties
        status = "running" if is_onderbroken else "complete"
        metadata = {"inputs": inputs} if laag == "functioneel_landgebruik" else {}
        _schrijf_manifest(folder, laag, area, parameters[laag], status, **metadata)
        if is_onderbroken:
            raise subprocess.CalledProcessError(17, command)
        if laag in ("inwoners", "autos"):
            (folder / f"{laag}.gpkg").touch()
            (folder / f"{laag}.parquet").touch()
        else:
            (folder / f"{laag}.tif").touch()

    monkeypatch.setattr(proefproductie.subprocess, "run", run)
    dem_opties = (
        "--ahn-version",
        "latest",
        "--workers",
        "8",
        "--building-workers",
        "4",
        "--landuse-run",
        str(landgebruik),
    )

    assert proefproductie._voer_proef_uit(BOUNDS, RUN_ID, VERSIES, trial=trial) == 17
    assert not published
    assert calls == [
        ("functioneel_landgebruik", ("--workers", "8")),
        ("dem", dem_opties),
    ]
    assert "dem mislukt (foutcode 17)" in capsys.readouterr().err
    bestaand = (landgebruik / "run.json").read_bytes()

    assert proefproductie._voer_proef_uit(BOUNDS, RUN_ID, VERSIES, trial=trial) == 9
    assert len(published) == 1
    assert calls[2:] == [
        ("dem", (*dem_opties, "--resume")),
        ("inwoners", ()),
        ("autos", ()),
    ]
    assert (landgebruik / "run.json").read_bytes() == bestaand
    manifests = list(output.glob(f"*/{area.value}/{RUN_ID}/run.json"))
    assert len(manifests) == 4
    assert all(
        json.loads(path.read_text("utf-8"))["status"] == "complete"
        for path in manifests
    )


@pytest.mark.parametrize("status", ["running", "complete"])
def test_onverenigbare_run_wordt_niet_hervat(proefmap, monkeypatch, capsys, status):
    output, area, _ = proefmap
    landgebruik = output / "functioneel_landgebruik" / area.value / RUN_ID
    parameters = proefproductie._verwachte_parameters(area, landgebruik)[
        "functioneel_landgebruik"
    ]
    parameters["building_context_m"] = 1.0
    manifest = _schrijf_manifest(
        landgebruik, "functioneel_landgebruik", area, parameters, status
    )
    bestaand = manifest.read_bytes()

    def geen_productie(*args, **kwargs):
        pytest.fail("Een onverenigbare run mag geen productielaag starten.")

    monkeypatch.setattr(proefproductie.subprocess, "run", geen_productie)
    assert proefproductie._voer_proef_uit(BOUNDS, RUN_ID, VERSIES) == 1
    assert "functioneel_landgebruik mislukt" in capsys.readouterr().err
    assert manifest.read_bytes() == bestaand


@pytest.mark.parametrize(
    "wijziging",
    ["gewijzigd", "verwijderd", "vrt-verwijzing", "vrt-ongeldig", "geen-invoer"],
)
def test_complete_run_met_afwijkende_bron_stopt_voor_dem(
    proefmap, monkeypatch, capsys, wijziging
):
    output, area, _ = proefmap
    laag = "functioneel_landgebruik"
    landgebruik = output / laag / area.value / RUN_ID
    parameters = proefproductie._verwachte_parameters(area, landgebruik)[laag]
    bron = output.parent / "bron.tif"
    bron.write_bytes(b"origineel")
    invoer = bron
    if wijziging.startswith("vrt-"):
        invoer = bron.with_suffix(".vrt")
        invoer.write_text(
            '<VRTDataset><SourceFilename relativeToVRT="1">bron.tif</SourceFilename></VRTDataset>',
            encoding="utf-8",
        )
    _kies_bag(output, invoer.name)
    metadata = {} if wijziging == "geen-invoer" else {"inputs": _landgebruik_inputs()}
    manifest = _schrijf_manifest(
        landgebruik, laag, area, parameters, "complete", **metadata
    )
    resultaat = landgebruik / f"{laag}.tif"
    resultaat.write_bytes(b"behoud deze uitvoer")
    origineel = manifest.read_bytes()

    if wijziging in ("gewijzigd", "vrt-verwijzing"):
        bron.write_bytes(b"andere brongegevens")
    elif wijziging == "verwijderd":
        bron.unlink()
    elif wijziging == "vrt-ongeldig":
        invoer.write_bytes(b"<VRTDataset>")

    def geen_productie(*args, **kwargs):
        pytest.fail("De proef moet bij de broncontrole van landgebruik stoppen.")

    monkeypatch.setattr(proefproductie.subprocess, "run", geen_productie)
    assert proefproductie._voer_proef_uit(BOUNDS, RUN_ID, VERSIES) == 1
    fout = capsys.readouterr().err
    assert f"{laag} mislukt" in fout
    assert "Kies een nieuwe run-ID" in fout
    assert str(manifest if wijziging == "geen-invoer" else invoer) in fout
    assert manifest.read_bytes() == origineel
    assert resultaat.read_bytes() == b"behoud deze uitvoer"
    assert not (output / "dem").exists()


@pytest.mark.parametrize("status", ["complete", "failed"])
def test_bestaande_run_weigert_andere_bag_keuze_voor_dem(
    proefmap, monkeypatch, capsys, status
):
    output, area, _ = proefmap
    laag = "functioneel_landgebruik"
    landgebruik = output / laag / area.value / RUN_ID
    parameters = proefproductie._verwachte_parameters(area, landgebruik)[laag]
    oud = output.parent / "bag-oud.gpkg"
    nieuw = output.parent / "bag-nieuw.gpkg"
    oud.write_bytes(b"oude bron")
    nieuw.write_bytes(b"nieuwe bron")
    _kies_bag(output, oud.name)
    manifest = _schrijf_manifest(
        landgebruik, laag, area, parameters, status, inputs=_landgebruik_inputs()
    )
    resultaat = landgebruik / f"{laag}.tif"
    resultaat.write_bytes(b"behoud deze uitvoer")
    origineel = manifest.read_bytes()

    def geen_productie(*args, **kwargs):
        pytest.fail("De proef moet bij de bronkeuze van landgebruik stoppen.")

    _kies_bag(output, nieuw.name)
    monkeypatch.setattr(proefproductie.subprocess, "run", geen_productie)
    assert proefproductie._voer_proef_uit(BOUNDS, RUN_ID, VERSIES) == 1
    fout = capsys.readouterr().err
    assert f"{laag} mislukt" in fout
    assert str(nieuw) in fout
    assert "Kies een nieuwe run-ID" in fout
    assert oud.read_bytes() == b"oude bron"
    assert manifest.read_bytes() == origineel
    assert resultaat.read_bytes() == b"behoud deze uitvoer"
    assert not (output / "dem").exists()


def test_controle_maakt_geen_nieuwe_bronmappen(proefmap, monkeypatch, capsys):
    output, area, _ = proefmap
    laag = "functioneel_landgebruik"
    landgebruik = output / laag / area.value / RUN_ID
    parameters = proefproductie._verwachte_parameters(area, landgebruik)[laag]
    _schrijf_manifest(
        landgebruik, laag, area, parameters, "complete", inputs=_landgebruik_inputs()
    )
    (landgebruik / f"{laag}.tif").touch()
    (output.parent / ".datastore").write_text(
        "SOURCE_DATA_DIR=./nieuwe-bronnen\nPROCESSED_DATA_DIR=./resultaten\n",
        encoding="utf-8",
    )

    def geen_productie(*args, **kwargs):
        pytest.fail("De proef moet bij de bronkeuze van landgebruik stoppen.")

    monkeypatch.setattr(proefproductie.subprocess, "run", geen_productie)
    assert proefproductie._voer_proef_uit(BOUNDS, RUN_ID, VERSIES) == 1
    assert "nieuwe-bronnen" in capsys.readouterr().err
    assert not (output.parent / "nieuwe-bronnen").exists()


@pytest.mark.parametrize("wijziging", ["ahn", "landgebruik"])
def test_complete_dem_weigert_gewijzigde_bron(proefmap, monkeypatch, capsys, wijziging):
    output, area, _ = proefmap
    landgebruik = output / "functioneel_landgebruik" / area.value / RUN_ID
    dem = output / "dem" / area.value / RUN_ID
    parameters = proefproductie._verwachte_parameters(area, landgebruik)
    ahn = output.parent / "ahn.tif"
    ahn.write_bytes(b"origineel")
    sheet = AHNSheet.from_file(ahn, location="blad", name="ahn.tif", download_url=None)
    selectie = AHNSelection(
        publications=[AHNPublicationSelection.from_index(4, [sheet])]
    )
    _schrijf_manifest(
        landgebruik,
        "functioneel_landgebruik",
        area,
        parameters["functioneel_landgebruik"],
        "complete",
        inputs=_landgebruik_inputs(),
    )
    (landgebruik / "functioneel_landgebruik.tif").touch()
    tegel = landgebruik / "tiles" / "oude-tegel" / "functioneel_landgebruik.tif"
    ids, gebouwen = building_paths(tegel)
    bronnen = {
        "tile_index": landgebruik / "tiles.gpkg",
        "mapping": landgebruik / "landgebruik_met_code.csv",
        "landuse_0": tegel,
        "sources_0": source_path(tegel),
        "ids_0": ids,
        "buildings_0": gebouwen,
    }
    for pad in bronnen.values():
        pad.parent.mkdir(parents=True, exist_ok=True)
        pad.touch()

    actuele_tegel = tegel
    if wijziging == "landgebruik":
        actuele_tegel = tegel.parent.with_name("nieuwe-tegel") / tegel.name
        actuele_tegel.parent.mkdir()
        actuele_tegel.touch()
    monkeypatch.setattr(
        dem_inputs,
        "validate_landuse_run",
        lambda path, area, context: SimpleNamespace(path=path, paths=[actuele_tegel]),
    )
    manifest = _schrijf_manifest(
        dem,
        "dem",
        area,
        parameters["dem"],
        "complete",
        inputs={naam: _file_identity(pad) for naam, pad in bronnen.items()},
        landuse_dependency={
            "path": str(landgebruik.resolve()),
            "created_by_dem": False,
        },
        source_provenance={"ahn": selectie.model_dump(mode="json")},
    )
    resultaat = dem / "dem.tif"
    resultaat.write_bytes(b"behoud dit hoogtemodel")
    origineel = manifest.read_bytes()
    if wijziging == "ahn":
        ahn.write_bytes(b"gewijzigd terreinhoogtebestand")

    def geen_productie(*args, **kwargs):
        pytest.fail("De proef moet bij de broncontrole van HydroDEM stoppen.")

    monkeypatch.setattr(proefproductie.subprocess, "run", geen_productie)
    assert proefproductie._voer_proef_uit(BOUNDS, RUN_ID, VERSIES) == 1
    fout = capsys.readouterr().err
    assert "dem mislukt" in fout
    if wijziging == "ahn":
        assert str(ahn) in fout
        assert "Kies een nieuwe --run-id" in fout
    else:
        assert str(actuele_tegel) in fout
        assert "Kies een nieuwe run-ID" in fout
    assert manifest.read_bytes() == origineel
    assert resultaat.read_bytes() == b"behoud dit hoogtemodel"
    assert not (output / "inwoners").exists()


@pytest.mark.parametrize("tag", ["2026.12.3rc1", "wswo-lagen-v2026.12.3"])
def test_selected_release_and_lock_are_bound_to_trial_run(tmp_path, monkeypatch, tag):
    from io import BytesIO
    from zipfile import ZipFile

    from waterlagen._production import validate_run_options

    from production import select_trial

    versions = {
        "waterlagen": "2026.12.2",
        "wswo-lagen": tag.removeprefix("wswo-lagen-v"),
    }
    profile = (
        "[pypi-dependencies]\n"
        + "\n".join(f'{name} = "=={version}"' for name, version in versions.items())
    ).encode()
    lock = b"frozen lock"
    archive = BytesIO()
    with ZipFile(archive, "w") as file:
        file.writestr("pixi.toml", profile)
        file.writestr("pixi.lock", lock)
        file.writestr(
            "productiepakket.json",
            json.dumps(
                {
                    "release_tag": tag,
                    "product": "wswo",
                    "versions": versions,
                    "lock_sha256": select_trial._digest(lock),
                }
            ),
        )
    payload = archive.getvalue()
    base = f"https://github.com/d2hydro/waterlagen/releases/download/{tag}"
    responses = {
        f"https://api.github.com/repos/d2hydro/waterlagen/releases/tags/{tag}": json.dumps(
            {
                "id": 27,
                "tag_name": tag,
                "draft": False,
                "prerelease": True,
                "assets": [
                    {"name": name, "state": "uploaded"}
                    for name in (select_trial.TRIAL, select_trial.TESTED)
                ],
            }
        ).encode(),
        f"{base}/{select_trial.TRIAL}": payload,
        f"{base}/{select_trial.TESTED}": json.dumps(
            {
                "release_tag": tag,
                "trial_sha256": select_trial._digest(payload),
            }
        ).encode(),
    }
    monkeypatch.setattr(select_trial, "_read", responses.__getitem__)
    target = select_trial.prepare_profile(tag, tmp_path)
    assert target == tmp_path / tag / "pixi.toml"
    assert target.read_bytes() == profile
    assert target.with_name("pixi.lock").read_bytes() == lock
    assert select_trial.prepare_profile(tag, tmp_path) == target
    run_id = select_trial.trial_run_id(tag)
    validate_run_options(run_id, resume=False, overwrite=False)
    assert run_id == f"wswo-dordrecht-{tag.replace('.', '-')}"
    target.with_name("pixi.lock").write_bytes(b"changed")
    with pytest.raises(ValueError, match="gewijzigd"):
        select_trial.prepare_profile(tag, tmp_path)


def test_missing_trial_lock_stops_before_pixi_or_calculation(tmp_path, monkeypatch):
    from production import select_trial

    tag = "2026.12.3rc1"
    monkeypatch.setattr(
        select_trial,
        "_read",
        lambda url: json.dumps(
            {
                "id": 28,
                "tag_name": tag,
                "draft": False,
                "prerelease": True,
                "assets": [],
            }
        ).encode(),
    )
    monkeypatch.setattr(
        select_trial.shutil, "which", lambda _: pytest.fail("Pixi was started")
    )
    with pytest.raises(
        ValueError,
        match="geen getoetste WSWO-combinatie|Geen getoetste WSWO-combinatie",
    ):
        select_trial.run_trial(tag, tmp_path)


def test_oude_wheel_stopt_voordat_productie_begint(tmp_path, monkeypatch, capsys):
    import builtins

    profile = tmp_path / "pixi.toml"
    monkeypatch.setattr(proefproductie, "_controleer_omgeving", lambda: VERSIES)
    monkeypatch.setattr(
        proefproductie.sys,
        "argv",
        [
            "proefproductie.py",
            "--profile",
            str(profile),
            "--bounds",
            *BOUNDS,
            "--run-id",
            RUN_ID,
        ],
    )
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == "wswo_lagen.publication_trial":
            raise ModuleNotFoundError(name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    monkeypatch.setattr(
        proefproductie,
        "_voer_proef_uit",
        lambda *a, **k: pytest.fail("Productie gestart"),
    )
    assert proefproductie.main() == 1
    assert "wheels ondersteunen proefpublicatie niet" in capsys.readouterr().err
