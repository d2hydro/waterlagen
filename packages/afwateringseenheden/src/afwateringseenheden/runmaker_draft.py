"""Herken een Runmaker-concept in de productiemap."""

import re
import tomllib
from pathlib import Path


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
                child.name not in {"run.toml", ".run.guard", ".run.lock"}
                and not re.fullmatch(r"gebied-[a-f0-9]{16}\.gpkg", child.name)
            )
            for child in children
        ):
            return False
        with (path / "run.toml").open("rb") as stream:
            form = tomllib.load(stream)
        run = form.get("run")
        production = form.get("production")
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
