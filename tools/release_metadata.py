"""Share package identifiers and version syntax between release tools."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("waterlagen", "wswo-lagen", "afwateringseenheden")
VERSION = r"\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?"
STABLE_CALVER = r"[1-9][0-9]{3}\.(?:[1-9]|1[0-2])\.(?:0|[1-9][0-9]*)"
RC_CALVER = rf"{STABLE_CALVER}rc(?:0|[1-9][0-9]*)"
RELEASE_VERSION = rf"(?:{RC_CALVER}|{STABLE_CALVER}(?:\.dev(?:0|[1-9][0-9]*))?)"


def select_package(tag: str) -> tuple[str, str]:
    """Return the sole package and canonical CalVer version selected by a tag."""
    match = re.fullmatch(rf"({'|'.join(PACKAGES)})-v({RELEASE_VERSION})", tag)
    if match is None:
        raise ValueError("Use a package CalVer tag, for example wswo-lagen-v2026.12.2")
    return match.group(1), match.group(2)


def distribution_filenames(package: str, version: str) -> set[str]:
    """Return the filenames of the sole wheel and sdist for a package release."""
    distribution = package.replace("-", "_")
    return {
        f"{distribution}-{version}-py3-none-any.whl",
        f"{distribution}-{version}.tar.gz",
    }


def is_prerelease(version: str) -> bool:
    """Recognize release candidates and development releases."""
    return re.fullmatch(r"\d+\.\d+\.\d+(?:rc\d+|\.dev\d+)", version) is not None


def replace_toml_value(text: str, section: str, key: str, value: str) -> str:
    """Replace a TOML string value while preserving surrounding text."""
    pattern = rf"(?ms)(^\[{re.escape(section)}\][^\n]*\n)(.*?)(?=^\[|\Z)"
    match = re.search(pattern, text)
    if match is None:
        raise ValueError(f"Missing TOML section: {section}")
    field = rf"""(?m)^({re.escape(key)}\s*=\s*)(?:"[^"]*"|'[^']*')"""
    content, count = re.subn(field, lambda item: item[1] + f'"{value}"', match[2])
    if count != 1:
        raise ValueError(f"Expected one TOML field: {section}.{key}")
    return text[: match.start(2)] + content + text[match.end(2) :]
