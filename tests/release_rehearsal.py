"""Rehearse all three releases and a one-product lock change without publishing."""

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    import yaml
    from tools.build_product_bundles import ProductVersions, build_bundles
    from tools.release_package import PACKAGES, build_distribution
    from tools.prepare_release import prepare_release

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--no-isolation", action="store_true")
    parser.add_argument("--skip-native", action="store_true")
    parser.add_argument("--skip-windows-host", action="store_true")
    args = parser.parse_args()
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    spec = tomllib.loads((ROOT / "production/versions.toml").read_text("utf-8"))
    started = time.monotonic()
    commit = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    wheels = output / "wheels"
    wheels.mkdir(exist_ok=True)
    for package in PACKAGES:
        directory = output / package
        build_distribution(
            f"{package}-v{spec['packages'][package]}",
            directory,
            isolation=not args.no_isolation,
        )
        for wheel in directory.glob("*.whl"):
            shutil.copyfile(wheel, wheels / wheel.name)
    versions = ProductVersions(
        spec["packages"]["waterlagen"],
        spec["packages"]["wswo-lagen"],
        spec["packages"]["afwateringseenheden"],
    )
    baseline = output / "baseline"
    build_bundles(
        versions,
        baseline,
        wheel_dir=wheels,
        revision=spec["revision"],
        release_tag=f"wswo-lagen-v{versions.wswo}",
        commit=commit,
    )

    def probe(directory: Path) -> None:
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "tests/check_release_archives.py"),
                "--asset-dir",
                str(directory),
                "--output-dir",
                str(output / "installed"),
                *(["--skip-native"] if args.skip_native else []),
                *(["--skip-windows-host"] if args.skip_windows_host else []),
            ],
            check=True,
        )

    probe(baseline)
    # Change only Afwateringseenheden's version in a temporary package copy.
    temporary_repository = output / "changed-package"
    copied = temporary_repository / "packages/afwateringseenheden"
    shutil.copytree(
        ROOT / "packages/afwateringseenheden",
        copied,
        ignore=shutil.ignore_patterns("__pycache__", "*.egg-info", "dist"),
    )
    old = versions.afwateringseenheden
    components = old.split(".")
    new = ".".join([*components[:-1], str(int(components[-1]) + 1)])
    (temporary_repository / "production").mkdir()
    shutil.copyfile(
        ROOT / "production/versions.toml",
        temporary_repository / "production/versions.toml",
    )
    citation_year = yaml.safe_load((copied / "CITATION.cff").read_text("utf-8"))[
        "preferred-citation"
    ]["year"]
    prepare_release(
        "afwateringseenheden", new, year=citation_year, repository=temporary_repository
    )
    subprocess.run(
        [
            sys.executable,
            "-m",
            "build",
            str(copied),
            "--wheel",
            "--outdir",
            str(wheels),
            *(["--no-isolation"] if args.no_isolation else []),
        ],
        check=True,
    )
    changed = output / "changed"
    prepared = tomllib.loads(
        (temporary_repository / "production/versions.toml").read_text("utf-8")
    )
    build_bundles(
        ProductVersions(versions.waterlagen, versions.wswo, new),
        changed,
        wheel_dir=wheels,
        seed_lockfile=baseline / "pixi.lock",
        revision=prepared["revision"],
        release_tag=f"afwateringseenheden-v{new}",
        commit=commit,
    )
    before = (baseline / "pixi.lock").read_text("utf-8")
    after = (changed / "pixi.lock").read_text("utf-8")
    assert before != after

    # Preserve every other resolved package while updating the one selected product.
    def references(text: str) -> set[str]:
        return {
            reference
            for reference in re.findall(
                r"^\s*- (?:conda|pypi): (.+)$", text, re.MULTILINE
            )
            if "afwateringseenheden-" not in reference
        }

    assert references(before) == references(after)
    for product in ("wswo", "afwateringseenheden"):
        with (
            ZipFile(baseline / f"{product}-productie.zip") as first,
            ZipFile(changed / f"{product}-productie.zip") as second,
        ):
            assert first.read("pixi.lock") != second.read("pixi.lock")
            first_metadata = json.loads(first.read("productiepakket.json"))
            second_metadata = json.loads(second.read("productiepakket.json"))
            assert (
                first_metadata["versions"]["wswo-lagen"]
                == second_metadata["versions"]["wswo-lagen"]
            )
            assert (
                first_metadata["versions"]["waterlagen"]
                == second_metadata["versions"]["waterlagen"]
            )
    probe(changed)
    report = {
        "platform": sys.platform,
        "seconds": round(time.monotonic() - started, 2),
        "selected_distributions": list(PACKAGES),
        "changed_product": {"from": old, "to": new},
        "other_lock_references_unchanged": True,
        "both_revisions_probed": True,
        "native_tk_probed": not args.skip_native,
        "windows_host_probed": sys.platform == "win32"
        and not args.skip_native
        and not args.skip_windows_host,
    }
    (output / "rehearsal.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(json.dumps(report))


if __name__ == "__main__":
    main()
