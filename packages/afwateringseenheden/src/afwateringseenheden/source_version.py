"""Identificeer de gebruikte Waterlagen-broncode, ook bij lokale wijzigingen."""

import subprocess
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import waterlagen

from .distribution_archive import manifest_hash

# Include the added product modules before they are first tracked in Git.
NEW_PRODUCT_MODULES = {
    "_discharge_project_findings.py",
    "_discharge_project_layers.py",
    "_discharge_project_selection.py",
    "_discharge_project_styles.py",
    "_discharge_project_writer.py",
    "discharge_cli.py",
    "discharge_delivery.py",
    "discharge_input.py",
    "discharge_project_data.py",
    "discharge_rules.py",
    "discharge_supply.py",
    "distribution_archive.py",
    "distribution_cli.py",
    "import_water_supply.py",
    "import_water_supply_source.py",
    "loop_routing.py",
    "management_input.py",
    "point_rule_labels.py",
    "management_link.py",
    "management_migration.py",
    "omweg_bronnen.py",
    "omwegen.py",
    "scenario_routing.py",
    "source_version.py",
    "specific_discharge.py",
    "vispassages.py",
    "water_distribution.py",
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


def _workspace(source: Path, prefix: Path) -> Path | None:
    for root in source.parents:
        if root / prefix == source and (root / ".git").exists():
            return root
    return None


def _source_files(
    source: Path,
    prefix: Path,
    workspace: Path | None,
    additional: set[str],
) -> dict[str, tuple[Path, Path]]:
    tracked = set()
    if workspace is not None:
        tail = prefix.as_posix() + "/"
        tracked = {
            name.removeprefix(tail)
            for name in _tracked(workspace)
            if name.startswith(tail) and name.endswith(".py")
        }
    if tracked:
        filenames = tracked | {name for name in additional if (source / name).is_file()}
    else:
        filenames = {
            entry.relative_to(source).as_posix() for entry in source.rglob("*.py")
        }
    return {(prefix / name).as_posix(): (source / name, source) for name in filenames}


def capture_source_version(launcher: Path) -> SourceVersion:
    """Hash the active sources of both distributions and the Pixi workspace."""
    launcher = launcher.resolve()
    shared = Path(waterlagen.__file__).resolve().parent
    product = launcher.parent
    shared_prefix = Path("packages/waterlagen/src/waterlagen")
    product_prefix = Path("packages/afwateringseenheden/src/afwateringseenheden")
    shared_root = _workspace(shared, shared_prefix)
    product_root = _workspace(product, product_prefix)
    package_git = (
        _checkout(shared_root) if shared_root else {"git_commit": None, "dirty": None}
    )
    launcher_git = (
        package_git
        if product_root == shared_root
        else _checkout(product_root)
        if product_root
        else {"git_commit": None, "dirty": None}
    )

    sources = _source_files(shared, shared_prefix, shared_root, set())
    sources.update(
        _source_files(product, product_prefix, product_root, NEW_PRODUCT_MODULES)
    )
    for directory, prefix, names in (
        (shared, shared_prefix, ("waterlagen_paths.py", "waterlagen_run_script.py")),
        (product, product_prefix, ("afwateringseenheden_entry.py",)),
    ):
        for name in names:
            parent = directory.parent
            path = parent / name
            if path.is_file():
                sources[(prefix.parent / name).as_posix()] = (path, parent)
    workspace = product_root or shared_root
    if workspace is not None:
        for name in CONFIG_FILES:
            path = workspace / name
            if path.is_file():
                sources[name] = (path, workspace)

    manifest = {}
    contents = {}
    for filename, (path, root) in sorted(sources.items()):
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
