"""Use the declared Waterlagen dependency in product builds and rehearsals."""

import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from tools.check_waterlagen_compatibility import (
    PRODUCT_ENVIRONMENTS,
    download_waterlagen_wheel,
    waterlagen_band,
    waterlagen_rc,
    waterlagen_requirement,
)
from tools.release_metadata import ROOT
from tools.verify_pypi_release import published_waterlagen_rc


def product_waterlagen_dependency(manifest: str) -> Requirement:
    """Read the product's unconditional Waterlagen dependency."""
    dependencies = tomllib.loads(manifest)["project"]["dependencies"]
    requirement = waterlagen_requirement(dependencies)
    if requirement is None:
        raise ValueError("Expected one unconditional product dependency on Waterlagen")
    return requirement


def replace_waterlagen_dependency(manifest: str, pin: str) -> str:
    """Replace the Waterlagen requirement while preserving the other metadata."""
    product_waterlagen_dependency(manifest)
    dependencies = tomllib.loads(manifest)["project"]["dependencies"]
    requirement = next(
        text
        for text in dependencies
        if canonicalize_name(Requirement(text).name) == "waterlagen"
    )
    pattern = rf"""(?m)^([ \t]*)(["']){re.escape(requirement)}\2(?=[ \t]*,)"""
    updated, count = re.subn(pattern, rf'\g<1>"waterlagen{pin}"', manifest)
    if count != 1:
        raise ValueError("Expected one Waterlagen dependency on a separate line")
    return updated


def build_product_wheels(packages: list[str], directory: Path) -> None:
    """Build product wheels against their published RC or the stable checkout wheel."""
    sources = [ROOT / "packages" / package for package in packages]
    rc_versions = set()
    for source in sources:
        requirement = product_waterlagen_dependency(
            (source / "pyproject.toml").read_text("utf-8")
        )
        rc = waterlagen_rc(requirement)
        if rc is None and waterlagen_band(requirement) is None:
            raise ValueError(
                f"{source.name} needs stable Waterlagen bounds or an RC pin"
            )
        rc_versions.add(rc)
    if len(rc_versions) != 1:
        raise ValueError("Product wheels need the same Waterlagen RC or stable bounds")
    (rc_version,) = rc_versions
    directory.mkdir(parents=True, exist_ok=True)
    if rc_version is None:
        sources.append(ROOT / "packages/waterlagen")
    else:
        files = published_waterlagen_rc(rc_version)
        download_waterlagen_wheel(rc_version, files, directory)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--wheel-dir",
            directory,
            *sources,
        ],
        check=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel-dir", required=True, type=Path)
    parser.add_argument("packages", nargs="+", choices=PRODUCT_ENVIRONMENTS)
    args = parser.parse_args()
    build_product_wheels(args.packages, args.wheel_dir)


if __name__ == "__main__":
    main()
