"""Build each production archive with its own exact pins and Pixi lock."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from time import sleep
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from tools.build_production_bundle import REPO_ROOT, RUNSCRIPT_FILES, UPDATER_FILES
from tools.release_event import file_digest

PRODUCT_PACKAGES = {"wswo": "wswo-lagen", "afwateringseenheden": "afwateringseenheden"}
MANIFEST = "production-manifest.json"
METADATA = "productiepakket.json"
TRIAL_ASSET = "wswo-proefprofiel.zip"
PROFILE_FILES = ("pixi.toml", "pixi.lock")
SUPPORT_FILES = (
    *(name for name in RUNSCRIPT_FILES if name != "run-maken.bat"),
    *UPDATER_FILES,
    "tools/controleer_productie.py",
)


def render_manifest(
    repository: Path,
    product: str,
    versions: dict[str, str],
    wheels: dict[str, str],
    revision: str,
) -> str:
    """Declare one product environment and its shared runtime dependencies."""
    workspace = tomllib.loads((repository / "pixi.toml").read_text("utf-8"))
    dependencies = dict(workspace["dependencies"])
    dependencies.update(
        {"python": "3.13.*", "pandas": "*", "python-dotenv": "*", "pillow": "*"}
    )
    # Match the product wheel environment when resolving the offline archive.
    dependencies.update(
        (name, value)
        for name, value in workspace["feature"][f"{product}-wheel"][
            "dependencies"
        ].items()
        if name != "pip"
    )
    package = PRODUCT_PACKAGES[product]
    pins = [
        f"{name} = {{ path = {json.dumps(wheels[name])} }}"
        if name in wheels
        else f"{name} = {json.dumps('==' + versions[name])}"
        for name in ("waterlagen", package)
    ]
    tasks = {
        "run-maken": "python tools/runscript_maken.py",
        "controleer": "python tools/controleer_productie.py",
    }
    if product == "wswo":
        tasks.update(
            {
                layer: f'python -c "from wswo_lagen_entry import {layer}; {layer}()"'
                for layer in ("functioneel_landgebruik", "dem", "inwoners", "autos")
            }
        )
        tasks.update(
            {
                task: f"python -m wswo_lagen.publicatie_cli {task}"
                for task in ("maak-publicatie", "verifieer-publicatie")
            }
        )
    else:
        tasks.update(
            {
                "afwateringseenheden": 'python -c "from afwateringseenheden_entry import main; main()"',
                "bovenstrooms": 'python -c "from afwateringseenheden.upstream_cli import cli; cli()"',
                **{
                    task: f"python -m afwateringseenheden.{module}"
                    for task, module in (
                        ("afvoerkaart", "discharge_cli"),
                        ("waterverdeling", "distribution_cli"),
                        ("afvoeranalyses", "analysis_plan"),
                        ("afvoerkaart-leveren", "discharge_delivery"),
                        ("import-wateraanvoersysteem", "import_water_supply"),
                    )
                },
            }
        )
    return "\n".join(
        [
            "[workspace]",
            'name = "waterlagen-productie"',
            f'version = "{revision}"',
            "channels = " + json.dumps(workspace["workspace"]["channels"]),
            "platforms = " + json.dumps(workspace["workspace"]["platforms"]),
            "",
            "[dependencies]",
            *(
                f"{json.dumps(name)} = {json.dumps(req)}"
                for name, req in dependencies.items()
            ),
            "",
            "[pypi-dependencies]",
            *pins,
            "",
            "[tasks]",
            *(f"{task} = {json.dumps(command)}" for task, command in tasks.items()),
            "",
            "[environments]",
            f"{product} = []",
            "",
        ]
    )


def _missing_direct_pypi_pin(manifest_path: Path, stderr: str) -> bool:
    """Recognize the resolver's missing-version error for a direct exact pin."""
    if "failed to resolve pypi dependencies" not in stderr:
        return False
    diagnostic = " ".join(stderr.split())
    manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    for package, requirement in manifest.get("pypi-dependencies", {}).items():
        if isinstance(requirement, str) and requirement.startswith("=="):
            pin = f"{package}{requirement}"
            if f"there is no version of {pin} and you require {pin}," in diagnostic:
                return True
    return False


def _lock(project: Path, *, check: bool) -> None:
    """Check a saved lock once or retry a solve for a temporarily missing pin."""
    manifest_path = project / "pixi.toml"
    command = [
        "pixi",
        "lock",
        "--manifest-path",
        str(manifest_path),
        "--no-config",
        "--quiet",
        *(["--check"] if check else []),
    ]
    max_attempts = 1 if check else 4
    for attempt in range(1, max_attempts + 1):
        env = None
        if attempt > 1:
            # Pixi also caches PyPI index responses in its wheel cache.
            cache = tempfile.mkdtemp(prefix="pypi-cache-", dir=project.resolve())
            env = {**os.environ, "PIXI_CACHE_PYPI_WHEELS_DIR": cache}
        try:
            result = subprocess.run(
                command,
                cwd=project,
                env=env,
                check=True,
                stderr=subprocess.PIPE,
                encoding="utf-8",
                errors="replace",
            )
        except subprocess.CalledProcessError as error:
            stderr = error.stderr or ""
            sys.stderr.write(stderr)
            if attempt == max_attempts or not _missing_direct_pypi_pin(
                manifest_path, stderr
            ):
                raise
            delay = 5 * 2 ** (attempt - 1)
            print(
                f"Retrying Pixi lock in {delay}s (attempt {attempt + 1}/{max_attempts}).",
                file=sys.stderr,
                flush=True,
            )
            sleep(delay)
        else:
            sys.stderr.write(result.stderr)
            return


def zip_files(path: Path, files: dict[str, bytes]) -> None:
    """Write stable archive bytes for unchanged content and consistent timestamps."""
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        for name, content in sorted(files.items()):
            entry = ZipInfo(name)
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, content, compress_type=ZIP_DEFLATED)


def _profile(
    project: Path,
    repository: Path,
    product: str,
    versions: dict[str, str],
    revision: str,
    wheel_dir: Path | None,
    previous: Path | None,
    *,
    trial: bool,
) -> dict[str, bytes]:
    if previous is not None:
        with ZipFile(previous) as archive:
            for name in PROFILE_FILES:
                (project / name).write_bytes(archive.read(name))
            wheel_files = {
                name: archive.read(name)
                for name in archive.namelist()
                if re.fullmatch(r"wheels/[^/]+\.whl", name)
            }
        for name, content in wheel_files.items():
            (project / name).parent.mkdir(exist_ok=True)
            (project / name).write_bytes(content)
        _lock(project, check=True)
    else:
        wheels = {}
        wheel_files = {}
        if wheel_dir is not None:
            (project / "wheels").mkdir()
            for name, version in versions.items():
                wheel = (
                    wheel_dir / f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
                )
                relative = f"wheels/{wheel.name}"
                wheels[name] = relative
                wheel_files[relative] = wheel.read_bytes()
                (project / relative).write_bytes(wheel_files[relative])
        local_index = trial and wheel_dir is not None
        manifest = render_manifest(
            repository, product, versions, {} if local_index else wheels, revision
        )
        if local_index:
            manifest += '\n[pypi-options]\nfind-links = [{path = "wheels"}]\n'
        (project / "pixi.toml").write_text(
            manifest,
            encoding="utf-8",
            newline="\n",
        )
        _lock(project, check=False)
    return {
        **{name: (project / name).read_bytes() for name in PROFILE_FILES},
        **wheel_files,
    }


def build_product(
    product: str,
    entry: dict,
    output: Path,
    *,
    repository: Path = REPO_ROOT,
    previous: Path | None = None,
    wheel_dir: Path | None = None,
    trial: bool = False,
) -> Path:
    """Build a locked product archive or a lightweight trial profile from exact pins."""
    revision = entry["revision"]
    versions = entry["versions"]
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="product-", dir=output) as temporary:
        project = Path(temporary).resolve()
        files = _profile(
            project,
            repository,
            product,
            versions,
            revision,
            wheel_dir,
            previous,
            trial=trial,
        )
        metadata = {
            **entry,
            "schema": 2,
            "product": product,
            "version": revision,
            "lock_sha256": hashlib.sha256(files["pixi.lock"]).hexdigest(),
        }
        if not trial:
            for name in SUPPORT_FILES:
                source = repository / (
                    name if name.startswith(("tools/", "docs/")) else f"envs/{name}"
                )
                files[name] = source.read_bytes()
            launcher = (repository / "envs/run-maken.bat").read_text("utf-8")
            launcher = launcher.replace(
                ".pixi\\envs\\default", f".pixi\\envs\\{product}"
            )
            launcher = launcher.replace(
                "'install','--locked'",
                f"'install','--locked','--environment','{product}'",
            )
            launcher = launcher.replace(
                "'run','--locked','python'",
                f"'run','--locked','--environment','{product}','python'",
            )
            files.update(
                {
                    ".datastore": b"DATA_DIR=./data\n",
                    "LICENSE": (repository / "LICENSE").read_bytes(),
                    "run-maken.bat": launcher.encode(),
                    "run-maken.sh": (
                        '#!/bin/sh\ncd -- "$(dirname -- "$0")" || exit 1\n'
                        f"exec pixi run --locked --environment {product} run-maken\n"
                    ).encode(),
                    "README.md": (
                        f"# {product} produceren\n\n"
                        "Installeer Pixi, pak de zip uit en start `run-maken.bat` (Windows) "
                        "of `sh run-maken.sh` (Linux). Kies een datastoreprofiel en een gebied.\n"
                    ).encode(),
                }
            )
        metadata["files"] = {
            name: hashlib.sha256(content).hexdigest()
            for name, content in files.items()
            if name != ".datastore"
        }
        files[METADATA] = json.dumps(metadata, indent=2, sort_keys=True).encode()
        name = TRIAL_ASSET if trial else f"{product}-productie.zip"
        path = project / name
        zip_files(path, files)
        path.replace(output / name)
    return output / name


def archive_metadata(path: Path) -> dict:
    with ZipFile(path) as archive:
        metadata = json.loads(archive.read(METADATA))
        if (
            hashlib.sha256(archive.read("pixi.lock")).hexdigest()
            != metadata["lock_sha256"]
        ):
            raise ValueError(f"Lock differs from archive metadata: {path.name}")
        if (
            hashlib.sha256(archive.read("pixi.toml")).hexdigest()
            != metadata["files"]["pixi.toml"]
        ):
            raise ValueError(f"Profile differs from archive metadata: {path.name}")
    return metadata


def delivery_manifest(output: Path, revision: str, tag: str, commit: str) -> dict:
    """Describe both exact zip bytes and each product's original tested profile."""
    assets = {}
    products = {}
    for product in PRODUCT_PACKAGES:
        path = output / f"{product}-productie.zip"
        if path.is_file():
            entry = archive_metadata(path)
            assets[path.name] = file_digest(path)
            products[product] = {
                key: entry[key]
                for key in (
                    "release_tag",
                    "commit",
                    "revision",
                    "versions",
                    "lock_sha256",
                    "package_releases",
                    "runmaker_sha256",
                )
                if key in entry
            }
    return {
        "schema": 2,
        "revision": revision,
        "release_tag": tag,
        "commit": commit,
        "products": products,
        "assets": assets,
        "updater_sha256": file_digest(output / "code_bijwerken.py"),
    }


def write_manifest(output: Path, revision: str, tag: str, commit: str) -> dict:
    manifest = delivery_manifest(output, revision, tag, commit)
    (output / MANIFEST).write_text(
        json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8"
    )
    return manifest
