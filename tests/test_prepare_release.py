"""Verify local preparation and read-only rejection of stale release tags."""

import importlib
import shutil
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
prepare = importlib.import_module("tools.prepare_release")
citations = importlib.import_module("tools.update_citations")
builder = importlib.import_module("tools.release_package")
PACKAGES = ("waterlagen", "wswo-lagen", "afwateringseenheden")


@pytest.fixture
def repository(tmp_path):
    (tmp_path / "production").mkdir()
    shutil.copyfile(
        ROOT / "production/versions.toml", tmp_path / "production/versions.toml"
    )
    for package in PACKAGES:
        directory = tmp_path / "packages" / package
        directory.mkdir(parents=True)
        for name in ("pyproject.toml", "README.md", "CITATION.cff"):
            shutil.copyfile(ROOT / "packages" / package / name, directory / name)
    return tmp_path


def snapshot(repository):
    return {
        path.relative_to(repository): path.read_bytes()
        for path in repository.rglob("*")
        if path.is_file()
    }


def test_one_preparation_command_needs_no_separate_citation_step(
    repository, monkeypatch
):
    monkeypatch.setattr(prepare, "ROOT", repository)
    monkeypatch.setattr(prepare, "_current_year", lambda: 2034)
    monkeypatch.setattr(sys, "argv", ["prepare_release", "wswo-lagen", "0.2.0"])
    prepare.main()
    directory = repository / "packages/wswo-lagen"
    citations.validate_citation(directory, "0.2.0")
    assert (
        tomllib.loads((directory / "pyproject.toml").read_text("utf-8"))["project"][
            "version"
        ]
        == "0.2.0"
    )
    assert (
        yaml.safe_load((directory / "CITATION.cff").read_text("utf-8"))[
            "preferred-citation"
        ]["year"]
        == 2034
    )


@pytest.mark.parametrize("package", PACKAGES)
@pytest.mark.parametrize("version", ["2026.12.2rc1", "2026.12.2.dev1"])
def test_prerelease_build_uses_tag_without_changing_production(
    repository, monkeypatch, package, version
):
    before = snapshot(repository)
    prepare.prepare_release(package, version, year=2026, repository=repository)
    prepared = snapshot(repository)
    package_dir = repository / "packages" / package
    assert {path for path in prepared if prepared[path] != before[path]} == {
        (package_dir / name).relative_to(repository)
        for name in ("README.md", "CITATION.cff")
    }
    citations.validate_citation(package_dir, version)
    tag = f"{package}-v{version}"
    assert builder.select_package(tag, repository=repository) == (package, version)

    def build(command, *, env, check):
        source = Path(command[3])
        assert check is True
        if package == "waterlagen":
            assert source == package_dir
            assert env["SETUPTOOLS_SCM_PRETEND_VERSION"] == version
        else:
            assert source != package_dir
            assert (
                tomllib.loads((source / "pyproject.toml").read_text("utf-8"))[
                    "project"
                ]["version"]
                == version
            )
            assert (source / "CITATION.cff").read_bytes() == (
                package_dir / "CITATION.cff"
            ).read_bytes()

    def verify(output, selected_package, selected_version, *, publication, repository):
        assert selected_package == package
        assert selected_version == version
        assert publication is True

    monkeypatch.setattr(builder, "ROOT", repository)
    monkeypatch.setattr(builder.subprocess, "run", build)
    monkeypatch.setattr(builder, "verify_distributions", verify)
    builder.build_distribution(tag, repository / "dist", publication=True)
    assert snapshot(repository) == prepared


@pytest.mark.parametrize(
    "package,version",
    [
        ("waterlagen", "2027.1.0"),
        ("wswo-lagen", "0.2.0"),
        ("afwateringseenheden", "0.2.0"),
    ],
)
def test_prepare_one_package_and_repeat_in_later_year(
    repository, monkeypatch, package, version
):
    before = snapshot(repository)
    old_pins = tomllib.loads(
        (repository / "production/versions.toml").read_text("utf-8")
    )
    citation_path = repository / "packages" / package / "CITATION.cff"
    previous_citation = yaml.safe_load(citation_path.read_text("utf-8"))
    previous_citation["date-released"] = "2026-01-01"
    citation_path.write_text(
        yaml.safe_dump(previous_citation, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    authors = {
        name: tomllib.loads(
            (repository / "packages" / name / "pyproject.toml").read_text("utf-8")
        )["project"]["authors"]
        for name in PACKAGES
    }
    monkeypatch.setattr(prepare, "_current_year", lambda: 2040)
    prepare.prepare_release(package, version, repository=repository)
    directory = repository / "packages" / package
    metadata = yaml.safe_load((directory / "CITATION.cff").read_text("utf-8"))
    pins = tomllib.loads((repository / "production/versions.toml").read_text("utf-8"))
    assert pins["packages"][package] == metadata["version"] == version
    assert metadata["preferred-citation"]["year"] == 2040
    assert "date-released" not in metadata
    assert (
        int(pins["revision"].split(".")[-1])
        == int(old_pins["revision"].split(".")[-1]) + 1
    )
    citations.validate_citation(directory, version)
    for name in PACKAGES:
        project = tomllib.loads(
            (repository / "packages" / name / "pyproject.toml").read_text("utf-8")
        )["project"]
        assert project["authors"] == authors[name]
        if name != package:
            assert pins["packages"][name] == old_pins["packages"][name]
            for path, content in before.items():
                if path.parts[:2] == ("packages", name):
                    assert (repository / path).read_bytes() == content
        elif name != "waterlagen":
            assert project["version"] == version
    prepared = snapshot(repository)
    monkeypatch.setattr(prepare, "_current_year", lambda: 2041)
    prepare.prepare_release(package, version, repository=repository)
    assert snapshot(repository) == prepared
    citations.validate_citation(directory, version)
    assert snapshot(repository) == prepared
    prepare.prepare_release(package, version, year=2042, repository=repository)
    assert (
        yaml.safe_load((directory / "CITATION.cff").read_text("utf-8"))[
            "preferred-citation"
        ]["year"]
        == 2042
    )
    assert (
        tomllib.loads((repository / "production/versions.toml").read_text("utf-8"))[
            "revision"
        ]
        == pins["revision"]
    )


@pytest.mark.parametrize("stale", ["name", "version", "link", "readme"])
def test_stale_tag_is_rejected_before_build_without_writes(
    repository, monkeypatch, stale
):
    prepare.prepare_release("wswo-lagen", "0.2.0", year=2031, repository=repository)
    directory = repository / "packages/wswo-lagen"
    path = directory / "CITATION.cff"
    metadata = yaml.safe_load(path.read_text("utf-8"))
    if stale == "name":
        metadata["title"] = "waterlagen"
    elif stale == "version":
        metadata["version"] = "0.1.0"
    elif stale == "link":
        metadata["url"] = metadata["url"].replace("wswo-lagen", "waterlagen")
    else:
        readme = directory / "README.md"
        readme.write_text(
            readme.read_text("utf-8").replace("(LVO, 2031)", "(LVO, 2032)"),
            encoding="utf-8",
        )
    path.write_text(
        yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    before = snapshot(repository)
    monkeypatch.setattr(builder, "ROOT", repository)
    monkeypatch.setattr(
        builder.subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("Stale tag must not build"),
    )
    with pytest.raises(ValueError, match="[Cc]itation"):
        builder.build_distribution(
            "wswo-lagen-v0.2.0", repository / "dist", publication=True
        )
    assert snapshot(repository) == before
    assert not (repository / "dist").exists()


def test_retry_after_interrupted_preparation_keeps_year_and_bumps_revision_once(
    repository, monkeypatch
):
    original = prepare._write_text
    old_pins = (repository / "production/versions.toml").read_bytes()
    monkeypatch.setattr(prepare, "_current_year", lambda: 2030)

    def interrupt(path, content):
        if path.name == "README.md":
            raise OSError("interrupted")
        original(path, content)

    monkeypatch.setattr(prepare, "_write_text", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        prepare.prepare_release("wswo-lagen", "0.2.0", repository=repository)
    assert (repository / "production/versions.toml").read_bytes() == old_pins
    monkeypatch.setattr(prepare, "_write_text", original)
    monkeypatch.setattr(prepare, "_current_year", lambda: 2031)
    prepare.prepare_release("wswo-lagen", "0.2.0", repository=repository)
    metadata = yaml.safe_load(
        (repository / "packages/wswo-lagen/CITATION.cff").read_text("utf-8")
    )
    assert metadata["preferred-citation"]["year"] == 2030
    pins = tomllib.loads((repository / "production/versions.toml").read_text("utf-8"))
    assert (
        int(pins["revision"].split(".")[-1])
        == int(tomllib.loads(old_pins.decode())["revision"].split(".")[-1]) + 1
    )
