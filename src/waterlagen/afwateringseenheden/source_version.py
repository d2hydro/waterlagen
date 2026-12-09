"""Identificeer de gebruikte Waterlagen-broncode, ook bij lokale wijzigingen."""

import subprocess
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import waterlagen

from .distribution_archive import manifest_hash

NEW_SOURCE_MODULES = {
    "afwateringseenheden/discharge_input.py",
    "afwateringseenheden/distribution_archive.py",
    "afwateringseenheden/loop_routing.py",
    "afwateringseenheden/management_input.py",
    "afwateringseenheden/management_link.py",
    "afwateringseenheden/management_migration.py",
    "afwateringseenheden/source_version.py",
    "afwateringseenheden/water_distribution.py",
    "import_water_supply_source.py",
}
NEW_LAUNCHER_MODULES = {
    "_discharge_project_selection.py",
    "_discharge_project_layers.py",
    "_discharge_project_findings.py",
    "_discharge_project_styles.py",
    "_discharge_project_writer.py",
    "discharge_project_data.py",
    "distribution_cli.py",
}
CONFIG_FILES = ("pixi.toml", "pixi.lock", "pyproject.toml")


@dataclass(frozen=True)
class SourceVersion:
    """Bewaar de herkomst en manifeste inhoud van de werkelijk gebruikte bronbestanden."""

    metadata: dict
    contents: dict[str, bytes]

    def archive(self, path: Path) -> None:
        """Bewaar de bronbestanden voor herhaling van een lokale rekenversie."""
        with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
            for filename, contents in self.contents.items():
                archive.writestr(filename, contents)


def _git(location: Path, *command: str) -> str | None:
    try:
        process = subprocess.run(
            ["git", "-C", str(location), *command],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if process.returncode:
        return None
    return process.stdout.decode("utf-8", errors="surrogateescape").rstrip("\r\n")


def _checkout(root: Path) -> dict[str, str | bool | None]:
    commit = (
        _git(root, "rev-parse", "--verify", "HEAD")
        if (root / ".git").exists()
        else None
    )
    status = _git(root, "status", "--porcelain") if commit else None
    return {"git_commit": commit, "dirty": None if status is None else bool(status)}


def _tracked(root: Path) -> set[str]:
    return set((_git(root, "ls-files", "-z", "--cached") or "").split("\0"))


def capture_source_version(launcher: Path) -> SourceVersion:
    """Hash de actieve pakketbron, afvoerkaartlauncher en relevante projectconfiguratie."""
    package = Path(waterlagen.__file__).resolve().parent
    package_root = package.parent.parent
    repo = launcher.resolve().parents[2]
    package_git = (
        _checkout(package_root)
        if package.parent.name == "src"
        else {"git_commit": None, "dirty": None}
    )
    launcher_git = package_git if package_root == repo else _checkout(repo)

    sources = {}
    if package_git["git_commit"]:
        packaged = {
            name.removeprefix("src/waterlagen/")
            for name in _tracked(package_root)
            if name.startswith("src/waterlagen/") and name.endswith(".py")
        }
        packaged.update(
            name for name in NEW_SOURCE_MODULES if (package / name).is_file()
        )
    else:
        packaged = {
            item.relative_to(package).as_posix() for item in package.rglob("*.py")
        }
    for name in packaged:
        sources[f"src/waterlagen/{name}"] = package / name
    module_paths = package.parent / "waterlagen_paths.py"
    if module_paths.is_file() or package_git["git_commit"]:
        sources["src/waterlagen_paths.py"] = module_paths

    if launcher_git["git_commit"]:
        launcher_files = {
            name
            for name in _tracked(repo)
            if name.startswith("tools/runscript_maken/") and name.endswith(".py")
        }
        launcher_files.add(launcher.relative_to(repo).as_posix())
        launcher_files.update(
            item.relative_to(repo).as_posix()
            for name in NEW_LAUNCHER_MODULES
            if (item := launcher.parent / name).is_file()
        )
    else:
        launcher_files = {
            item.relative_to(repo).as_posix() for item in launcher.parent.glob("*.py")
        }
    for name in launcher_files:
        sources[name] = repo / name
    for name in CONFIG_FILES:
        if (repo / name).is_file() or launcher_git["git_commit"]:
            sources[name] = repo / name

    manifest = {}
    contents = {}
    for filename, path in sorted(sources.items()):
        root = package if filename.startswith("src/waterlagen/") else repo
        if filename == "src/waterlagen_paths.py":
            root = package.parent
        if not path.resolve().is_relative_to(root):
            raise ValueError(f"Rekenbron verwijst buiten de softwaremap: {path}")
        try:
            content = path.read_bytes()
        except FileNotFoundError:
            manifest[filename] = "DELETED"
        else:
            manifest[filename] = sha256(content).hexdigest()
            contents[filename] = content
    return SourceVersion(
        {
            **package_git,
            "launcher_git": launcher_git,
            "pakketversie": waterlagen.__version__,
            "broncode_sha256": manifest_hash(manifest),
            "bestanden": manifest,
        },
        contents,
    )
