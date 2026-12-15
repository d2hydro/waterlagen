"""Build and verify one distribution from the frozen package release plan."""

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from email.parser import BytesParser
from email.utils import getaddresses
from pathlib import Path
from zipfile import ZipFile

from tools.release_metadata import (
    PACKAGES,
    ROOT,
    distribution_filenames,
    release_url,
    replace_toml_value,
)
from tools.product_waterlagen import replace_waterlagen_dependency
from tools.update_citations import update_citation, validate_citation


def verify_distributions(
    directory: Path,
    package: str,
    version: str,
    *,
    publication: bool = False,
    repository: Path = ROOT,
    tag: str | None = None,
    waterlagen: str | None = None,
) -> None:
    """Check selection, versions, package boundaries and canonical license bytes."""
    normalized = package.replace("-", "_")
    expected = distribution_filenames(package, version)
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
    validate_citation(package_dir, version, tag=tag)
    citation = (package_dir / "CITATION.cff").read_bytes()
    if publication:
        if (
            b"Ontwikkelaars Waterlagen" in license_bytes
            or b"Copyright (c)" not in license_bytes
        ):
            raise ValueError(
                "Publication blocked: verify the copyright notice in "
                f"packages/{package}/LICENSE"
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
        if tag is not None and f"Release, {release_url(tag)}" not in info.get_all(
            "Project-URL", []
        ):
            raise ValueError(f"Missing GitHub release URL in {path.name}")
        if waterlagen is not None:
            from tools.check_waterlagen_compatibility import waterlagen_requirement

            dependency = waterlagen_requirement(info.get_all("Requires-Dist", []))
            if dependency is None or str(dependency.specifier) != f"=={waterlagen}":
                raise ValueError(f"Wrong Waterlagen pin in {path.name}")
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
            (author.get("name", ""), author["email"])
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
    package: str,
    version: str,
    tag: str,
    output: Path,
    *,
    waterlagen: str | None = None,
    publication: bool = False,
    isolation: bool = True,
    repository: Path | None = None,
    source_date_epoch: str | None = None,
) -> None:
    """Build the package from an isolated copy with its release metadata."""
    if repository is None:
        repository = ROOT
    if output.exists() and any(output.iterdir()):
        raise ValueError("Use an empty publication directory")
    if package not in PACKAGES or (package == "waterlagen") != (waterlagen is None):
        raise ValueError("Specify the selected package and the exact pin for a product")
    package_dir = repository / "packages" / package
    with tempfile.TemporaryDirectory() as temporary:
        build_root = Path(temporary)
        package_dir = shutil.copytree(
            package_dir,
            build_root / "packages" / package,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        update_citation(package_dir, version, int(version[:4]), tag=tag)
        project = package_dir / "pyproject.toml"
        manifest = replace_toml_value(
            project.read_text("utf-8"), "project", "version", version
        ).replace(
            "[project.urls]\n",
            f'[project.urls]\nRelease = "{release_url(tag)}"\n',
            1,
        )
        if waterlagen is not None:
            manifest = replace_waterlagen_dependency(manifest, f"=={waterlagen}")
        project.write_text(manifest, encoding="utf-8")
        environment = None
        if source_date_epoch is not None:
            environment = os.environ | {"SOURCE_DATE_EPOCH": source_date_epoch}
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
            check=True,
            env=environment,
        )
        verify_distributions(
            output,
            package,
            version,
            publication=publication,
            repository=package_dir.parents[1],
            tag=tag,
            waterlagen=waterlagen,
        )
    print(json.dumps({"package": package, "version": version, "tag": tag}))
