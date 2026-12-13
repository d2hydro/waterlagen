"""Freeze the three published package pins and shared lock on a stable tag."""

import argparse
import json
import re
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.code_bijwerken import PRODUCTION_ASSETS, _release_order
from tools.release_event import (
    ReleaseEvent,
    asset_matches,
    download_asset,
    github,
    live_release,
    read_event,
    release_assets,
    upload_asset,
)
from tools.release_metadata import PACKAGES, STABLE_CALVER, is_prerelease

PLAN = "production-plan.json"
LOCK = "pixi.lock"
MANIFEST = "production-manifest.json"


def previous_deliveries(event: ReleaseEvent) -> tuple[dict | None, str | None]:
    """Read the highest complete production revision and older combined delivery."""
    pages = json.loads(
        github(
            "--paginate", "--slurp", f"repos/{event.repository}/releases?per_page=100"
        )
    )
    manifests = []
    legacy = []
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / MANIFEST
        for page in pages:
            for release in page:
                if (
                    release["draft"]
                    or release["prerelease"]
                    or release["id"] == event.release_id
                ):
                    continue
                assets = {
                    asset["name"]: asset
                    for asset in release["assets"]
                    if asset["state"] == "uploaded"
                }
                tag = release["tag_name"]
                if PRODUCTION_ASSETS.issubset(assets):
                    download_asset(event.repository, assets[MANIFEST], path)
                    manifest = json.loads(path.read_bytes())
                    if (
                        manifest["release_tag"] != tag
                        or set(manifest["versions"]) != set(PACKAGES)
                        or re.fullmatch(STABLE_CALVER, manifest["revision"]) is None
                    ):
                        raise ValueError(
                            f"Invalid production manifest on GitHub release {tag}"
                        )
                    manifests.append(manifest)
                elif "waterlagen-productie.zip" in assets and re.fullmatch(
                    rf"v?{STABLE_CALVER}", tag
                ):
                    legacy.append(tag.removeprefix("v"))
    return (
        max(
            manifests,
            key=lambda manifest: _release_order(manifest["revision"]),
            default=None,
        ),
        max(legacy, key=_release_order, default=None),
    )


def read_plan(path: Path, event: ReleaseEvent) -> dict:
    """Validate the frozen plan before reusing its exact versions and revision."""
    plan = json.loads(path.read_bytes())
    if (
        plan["release_id"] != event.release_id
        or plan["release_tag"] != event.tag
        or plan["commit"] != event.commit
        or plan["revision"] != event.revision
        or set(plan["versions"]) != set(PACKAGES)
        or plan["versions"][event.package] != event.version
        or any(
            re.fullmatch(STABLE_CALVER, version) is None
            for version in plan["versions"].values()
        )
    ):
        raise ValueError(
            "Frozen production plan does not match the stable release event"
        )
    return plan


def freeze_plan(event: ReleaseEvent, directory: Path) -> bool:
    """Freeze or reuse the exact plan when all selected versions are compatible."""
    if is_prerelease(event.version):
        raise ValueError("Production requires a stable package tag")
    if not live_release(event)["prerelease"]:
        raise ValueError("Only a live prerelease can reserve a production plan")
    assets = release_assets(event)
    path = directory / PLAN
    if PLAN in assets and assets[PLAN]["state"] == "uploaded":
        download_asset(event.repository, assets[PLAN], path)
        read_plan(path, event)
        if LOCK in assets and assets[LOCK]["state"] == "uploaded":
            download_asset(event.repository, assets[LOCK], directory / LOCK)
        return True

    if LOCK in assets and assets[LOCK]["state"] == "uploaded":
        raise ValueError("Cannot reuse a production lock without its frozen plan")

    from tools.check_waterlagen_compatibility import (
        published_versions,
        supports_waterlagen,
    )

    for attempt in range(6):
        own_versions = published_versions(event.package)
        if event.version in own_versions:
            break
        if attempt == 5:
            raise ValueError(
                f"Published wheel is not yet available on PyPI: {event.tag}"
            )
        time.sleep(5)

    versions = {event.package: event.version}
    missing = []
    for package in PACKAGES:
        if package == event.package:
            continue
        available = published_versions(package)
        if available:
            versions[package] = max(available, key=_release_order)
        else:
            missing.append(package)
    if missing:
        print(f"Production awaits stable PyPI wheels: {', '.join(missing)}")
        return False

    waterlagen = versions["waterlagen"]
    incompatible = [
        f"{package} {versions[package]}"
        for package in PACKAGES
        if package != "waterlagen"
        and not supports_waterlagen(package, versions[package], waterlagen)
    ]
    if incompatible:
        print(
            f"Production awaits compatibility with Waterlagen {waterlagen}: {', '.join(incompatible)}"
        )
        return False

    plan = {
        "release_id": event.release_id,
        "release_tag": event.tag,
        "commit": event.commit,
        "revision": event.revision,
        "versions": versions,
    }
    directory.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    read_plan(path, event)
    upload_asset(event, path, assets.get(PLAN))
    return True


def save_lock(event: ReleaseEvent, directory: Path) -> None:
    """Preserve the newly generated lock for retries with the same frozen plan."""
    if not live_release(event)["prerelease"]:
        raise ValueError("Only a live prerelease can preserve a production lock")
    assets = release_assets(event)
    read_plan(directory / PLAN, event)
    if PLAN not in assets or not asset_matches(assets[PLAN], directory / PLAN):
        raise ValueError("The production plan changed during the build")
    upload_asset(event, directory / LOCK, assets.get(LOCK))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("plan", "lock"))
    parser.add_argument("--asset-dir", type=Path, default=Path("dist"))
    args = parser.parse_args()
    event = read_event()
    if args.step == "plan":
        freeze_plan(event, args.asset_dir)
    else:
        save_lock(event, args.asset_dir)


if __name__ == "__main__":
    main()
