"""Build and probe both production archives using local package wheels."""

import argparse
import os
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY))


def main() -> None:
    """Install each archive's own environment and exercise its copied Runmaker."""
    from tools.build_product_bundles import ProductVersions, build_bundles

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument(
        "--skip-native",
        action="store_true",
        help="Skip only the native Tk probe when the host cannot open a display or the unpacked filesystem",
    )
    args = parser.parse_args()

    def version(name: str) -> str:
        wheels = list(args.wheel_dir.glob(f"{name}-*.whl"))
        assert len(wheels) == 1, wheels
        return wheels[0].name.split("-")[1]

    versions = ProductVersions(
        version("waterlagen"), version("wswo_lagen"), version("afwateringseenheden")
    )
    archives = build_bundles(
        versions, args.output_dir / "bundles", wheel_dir=args.wheel_dir
    )
    with ZipFile(archives[0]) as first, ZipFile(archives[1]) as second:
        assert first.read("pixi.lock") == second.read("pixi.lock")
        for name in first.namelist():
            if name.startswith("tools/"):
                assert (
                    first.read(name)
                    == second.read(name)
                    == (REPOSITORY / name).read_bytes()
                )
    # Do not let the calling development environment supply DLLs to a product.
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
        }
    }
    clean_env["PATH"] = os.pathsep.join(
        part
        for part in clean_env["PATH"].split(os.pathsep)
        if ".pixi" not in part.lower()
    )
    for archive in archives:
        product = archive.name.removesuffix("-productie.zip")
        project = (args.output_dir / "unpacked" / product).resolve()
        with ZipFile(archive) as source:
            source.extractall(project)
        subprocess.run(
            [
                "pixi",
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
                "pixi",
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
                *(["--skip-native"] if args.skip_native else []),
            ],
            env=clean_env,
            check=True,
        )


if __name__ == "__main__":
    main()
