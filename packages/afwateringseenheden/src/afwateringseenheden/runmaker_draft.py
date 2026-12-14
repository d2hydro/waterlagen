"""Herken een Runmaker-concept in de productiemap."""

import re
import tomllib
from hashlib import file_digest
from pathlib import Path

RUN_DISTRIBUTION = "waterverdeling.gpkg"


def is_runmaker_draft(path: Path) -> bool:
    """Geef aan of de map uitsluitend nog invoer van deze conceptbasisrun bevat."""
    if path.is_symlink() or not path.is_dir():
        return False
    try:
        children = list(path.iterdir())
        if any(
            child.is_symlink()
            or not child.is_file()
            or (
                child.name
                not in {"run.toml", ".run.guard", ".run.lock", RUN_DISTRIBUTION}
                and not re.fullmatch(r"gebied-[a-f0-9]{16}\.gpkg", child.name)
            )
            for child in children
        ):
            return False
        with (path / "run.toml").open("rb") as stream:
            form = tomllib.load(stream)
        run = form.get("run")
        production = form.get("production")
        metadata = form.get("metadata", {})
        if not isinstance(metadata, dict):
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
            with package.open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() != distribution.get(
                    "sha256"
                ):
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
