"""Check the tested Waterlagen versions of each independently released product."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from email.parser import BytesParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen
from zipfile import ZipFile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from tools.release_metadata import (
    RC_CALVER,
    RELEASE_VERSION,
    ROOT,
    STABLE_CALVER,
    select_package,
)
from tools.verify_pypi_release import PyPIFile

PRODUCT_ENVIRONMENTS = {
    "wswo-lagen": "wswo",
    "afwateringseenheden": "afwateringseenheden",
}


def _project_releases(package: str) -> dict[str, list[PyPIFile]]:
    try:
        with urlopen(f"https://pypi.org/pypi/{package}/json", timeout=30) as response:
            return json.load(response)["releases"]
    except HTTPError as error:
        if error.code == 404:
            return {}
        raise


def _stable_releases(package: str) -> dict[str, list[PyPIFile]]:
    releases = {}
    for version, files in _project_releases(package).items():
        if re.fullmatch(STABLE_CALVER, version):
            if files:
                releases[version] = files
    return releases


def published_versions(package: str) -> set[str]:
    """Find stable CalVer releases with a non-yanked wheel."""
    return {
        version
        for version, files in _stable_releases(package).items()
        if any(
            file["packagetype"] == "bdist_wheel" and not file["yanked"]
            for file in files
        )
    }


def waterlagen_requirement(requirements: list[str]) -> Requirement | None:
    """Find the single unconditional Waterlagen requirement."""
    parsed = [Requirement(text) for text in requirements]
    dependencies = [
        requirement
        for requirement in parsed
        if canonicalize_name(requirement.name) == "waterlagen"
    ]
    if len(dependencies) != 1:
        return None
    dependency = dependencies[0]
    if dependency.marker is not None or dependency.url is not None or dependency.extras:
        return None
    return dependency


def waterlagen_band(dependency: Requirement | None) -> tuple[Version, Version] | None:
    """Read the inclusive stable Waterlagen bounds, when present."""
    if dependency is None:
        return None
    specifiers = {
        specifier.operator: specifier.version for specifier in dependency.specifier
    }
    if (
        len(dependency.specifier) != 2
        or specifiers.keys() != {">=", "<="}
        or any(
            re.fullmatch(STABLE_CALVER, version) is None
            for version in specifiers.values()
        )
    ):
        return None
    lower, upper = Version(specifiers[">="]), Version(specifiers["<="])
    return (lower, upper) if lower <= upper else None


def published_waterlagen_band(
    package: str, package_version: str
) -> tuple[Version, Version] | None:
    """Read the tested Waterlagen bounds from the exact published PyPI release."""
    with urlopen(
        f"https://pypi.org/pypi/{package}/{package_version}/json", timeout=30
    ) as response:
        info = json.load(response)["info"]
    if canonicalize_name(info["name"]) != package or info["version"] != package_version:
        raise ValueError(f"PyPI metadata does not match {package} {package_version}")
    return waterlagen_band(waterlagen_requirement(info["requires_dist"] or []))


def supports_waterlagen(
    package: str, package_version: str, waterlagen_version: str
) -> bool:
    """Check if a published consumer declares support for a Waterlagen version."""
    band = published_waterlagen_band(package, package_version)
    return bool(
        band
        and re.fullmatch(STABLE_CALVER, waterlagen_version)
        and band[0] <= Version(waterlagen_version) <= band[1]
    )


def _report_waterlagen_compatibility(version: str) -> None:
    for package in PRODUCT_ENVIRONMENTS:
        try:
            latest = max(published_versions(package), key=Version, default=None)
            if latest is None:
                print(f"{package}: no stable wheel on PyPI yet")
                continue
            supports = supports_waterlagen(package, latest, version)
            result = (
                "declares support for" if supports else "does not declare support for"
            )
            print(f"{package} {latest} {result} Waterlagen {version}")
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"{package}: compatibility could not be determined ({error})")


def _check_waterlagen_release_order(version: str) -> None:
    if re.fullmatch(STABLE_CALVER, version) is None:
        return
    published = _stable_releases("waterlagen")
    newest = max(published, key=Version, default=None)
    if newest is None or version in published or Version(version) > Version(newest):
        return
    for package in PRODUCT_ENVIRONMENTS:
        releases = _project_releases(package)
        for product_version, files in releases.items():
            if (
                files
                and re.fullmatch(RELEASE_VERSION, product_version)
                and supports_waterlagen(package, product_version, version)
            ):
                raise ValueError(
                    f"New Waterlagen {version} falls inside the already tested band of "
                    f"{package} {product_version}"
                )


def _wheel_name(package: str, version: str) -> str:
    return f"{package.replace('-', '_')}-{version}-py3-none-any.whl"


def _candidate_requirement(
    wheel: Path, package: str, version: str
) -> Requirement | None:
    with ZipFile(wheel) as archive:
        metadata_path = f"{package.replace('-', '_')}-{version}.dist-info/METADATA"
        metadata = BytesParser().parsebytes(archive.read(metadata_path))
    if metadata["Name"] != package or metadata["Version"] != version:
        raise ValueError(f"Candidate metadata does not match {package} {version}")
    return waterlagen_requirement(metadata.get_all("Requires-Dist", []))


def waterlagen_rc(dependency: Requirement | None) -> str | None:
    """Read an exact Waterlagen RC pin, when present."""
    if dependency is not None and len(dependency.specifier) == 1:
        pin = next(iter(dependency.specifier))
        if pin.operator == "==" and re.fullmatch(RC_CALVER, pin.version):
            return pin.version
    return None


def download_waterlagen_wheel(
    version: str, files: list[PyPIFile], directory: Path
) -> Path:
    """Download the Waterlagen wheel and verify its published SHA-256."""
    filename = _wheel_name("waterlagen", version)
    wheel = next((file for file in files if file["filename"] == filename), None)
    if wheel is None:
        raise ValueError(f"Waterlagen {version} has no {filename} on PyPI")
    with urlopen(wheel["url"], timeout=60) as response:
        content = response.read()
    if hashlib.sha256(content).hexdigest() != wheel["digests"]["sha256"]:
        raise ValueError(f"PyPI wheel checksum mismatch: {filename}")
    target = directory / filename
    target.write_bytes(content)
    return target


def _probe_manifest(package: str, wheel: Path, waterlagen: Path) -> str:
    workspace = tomllib.loads((ROOT / "pixi.toml").read_text(encoding="utf-8"))
    environment = PRODUCT_ENVIRONMENTS[package]
    feature = workspace["feature"][f"{environment}-wheel"]
    dependencies = dict(workspace["dependencies"])
    dependencies.update(
        (name, value)
        for name, value in feature["dependencies"].items()
        if name != "pip"
    )
    return (
        "\n".join(
            [
                "[workspace]",
                'name = "waterlagen-compatibility"',
                "channels = " + json.dumps(workspace["workspace"]["channels"]),
                "platforms = " + json.dumps(workspace["workspace"]["platforms"]),
                "",
                "[dependencies]",
                *(
                    f"{name} = {json.dumps(value)}"
                    for name, value in dependencies.items()
                ),
                "",
                "[pypi-dependencies]",
                f"{package} = {{ path = {json.dumps(wheel.name)} }}",
                f"waterlagen = {{ path = {json.dumps(waterlagen.name)} }}",
            ]
        )
        + "\n"
    )


def _probe_product(
    package: str, version: str, waterlagen_version: str, wheel: Path, waterlagen: Path
) -> None:
    if shutil.which("pixi") is None:
        raise FileNotFoundError("Install Pixi before checking Waterlagen compatibility")
    project = wheel.parent
    manifest = project / "pixi.toml"
    manifest.write_text(_probe_manifest(package, wheel, waterlagen), encoding="utf-8")
    environment = os.environ.copy()
    for name in ("PYTHONPATH", "PYTHONHOME", "PIXI_PROJECT_MANIFEST"):
        environment.pop(name, None)
    environment["PYTHONNOUSERSITE"] = "1"
    print(
        f"Checking {package} {version} with Waterlagen {waterlagen_version}", flush=True
    )
    options = ["--manifest-path", str(manifest)]
    subprocess.run(
        ["pixi", "install", *options], cwd=project, env=environment, check=True
    )
    python = ["pixi", "run", "--locked", *options, "python", "-I"]
    expected = {"waterlagen": waterlagen_version, package: version}
    version_check = (
        "from importlib.metadata import version; "
        f"expected = {expected!r}; "
        "actual = {name: version(name) for name in expected}; "
        "assert actual == expected, (actual, expected)"
    )
    subprocess.run(
        [*python, "-c", version_check], cwd=project, env=environment, check=True
    )
    subprocess.run(
        [
            *python,
            str(ROOT / "tests/release_product_probe.py"),
            PRODUCT_ENVIRONMENTS[package],
            str(project),
        ],
        cwd=project,
        env=environment,
        check=True,
    )


def check_compatibility(tag: str, artifact_dir: Path) -> None:
    """Advise on Waterlagen releases and require wheel probes for product releases."""
    package, version = select_package(tag)
    if package == "waterlagen":
        _check_waterlagen_release_order(version)
        _report_waterlagen_compatibility(version)
        return

    candidate = artifact_dir / _wheel_name(package, version)
    dependency = _candidate_requirement(candidate, package, version)
    requested_rc = (
        waterlagen_rc(dependency) if re.fullmatch(RC_CALVER, version) else None
    )
    if requested_rc is not None:
        files = _project_releases("waterlagen").get(requested_rc, [])
        wheels = [
            file
            for file in files
            if file["packagetype"] == "bdist_wheel"
            and not file["yanked"]
            and file["filename"] == _wheel_name("waterlagen", requested_rc)
        ]
        if not wheels:
            raise ValueError(
                f"Publish a non-yanked Waterlagen {requested_rc} wheel before {package} {version}"
            )
        tested_releases = {requested_rc: wheels}
    else:
        band = waterlagen_band(dependency)
        if band is None:
            message = (
                f"{candidate.name} needs inclusive stable Waterlagen bounds (>= and <=)"
            )
            if re.fullmatch(RC_CALVER, version):
                message += " or one exact Waterlagen RC pin (==)"
            raise ValueError(message)
        lower, upper = band
        releases = _stable_releases("waterlagen")
        for boundary in sorted({lower, upper}):
            if str(boundary) not in releases:
                raise ValueError(
                    f"Publish stable Waterlagen {boundary} before {package} {version}"
                )
        tested_releases = {
            release: releases[release]
            for release in sorted(releases, key=Version)
            if lower <= Version(release) <= upper
        }

    for waterlagen_version, files in tested_releases.items():
        with tempfile.TemporaryDirectory(prefix="wc-") as temporary:
            project = Path(temporary).resolve() / "probe" / "project"
            project.mkdir(parents=True)
            wheel = Path(shutil.copyfile(candidate, project / candidate.name))
            waterlagen = download_waterlagen_wheel(waterlagen_version, files, project)
            _probe_product(package, version, waterlagen_version, wheel, waterlagen)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-dir", required=True, type=Path)
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    check_compatibility(args.tag, args.artifact_dir)


if __name__ == "__main__":
    main()
