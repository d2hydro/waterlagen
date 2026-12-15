"""Build and probe both production archives using local package wheels."""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY))


def _probe_environment(pixi_executable: Path) -> dict[str, str]:
    """Keep the standalone Pixi CLI while removing inherited Python environments."""
    prefixes = [
        Path(value).resolve()
        for key, value in os.environ.items()
        if key == "CONDA_PREFIX" or key.startswith("CONDA_PREFIX_")
    ]
    clean_env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(
            ("CONDA_", "PIXI_ENVIRONMENT", "PIXI_PROJECT", "PIXI_IN_SHELL")
        )
        and key
        not in {
            "GDAL_DATA",
            "GDAL_DRIVER_PATH",
            "PROJ_DATA",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "PYTHONPATH",
            "PYTHONHOME",
        }
    }
    paths = [str(pixi_executable.parent)]
    for entry in os.environ["PATH"].split(os.pathsep):
        if not entry:
            continue
        path = Path(entry.strip('"'))
        location = path.resolve()
        # A detached Pixi environment may resolve outside its .pixi/envs path.
        parts = [part.casefold() for part in path.parts]
        in_pixi_environment = any(
            parts[index : index + 2] == [".pixi", "envs"]
            for index in range(len(parts) - 1)
        )
        in_conda_environment = any(
            location == prefix or prefix in location.parents for prefix in prefixes
        )
        if in_pixi_environment or in_conda_environment:
            continue
        if location != pixi_executable.parent:
            paths.append(entry)
    clean_env["PATH"] = os.pathsep.join(paths)
    clean_env["PYTHONNOUSERSITE"] = "1"
    return clean_env


def main() -> None:
    """Install each archive's own environment and exercise its copied Runmaker."""
    from tools.build_product_bundles import PRODUCT_PACKAGES, build_product

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument(
        "--skip-native",
        action="store_true",
        help="Skip only the native Tk probe when the host cannot open a display or the unpacked filesystem",
    )
    args = parser.parse_args()
    pixi = shutil.which("pixi")
    if pixi is None:
        raise FileNotFoundError("Install Pixi before probing the product archives")
    pixi_executable = Path(pixi).resolve()

    def version(name: str) -> str:
        wheels = list(args.wheel_dir.glob(f"{name}-*.whl"))
        assert len(wheels) == 1, wheels
        return wheels[0].name.split("-")[1]

    archives = [
        build_product(
            product,
            {
                "revision": "2026.12.2",
                "release_tag": "rehearsal",
                "commit": "rehearsal",
                "versions": {
                    "waterlagen": version("waterlagen"),
                    package: version(package.replace("-", "_")),
                },
            },
            args.output_dir / "bundles",
            wheel_dir=args.wheel_dir,
        )
        for product, package in sorted(PRODUCT_PACKAGES.items())
    ]
    with ZipFile(archives[0]) as first, ZipFile(archives[1]) as second:
        assert first.read("pixi.lock") != second.read("pixi.lock")
        for name in first.namelist():
            if name.startswith("tools/"):
                assert (
                    first.read(name)
                    == second.read(name)
                    == (REPOSITORY / name).read_bytes()
                )
    clean_env = _probe_environment(pixi_executable)
    for archive in archives:
        product = archive.name.removesuffix("-productie.zip")
        project = (args.output_dir / "unpacked" / product).resolve()
        with ZipFile(archive) as source:
            source.extractall(project)
        if product == "wswo":
            # Only the checkout's dev environment generates the offline inputs.
            # The later probe runs entirely in the product's own installation.
            subprocess.run(
                [
                    str(pixi_executable),
                    "run",
                    "--locked",
                    "python",
                    "-m",
                    "pytest",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    "tests/test_publicatie_cli.py::test_export_publication_bundle_fixture",
                ],
                cwd=REPOSITORY,
                env=clean_env
                | {"WATERLAGEN_BUNDLE_PROEFINVOER": str(project / "WSWO data")},
                check=True,
            )
        subprocess.run(
            [
                str(pixi_executable),
                "install",
                "--locked",
                "--manifest-path",
                str(project / "pixi.toml"),
                "--environment",
                product,
                "--quiet",
            ],
            env=clean_env,
            check=True,
        )
        subprocess.run(
            [
                str(pixi_executable),
                "run",
                "--locked",
                "--manifest-path",
                str(project / "pixi.toml"),
                "--environment",
                product,
                "python",
                "-I",
                str(REPOSITORY / "tests/runmaker_product_probe.py"),
                str(project),
                product,
                *(["--check-publication"] if product == "wswo" else []),
                *(["--skip-native"] if args.skip_native else []),
            ],
            env=clean_env,
            check=True,
        )


if __name__ == "__main__":
    main()
