"""Check the tested Waterlagen versions of each independently released product."""

import hashlib
import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import urlopen

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from tools.release_metadata import ROOT
from tools.verify_pypi_release import PyPIFile

PRODUCT_ENVIRONMENTS = {
    "wswo-lagen": "wswo",
    "afwateringseenheden": "afwateringseenheden",
}


def project_releases(package: str) -> dict[str, list[PyPIFile]]:
    try:
        with urlopen(f"https://pypi.org/pypi/{package}/json", timeout=30) as response:
            return json.load(response)["releases"]
    except HTTPError as error:
        if error.code == 404:
            return {}
        raise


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


def _wheel_name(package: str, version: str) -> str:
    return f"{package.replace('-', '_')}-{version}-py3-none-any.whl"


def download_waterlagen_wheel(
    version: str, files: list[PyPIFile], directory: Path
) -> Path:
    """Download the Waterlagen wheel and verify its published SHA-256."""
    filename = _wheel_name("waterlagen", version)
    wheel = next(
        (
            file
            for file in files
            if file["filename"] == filename
            and file["packagetype"] == "bdist_wheel"
            and not file["yanked"]
        ),
        None,
    )
    if wheel is None:
        raise ValueError(f"Waterlagen {version} has no {filename} on PyPI")
    address = urlsplit(wheel["url"])
    if address.scheme != "https" or address.netloc != "files.pythonhosted.org":
        raise ValueError(f"Unexpected download host for {filename}")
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
    dependencies.update({"python": "3.13.*", "pandas": "*"})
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


def probe_product(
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
