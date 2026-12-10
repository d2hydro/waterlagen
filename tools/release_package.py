"""Build and verify only the distribution selected by a package release tag."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from contextlib import ExitStack
from email.parser import BytesParser
from email.utils import getaddresses
from pathlib import Path
from zipfile import ZipFile

from tools.release_metadata import (
    PACKAGES,
    ROOT,
    VERSION,
    is_prerelease,
    replace_toml_value,
)
from tools.update_citations import validate_citation


def select_package(tag: str, repository: Path = ROOT) -> tuple[str, str]:
    """Select the tagged package and check the production pin for stable tags."""
    match = re.fullmatch(rf"({'|'.join(PACKAGES)})-v({VERSION})", tag)
    if match is None:
        raise ValueError("Use a package tag, for example wswo-lagen-v0.1.0")
    package, version = match.groups()
    if is_prerelease(version):
        return package, version
    spec = tomllib.loads((repository / "production/versions.toml").read_text("utf-8"))
    if spec["packages"][package] != version:
        raise ValueError("Release tag differs from the production package pin")
    project = tomllib.loads(
        (repository / "packages" / package / "pyproject.toml").read_text("utf-8")
    )
    if package != "waterlagen" and project["project"]["version"] != version:
        raise ValueError("Release tag differs from the package version")
    return package, version


def verify_distributions(
    directory: Path,
    package: str,
    version: str,
    *,
    publication: bool = False,
    repository: Path = ROOT,
) -> None:
    """Check selection, versions, package boundaries and canonical license bytes."""
    normalized = package.replace("-", "_")
    expected = {
        f"{normalized}-{version}-py3-none-any.whl",
        f"{normalized}-{version}.tar.gz",
    }
    if {path.name for path in directory.iterdir()} != expected:
        raise ValueError(
            "Publication directory must contain only the selected wheel and sdist"
        )
    license_bytes = (repository / "packages" / package / "LICENSE").read_bytes()
    package_dir = repository / "packages" / package
    project = tomllib.loads((package_dir / "pyproject.toml").read_text("utf-8"))[
        "project"
    ]
    readme = (
        (package_dir / project["readme"])
        .read_text("utf-8")
        .replace("\r\n", "\n")
        .rstrip("\n")
    )
    validate_citation(package_dir, version)
    citation = (package_dir / "CITATION.cff").read_bytes()
    if publication:
        if (
            b"Ontwikkelaars Waterlagen" in license_bytes
            or b"Copyright (c)" not in license_bytes
        ):
            raise ValueError(
                "Publication blocked: confirm package copyright in #131 first"
            )
    for path in directory.iterdir():
        if path.suffix == ".whl":
            with ZipFile(path) as archive:
                contents = {
                    name: archive.read(name)
                    for name in archive.namelist()
                    if not name.endswith("/")
                }
            metadata = next(
                value
                for name, value in contents.items()
                if name.endswith(".dist-info/METADATA")
            )
        else:
            with tarfile.open(path) as archive:
                contents = {
                    member.name: archive.extractfile(member).read()
                    for member in archive.getmembers()
                    if member.isfile()
                }
            metadata = next(
                value for name, value in contents.items() if name.endswith("/PKG-INFO")
            )
        licenses = [
            value for name, value in contents.items() if Path(name).name == "LICENSE"
        ]
        if not licenses or any(value != license_bytes for value in licenses):
            raise ValueError(f"Missing canonical license in {path.name}")
        info = BytesParser().parsebytes(metadata)
        if info["Name"] != package or info["Version"] != version:
            raise ValueError(f"Wrong distribution identity in {path.name}")
        description = re.split(rb"\r?\n\r?\n", metadata, maxsplit=1)[1].decode("utf-8")
        if description.replace("\r\n", "\n").rstrip("\n") != readme:
            raise ValueError(
                f"Distribution description differs from the canonical README in {path.name}"
            )
        expected_names = [
            author["name"] for author in project["authors"] if "email" not in author
        ]
        actual_names = [
            name.strip()
            for header in info.get_all("Author", [])
            for name in header.split(",")
        ]
        expected_emails = [
            (author["name"], author["email"])
            for author in project["authors"]
            if "email" in author
        ]
        if (
            actual_names != expected_names
            or getaddresses(info.get_all("Author-email", [])) != expected_emails
        ):
            raise ValueError(
                f"Distribution authors differ from package metadata in {path.name}"
            )
        if path.suffix != ".whl":
            sdist_readme = contents.get(f"{normalized}-{version}/{project['readme']}")
            if (
                sdist_readme is None
                or sdist_readme.decode("utf-8").replace("\r\n", "\n").rstrip("\n")
                != readme
            ):
                raise ValueError(
                    "Source distribution must contain the canonical README"
                )
        citation_name = (
            f"{normalized}/CITATION.cff"
            if path.suffix == ".whl"
            else f"{normalized}-{version}/CITATION.cff"
        )
        if contents.get(citation_name) != citation:
            raise ValueError(
                f"Distribution citation differs from the tag source in {path.name}"
            )
        if any("runscript_maken" in name or "Runmaker" in name for name in contents):
            raise ValueError("Runmaker must remain outside Python distributions")
        other_packages = {
            name.replace("-", "_") for name in PACKAGES if name != package
        }
        if any(
            any(part in other_packages for part in Path(name).parts)
            for name in contents
        ):
            raise ValueError("Another package leaked into the distribution")


def build_distribution(
    tag: str, output: Path, *, publication: bool = False, isolation: bool = True
) -> None:
    """Build the selected package, never its sibling packages."""
    package, version = select_package(tag, repository=ROOT)
    prerelease = is_prerelease(version)
    # Validate the tag's source without rewriting it, also on a later-year rebuild.
    validate_citation(ROOT / "packages" / package, version)
    if (
        publication
        and not prerelease
        and re.fullmatch(r"\d+\.\d+\.\d+(?:\.post\d+)?", version) is None
    ):
        raise ValueError("Publish a stable version, release candidate or dev release")
    if output.exists() and any(output.iterdir()):
        raise ValueError("Use an empty publication directory")
    environment = os.environ.copy()
    package_dir = ROOT / "packages" / package
    with ExitStack() as stack:
        if package == "waterlagen":
            environment["SETUPTOOLS_SCM_PRETEND_VERSION"] = version
        elif prerelease:
            # Hatchling reads the static version. Apply the tag version in a build copy.
            build_dir = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            package_dir = shutil.copytree(
                package_dir,
                build_dir / package,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            project = package_dir / "pyproject.toml"
            project.write_text(
                replace_toml_value(
                    project.read_text("utf-8"), "project", "version", version
                ),
                encoding="utf-8",
            )
        subprocess.run(
            [
                sys.executable,
                "-m",
                "build",
                str(package_dir),
                "--outdir",
                str(output.resolve()),
                *([] if isolation else ["--no-isolation"]),
            ],
            env=environment,
            check=True,
        )
    verify_distributions(
        output, package, version, publication=publication, repository=ROOT
    )
    print(json.dumps({"package": package, "version": version, "tag": tag}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--output-dir", type=Path, default=Path("dist/package"))
    parser.add_argument(
        "--publication", action="store_true", help="Require #131 copyright approval"
    )
    parser.add_argument(
        "--no-isolation",
        action="store_true",
        help="Use preinstalled build tools for offline rehearsals",
    )
    args = parser.parse_args()
    build_distribution(
        args.tag,
        args.output_dir,
        publication=args.publication,
        isolation=not args.no_isolation,
    )


if __name__ == "__main__":
    main()
