"""Verify the tested production assets and promote the original GitHub release."""

import argparse
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.code_bijwerken import PRODUCTION_ASSETS, _release_order
from tools.production_release import (
    LOCK,
    MANIFEST,
    PLAN,
    previous_deliveries,
    read_plan,
)
from tools.release_event import (
    ReleaseEvent,
    asset_matches,
    download_asset,
    file_digest,
    github,
    live_release,
    read_event,
    release_assets,
    upload_asset,
)
from tools.release_metadata import is_prerelease

PRODUCT_ZIPS = {"wswo-productie.zip", "afwateringseenheden-productie.zip"}


def make_latest(event: ReleaseEvent, plan: dict) -> bool:
    """Keep a historical delivery from replacing a newer production combination."""
    previous, legacy = previous_deliveries(event)
    revision = _release_order(plan["revision"])
    if legacy is not None and _release_order(
        plan["versions"]["waterlagen"]
    ) < _release_order(legacy):
        raise ValueError("Production would downgrade the legacy Waterlagen pin")
    if previous is not None:
        previous_revision = _release_order(previous["revision"])
        if revision == previous_revision:
            raise ValueError("A production revision may belong to only one release")
        if revision < previous_revision:
            return False
        if any(
            _release_order(version) < _release_order(previous["versions"][package])
            for package, version in plan["versions"].items()
        ):
            raise ValueError("Production would downgrade a package pin")
    return legacy is None or revision > _release_order(legacy)


def _tested_hashes(event: ReleaseEvent, directory: Path) -> tuple[dict, dict[str, str]]:
    plan = read_plan(directory / PLAN, event)
    manifest = json.loads((directory / MANIFEST).read_bytes())
    if any(
        manifest[key] != plan[key]
        for key in ("release_tag", "commit", "revision", "versions")
    ):
        raise ValueError("Production manifest differs from the frozen plan")
    if set(manifest["assets"]) != PRODUCT_ZIPS:
        raise ValueError("Production manifest must identify both product archives")
    return plan, {
        **manifest["assets"],
        LOCK: manifest["lock_sha256"],
        "code_bijwerken.py": manifest["updater_sha256"],
    }


def verify_completed_release(event: ReleaseEvent) -> None:
    """Recognize an already promoted release from its frozen plan and assets."""
    assets = release_assets(event)
    for name in PRODUCTION_ASSETS | {PLAN}:
        asset = assets.get(name)
        if (
            asset is None
            or asset["state"] != "uploaded"
            or re.fullmatch(r"sha256:[0-9a-f]{64}", asset.get("digest") or "") is None
        ):
            raise ValueError(f"Existing stable release lacks a verified asset: {name}")
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        for name in (PLAN, MANIFEST):
            download_asset(event.repository, assets[name], directory / name)
        _, hashes = _tested_hashes(event, directory)
    for name, digest in hashes.items():
        if assets[name]["digest"] != f"sha256:{digest}":
            raise ValueError(
                f"Existing stable release differs from the tested delivery: {name}"
            )


def finalize(event: ReleaseEvent, directory: Path) -> None:
    """Verify local and downloaded assets before the single promotion update."""
    if is_prerelease(event.version):
        raise ValueError("Production requires a stable package tag")
    plan, hashes = _tested_hashes(event, directory)
    for name in PRODUCTION_ASSETS:
        if not (directory / name).is_file():
            raise ValueError(f"Missing release asset: {name}")
    for name, digest in hashes.items():
        if file_digest(directory / name) != digest:
            raise ValueError(f"Release asset differs from the tested delivery: {name}")

    release = live_release(event)
    assets = release_assets(event)
    for name in (PLAN, LOCK):
        if name not in assets or not asset_matches(assets[name], directory / name):
            raise ValueError(
                f"Frozen GitHub asset differs from the tested delivery: {name}"
            )

    if release["prerelease"]:
        latest = make_latest(event, plan)
        for name in sorted(PRODUCTION_ASSETS - {LOCK}):
            upload_asset(event, directory / name, assets.get(name), replace=True)
        assets = release_assets(event)

    for name in PRODUCTION_ASSETS | {PLAN}:
        if name not in assets or not asset_matches(assets[name], directory / name):
            raise ValueError(f"Uploaded asset failed verification: {name}")
    with TemporaryDirectory() as temporary:
        for name in sorted(PRODUCT_ZIPS):
            download_asset(event.repository, assets[name], Path(temporary) / name)

    if release["prerelease"]:
        if not live_release(event)["prerelease"]:
            raise ValueError("GitHub release changed during verification")
        github(
            "--method",
            "PATCH",
            event.endpoint,
            "--input",
            "-",
            payload={"prerelease": False, "make_latest": "true" if latest else "false"},
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset-dir", required=True, type=Path)
    args = parser.parse_args()
    finalize(read_event(), args.asset_dir)


if __name__ == "__main__":
    main()
