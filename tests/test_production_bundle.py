import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from zipfile import ZipFile

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "build_production_bundle", REPOSITORY / "tools/build_production_bundle.py"
)
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


def public_lock(version):
    return (
        "version: 7\npackages:\n"
        "- conda: https://conda.anaconda.org/conda-forge/noarch/example-1.conda\n"
        f"- pypi: https://files.pythonhosted.org/packages/waterlagen-{version}-py3-none-any.whl\n"
    )


def test_builder_output_is_accepted_by_the_real_updater(tmp_path, monkeypatch):
    from test_production_update import updater

    def local_lock(command, *, cwd, check):
        assert check
        (cwd / "pixi.lock").write_text(public_lock("2026.11.1"))

    monkeypatch.setattr(builder.subprocess, "run", local_lock)
    archive_path = builder.build_bundle("2026.11.1", tmp_path / "output")
    monkeypatch.setattr(updater, "_get", lambda url: archive_path.read_bytes())

    files = updater._bundle("2026.11.1")
    assert "tools/runscript_maken/dem_preview.py" in files
    assert (
        files["tools/code_bijwerken.py"]
        == (REPOSITORY / "tools/code_bijwerken.py").read_bytes()
    )
    assert (archive_path.parent / "waterlagen-updater.py").read_bytes() == files[
        "tools/code_bijwerken.py"
    ]


@pytest.mark.parametrize("tag", ["2026.9.0rc1", "v2026.9.0", "2026.7.0.dev0"])
def test_bundle_is_standalone_and_contains_only_public_inputs(
    tmp_path, monkeypatch, tag
):
    real_run = subprocess.run
    repository = tmp_path / "private-checkout"
    for path in [
        "pyproject.toml",
        "pixi.toml",
        "LICENSE",
        "envs/pixi.toml.in",
        "envs/README.md",
        *(
            name if name.startswith("tools/") else f"envs/{name}"
            for name in builder.UPDATER_FILES
        ),
        *(
            name if name.startswith(("tools/", "docs/")) else f"envs/{name}"
            for name in builder.RUNSCRIPT_FILES
        ),
        *(f"scripts/{name}" for name in builder.PRODUCTION_SCRIPTS),
    ]:
        target = repository / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPOSITORY / path, target)
    (repository / ".env").write_text("PRIVATE_KEY=never-copy-me")
    (repository / ".datastore").write_text("DATA_DIR=D:/private-production")
    (repository / "scripts/private.py").write_text("secret = 'never-copy-me'")
    calls = []

    def fake_lock(command, *, cwd, check):
        calls.append(command)
        assert check
        manifest = tomllib.loads((cwd / "pixi.toml").read_text("utf-8"))
        version = tag.removeprefix("v")
        assert manifest["pypi-dependencies"] == {"waterlagen": f"=={version}"}
        assert "pcraster" in manifest["dependencies"]
        assert (
            not {"pytest", "ruff", "ipykernel", "mkdocs"}
            & manifest["dependencies"].keys()
        )
        assert set(manifest["tasks"]) == {
            "controleer",
            "run-maken",
            "autos",
            "inwoners",
            "afwateringseenheden",
            "bovenstrooms",
            "afvoerkaart",
            "waterverdeling",
            "import-wateraanvoersysteem",
            "afvoerkaart-leveren",
            "functioneel_landgebruik",
            "dem",
        }
        (cwd / "pixi.lock").write_text(public_lock(version))
        (cwd / "unexpected.log").write_text("never-copy-me")

    monkeypatch.setattr(builder.subprocess, "run", fake_lock)
    archive_path = builder.build_bundle(tag, tmp_path / "output", repository)
    assert len(calls) == 1
    assert "--no-config" in calls[0]
    assert archive_path.name == "waterlagen-productie.zip"
    with ZipFile(archive_path) as archive:
        members = set(archive.namelist())
        assert members == {
            "pixi.toml",
            "pixi.lock",
            "README.md",
            "LICENSE",
            ".datastore",
            "productiepakket.json",
            *builder.UPDATER_FILES,
            *builder.RUNSCRIPT_FILES,
            *(f"scripts/{name}" for name in builder.PRODUCTION_SCRIPTS),
        }
        # The installed Runmaker needs the analysis view and its imports.
        assert {
            "tools/runscript_maken/_qgis_project_writer.py",
            "tools/runscript_maken/analysis_console.py",
            "tools/runscript_maken/qgis_project.py",
            "tools/runscript_maken/upstream_cli.py",
            "tools/runscript_maken/upstream_files.py",
            "tools/runscript_maken/upstream_map.py",
            "tools/runscript_maken/web/classification_options.js",
            "tools/runscript_maken/web/file_icon.js",
            "tools/runscript_maken/web/upstream.css",
            "tools/runscript_maken/web/upstream.html",
            "tools/runscript_maken/web/upstream.js",
            "tools/runscript_maken/web/workspace_tabs.js",
        } <= members
        template = "docs/reference/voorbeelden/brandlagen.toml"
        assert archive.read(template) == (repository / template).read_bytes()
        assert archive.read(".datastore") == b"DATA_DIR=./data\n"
        metadata = json.loads(archive.read("productiepakket.json"))
        assert metadata["version"] == tag.removeprefix("v")
        assert set(metadata["files"]) == members - {
            ".datastore",
            "productiepakket.json",
        }
        for name, digest in metadata["files"].items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == digest
        assert archive.getinfo("code_bijwerken.sh").external_attr >> 16 & 0o111
        for name in builder.PRODUCTION_SCRIPTS:
            assert (
                archive.read(f"scripts/{name}")
                == (repository / "scripts" / name).read_bytes()
            )
        readme = archive.read("README.md").decode()
        assert "@VERSION@" not in readme
        assert tag.removeprefix("v") in readme
        manifest = tomllib.loads(archive.read("pixi.toml").decode())
        assert (
            manifest["tasks"]["bovenstrooms"]
            == "python -m tools.runscript_maken.upstream_cli"
        )
        for task in manifest["tasks"].values():
            command = task if isinstance(task, str) else task.get("cmd", "")
            for script in re.findall(r"\./(scripts/\S+\.py)", command):
                assert script in members
        for name in archive.namelist():
            content = archive.read(name)
            assert b"never-copy-me" not in content
            assert str(repository).encode() not in content

        unpacked = tmp_path / "unpacked"
        archive.extractall(unpacked)
    # De starter moet alle modules in de ZIP vinden, zonder de checkout op sys.path.
    result = real_run(
        [sys.executable, "-I", str(unpacked / "tools/runscript_maken.py"), "--help"],
        cwd=unpacked,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--area-file" in result.stdout
    for task_name in (
        "afvoerkaart",
        "waterverdeling",
        "import-wateraanvoersysteem",
        "afvoerkaart-leveren",
    ):
        task = shlex.split(manifest["tasks"][task_name])
        result = real_run(
            [sys.executable, *task[1:], "--help"],
            cwd=unpacked,
            env={**os.environ, "PYTHONPATH": str(REPOSITORY / "src")},
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, (task_name, result.stderr)
    task = shlex.split(manifest["tasks"]["bovenstrooms"])
    result = real_run(
        [sys.executable, *task[1:], "--help"],
        cwd=unpacked,
        env={**os.environ, "PYTHONPATH": str(REPOSITORY / "src")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--bestaande-run" in result.stdout
    assert "--qgis-project" in result.stdout
    result = real_run(
        [
            sys.executable,
            "-I",
            str(archive_path.parent / "waterlagen-updater.py"),
            "--help",
        ],
        cwd=unpacked,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--project-dir" in result.stdout
    # dem_preview wordt pas bij de DEM-toelichting geïmporteerd, niet door --help.
    result = real_run(
        [
            sys.executable,
            "-I",
            "-c",
            "import sys; from pathlib import Path; "
            "sys.path.insert(0, str(Path('tools').resolve())); "
            "import runscript_maken.dem_preview",
        ],
        cwd=unpacked,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("tag", ["../2026.9.0", "2026.9.0/secret", "$(secret)", "main"])
def test_rejects_invalid_release_tag(tmp_path, tag):
    with pytest.raises(ValueError, match="version scheme"):
        builder.build_bundle(tag, tmp_path / "output")
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize(
    "reference",
    [
        "file:///private/waterlagen.whl",
        "../waterlagen",
        "https://token@files.pythonhosted.org/waterlagen.whl",
        "https://private.example.org/waterlagen.whl",
        "https://conda.anaconda.org/private/package.conda",
    ],
)
def test_rejects_non_public_lock_references(tmp_path, reference):
    lock_path = tmp_path / "pixi.lock"
    lock_path.write_text(f"- pypi: {reference}\n")
    with pytest.raises(ValueError):
        builder.validate_lock(lock_path, "2026.9.0rc1")


def test_rejects_wrong_locked_waterlagen_version(tmp_path):
    lock_path = tmp_path / "pixi.lock"
    lock_path.write_text(public_lock("2026.2.1"))
    with pytest.raises(ValueError, match="differs"):
        builder.validate_lock(lock_path, "2026.9.0rc1")


def test_failed_lock_does_not_replace_existing_asset(tmp_path, monkeypatch):
    target = tmp_path / "waterlagen-productie.zip"
    target.write_bytes(b"previous valid asset")
    standalone = tmp_path / "waterlagen-updater.py"
    standalone.write_bytes(b"previous valid updater")

    def fail_lock(*args, **kwargs):
        raise subprocess.CalledProcessError(1, ["pixi", "lock"])

    monkeypatch.setattr(builder.subprocess, "run", fail_lock)
    with pytest.raises(subprocess.CalledProcessError):
        builder.build_bundle("2026.9.0rc1", tmp_path)
    assert target.read_bytes() == b"previous valid asset"
    assert standalone.read_bytes() == b"previous valid updater"


@pytest.mark.parametrize("existing", [False, True])
def test_failed_artifact_replacement_keeps_the_previous_pair(
    tmp_path, monkeypatch, existing
):
    archive = tmp_path / "waterlagen-productie.zip"
    standalone = tmp_path / "waterlagen-updater.py"
    if existing:
        archive.write_bytes(b"previous package")
        standalone.write_bytes(b"previous updater")

    def local_lock(command, *, cwd, check):
        (cwd / "pixi.lock").write_text(public_lock("2026.11.1"))

    original_replace = Path.replace

    def fail_updater_replacement(source, target):
        if Path(target) == standalone:
            raise PermissionError("updater destination locked")
        return original_replace(source, target)

    monkeypatch.setattr(builder.subprocess, "run", local_lock)
    monkeypatch.setattr(Path, "replace", fail_updater_replacement)
    with pytest.raises(PermissionError, match="destination locked"):
        builder.build_bundle("2026.11.1", tmp_path)
    if existing:
        assert archive.read_bytes() == b"previous package"
        assert standalone.read_bytes() == b"previous updater"
    else:
        assert not archive.exists()
        assert not standalone.exists()


def test_compiled_runmaker_is_the_host_in_the_bundle(tmp_path, monkeypatch):
    def local_lock(command, *, cwd, check):
        (cwd / "pixi.lock").write_text(public_lock("2026.11.1"))

    monkeypatch.setattr(builder.subprocess, "run", local_lock)
    host = tmp_path / "compiled-runmaker.exe"
    host.write_bytes(b"clean build")
    archive_path = builder.build_bundle(
        "2026.11.1", tmp_path / "bundle", runmaker_exe=host
    )
    with ZipFile(archive_path) as archive:
        assert archive.read(builder.RUNMAKER_EXE) == host.read_bytes()
        metadata = json.loads(archive.read("productiepakket.json"))
        assert (
            metadata["files"][builder.RUNMAKER_EXE]
            == hashlib.sha256(host.read_bytes()).hexdigest()
        )
