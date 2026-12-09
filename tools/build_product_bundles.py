"""Build both product archives with one Runmaker and one Pixi lockfile."""

import argparse
import json
import re
import shutil
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from tools.build_production_bundle import REPO_ROOT, RUNSCRIPT_FILES


@dataclass(frozen=True)
class ProductVersions:
    """Record the three independently versioned distributions."""

    waterlagen: str
    wswo: str
    afwateringseenheden: str

    def __post_init__(self) -> None:
        for version in (self.waterlagen, self.wswo, self.afwateringseenheden):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]*", version):
                raise ValueError(f"Invalid package version: {version}")


def render_manifest(
    repository: Path, versions: ProductVersions, wheels: dict[str, str]
) -> str:
    """Declare isolated product features with shared source dependencies."""
    workspace = tomllib.loads((repository / "pixi.toml").read_text("utf-8"))
    dependencies = dict(workspace["dependencies"])
    dependencies["python-dotenv"] = "*"
    dependencies["pillow"] = "*"
    lines = [
        "[workspace]",
        'name = "waterlagen-productie"',
        'channels = ["conda-forge"]',
        "platforms = " + json.dumps(workspace["workspace"]["platforms"]),
        "",
        "[dependencies]",
        *(
            f"{json.dumps(name)} = {json.dumps(requirement)}"
            for name, requirement in dependencies.items()
        ),
        "",
        "[pypi-dependencies]",
    ]

    def requirement(name: str, version: str) -> str:
        if name in wheels:
            return f"{name} = {{ path = {json.dumps(wheels[name])} }}"
        return f"{name} = {json.dumps('==' + version)}"

    lines.extend(
        [
            requirement("waterlagen", versions.waterlagen),
            "",
            "[tasks]",
            'run-maken = "python tools/runscript_maken.py"',
            "",
            "[feature.wswo.pypi-dependencies]",
            requirement("wswo-lagen", versions.wswo),
            "",
            "[feature.wswo.tasks]",
        ]
    )
    for layer in ("functioneel_landgebruik", "dem", "inwoners", "autos"):
        command = f'python -c "from wswo_lagen_entry import {layer}; {layer}()"'
        lines.append(f"{layer} = {json.dumps(command)}")
    lines.extend(
        [
            "",
            "[feature.afwateringseenheden.dependencies]",
            'pcraster = "*"',
            'scipy = "*"',
            "",
            "[feature.afwateringseenheden.pypi-dependencies]",
            requirement("afwateringseenheden", versions.afwateringseenheden),
            "",
            "[feature.afwateringseenheden.tasks]",
            "afwateringseenheden = "
            + json.dumps(
                'python -c "from afwateringseenheden_entry import main; main()"'
            ),
            "bovenstrooms = "
            + json.dumps(
                'python -c "from afwateringseenheden.upstream_cli import cli; cli()"'
            ),
            "",
            "[environments]",
            'wswo = ["wswo"]',
            'afwateringseenheden = ["afwateringseenheden"]',
            "",
        ]
    )
    return "\n".join(lines)


def build_bundles(
    versions: ProductVersions,
    output_dir: Path,
    repository: Path = REPO_ROOT,
    *,
    wheel_dir: Path | None = None,
    offline: bool = False,
    lockfile: Path | None = None,
) -> tuple[Path, Path]:
    """Build two archives, locking once before replacing either output.

    ``wheel_dir`` creates portable local test archives without publishing.
    Omit it to resolve the specified published package versions.
    """
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="products-", dir=output_dir) as temporary:
        project = Path(temporary)
        wheels = {}
        if wheel_dir is not None:
            (project / "wheels").mkdir()
            for name, version in (
                ("waterlagen", versions.waterlagen),
                ("wswo-lagen", versions.wswo),
                ("afwateringseenheden", versions.afwateringseenheden),
            ):
                matches = list(
                    wheel_dir.glob(f"{name.replace('-', '_')}-{version}-*.whl")
                )
                if len(matches) != 1 or matches[0].is_symlink():
                    raise ValueError(f"Expected one local wheel for {name} {version}")
                relative = "wheels/" + matches[0].name
                shutil.copyfile(matches[0], project / relative)
                wheels[name] = relative
        (project / "pixi.toml").write_text(
            render_manifest(repository, versions, wheels), encoding="utf-8"
        )
        if lockfile is not None:
            shutil.copyfile(lockfile, project / "pixi.lock")
        command = [
            "pixi",
            "lock",
            "--manifest-path",
            str(project / "pixi.toml"),
            "--no-config",
            "--quiet",
        ]
        if lockfile is not None:
            command.append("--check")
        if offline:
            command.append("--offline")
        subprocess.run(command, cwd=project, check=True)
        (project / ".datastore").write_text("DATA_DIR=./data\n", encoding="utf-8")
        shutil.copyfile(repository / "LICENSE", project / "LICENSE")
        for name in RUNSCRIPT_FILES:
            if name == "run-maken.bat":
                continue
            source = repository / name
            if source.is_symlink() or not source.resolve().is_relative_to(
                repository.resolve()
            ):
                raise ValueError(f"Expected repository file: {name}")
            target = project / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        # These are the only product-specific files; code, manifest and lock stay identical.
        prepared = []
        for product in ("afwateringseenheden", "wswo"):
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
            (project / "run-maken.bat").write_text(launcher, encoding="utf-8")
            (project / "run-maken.sh").write_text(
                f'#!/bin/sh\ncd -- "$(dirname -- "$0")" || exit 1\nexec pixi run --locked --environment {product} run-maken\n',
                encoding="utf-8",
            )
            (project / "README.md").write_text(
                f"# {product} produceren\n\nPak de zip uit en start `run-maken.bat` (Windows) of `sh run-maken.sh` (Linux).\nInstalleer eerst Pixi. Kies een datastoreprofiel en een gebied.\nVia de terminal: `pixi run --locked --environment {product} run-maken`.\nOpen resultaten in QGIS; voortgang en fouten staan in het runvenster en het productielog.\n",
                encoding="utf-8",
            )
            (project / "productiepakket.json").write_text(
                json.dumps(
                    {
                        "product": product,
                        "versions": {
                            "waterlagen": versions.waterlagen,
                            "wswo-lagen": versions.wswo,
                            "afwateringseenheden": versions.afwateringseenheden,
                        },
                    }
                ),
                encoding="utf-8",
            )
            archive_path = Path(temporary) / f"{product}-productie.zip"
            files = [
                "pixi.toml",
                "pixi.lock",
                ".datastore",
                "LICENSE",
                "run-maken.bat",
                "run-maken.sh",
                "README.md",
                "productiepakket.json",
                *(name for name in RUNSCRIPT_FILES if name != "run-maken.bat"),
                *wheels.values(),
            ]
            with ZipFile(archive_path, "w", compression=ZIP_DEFLATED) as archive:
                for name in sorted(files):
                    archive.write(project / name, name)
            prepared.append(archive_path)
        targets = tuple(output_dir / path.name for path in prepared)
        previous = {
            target: target.read_bytes() if target.exists() else None
            for target in targets
        }
        replaced = []
        try:
            for source, target in zip(prepared, targets, strict=True):
                source.replace(target)
                replaced.append(target)
        except OSError:
            for target in reversed(replaced):
                if previous[target] is None:
                    target.unlink()
                else:
                    target.write_bytes(previous[target])
            raise
        return targets


def main() -> None:
    """Build local test archives or archives for published versions."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--waterlagen-version", required=True)
    parser.add_argument("--wswo-version", required=True)
    parser.add_argument("--afwateringseenheden-version", required=True)
    parser.add_argument("--output-dir", type=Path, default=Path("dist"))
    parser.add_argument("--wheel-dir", type=Path)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--lockfile", type=Path)
    args = parser.parse_args()
    for path in build_bundles(
        ProductVersions(
            args.waterlagen_version, args.wswo_version, args.afwateringseenheden_version
        ),
        args.output_dir,
        wheel_dir=args.wheel_dir,
        offline=args.offline,
        lockfile=args.lockfile,
    ):
        print(path)


if __name__ == "__main__":
    main()
