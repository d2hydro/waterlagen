"""Verwijder uitsluitend synthetische, gemarkeerde kopieën van opgeslagen runs."""

import json
import shutil
from pathlib import Path
from threading import Lock
from unittest.mock import Mock

import pytest
from afwateringseenheden import runmaker_package
from test_afwateringseenheden_watersysteem import standalone_model as standalone_model
from test_runmaker_results import _files, _prepare
from test_runmaker_results import analysis_run as analysis_run
from waterlagen._run_lock import production_lock

from tools.runscript_maken import drainage_design as design
from tools.runscript_maken import drainage_remove_run as removal
from tools.runscript_maken import run_execution
from tools.runscript_maken.drainage_runfile import encode_run
from tools.runscript_maken.native_dialogs import remember_directory


@pytest.fixture
def store(tmp_path, monkeypatch):
    folder = tmp_path / "KOPIE-VOOR-TEST"
    folder.mkdir()
    (folder / "KOPIE-VOOR-TEST").touch()
    roots = (
        folder / "afwateringseenheden",
        folder / "runmaker" / "afwateringseenheden",
    )
    monkeypatch.setattr(design, "_product_run_root", lambda *args: roots[0])
    monkeypatch.setattr(design, "_managed_run_root", lambda: roots[1])
    monkeypatch.setenv("LOCALAPPDATA", str(folder / "voorkeuren"))
    return roots


def _create(roots, name, model=None, *, legacy=False):
    root = roots[1] if legacy else roots[0] / "testgebied"
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "KOPIE-VOOR-TEST").touch()
    config = folder / "run.toml"
    run = {"name": name, "basis": str(model) if model else None}
    config.write_bytes(
        encode_run(folder, {"run": run, "production": {}, "when": "analyse"}, {})
    )
    return config


def _app():
    return Mock(
        drainage_run_directory=None, drainage_starts={}, waterverdeling_lock=Lock()
    )


def _dispose(app, path, users=()):
    assert (path.parent / "KOPIE-VOOR-TEST").is_file()
    preview = design.dispatch(app, "remove-run-preview", {"path": str(path)})
    return design.dispatch(
        app,
        "remove-run",
        {"path": str(path), "users": list(users), "revision": preview["revision"]},
    )


def test_verwijdert_een_run_en_toont_lijst_bij_opstarten(store):
    path = _create(store, "proef")
    _create(store, "andere")
    (path.parent / "resultaat.qgz").write_bytes(b"kaart")
    app = _app()
    app.drainage_run_directory = path.parent
    remember_directory(design._recent_run_key(), path.parent)
    preview = design.dispatch(
        app, "remove-run-preview", {"path": str(path), "size": True}
    )
    assert preview["bytes_removed"] == path.stat().st_size + 5
    assert _dispose(app, path) == preview
    assert not path.parent.exists()
    assert app.drainage_run_directory is None
    data = design.dispatch(app, "listed-runs", {"summary": True})
    assert data["show_list"]
    assert [row["name"] for row in data["runs"]] == ["andere"]


def test_rekent_met_behouden_model_en_ruimt_daarna_bron_op(store, request, monkeypatch):
    app, form, launcher, _ = request.getfixturevalue("analysis_run")
    monkeypatch.setattr(design, "_product_run_root", lambda *args: store[0])
    source = _create(store, "bron", legacy=True)
    initial = Path(form["run"]["basis"])
    model = source.parent / initial.name
    shutil.copyfile(initial, model)
    form["run"].update(basis=str(model), basis_source_name="bron")
    (source.parent / "te-verwijderen.qgz").write_bytes(b"kaart")
    signals = source.parent / "signaalkaart.gpkg"
    signals.write_bytes(b"signalen")
    expected = design.model_checksum(model)
    args = _prepare(app, form, launcher)
    path = Path(form["run"]["run_file"])
    (path.parent / "KOPIE-VOOR-TEST").touch()
    result = _dispose(app, source, ["proef"])
    assert result["bytes_retained"] == model.stat().st_size + signals.stat().st_size
    assert design.model_checksum(model) == expected
    assert {file.name for file in source.parent.iterdir()} - {".run.guard"} == {
        model.name,
        signals.name,
        removal.MARKER,
    }
    assert design.dispatch(app, "open-run", {"path": str(path), "defer_results": True})[
        "basis_source_removed"
    ]
    run_execution.execute(*args)
    assert all(file.is_file() for file in _files(path.parent))
    _dispose(app, path)
    assert not source.parent.exists()


def test_oude_run_bewaart_catalogus_voor_hergebruik(store):
    source = _create(store, "bron")
    _create(store, "afhankelijk", source.parent)
    (source.parent / "watersysteem.gpkg").touch()
    (source.parent / "berekening" / "tegels").mkdir(parents=True)
    (source.parent / "berekening" / "tegels" / "tiles.gpkg").touch()
    (source.parent / "run.json").write_text("{}", encoding="utf-8")
    (source.parent / "controle.gpkg").touch()
    (source.parent / "brandlagen.gpkg").touch()
    (source.parent / "signaalkaart.gpkg").touch()
    (source.parent / "stationaire_afvoer").mkdir()
    (source.parent / "stationaire_afvoer" / "zomer.gpkg").touch()
    (source.parent / "analyse.log").touch()
    _dispose(_app(), source, ["afhankelijk"])
    assert (source.parent / "berekening" / "tegels" / "tiles.gpkg").is_file()
    assert (source.parent / "watersysteem.gpkg").is_file()
    assert (source.parent / "run.json").is_file()
    assert (source.parent / "controle.gpkg").is_file()
    assert (source.parent / "brandlagen.gpkg").is_file()
    assert (source.parent / "signaalkaart.gpkg").is_file()
    assert (source.parent / "stationaire_afvoer" / "zomer.gpkg").is_file()
    assert not (source.parent / "analyse.log").exists()


def test_verwijdering_weigert_open_kaart_en_draaiende_run(store, monkeypatch):
    path = _create(store, "proef")
    app = _app()
    qgz = path.parent / "b.qgz"
    qgz.touch()
    before = sorted(path.parent.iterdir())
    monkeypatch.setattr(removal, "_in_use_on_windows", lambda file: file == qgz)
    with pytest.raises(ValueError, match="b.qgz is in gebruik"):
        _dispose(app, path)
    assert sorted(path.parent.iterdir()) == before
    with production_lock(path.parent):
        (row,) = design.dispatch(app, "listed-runs", {"summary": True})["runs"]
        assert row["running"]
        with pytest.raises(ValueError, match="rekent nog"):
            _dispose(app, path)
        assert qgz.is_file()
    monkeypatch.setattr(removal, "_in_use_on_windows", lambda file: False)
    _dispose(app, path)


def test_mislukte_hernoeming_zet_al_verplaatste_bestanden_terug(store, monkeypatch):
    path = _create(store, "proef")
    blocked = path.parent / "z.qgz"
    blocked.write_bytes(b"kaart")
    before = {p.name: p.read_bytes() for p in path.parent.iterdir()}
    real = Path.rename

    def deny(self, target):
        if self == blocked:
            raise PermissionError("open")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", deny)
    with pytest.raises(ValueError, match="Kan z.qgz niet verplaatsen"):
        _dispose(_app(), path)
    assert {
        p.name: p.read_bytes() for p in path.parent.iterdir() if p.name != ".run.guard"
    } == before


def test_herstelt_een_onderbroken_verwijdering(store):
    path = _create(store, "proef")
    staging = store[0].parent / ".runmaker-verwijderen"
    stage = staging / "run-proef"
    (stage / "0").mkdir(parents=True)
    (stage / "herstel.json").write_text(
        json.dumps([(str(path.parent), [path.name])]), encoding="utf-8"
    )
    path.rename(stage / "0" / path.name)
    removal.recover(staging, store)
    assert path.is_file()
    assert not stage.exists()


def test_onbekende_run_en_gewijzigde_afhankelijkheid_worden_geweigerd(store, tmp_path):
    source = _create(store, "proef")
    _create(store, "afhankelijk", source.parent)
    with pytest.raises(
        ValueError, match="afwateringseenheden gebruiken zijn gewijzigd"
    ):
        _dispose(_app(), source)
    outside = tmp_path / "run.toml"
    outside.write_bytes(source.read_bytes())
    with pytest.raises(ValueError, match="actieve datastore"):
        design.dispatch(_app(), "remove-run", {"path": str(outside), "users": []})
    assert outside.is_file()
    assert source.is_file()


def test_bevestiging_geldt_alleen_voor_dezelfde_run(store):
    path = _create(store, "proef")
    app = _app()
    preview = design.dispatch(app, "remove-run-preview", {"path": str(path)})
    path.write_bytes(path.read_bytes() + b"\n# gewijzigd\n")
    with pytest.raises(ValueError, match="run is gewijzigd"):
        design.dispatch(
            app,
            "remove-run",
            {"path": str(path), "users": [], "revision": preview["revision"]},
        )
    assert path.is_file()


def test_open_gedeeld_model_blijft_op_zijn_plek(store, request, monkeypatch):
    source = _create(store, "bron")
    model = source.parent / "afwateringseenheden.gpkg"
    shutil.copyfile(request.getfixturevalue("standalone_model"), model)
    _create(store, "afhankelijk", model)
    reference = design.model_checksum(model)
    monkeypatch.setattr(
        runmaker_package, "_in_use_on_windows", lambda file: file == model
    )
    _dispose(_app(), source, ["afhankelijk"])
    assert design.model_checksum(model) == reference


def test_onopgeruimde_verwijdering_is_geen_mislukte_runactie(store, monkeypatch):
    path = _create(store, "proef")
    (path.parent / "resultaat.qgz").touch()
    real = shutil.rmtree

    def blocked(directory, *args, **kw):
        if directory.name == "0":
            raise PermissionError("open")
        return real(directory, *args, **kw)

    monkeypatch.setattr(shutil, "rmtree", blocked)
    app = _app()
    app.drainage_run_directory = path.parent
    response = _dispose(app, path)
    assert response["cleanup_pending"]
    assert app.drainage_run_directory is None
    assert not path.is_file()
    assert design.dispatch(app, "listed-runs", {"summary": True})["runs"] == []
    monkeypatch.setattr(shutil, "rmtree", real)
    design.dispatch(app, "listed-runs", {"summary": True})
    assert not path.parent.exists()


def test_herstelconflict_blokkeert_een_andere_run_niet(store):
    path = _create(store, "proef")
    other = _create(store, "opruimen")
    staging = store[0].parent / ".runmaker-verwijderen"
    stage = staging / "run-proef"
    (stage / "0").mkdir(parents=True)
    (stage / "herstel.json").write_text(
        json.dumps([(str(path.parent), [path.name])]), encoding="utf-8"
    )
    (path.parent / removal.PENDING).write_text(stage.name, encoding="utf-8")
    shutil.copyfile(path, stage / "0" / path.name)
    app = _app()
    listing = design.dispatch(app, "listed-runs", {"summary": True})
    assert listing["recovery_conflicts"] == ["proef"]
    assert [row["name"] for row in listing["runs"]] == ["opruimen"]
    _dispose(app, other)
    assert not other.parent.exists()
    assert (stage / "0" / path.name).is_file()
    assert path.is_file()


def test_eerder_gestarte_opdracht_hermaakt_verwijderde_run_niet(store):
    path = _create(store, "proef")
    _dispose(_app(), path)
    with pytest.raises(ValueError, match="opgeslagen run bestaat niet meer"):
        run_execution._claim_run_folder(
            {"metadata": {"config_sha256": "eerdere-configuratie"}},
            path.parent,
            "eigenaar",
        )
    assert not path.parent.exists()


def test_bewaart_manifest_voor_run_die_basis_uit_metadata_haalt(store, request):
    source = _create(store, "bron")
    model = source.parent / "afwateringseenheden.gpkg"
    shutil.copyfile(request.getfixturevalue("standalone_model"), model)
    manifest = source.parent / "run.json"
    manifest.write_text('{"status":"complete"}', encoding="utf-8")
    dependant = _create(store, "afhankelijk")
    dependant.write_bytes(
        encode_run(
            dependant.parent,
            {"run": {"name": "afhankelijk"}, "production": {}, "when": "analyse"},
            {"basis_result": str(source.parent)},
        )
    )
    _dispose(_app(), source, ["afhankelijk"])
    assert model.is_file()
    assert manifest.is_file()


def test_behoudt_model_voor_beheerbestand_van_een_nieuwere_versie(store, request):
    source = _create(store, "bron")
    model = source.parent / "afwateringseenheden.gpkg"
    shutil.copyfile(request.getfixturevalue("standalone_model"), model)
    dependant = _create(store, "afhankelijk", model)
    raw = dependant.read_text(encoding="utf-8").replace("version = 1", "version = 2")
    dependant.write_text(raw, encoding="utf-8")
    _dispose(_app(), source, ["afhankelijk"])
    assert model.is_file()
    assert not source.exists()


def test_vrijgeven_runslot_na_definitief_verwijderen_mag_later(store, monkeypatch):
    path = _create(store, "proef")
    app = _app()
    app.drainage_run_directory = path.parent
    real = Path.unlink

    def blocked(self, *args, **kwargs):
        if self.name == ".run.lock":
            raise PermissionError("open")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", blocked)
    response = _dispose(app, path)
    assert response["cleanup_pending"]
    assert app.drainage_run_directory is None
    assert not path.is_file()
    monkeypatch.setattr(Path, "unlink", real)
    design.dispatch(app, "listed-runs", {"summary": True})
    assert not path.parent.exists()
