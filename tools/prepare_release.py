"""Prepare one package version and its citation locally, without Git or publication."""

import argparse
import re
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from tools.release_metadata import PACKAGES, ROOT, VERSION
from tools.update_citations import citation_files


def _current_year() -> int:
    return datetime.now(UTC).year


def _toml_value(text: str, section: str, key: str, value: str) -> str:
    """Replace one existing string value while preserving comments and other sections."""
    pattern = rf"(?ms)(^\[{re.escape(section)}\][^\n]*\n)(.*?)(?=^\[|\Z)"
    match = re.search(pattern, text)
    if match is None:
        raise ValueError(f"Missing TOML section: {section}")
    field = rf"""(?m)^({re.escape(key)}\s*=\s*)(?:"[^"]*"|'[^']*')"""
    content, count = re.subn(field, lambda item: item[1] + f'"{value}"', match[2])
    if count != 1:
        raise ValueError(f"Expected one TOML field: {section}.{key}")
    return text[: match.start(2)] + content + text[match.end(2) :]


def _write_text(path: Path, content: str) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        temporary = Path(handle.name)
        handle.write(content)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def prepare_release(
    package: str, version: str, *, year: int | None = None, repository: Path = ROOT
) -> None:
    """Prepare pins, static product version and citation; preserve a repeated preparation."""
    import yaml

    if package not in PACKAGES or re.fullmatch(VERSION, version) is None:
        raise ValueError("Choose a known package and valid version")
    pins_path = repository / "production/versions.toml"
    pins_text = pins_path.read_text("utf-8")
    pins = tomllib.loads(pins_text)
    package_dir = repository / "packages" / package
    citation = yaml.safe_load((package_dir / "CITATION.cff").read_text("utf-8"))
    if year is None:
        previous_year = citation.get("preferred-citation", {}).get("year")
        if (
            citation.get("version") == version
            and type(previous_year) is int
            and 1000 <= previous_year <= 9999
        ):
            year = previous_year
        else:
            year = _current_year()
    files = citation_files(package_dir, version, year)
    if package != "waterlagen":
        project = package_dir / "pyproject.toml"
        files[project] = _toml_value(
            project.read_text("utf-8"), "project", "version", version
        )
    if pins["packages"][package] != version:
        pins_text = _toml_value(pins_text, "packages", package, version)
        revision = pins["revision"].split(".")
        revision[-1] = str(int(revision[-1]) + 1)
        # Revision is independent of the selected package's version/calendar scheme.
        pins_text, count = re.subn(
            r'(?m)^revision\s*=\s*"[^"]*"',
            'revision = "' + ".".join(revision) + '"',
            pins_text,
        )
        if count != 1:
            raise ValueError("Expected one production revision")
    # Store pins last: a retry can reuse the saved citation year without double bumping.
    files[pins_path] = pins_text
    for path, content in files.items():
        _write_text(path, content)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", choices=PACKAGES)
    parser.add_argument("version")
    parser.add_argument(
        "--year",
        type=int,
        help="Release year; default: existing year for this version, otherwise current UTC year",
    )
    args = parser.parse_args()
    prepare_release(args.package, args.version, year=args.year, repository=ROOT)


if __name__ == "__main__":
    main()
