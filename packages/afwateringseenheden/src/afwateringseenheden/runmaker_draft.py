"""Herken een Runmaker-concept in de productiemap."""

import re
from hashlib import file_digest, sha256
from pathlib import Path

import tomllib

from .runmaker_package import package_identity

RUN_DISTRIBUTION = "waterverdeling.gpkg"


def validate_runmaker_revision(path: Path, expected: str) -> None:
    """Controleer onder het productieslot dat de gestarte invoer nog actueel is."""
    config = path / "run.toml"
    if config.is_symlink() or config.resolve() != config:
        raise ValueError(f"Ongeldige verwijzing naar de runinstellingen: {config}")
    with config.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(
                "De opgeslagen run is gewijzigd. Open de run en start opnieuw."
            )


def _export_files(files: dict[str, Path], owner: str | None, folder: Path) -> set[str]:
    """Herken een Runmaker-export waarvan het paar naar dit concept verwijst."""
    allowed: set[str] = set()
    if owner is None:
        return allowed
    for name, script in files.items():
        if script.suffix.casefold() != ".ps1":
            continue
        snapshot = files.get(script.with_suffix(".toml").name)
        if snapshot is None or snapshot.name == "run.toml":
            continue
        try:
            content = snapshot.read_bytes()
            form = tomllib.loads(content.decode("utf-8-sig"))
            binding = form.get("metadata", {})
            if (
                form.get("kind") != "snapshot"
                or binding.get("run_owner") != owner
                or binding.get("run_directory") != str(folder)
                or sha256(content).hexdigest()
                not in script.read_text(encoding="utf-8-sig")
            ):
                continue
            allowed.update((name, snapshot.name))
            distribution = binding.get("waterverdeling", {})
            package = files.get(f"{script.stem}-waterverdeling.gpkg")
            if package and distribution.get("bestand") == package.name:
                expected = distribution.get("sha256")
                if package_identity(package, expected) == expected:
                    allowed.add(package.name)
        except (OSError, ValueError, AttributeError):
            continue
    return allowed


def is_runmaker_draft(path: Path) -> bool:
    """Geef aan of de map uitsluitend nog invoer van deze conceptbasisrun bevat."""
    if path.is_symlink() or not path.is_dir():
        return False
    try:
        children = list(path.iterdir())
        if any(child.is_symlink() or not child.is_file() for child in children):
            return False
        with (path / "run.toml").open("rb") as stream:
            form = tomllib.load(stream)
        run = form.get("run")
        production = form.get("production")
        metadata = form.get("metadata", {})
        if not isinstance(metadata, dict):
            return False
        unexpected = {
            child.name
            for child in children
            if child.name
            not in {"run.toml", ".run.guard", ".run.lock", RUN_DISTRIBUTION}
            and not re.fullmatch(r"gebied-[a-f0-9]{16}\.gpkg", child.name)
        }
        # Alleen hulpbestanden van een daadwerkelijk aanwezige, toegestane bron.
        unexpected = {
            name
            for name in unexpected
            if not (
                re.fullmatch(r".+\.gpkg-(wal|shm|journal)", name)
                and (path / name.rsplit("-", 1)[0]).is_file()
            )
        }
        if unexpected - _export_files(
            {child.name: child for child in children}, metadata.get("run_owner"), path
        ):
            return False
        distribution = metadata.get("waterverdeling")
        package = path / RUN_DISTRIBUTION
        if "waterverdeling" in metadata or package.exists():
            if (
                not isinstance(run, dict)
                or not isinstance(distribution, dict)
                or run.get("source") != package.name
                or distribution.get("bestand") != package.name
            ):
                return False
            expected = distribution.get("sha256")
            if package_identity(package, expected) != expected:
                return False
        return (
            form.get("version") == 1
            and form.get("kind") == "run"
            and isinstance(run, dict)
            and run.get("name") == path.name
            and not run.get("basis")
            and isinstance(production, dict)
            and production.get("run_id") == path.name
            and production.get("layers") == ["afwateringseenheden"]
        )
    except (OSError, ValueError):
        return False
