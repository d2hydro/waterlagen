"""Build a production ZIP and standalone updater for a published release."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import tomllib

REPO_ROOT = Path(__file__).resolve().parents[1]
PRODUCTION_SCRIPTS = (
    "_datastore_select.py",
    "afwateringseenheden.py",
    "autos.py",
    "dem.py",
    "functioneel_landgebruik.py",
    "inwoners.py",
)
UPDATER_FILES = ("tools/code_bijwerken.py", "code_bijwerken.bat", "code_bijwerken.sh")
RUNSCRIPT_FILES = (
    "tools/runscript_maken/datastore_window.py",
    "tools/runscript_maken/desktop/LICENSE.txt",
    "tools/runscript_maken/desktop/NOTICE.txt",
    "tools/runscript_maken/desktop/Microsoft.Web.WebView2.Core.dll",
    "tools/runscript_maken/desktop/Microsoft.Web.WebView2.WinForms.dll",
    "tools/runscript_maken/desktop/WebView2Loader.dll",
    "tools/runscript_maken/desktop/Waterlagen.Runmaker.exe",
    "tools/runscript_maken/desktop/Runmaker.cs",
    "tools/runscript_maken/desktop/Runmaker.manifest",
    "tools/runscript_maken/desktop/build.cmd",
    "tools/runscript_maken/web/waterlagen.ico",
    "tools/runscript_maken/web/LUCIDE-LICENSE.txt",
    "tools/runscript_maken/analysis_console.py",
    "tools/runscript_maken/publication.py",
    "tools/runscript_maken/browser_app.py",
    "tools/runscript_maken/dem_preview.py",
    "tools/runscript_maken/ahn_preview.py",
    "tools/runscript_maken/browser_server.py",
    "tools/runscript_maken/map_data.py",
    "tools/runscript_maken/map_tiles.py",
    "tools/runscript_maken/native_dialogs.py",
    "tools/runscript_maken/windows_dataset_dialog.py",
    "tools/runscript_maken/distribution_points.py",
    "tools/runscript_maken/web/distribution_points.js",
    "tools/runscript_maken/upstream_run.py",
    "tools/runscript_maken/discharge_workspace.py",
    "tools/runscript_maken/web/discharge.js",
    "tools/runscript_maken/upstream_cli.py",
    "tools/runscript_maken/upstream_map.py",
    "tools/runscript_maken/web/app.js",
    "tools/runscript_maken/web/publication.js",
    "tools/runscript_maken/web/publication.css",
    "tools/runscript_maken/web/file_icon.js",
    "tools/runscript_maken/web/upstream.css",
    "tools/runscript_maken/web/upstream.html",
    "tools/runscript_maken/web/upstream.js",
    "tools/runscript_maken/web/workspace_tabs.js",
    "tools/runscript_maken/web/appearance.json",
    "tools/runscript_maken/web/D3-LICENSE.txt",
    "tools/runscript_maken/web/d3.min.js",
    "tools/runscript_maken/web/favicon.png",
    "tools/runscript_maken/web/index.html",
    "tools/runscript_maken/drainage_design.py",
    "tools/runscript_maken/drainage_basis_stop.py",
    "tools/runscript_maken/drainage_model_identity.py",
    "tools/runscript_maken/drainage_project.py",
    "tools/runscript_maken/drainage_remove_run.py",
    "tools/runscript_maken/drainage_restart.py",
    "tools/runscript_maken/drainage_result_stamp.py",
    "tools/runscript_maken/drainage_results.py",
    "tools/runscript_maken/drainage_reuse.py",
    "tools/runscript_maken/drainage_runfile.py",
    "tools/runscript_maken/run_execution.py",
    "tools/runscript_maken/drainage_import.py",
    "tools/runscript_maken/drainage_input.py",
    "tools/runscript_maken/web/drainage_design.html",
    "tools/runscript_maken/web/drainage_design.css",
    "tools/runscript_maken/web/drainage_design.js",
    "tools/runscript_maken/web/drainage_actions.js",
    "tools/runscript_maken/web/drainage_points.js",
    "tools/runscript_maken/web/drainage_points.css",
    "tools/runscript_maken/web/style.css",
    "tools/runscript_maken.py",
    "tools/runscript_maken/waterlagen_run_script.py",
    "run-maken.bat",
    "tools/runscript_maken/__init__.py",
    "tools/runscript_maken/script.py",
    "tools/runscript_maken/window.py",
    "tools/runscript_maken/waterlagen.py",
    "tools/runscript_maken/waterlagen_options.py",
    "tools/runscript_maken/waterlagen_runfile.py",
    "tools/runscript_maken/brandlagen.py",
    "docs/icons/logo.png",
    "docs/icons/favicon.png",
)
STANDALONE_UPDATER = "waterlagen-updater.py"
RUNMAKER_EXE = "tools/runscript_maken/desktop/Waterlagen.Runmaker.exe"
LEGACY_TAG_PATTERN = (
    r"^(?:waterlagen-v|v)?"
    r"(?P<version>\d{4}\.\d{1,2}\.\d+(?:(?:a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?)$"
)


def release_version(tag: str, repository: Path) -> str:
    """Parse historical Waterlagen tags used by the legacy production archive."""
    match = re.fullmatch(LEGACY_TAG_PATTERN, tag)
    if match is None:
        raise ValueError(
            f"Release tag does not match the package version scheme: {tag!r}"
        )
    return match.group("version")


def render_manifest(repository: Path, version: str) -> str:
    """Reuse runtime dependency requirements; omit development features and paths."""
    project = tomllib.loads((repository / "pixi.toml").read_text("utf-8"))
    dependencies = dict(project["dependencies"])
    dependencies.update(project["feature"]["afwateringseenheden"]["dependencies"])
    for name, requirement in dependencies.items():
        if not isinstance(requirement, str):
            raise TypeError(f"Production dependency must be a version string: {name}")
    dependency_lines = "\n".join(
        f"{json.dumps(name)} = {json.dumps(requirement)}"
        for name, requirement in dependencies.items()
    )
    template = (repository / "envs" / "pixi.toml.in").read_text("utf-8")
    return (
        template.replace("@VERSION@", version)
        .replace("@DEPENDENCIES@", dependency_lines)
        .replace("@PLATFORMS@", json.dumps(project["workspace"]["platforms"]))
    )


def validate_lock(lock_path: Path, version: str) -> None:
    """Reject local or private package references before distributing the lock."""
    lock_text = lock_path.read_text("utf-8")
    references = re.findall(r"^\s*- (?:conda|pypi): (.+)$", lock_text, re.MULTILINE)
    if not references:
        raise ValueError("Pixi lock contains no package references")
    waterlagen_urls = set()
    for reference in references:
        url = urlsplit(reference)
        if (
            url.scheme != "https"
            or url.hostname not in {"conda.anaconda.org", "files.pythonhosted.org"}
            or url.username is not None
            or url.password is not None
            or url.query
        ):
            raise ValueError(f"Non-public package reference in Pixi lock: {reference}")
        if url.hostname == "conda.anaconda.org" and not url.path.startswith(
            "/conda-forge/"
        ):
            raise ValueError("Only the public conda-forge channel is allowed")
        filename = url.path.rsplit("/", 1)[-1]
        if filename.startswith("waterlagen-"):
            waterlagen_urls.add(reference)
            if not filename.startswith(f"waterlagen-{version}-"):
                raise ValueError("Locked Waterlagen version differs from release tag")
    if not waterlagen_urls:
        raise ValueError("Pixi lock must contain the released Waterlagen wheel")


def build_bundle(
    tag: str,
    output_dir: Path,
    repository: Path = REPO_ROOT,
    *,
    runmaker_exe: Path | None = None,
) -> Path:
    """Create waterlagen-productie.zip with project files at the archive root.

    Also write ``waterlagen-updater.py``, identical to the packaged updater.
    Replace existing artifacts only after locking and validation succeed.
    """
    repository = repository.resolve()
    version = release_version(tag, repository)
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    archive_path = output_dir / "waterlagen-productie.zip"
    updater_path = output_dir / STANDALONE_UPDATER

    with tempfile.TemporaryDirectory(prefix="production-", dir=output_dir) as temporary:
        project_dir = Path(temporary) / "project"
        project_dir.mkdir()
        (project_dir / "scripts").mkdir()
        (project_dir / "pixi.toml").write_text(
            render_manifest(repository, version), encoding="utf-8", newline="\n"
        )
        readme = (repository / "envs" / "README.md").read_text("utf-8")
        (project_dir / "README.md").write_text(
            readme.replace("@VERSION@", version).replace("@TAG@", tag),
            encoding="utf-8",
            newline="\n",
        )
        # Explicit public default; never copy the developer's local .datastore.
        (project_dir / ".datastore").write_text(
            "DATA_DIR=./data\n", encoding="utf-8", newline="\n"
        )
        included = ["pixi.toml", "pixi.lock", ".datastore", "README.md", "LICENSE"]
        copied_files = ["LICENSE", *(f"scripts/{name}" for name in PRODUCTION_SCRIPTS)]
        for relative_path in copied_files:
            source = repository / relative_path
            if source.is_symlink() or not source.resolve().is_relative_to(repository):
                raise ValueError(f"Source must be a repository file: {relative_path}")
            shutil.copyfile(source, project_dir / relative_path)
        included.extend(f"scripts/{name}" for name in PRODUCTION_SCRIPTS)
        for name in (*UPDATER_FILES, *RUNSCRIPT_FILES):
            relative_path = (
                name if name.startswith(("tools/", "docs/")) else f"envs/{name}"
            )
            source = repository / relative_path
            if source.is_symlink() or not source.resolve().is_relative_to(repository):
                raise ValueError(f"Source must be a repository file: {relative_path}")
            target = project_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(
                runmaker_exe if name == RUNMAKER_EXE and runmaker_exe else source,
                target,
            )
        included.extend(UPDATER_FILES)
        included.extend(RUNSCRIPT_FILES)

        # This runs after PyPI publication: no local wheel or editable dependency.
        subprocess.run(
            [
                "pixi",
                "lock",
                "--manifest-path",
                str(project_dir / "pixi.toml"),
                "--no-config",
                "--quiet",
            ],
            cwd=project_dir,
            check=True,
        )
        validate_lock(project_dir / "pixi.lock", version)
        metadata = {
            "version": version,
            "files": {
                name: hashlib.sha256((project_dir / name).read_bytes()).hexdigest()
                for name in included
                if name != ".datastore"
            },
        }
        (project_dir / "productiepakket.json").write_text(
            json.dumps(metadata, indent=2), encoding="utf-8"
        )
        included.append("productiepakket.json")
        # Only allowlisted files enter the archive, including after Pixi has run.
        temporary_zip = Path(temporary) / "bundle.zip"
        with ZipFile(temporary_zip, "w", compression=ZIP_DEFLATED) as archive:
            for relative_path in sorted(included):
                info = ZipInfo(relative_path)
                info.compress_type = ZIP_DEFLATED
                info.external_attr = (
                    0o100755 if relative_path.endswith(".sh") else 0o100644
                ) << 16
                archive.writestr(info, (project_dir / relative_path).read_bytes())
        if runmaker_exe is not None:
            with ZipFile(temporary_zip) as archive:
                if (
                    hashlib.sha256(archive.read(RUNMAKER_EXE)).digest()
                    != hashlib.sha256(runmaker_exe.read_bytes()).digest()
                ):
                    raise ValueError(
                        "The bundled Runmaker differs from the Windows build"
                    )
        temporary_updater = Path(temporary) / STANDALONE_UPDATER
        shutil.copyfile(project_dir / "tools/code_bijwerken.py", temporary_updater)
        # Houd beide releasebestanden bij dezelfde geslaagde pakketopbouw.
        artifacts = {archive_path: temporary_zip, updater_path: temporary_updater}
        previous = {
            target: target.read_bytes() if target.exists() else None
            for target in artifacts
        }
        replaced = []
        try:
            for target, prepared in artifacts.items():
                prepared.replace(target)
                replaced.append(target)
        except OSError:
            for target in reversed(replaced):
                content = previous[target]
                if content is None:
                    target.unlink()
                else:
                    recovery = Path(temporary) / (target.name + ".restore")
                    recovery.write_bytes(content)
                    recovery.replace(target)
            raise
    return archive_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="Published Waterlagen release tag")
    parser.add_argument("--output-dir", type=Path, default=Path("dist"))
    parser.add_argument(
        "--runmaker-exe", type=Path, help="Runmaker host built from the Windows source"
    )
    args = parser.parse_args()
    print(build_bundle(args.tag, args.output_dir, runmaker_exe=args.runmaker_exe))


if __name__ == "__main__":
    main()
