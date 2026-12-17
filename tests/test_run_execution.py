"""Controleer de losse PowerShell-export en de uitvoering zonder kaartvenster."""

import hashlib
from pathlib import Path
from unittest.mock import Mock

import geopandas as gpd
import pytest
from shapely.geometry import Point

pytest.importorskip("afwateringseenheden")
from afwateringseenheden import analysis_plan
from afwateringseenheden import cli as drainage_cli
from afwateringseenheden.config import Brandlaag, BrandlagenConfig

from tools.runscript_maken import run_execution
from tools.runscript_maken.drainage_runfile import encode_form, read_form
from tools.runscript_maken.waterlagen import _scope


def _basis(root):
    return {
        "run": {"name": "voorbeeld"},
        "production": {
            "mode": "authorities",
            "authorities": ["38"],
            "layers": ["afwateringseenheden"],
            "run_id": "voorbeeld",
            "output_root": str(root),
        },
        "when": "nieuw",
    }


def test_export_naast_script_met_eigen_configuratie(tmp_path):
    values = _basis(tmp_path)
    content = encode_form(values, snapshot=True)
    path = tmp_path / "Jan's zomer.ps1"
    run_execution.export_run(path, tmp_path, content)
    script = path.read_text(encoding="utf-8-sig")
    assert "$PSCommandPath" in script
    assert hashlib.sha256(content).hexdigest() in script
    assert "voorbeeld" not in script
    values["run"]["name"] = "gewijzigd"
    config = path.with_suffix(".toml")
    assert read_form(config)["run"]["name"] == "voorbeeld"
    path.unlink()
    with pytest.raises(ValueError, match="vrije naam"):
        run_execution.export_run(path, tmp_path, encode_form(values))
    assert config.read_bytes() == content
    with pytest.raises(ValueError, match="TOML is gewijzigd"):
        run_execution.execute(
            content + b" ", hashlib.sha256(content).hexdigest(), None, tmp_path
        )


def test_basis_herhalen_laat_oorspronkelijke_run_staan(tmp_path, monkeypatch):
    values = _basis(tmp_path)
    content = encode_form(values, snapshot=True)
    args = (
        content,
        hashlib.sha256(content).hexdigest(),
        run_execution._input_digest(values),
        tmp_path,
    )
    plan = Mock()
    monkeypatch.setattr(analysis_plan, "execute_plan", plan)
    run_execution.execute(*args)
    step = plan.call_args.args[0][0]
    assert step[0] == "afwateringseenheden"
    assert step[step.index("--run-id") + 1] == "voorbeeld"
    basis = (
        tmp_path
        / "afwateringseenheden"
        / _scope(("--waterbeheercode", "38"))
        / "voorbeeld"
    )
    basis.mkdir(parents=True)
    run_execution.execute(*args)
    step = plan.call_args.args[0][0]
    assert step[step.index("--run-id") + 1] != "voorbeeld"
    assert "--overwrite" not in step


@pytest.mark.parametrize("export", [False, True])
def test_basis_gebruikt_brandlagen_uit_run_toml(tmp_path, monkeypatch, export):
    source = tmp_path / "Eigen duikers.gpkg"
    values = _basis(tmp_path)
    values["run"]["brand"] = {
        "iso": 7,
        "layers": [
            {"bron": "bgt_duikers", "on": True, "value": -3, "prio": 1},
            {"bron": "osm_duikers", "on": False, "value": -1},
        ],
        "own": [
            {"path": str(source), "layer": 'Duikers "beheer"', "on": True, "prio": 0}
        ],
    }
    content = encode_form(values, snapshot=export)
    inputs = None
    if export:
        script = tmp_path / "run.ps1"
        run_execution.export_run(script, tmp_path, content)
        content = script.with_suffix(".toml").read_bytes()
        inputs = run_execution._input_digest(values)
    production = Mock(return_value=tmp_path / "result")
    monkeypatch.setattr(drainage_cli.productie, "main", production)
    run_execution.execute(
        content, hashlib.sha256(content).hexdigest(), inputs, tmp_path
    )
    assert production.call_args.kwargs["brandlagen"] == BrandlagenConfig(
        (
            Brandlaag(bron="bgt_duikers", brandwaarde=-3, prioriteit=1),
            Brandlaag(source, 'Duikers "beheer"', prioriteit=0),
        ),
        geisoleerde_branddiepte_m=7,
    )
    assert not (tmp_path / "brandlagen.toml").exists()


def test_productie_cli_weigert_losse_brandlagen_toml(capsys):
    with pytest.raises(SystemExit) as error:
        drainage_cli.cli(["--brandlagen-config", "brandlagen.toml"])
    assert error.value.code == 2
    error = capsys.readouterr().err
    assert "--brandlagen-config is vervallen" in error
    assert "Extra waterlopen en duikers" in error


def test_export_bevriest_de_geselecteerde_extra_doelenlaag(tmp_path, monkeypatch):
    source = tmp_path / "Eigen extra doelen.gpkg"
    points = gpd.GeoDataFrame(geometry=[Point(10, 4)], crs=28992)
    points.to_file(source, layer="gemalen")
    points.to_file(source, layer="uitlaten")
    values = _basis(tmp_path)
    values["production"].update(mode="bounds", bounds=[0, 0, 20, 20])
    network = {"extraGoals": {"path": str(source), "layer": "gemalen"}}
    values["run"]["network"] = network
    values["production"]["extra_options"] = [
        {
            "layer": "afwateringseenheden",
            "flag": "extra-afwateringsdoelen",
            "value": str(source),
        },
        {
            "layer": "afwateringseenheden",
            "flag": "extra-afwateringsdoelen-laag",
            "value": "gemalen",
        },
    ]
    content = encode_form(values, snapshot=True)
    exported = tmp_path / "run.ps1"
    run_execution.export_run(exported, tmp_path, content)
    assert read_form(exported.with_suffix(".toml"))["run"]["network"] == network
    digest = run_execution._input_digest(values)
    assert f"--inputs {digest}" in exported.read_text(encoding="utf-8-sig")
    plan = Mock()
    monkeypatch.setattr(analysis_plan, "execute_plan", plan)
    args = content, hashlib.sha256(content).hexdigest(), digest, tmp_path

    changed = points.assign(geometry=[Point(11, 4)])
    changed.to_file(source, layer="uitlaten")
    run_execution.execute(*args)
    step = plan.call_args.args[0][0]
    assert step[step.index("--extra-afwateringsdoelen") + 1] == str(source)
    assert step[step.index("--extra-afwateringsdoelen-laag") + 1] == "gemalen"

    changed.to_file(source, layer="gemalen")
    with pytest.raises(ValueError, match="gekoppelde invoer wijkt af"):
        run_execution.execute(*args)
    plan.assert_called_once()


def test_basis_cli_geeft_extra_doelen_door(tmp_path, monkeypatch, capsys):
    source = tmp_path / "doelen.gpkg"
    workflow = Mock(return_value=tmp_path / "result")
    monkeypatch.setattr(drainage_cli.productie, "main", workflow)
    with pytest.raises(SystemExit) as failure:
        drainage_cli.cli(["--extra-afwateringsdoelen-laag", "gemalen"])
    assert failure.value.code == 2
    assert "--extra-afwateringsdoelen-laag vereist" in capsys.readouterr().err
    workflow.assert_not_called()
    drainage_cli.cli(
        [
            "--extra-afwateringsdoelen",
            str(source),
            "--extra-afwateringsdoelen-laag",
            "gemalen",
        ]
    )
    assert workflow.call_args.kwargs["extra_afwateringsdoelen"] == source
    assert workflow.call_args.kwargs["extra_afwateringsdoelen_laag"] == "gemalen"


@pytest.mark.parametrize("with_distribution", [False, True])
def test_eerste_start_neemt_het_opgeslagen_concept_over(
    tmp_path, monkeypatch, with_distribution
):
    from afwateringseenheden.runmaker_draft import is_runmaker_draft
    from waterlagen._production import production_run, validate_run_target

    values = _basis(tmp_path)
    target = tmp_path / "afwateringseenheden/waterschap_38/voorbeeld"
    target.mkdir(parents=True)
    config = target / "run.toml"
    metadata = None
    if with_distribution:
        from afwateringseenheden.distribution_cli import create_management_example

        package = create_management_example(target / "waterverdeling.gpkg")
        values["run"]["source"] = package.name
        metadata = {
            "waterverdeling": {
                "bestand": package.name,
                "sha256": hashlib.sha256(package.read_bytes()).hexdigest(),
            }
        }
    config.write_bytes(encode_form(values, metadata=metadata))
    assert is_runmaker_draft(target)

    def production(data_store, *, area, run_id, resume, overwrite, _runmaker, **kwargs):
        assert _runmaker and not resume and not overwrite
        prepared = is_runmaker_draft if _runmaker else None
        scope = _scope(("--waterbeheercode", "38"))
        with pytest.raises(ValueError, match="bestaat al"):
            validate_run_target(
                data_store.processed_data_dir,
                "afwateringseenheden",
                scope,
                run_id,
                resume=False,
                overwrite=False,
            )
        with production_run(
            data_store.processed_data_dir,
            "afwateringseenheden",
            scope,
            run_id=run_id,
            parameters={},
            prepared=prepared,
        ) as result:
            assert result.path == target
            assert config.is_file()
        return result.path

    monkeypatch.setattr(drainage_cli.productie, "main", production)
    content = encode_form(values, metadata=metadata)
    run_execution.execute(content, hashlib.sha256(content).hexdigest(), None, tmp_path)
    assert config.read_bytes() == content
    assert (target / "run.json").is_file()
    assert not is_runmaker_draft(target)


def test_bestanden_van_een_andere_productie_blokkeren_eerste_start(tmp_path):
    values = _basis(tmp_path)
    target = tmp_path / "afwateringseenheden/waterschap_38/voorbeeld"
    target.mkdir(parents=True)
    (target / "run.toml").write_bytes(encode_form(values))
    result = target / "afwateringseenheden.gpkg"
    result.write_bytes(b"bestaande productie")
    content = encode_form(values)

    with pytest.raises(ValueError, match="geen run.json"):
        run_execution.execute(
            content, hashlib.sha256(content).hexdigest(), None, tmp_path
        )
    assert result.read_bytes() == b"bestaande productie"


def test_export_bewaart_scenariopad_en_weigert_gewijzigde_invoer(tmp_path, monkeypatch):
    basis = tmp_path / "basis"
    basis.mkdir()
    (basis / "run.json").write_text(
        '{"dataset":"afwateringseenheden","status":"complete"}'
    )
    run = {
        "name": "analyse",
        "basis": str(basis),
        "points": [],
        "groups": [],
        "analyses": {"upstream": False},
        "discharge": {"root": "", "replay": []},
        "scenarios": [
            {
                "code": "zomer",
                "calc": True,
                "factor": 50,
                "load": {"type": "vast", "mmd": 2},
            }
        ],
    }
    values = {"run": run, "when": "analyse", "production": {}}
    content = encode_form(values, snapshot=True)
    plan = Mock()
    monkeypatch.setattr(analysis_plan, "execute_plan", plan)
    args = (
        content,
        hashlib.sha256(content).hexdigest(),
        run_execution._input_digest(values),
        tmp_path,
    )
    run_execution.execute(*args)
    steps = plan.call_args.args[0]
    first = Path(steps[0][steps[0].index("--uitvoer") + 1])
    assert first == basis / "stationaire_afvoer" / "zomer.gpkg"
    first.parent.mkdir()
    first.write_bytes(b"bestaande kaart")
    with pytest.raises(ValueError, match="Uitvoer bestaat al"):
        run_execution.execute(*args)
    assert first.read_bytes() == b"bestaande kaart"
    first.unlink()
    assert steps[0][steps[0].index("--mm-per-dag") + 1] == "2.0"
    assert "--rasterpercentage" not in steps[0]
    source = tmp_path / "waterverdeling.gpkg"
    source.write_bytes(b"origineel")
    run["source"] = str(source)
    assert run_execution._input_digest(values) == args[2]
    run["points"] = [{"klass": "inlaat"}]
    run["wvSaved"] = True
    digest = run_execution._input_digest(values)
    content = encode_form(values, snapshot=True)
    source.write_bytes(b"gewijzigd")
    with pytest.raises(ValueError, match="waterverdeling"):
        run_execution.execute(
            content, hashlib.sha256(content).hexdigest(), digest, tmp_path
        )

    from test_discharge import _raster

    raster = _raster(tmp_path / "belasting.tif", [[6, 6], [6, 6]])
    run["scenarios"][0].update(
        factor=100, load={"type": "kaart", "mmd": 2, "file": str(raster)}
    )
    content = encode_form(values, snapshot=True)
    run_execution.execute(
        content,
        hashlib.sha256(content).hexdigest(),
        run_execution._input_digest(values),
        tmp_path,
    )
    card = plan.call_args.args[0][0]
    assert card[card.index("--afvoerraster") + 1] == str(raster)
    assert card[card.index("--rasterpercentage") + 1] == "100"
    assert card[card.index("--waterverdeling") + 1] == str(source)
    assert "--mm-per-dag" not in card


def test_start_gebruikt_eigen_kopie(tmp_path, monkeypatch):
    launcher = Mock()
    monkeypatch.setattr(run_execution, "start_commands", launcher)
    content = encode_form(_basis(tmp_path))
    assert run_execution.start_run(tmp_path, content) is launcher.return_value
    command = launcher.call_args.args[0]
    path = Path(command.split("run_execution '")[1].split("'")[0])
    try:
        assert path.read_bytes() == content
        assert "Sluiten onderbreekt de berekening." in command
        assert "finally" in command
    finally:
        path.unlink()


def test_exportpaar_van_eigen_concept_blokkeert_eerste_start_niet(
    tmp_path, monkeypatch
):
    from afwateringseenheden.runmaker_draft import is_runmaker_draft
    from tools.runscript_maken import drainage_design
    from tools.runscript_maken.browser_app import RunApplication

    values = _basis(tmp_path) | {"area_confirmed": True}
    app = RunApplication(Path.cwd(), Mock())
    saved = drainage_design.dispatch(app, "save-run", values)
    config = Path(saved["run_file"])
    values["run"]["run_file"] = str(config)
    original = config.read_bytes()
    app.dialogs.save.return_value = config.with_name("Opdracht voorbeeld.ps1")
    export = drainage_design.dispatch(app, "export-run", values)
    snapshot = Path(export["snapshot"])
    content = snapshot.read_bytes()
    assert config.read_bytes() == original
    assert is_runmaker_draft(config.parent)
    cli = Mock()
    monkeypatch.setattr(drainage_cli, "cli", cli)
    run_execution.execute(
        content,
        hashlib.sha256(content).hexdigest(),
        run_execution._input_digest(read_form(snapshot)),
        Path.cwd(),
        snapshot_directory=config.parent,
    )
    assert cli.call_args.kwargs["runmaker"] is True
    assert (
        cli.call_args.kwargs["runmaker_revision"]
        == hashlib.sha256(original).hexdigest()
    )
    assert config.read_bytes() == original
