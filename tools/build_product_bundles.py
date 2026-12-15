"""Build both product archives with one Runmaker and one Pixi lockfile."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import tomllib

from tools.build_production_bundle import REPO_ROOT, RUNSCRIPT_FILES, UPDATER_FILES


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
    repository: Path,
    versions: ProductVersions,
    wheels: dict[str, str],
    revision: str = "2026.12.2",
) -> str:
    """Declare isolated product features with shared source dependencies."""
    workspace = tomllib.loads((repository / "pixi.toml").read_text("utf-8"))
    dependencies = dict(workspace["dependencies"])
    dependencies["python-dotenv"] = "*"
    dependencies["pillow"] = "*"
    lines = [
        "[workspace]",
        'name = "waterlagen-productie"',
        f'version = "{revision}"',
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
            'controleer = "python tools/controleer_productie.py"',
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
    for task in ("maak-publicatie", "verifieer-publicatie"):
        lines.append(f'{task} = "python -m wswo_lagen.publicatie_cli {task}"')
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
            *(
                f'{task} = "python -m afwateringseenheden.{module}"'
                for task, module in (
                    ("afvoerkaart", "discharge_cli"),
                    ("waterverdeling", "distribution_cli"),
                    ("afvoeranalyses", "analysis_plan"),
                    ("afvoerkaart-leveren", "discharge_delivery"),
                    ("import-wateraanvoersysteem", "import_water_supply"),
                )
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
    seed_lockfile: Path | None = None,
    revision: str = "2026.12.2",
    release_tag: str = "rehearsal",
    commit: str = "rehearsal",
) -> tuple[Path, Path]:
    """Build two archives, locking once before replacing either output.

    ``wheel_dir`` creates portable local test archives without publishing.
    Omit it to resolve the specified published package versions.
    """
    output_dir = output_dir.resolve()
    if not re.fullmatch(r"\d{4}\.\d+\.\d+", revision):
        raise ValueError("Production revision must be YYYY.MM.patch")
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
            render_manifest(repository, versions, wheels, revision), encoding="utf-8"
        )
        if lockfile is not None and seed_lockfile is not None:
            raise ValueError(
                "Choose a checked release lock or a seed for a new revision"
            )
        input_lock = lockfile or seed_lockfile
        if input_lock is not None:
            shutil.copyfile(input_lock, project / "pixi.lock")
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
        if (
            lockfile is not None
            and (project / "pixi.lock").read_bytes() != lockfile.read_bytes()
        ):
            raise ValueError(
                "Rebuilding a production revision must preserve its lock bytes"
            )
        (project / ".datastore").write_text("DATA_DIR=./data\n", encoding="utf-8")
        shutil.copyfile(repository / "LICENSE", project / "LICENSE")
        for name in (*RUNSCRIPT_FILES, *UPDATER_FILES, "tools/controleer_productie.py"):
            if name == "run-maken.bat":
                continue
            source = repository / (
                name if name.startswith(("tools/", "docs/")) else f"envs/{name}"
            )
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
                newline="\n",
            )
            (project / "README.md").write_text(
                f"# {product} produceren\n\nPak de zip uit en start `run-maken.bat` (Windows) of `sh run-maken.sh` (Linux).\nInstalleer eerst Pixi. Kies een datastoreprofiel en een gebied.\nVia de terminal: `pixi run --locked --environment {product} run-maken`.\nOpen resultaten in QGIS; voortgang en fouten staan in het runvenster en het productielog.\n",
                encoding="utf-8",
            )
            (project / "productiepakket.json").write_text(
                json.dumps(
                    {
                        "version": revision,
                        "revision": revision,
                        "release_tag": release_tag,
                        "commit": commit,
                        "product": product,
                        "lock_sha256": hashlib.sha256(
                            (project / "pixi.lock").read_bytes()
                        ).hexdigest(),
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
                *UPDATER_FILES,
                "tools/controleer_productie.py",
                *wheels.values(),
            ]
            metadata = json.loads((project / "productiepakket.json").read_text("utf-8"))
            metadata["files"] = {
                name: hashlib.sha256((project / name).read_bytes()).hexdigest()
                for name in files
                if name not in {"productiepakket.json", ".datastore"}
            }
            (project / "productiepakket.json").write_text(
                json.dumps(metadata, indent=2), encoding="utf-8"
            )
            with ZipFile(archive_path, "w", compression=ZIP_DEFLATED) as archive:
                for name in sorted(files):
                    archive.write(project / name, name)
            prepared.append(archive_path)
        # Record the hashes of both archives and the standalone release files.
        standalone_updater = project / "tools/code_bijwerken.py"
        manifest_path = project / "production-manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "revision": revision,
                    "release_tag": release_tag,
                    "commit": commit,
                    "versions": metadata["versions"],
                    "lock_sha256": metadata["lock_sha256"],
                    "updater_sha256": hashlib.sha256(
                        standalone_updater.read_bytes()
                    ).hexdigest(),
                    "assets": {
                        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                        for path in prepared
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        artifacts = [
            *prepared,
            project / "pixi.lock",
            manifest_path,
            standalone_updater,
        ]
        artifact_targets = [output_dir / path.name for path in artifacts]
        targets = tuple(output_dir / path.name for path in prepared)
        previous = {
            target: target.read_bytes() if target.exists() else None
            for target in artifact_targets
        }
        replaced = []
        try:
            for source, target in zip(artifacts, artifact_targets, strict=True):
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
    parser.add_argument(
        "--versions", type=Path, default=REPO_ROOT / "production/versions.toml"
    )
    parser.add_argument("--plan", type=Path, help="Frozen GitHub production plan")
    parser.add_argument("--waterlagen-version")
    parser.add_argument("--wswo-version")
    parser.add_argument("--afwateringseenheden-version")
    parser.add_argument("--release-tag", default="rehearsal")
    parser.add_argument("--commit", default="rehearsal")
    parser.add_argument("--output-dir", type=Path, default=Path("dist"))
    parser.add_argument("--wheel-dir", type=Path)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--lockfile", type=Path)
    args = parser.parse_args()
    if args.plan is not None:
        from tools.production_release import read_plan
        from tools.release_event import read_event

        plan = read_plan(args.plan, read_event())
        versions = plan["versions"]
        revision = plan["revision"]
        release_tag = plan["release_tag"]
        commit = plan["commit"]
    else:
        spec = tomllib.loads(args.versions.read_text("utf-8"))
        versions = {
            "waterlagen": args.waterlagen_version or spec["packages"]["waterlagen"],
            "wswo-lagen": args.wswo_version or spec["packages"]["wswo-lagen"],
            "afwateringseenheden": (
                args.afwateringseenheden_version
                or spec["packages"]["afwateringseenheden"]
            ),
        }
        revision = spec["revision"]
        release_tag = args.release_tag
        commit = args.commit
    for path in build_bundles(
        ProductVersions(
            versions["waterlagen"],
            versions["wswo-lagen"],
            versions["afwateringseenheden"],
        ),
        args.output_dir,
        wheel_dir=args.wheel_dir,
        offline=args.offline,
        lockfile=args.lockfile,
        revision=revision,
        release_tag=release_tag,
        commit=commit,
    ):
        print(path)


if __name__ == "__main__":
    main()
