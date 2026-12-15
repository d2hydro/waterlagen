import importlib
import sys
import tomllib
from pathlib import Path

import pytest
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
updater = importlib.import_module("tools.update_proefproductie_pins")

HUIDIG = {"waterlagen": "2026.12.2", "wswo-lagen": "2026.12.2.dev1"}


def test_kies_nieuwste_wswo_met_de_nieuwste_ondersteunde_waterlagen(monkeypatch):
    pypi = {
        "waterlagen": {"2026.12.1", "2026.12.2", "2027.1.1", "2027.1.2"},
        "wswo-lagen": {"2026.12.1", "2026.12.2", "2027.1.0", "2027.1.1"},
    }
    banden = {
        "2027.1.1": ("2027.1.3", "2027.1.4"),
        "2027.1.0": ("2026.12.2", "2027.1.1"),
        "2026.12.2": ("2026.12.2", "2027.1.2"),
    }
    monkeypatch.setattr(updater, "published_versions", pypi.__getitem__)
    monkeypatch.setattr(
        updater,
        "published_waterlagen_band",
        lambda package, version: tuple(map(Version, banden[version])),
    )

    assert updater.kies_pins(HUIDIG) == {
        "waterlagen": "2027.1.1",
        "wswo-lagen": "2027.1.0",
    }


def test_bestaande_waterlagen_pin_wordt_niet_verlaagd(monkeypatch):
    pypi = {"waterlagen": {"2026.12.1", "2026.12.2"}, "wswo-lagen": {"2026.12.2"}}
    eerdere_versie = Version("2026.12.1")
    monkeypatch.setattr(updater, "published_versions", pypi.__getitem__)
    monkeypatch.setattr(
        updater,
        "published_waterlagen_band",
        lambda *args: (eerdere_versie, eerdere_versie),
    )

    assert updater.kies_pins(HUIDIG) == HUIDIG


@pytest.mark.parametrize("afwijkend", [False, True])
def test_hergebruik_alleen_een_branch_met_de_bedoelde_profielupdate(
    tmp_path, monkeypatch, afwijkend
):
    monkeypatch.chdir(tmp_path)
    updater.PROFIEL.parent.mkdir()
    updater.LOCK.write_bytes(b"lock op main")
    branch = "automation/wswo-proef-2026.12.2-wl-2026.12.2"
    ref = f"refs/heads/{branch}"
    head = "9" * 40
    files = f"{updater.PROFIEL.as_posix()}\n{updater.LOCK.as_posix()}\n"
    if afwijkend:
        files += "production/versions.toml\n"
    results = {
        ("ls-remote", "--heads", "origin", ref): f"{head}\t{ref}\n",
        ("rev-parse", "FETCH_HEAD"): f"{head}\n",
        ("merge-base", "HEAD", head): "basis\n",
        ("diff", "--name-only", "basis", head): files,
        ("show", f"{head}:{updater.PROFIEL.as_posix()}"): "nieuw manifest",
        ("show", f"{head}:{updater.LOCK.as_posix()}"): b"lock op updatebranch",
    }

    def run(command, *, check):
        assert check is True
        assert command == ["git", "fetch", "--no-tags", "origin", ref]

    monkeypatch.setattr(updater.subprocess, "run", run)
    monkeypatch.setattr(
        updater.subprocess,
        "check_output",
        lambda command, **kwargs: results[tuple(command[1:])],
    )
    if afwijkend:
        with pytest.raises(ValueError, match="wijkt af"):
            updater._bestaande_update(branch, "nieuw manifest")
        assert updater.LOCK.read_bytes() == b"lock op main"
    else:
        assert updater._bestaande_update(branch, "nieuw manifest") == head
        assert updater.LOCK.read_bytes() == b"lock op updatebranch"


@pytest.mark.parametrize("scenario", ["gelijk", "nieuwe_branch", "bestaande_branch"])
def test_toets_getoetste_lock_zonder_ongevraagde_wijzigingen(
    tmp_path, monkeypatch, scenario
):
    origineel = """[workspace]
name = "wswo-proefproductie"
platforms = ["win-64"]

[pypi-dependencies]
waterlagen = "==2026.12.2"
wswo-lagen = "==2026.12.2.dev1"
""".encode()
    monkeypatch.chdir(tmp_path)
    updater.PROFIEL.parent.mkdir()
    updater.PROFIEL.write_bytes(origineel)
    updater.LOCK.write_bytes(b"bestaande lock")
    nieuw = HUIDIG | {"wswo-lagen": "2026.12.2"}
    gekozen = HUIDIG if scenario == "gelijk" else nieuw
    monkeypatch.setattr(updater, "kies_pins", lambda huidig: gekozen)
    branchnaam = "automation/wswo-proef-2026.12.2-wl-2026.12.2"
    bestaand_head = "9" * 40 if scenario == "bestaande_branch" else ""
    calls = []

    def bestaande_update(branch, manifest):
        assert scenario != "gelijk"
        assert branch == branchnaam
        assert manifest == origineel.decode().replace("2026.12.2.dev1", "2026.12.2")
        if bestaand_head:
            updater.LOCK.write_bytes(b"eerder getoetste lock")
        return bestaand_head

    def run(command, *, check):
        assert check is True
        assert command[0] == "pixi"
        calls.append(command[1])
        if command[1] == "lock":
            updater.LOCK.write_bytes(b"nieuwe lock")
        else:
            assert "--locked" in command
        assert Path(command[command.index("--manifest-path") + 1]) == updater.PROFIEL

    monkeypatch.setattr(updater, "_bestaande_update", bestaande_update)
    monkeypatch.setattr(updater.subprocess, "run", run)
    resultaat = updater.werk_proefprofiel_bij()

    if scenario == "gelijk":
        assert resultaat == ("", "")
        assert calls == ["install", "run"]
        assert updater.PROFIEL.read_bytes() == origineel
        assert updater.LOCK.read_bytes() == b"bestaande lock"
    else:
        assert resultaat == (branchnaam, bestaand_head)
        assert tomllib.loads(updater.PROFIEL.read_text("utf-8"))[
            "pypi-dependencies"
        ] == {pakket: f"=={versie}" for pakket, versie in nieuw.items()}
        if scenario == "nieuwe_branch":
            assert calls == ["lock", "install", "run"]
            assert updater.LOCK.read_bytes() == b"nieuwe lock"
        else:
            assert calls == ["install", "run"]
            assert updater.LOCK.read_bytes() == b"eerder getoetste lock"
