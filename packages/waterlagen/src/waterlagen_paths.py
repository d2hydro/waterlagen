"""Resolve Waterlagen paths before opening a datastore."""

import argparse
import os
from collections.abc import Mapping
from pathlib import Path

from dotenv.variables import parse_variables


def resolve_profile_values(
    values: Mapping[str, str | None],
    defaults: Mapping[str, str | None] | None = None,
) -> dict[str, str | None]:
    """Expand dotenv references using the profile and any supplied defaults."""
    context = dict(defaults or {})
    result: dict[str, str | None] = {}
    for name, value in values.items():
        result[name] = (
            None
            if value is None
            else "".join(atom.resolve(context) for atom in parse_variables(value))
        )
        context[name] = result[name]
    return result


def profile_path(profile: Path, value: str) -> Path:
    """Resolve a configured path relative to its profile."""
    return Path(os.path.abspath(profile.parent / value))


def ahn_tile_directory(sources: Path, version: int, root: Path | None = None) -> Path:
    """Return the legacy tile directory for an AHN generation."""
    if root is not None:
        return root / f"AHN{version}"
    ahn = sources / "ahn"
    if version != 4:
        ahn = ahn / f"ahn{version}"
    return ahn / "dtm_05"


def ahn_generation_directory(sources: Path, version: int, root: Path | None) -> Path:
    """Return the generation root, respecting an existing shared AHN layout."""
    if root is None:
        return sources / "ahn" / f"ahn{version}"
    canonical = root / f"ahn{version}"
    legacy = root / f"AHN{version}"
    return legacy if not canonical.is_dir() and legacy.is_dir() else canonical


def select_datastore() -> None:
    """Selecteer het datastoreprofiel voordat productiemodules worden geimporteerd."""
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--datastore", type=Path)
    options, _ = parser.parse_known_args()
    if options.datastore is not None:
        if not options.datastore.is_file():
            parser.error(f"Datastorebestand ontbreekt: {options.datastore}")
        os.environ["WATERLAGEN_DATASTORE"] = str(options.datastore.resolve())
