"""Verify the frozen archives and atomically promote a complete stable delivery."""

import argparse
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from tools.build_product_bundles import (
    MANIFEST,
    PRODUCT_PACKAGES,
    TRIAL_ASSET,
    delivery_manifest,
)
from tools.code_bijwerken import _release_order
from tools.production_release import ASSETS, CANDIDATE, TESTED, read_deliveries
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
from tools.release_metadata import STABLE_CALVER, is_prerelease


def finalize(event: ReleaseEvent, directory: Path) -> None:
    """Expose the complete frozen delivery only after tests and download verification."""
    manifest = json.loads((directory / MANIFEST).read_bytes())
    if manifest != delivery_manifest(
        directory, event.revision, event.tag, event.commit
    ):
        raise ValueError("Production assets differ from their tested manifest")
    stable = not is_prerelease(event.version)
    complete = stable and set(manifest["products"]) == set(PRODUCT_PACKAGES)
    if stable and any(
        not re.fullmatch(STABLE_CALVER, version)
        for product in manifest["products"].values()
        for version in product["versions"].values()
    ):
        raise ValueError("Stable production requires stable package versions")

    release = live_release(event)
    assets = release_assets(event)
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        payload = root / CANDIDATE
        download_asset(event.repository, assets[CANDIDATE], payload)
        with ZipFile(payload) as archive:
            names = set(archive.namelist())
            if names - ASSETS or any(
                archive.read(name) != (directory / name).read_bytes() for name in names
            ):
                raise ValueError("Tested assets differ from the frozen delivery")
        for name in sorted(names):
            if release["prerelease"]:
                upload_asset(event, directory / name, assets.get(name))
        uploaded = release_assets(event)
        for name in names:
            if not asset_matches(uploaded[name], directory / name):
                raise ValueError(
                    f"GitHub asset differs from the tested delivery: {name}"
                )
            download_asset(event.repository, uploaded[name], root / name)

    marker = directory / TESTED
    marker.write_text(
        json.dumps(
            {
                "release_tag": event.tag,
                "manifest_sha256": file_digest(directory / MANIFEST),
                "trial_sha256": file_digest(directory / TRIAL_ASSET)
                if TRIAL_ASSET in names
                else None,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    if release["prerelease"]:
        upload_asset(event, marker, uploaded.get(TESTED))
    elif not asset_matches(uploaded[TESTED], marker):
        raise ValueError("Stable release does not match the test record")

    if complete and release["prerelease"]:
        historical = [
            manifest
            for release, manifest, _ in read_deliveries(event)
            if not release["prerelease"]
        ]
        if any(event.revision == old["revision"] for old in historical):
            raise ValueError("A production revision may belong to only one release")
        previous = max(
            historical, key=lambda old: _release_order(old["revision"]), default=None
        )
        latest = previous is None or _release_order(event.revision) > _release_order(
            previous["revision"]
        )
        if latest and previous is not None:
            for name, product in manifest["products"].items():
                versions = previous.get("products", {}).get(name, previous)["versions"]
                if any(
                    _release_order(version) < _release_order(versions[package])
                    for package, version in product["versions"].items()
                ):
                    raise ValueError(
                        f"Latest delivery would downgrade a package of {name}"
                    )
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
