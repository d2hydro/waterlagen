"""Kies en controleer een gepubliceerd WSWO-proefprofiel voor Dordrecht."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile

REPOSITORY = "d2hydro/waterlagen"
VERSION = r"[1-9][0-9]{3}\.(?:[1-9]|1[0-2])\.(?:0|[1-9][0-9]*)(?:rc(?:0|[1-9][0-9]*))?"
TAG = rf"(?:(?:waterlagen|wswo-lagen|afwateringseenheden)-v)?{VERSION}"
BOUNDS = ("101000", "425000", "109000", "430000")
MANIFEST = "production-manifest.json"
TRIAL = "wswo-proefprofiel.zip"
TESTED = "production-tested.json"
BUNDLE = "wswo-productie.zip"


def _read(url: str) -> bytes:
    with urlopen(url, timeout=30) as response:
        return response.read()


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def get_profile(tag: str) -> tuple[dict, bytes, bytes]:
    """Controleer de releasetag, het officiële proefprofiel en de exacte pins."""
    if not re.fullmatch(TAG, tag):
        raise ValueError(f"Ongeldige releasetag: {tag}")
    info = json.loads(
        _read(f"https://api.github.com/repos/{REPOSITORY}/releases/tags/{tag}")
    )
    if info["tag_name"] != tag or info["draft"]:
        raise ValueError(f"Release {tag} is ongeschikt voor de proef")
    assets = {
        asset["name"]: asset for asset in info["assets"] if asset["state"] == "uploaded"
    }
    base = f"https://github.com/{REPOSITORY}/releases/download/{tag}"

    def download(name: str, expected: str | None = None) -> bytes:
        if name not in assets:
            raise ValueError(f"Release {tag} bevat geen {name}")
        content = _read(f"{base}/{name}")
        digest = assets[name].get("digest")
        if (digest is not None and digest != "sha256:" + _digest(content)) or (
            expected is not None and _digest(content) != expected
        ):
            raise ValueError(f"Bestandscontrole mislukt voor {name}")
        return content

    if TRIAL in assets:
        tested = json.loads(download(TESTED))
        if tested["release_tag"] != tag or not tested["trial_sha256"]:
            raise ValueError(f"Geen getoetst WSWO-proefprofiel voor {tag}")
        content = download(TRIAL, tested["trial_sha256"])
        expected = {"release_tag": tag}
    elif not info["prerelease"]:
        manifest = json.loads(download(MANIFEST))
        if manifest["release_tag"] != tag:
            raise ValueError(f"Productiemanifest wijkt af voor {tag}")
        expected = manifest.get("products", {}).get("wswo", manifest)
        content = download(BUNDLE, manifest["assets"][BUNDLE])
    else:
        raise ValueError(f"Geen getoetste WSWO-combinatie met lock voor {tag}")

    with ZipFile(BytesIO(content)) as archive:
        profile = archive.read("pixi.toml")
        lock = archive.read("pixi.lock")
        metadata = json.loads(archive.read("productiepakket.json"))
    if (
        any(
            metadata[key] != expected[key]
            for key in ("release_tag", "commit", "versions", "lock_sha256")
            if key in expected
        )
        or metadata["product"] != "wswo"
        or _digest(lock) != metadata["lock_sha256"]
    ):
        raise ValueError("Het profiel en de lock wijken af van de WSWO-release")
    if "files" in metadata and _digest(profile) != metadata["files"]["pixi.toml"]:
        raise ValueError("Het Pixi-profiel wijkt af van de WSWO-release")
    manifest = tomllib.loads(profile.decode())
    from_features = (
        manifest.get("feature", {}).get("wswo", {}).get("pypi-dependencies", {})
    )
    pins = manifest["pypi-dependencies"] | from_features
    for package in ("waterlagen", "wswo-lagen"):
        version = metadata["versions"][package]
        if (
            not re.fullmatch(VERSION, version)
            or pins.get(package) != f"=={version}"
            or ("rc" not in tag and "rc" in version)
        ):
            raise ValueError(f"Geen exacte publicatiepin voor {package}")
    if not lock.strip():
        raise ValueError("Lege WSWO-lock")
    state = {
        "tag": tag,
        "release_id": info["id"],
        "profile_sha256": _digest(profile),
        "lock_sha256": _digest(lock),
        "versions": metadata["versions"],
    }
    return state, profile, lock


def prepare_profile(tag: str, directory: Path) -> Path:
    """Bewaar exact één combinatie per tag en controleer hervattingen."""
    state, profile, lock = get_profile(tag)
    project = (directory / tag).resolve()
    project.mkdir(parents=True, exist_ok=True)
    marker = project / ".wswo-proef-selectie.json"
    if marker.is_file() and json.loads(marker.read_bytes()) != state:
        raise ValueError(f"De vastgelegde combinatie voor {tag} is gewijzigd")
    for name, content in (
        ("pixi.toml", profile),
        ("pixi.lock", lock),
        (marker.name, json.dumps(state, sort_keys=True).encode()),
    ):
        target = project / name
        if target.is_file() and target.read_bytes() == content:
            continue
        if marker.is_file():
            raise ValueError(
                f"Vastgelegd proefbestand ontbreekt of is gewijzigd: {target}"
            )
        with NamedTemporaryFile(dir=project, delete=False) as file:
            temporary = Path(file.name)
            file.write(content)
        try:
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    return project / "pixi.toml"


def run_trial(tag: str, directory: Path) -> int:
    profile = prepare_profile(tag, directory)
    pixi = shutil.which("pixi")
    if pixi is None:
        raise FileNotFoundError("Pixi ontbreekt op PATH")
    environment = os.environ.copy()
    prefix = environment.get("CONDA_PREFIX")
    if prefix:
        root = Path(prefix).resolve()
        environment["PATH"] = os.pathsep.join(
            name
            for name in environment["PATH"].split(os.pathsep)
            if not Path(name).resolve().is_relative_to(root)
        )
    for name in tuple(environment):
        if name.startswith(
            ("CONDA_", "PIXI_PROJECT_", "PIXI_WORKSPACE_", "PIXI_ENVIRONMENT_")
        ) or name in {
            "PIXI_IN_SHELL",
            "GDAL_DATA",
            "GDAL_DRIVER_PATH",
            "PROJ_DATA",
            "PROJ_LIB",
            "SSL_CERT_DIR",
            "SSL_CERT_FILE",
            "PYTHONHOME",
            "PYTHONPATH",
        }:
            environment.pop(name, None)
    return subprocess.call(
        [
            pixi,
            "run",
            "--locked",
            "--manifest-path",
            str(profile),
            "--environment",
            "wswo",
            "python",
            "-I",
            str(Path(__file__).with_name("proefproductie.py")),
            "--profile",
            str(profile),
            "--bounds",
            *BOUNDS,
            "--run-id",
            trial_run_id(tag),
        ],
        env=environment,
    )


def trial_run_id(tag: str) -> str:
    return f"wswo-dordrecht-{tag.replace('.', '-')}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", nargs="?")
    args = parser.parse_args()
    try:
        tag = args.tag or input("Welke GitHub-releasetag wil je testen? ").strip()
        return run_trial(tag, Path(__file__).with_name(".trial"))
    except (OSError, EOFError, ValueError, KeyError, BadZipFile) as error:
        print(f"Proefproductie kan niet starten: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
