"""Check the agreed package citations in the existing documentation environment."""

import importlib
import re
import shutil
import sys
import tomllib
from pathlib import Path

import pytest

yaml = pytest.importorskip(
    "yaml", reason="Citation checks run in the Pixi docs environment"
)
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
updater = importlib.import_module("tools.update_citations")

ORGANIZATIONS = {
    "wswo-lagen": ["Landelijke Voorziening Overstromingsinformatie"],
    "waterlagen": [
        "Landelijke Voorziening Overstromingsinformatie",
        "Hoogheemraadschap Hollands Noorderkwartier",
        "Waterschap Aa en Maas",
        "Waterschap Brabantse Delta",
    ],
    "afwateringseenheden": [
        "D2Hydro",
        "Waterschap Aa en Maas",
        "Waterschap Brabantse Delta",
    ],
}
SHORT_NAMES = {
    "wswo-lagen": "LVO",
    "waterlagen": "LVO et al.",
    "afwateringseenheden": "D2Hydro et al.",
}


@pytest.mark.parametrize("package", ORGANIZATIONS)
def test_agreed_citation_matches_readme_and_actual_release_pin(package):
    directory = ROOT / "packages" / package
    metadata = yaml.safe_load((directory / "CITATION.cff").read_text("utf-8"))
    readme = (directory / "README.md").read_text("utf-8")
    pins = tomllib.loads((ROOT / "production/versions.toml").read_text("utf-8"))[
        "packages"
    ]
    assert metadata["cff-version"] == "1.2.0"
    assert metadata["title"] == package
    assert metadata["version"] == pins[package]
    assert metadata["type"] == "software"
    assert [author["name"] for author in metadata["authors"]] == ORGANIZATIONS[package]
    preferred = metadata["preferred-citation"]
    assert preferred["authors"] == metadata["authors"]
    assert preferred["title"] == package
    assert preferred["type"] == "software"
    assert preferred["version"] == metadata["version"]
    assert isinstance(preferred["year"], int)
    assert 1000 <= preferred["year"] <= 9999
    assert "date-released" not in metadata
    assert "date-released" not in preferred
    url = (
        f"https://github.com/d2hydro/waterlagen/releases/tag/{package}-v{pins[package]}"
    )
    assert metadata["url"] == preferred["url"] == url
    assert f"Kort: ({SHORT_NAMES[package]}, {preferred['year']})." in readme
    assert f"*{package}* (versie {pins[package]}) [Software]." in readme
    assert url in readme
    assert all(name in readme for name in ORGANIZATIONS[package])
    assert "releasejaar" in readme
    assert updater.citation_text(metadata) in readme


@pytest.mark.parametrize("package", ORGANIZATIONS)
def test_pypi_credits_contact_and_license(package):
    directory = ROOT / "packages" / package
    project = tomllib.loads((directory / "pyproject.toml").read_text("utf-8"))[
        "project"
    ]
    readme = (directory / "README.md").read_text("utf-8")
    developers = ["D2Hydro"]
    if package == "wswo-lagen":
        developers.append("Hoes Wateradvies")

    # PyPI displays Author as the link text when Author-email is also set.
    assert project["authors"] == [
        *({"name": name} for name in developers),
        {"email": "daniel@d2hydro.nl"},
    ]
    for text in (readme, (ROOT / "README.md").read_text("utf-8")):
        assert "[D2Hydro](https://d2hydro.nl/)" in text
        if package == "wswo-lagen":
            assert (
                "[Hoes Wateradvies](https://www.tudelft.nl/en/staff/o.a.c.hoes/" in text
            )
    assert "mailto:daniel@d2hydro.nl" in readme
    license_url = (
        f"https://github.com/d2hydro/waterlagen/blob/main/packages/{package}/LICENSE"
    )
    assert f"[MIT-licentie]({license_url})" in readme
    assert (directory / "LICENSE").is_file()


def test_next_release_updates_cff_and_both_examples_without_touching_other_packages(
    tmp_path,
):
    for package in ORGANIZATIONS:
        directory = tmp_path / package
        directory.mkdir()
        for name in ("README.md", "CITATION.cff", "pyproject.toml"):
            shutil.copyfile(ROOT / "packages" / package / name, directory / name)
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    updater.update_citation(tmp_path / "wswo-lagen", "0.2.0", 2027)
    metadata = yaml.safe_load((tmp_path / "wswo-lagen/CITATION.cff").read_text("utf-8"))
    readme = (tmp_path / "wswo-lagen/README.md").read_text("utf-8")
    assert metadata["version"] == metadata["preferred-citation"]["version"] == "0.2.0"
    assert metadata["preferred-citation"]["year"] == 2027
    assert "Kort: (LVO, 2027)." in readme
    assert "(versie 0.2.0) [Software]." in readme
    assert "releases/tag/wswo-lagen-v0.2.0" in readme
    assert (
        "2026"
        not in re.search(
            r"<!-- citation:start -->.*?<!-- citation:end -->", readme, re.DOTALL
        ).group()
    )
    assert "date-released" not in metadata
    for path, content in before.items():
        if path.parent.name != "wswo-lagen" or path.name == "pyproject.toml":
            assert path.read_bytes() == content


@pytest.mark.parametrize(
    "version,year", [("../bad", 2027), ("0.2.0", 27), ("0.2.0", 10000)]
)
def test_invalid_release_values_are_rejected_before_writing(tmp_path, version, year):
    with pytest.raises(ValueError):
        updater.update_citation(tmp_path, version, year)
    assert not list(tmp_path.iterdir())


def test_root_and_production_docs_direct_readers_to_each_package():
    assert not (ROOT / "CITATION.cff").exists()
    for path in (ROOT / "README.md", ROOT / "docs/produceren/index.md"):
        text = path.read_text("utf-8")
        for package in ORGANIZATIONS:
            assert f"packages/{package}/README.md#citeren" in text
