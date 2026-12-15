"""Rehearse release builds, independent locked updates, and the RC trial without publishing."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    from check_runmaker_bundles import _probe_environment
    from tools.build_product_bundles import PRODUCT_PACKAGES, archive_metadata
    from tools.package_release import Package, build_plan, probe_plan, select_plan
    from tools.production_release import assemble
    from tools.release_event import ReleaseEvent
    from tools.release_metadata import select_release

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--no-isolation", action="store_true")
    parser.add_argument("--skip-native", action="store_true")
    parser.add_argument("--skip-windows-host", action="store_true")
    args = parser.parse_args()
    output = args.output_dir.resolve()
    started = time.monotonic()
    commit = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    pixi = shutil.which("pixi")
    if pixi is None:
        raise FileNotFoundError("Install Pixi before running the rehearsal")
    clean = _probe_environment(Path(pixi).resolve())
    # Nested Pixi commands must not inherit libraries from the build environment.
    for name in tuple(os.environ):
        if name not in clean:
            os.environ.pop(name)
    os.environ.update(clean)

    wheels = output / "wheels"
    wheels.mkdir(parents=True, exist_ok=True)
    previous = {}
    report = []
    for count, (name, tag) in enumerate(
        (
            ("baseline", "2099.12.1"),
            ("changed", "afwateringseenheden-v2099.12.2"),
            ("rc", "2099.12.3rc1"),
        ),
        start=1,
    ):
        packages, version = select_release(tag)
        event = ReleaseEvent(
            "d2hydro/waterlagen",
            count,
            tag,
            commit,
            packages,
            version,
            f"2099.12.{count}",
        )
        prior = (
            Package("2099.12.1", "2099.12.1", commit, False)
            if name == "changed"
            else None
        )
        plan = select_plan(event, prior)
        directory = output / name
        artifacts = directory / "distributions"
        build_plan(plan, artifacts, publication=True, isolation=not args.no_isolation)
        if name == "rc":
            probe_plan(plan, artifacts)
        for wheel in artifacts.glob("*/*.whl"):
            shutil.copyfile(wheel, wheels / wheel.name)
        assemble(event, plan, directory, previous, wheel_dir=wheels)
        if name == "baseline":
            for product in PRODUCT_PACKAGES:
                archive = directory / f"{product}-productie.zip"
                previous[product] = archive, archive_metadata(archive)
        if name == "changed":
            for product, (archive, metadata) in previous.items():
                current = directory / archive.name
                if product == "wswo":
                    assert current.read_bytes() == archive.read_bytes()
                else:
                    new = archive_metadata(current)
                    assert new["lock_sha256"] != metadata["lock_sha256"]
                    assert (
                        new["versions"]["waterlagen"]
                        == metadata["versions"]["waterlagen"]
                    )
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "tests/check_release_archives.py"),
                "--asset-dir",
                str(directory),
                "--output-dir",
                str(output / f"installed-{name}"),
                *(["--skip-native"] if args.skip_native else []),
                *(["--skip-windows-host"] if args.skip_windows_host else []),
            ],
            env=clean,
            check=True,
        )
        report.append({"tag": tag, "publications": list(plan.selected())})
    result = {
        "platform": sys.platform,
        "seconds": round(time.monotonic() - started, 2),
        "releases": report,
        "wswo_archive_reused_identically": True,
        "drainage_lock_changed": True,
        "rc_trial_probed": True,
        "native_tk_probed": not args.skip_native,
        "windows_host_probed": sys.platform == "win32"
        and not args.skip_native
        and not args.skip_windows_host,
    }
    (output / "rehearsal.json").write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
