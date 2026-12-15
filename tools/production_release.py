"""Prepare and freeze a tested delivery or trial profile on its source release."""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from tools.build_product_bundles import (
    MANIFEST,
    METADATA,
    PRODUCT_PACKAGES,
    TRIAL_ASSET,
    archive_metadata,
    build_product,
    write_manifest,
    zip_files,
)
from tools.code_bijwerken import _release_order
from tools.package_release import RECORD, PackagePlan, read_plan
from tools.release_event import (
    ReleaseEvent,
    download_asset,
    file_digest,
    github,
    live_release,
    read_event,
    release_assets,
    upload_asset,
)
from tools.release_metadata import ROOT, STABLE_CALVER, is_prerelease

CANDIDATE = "production-candidate.zip"
TESTED = "production-tested.json"
UPDATER = "code_bijwerken.py"
ASSETS = {
    *[f"{product}-productie.zip" for product in PRODUCT_PACKAGES],
    UPDATER,
    MANIFEST,
    TRIAL_ASSET,
}


def runmaker_fingerprint(commit: str) -> str:
    """Compare the shared Runmaker sources independently of package changes."""
    tree = subprocess.check_output(
        [
            "git",
            "ls-tree",
            "-r",
            "-z",
            commit,
            "--",
            "tools/runscript_maken",
            "tools/runscript_maken.py",
            "envs/run-maken.bat",
            "docs/icons/logo.png",
            "docs/icons/favicon.png",
        ],
        cwd=ROOT,
    )
    return hashlib.sha256(tree).hexdigest()


def read_deliveries(event: ReleaseEvent) -> list[tuple[dict, dict, dict]]:
    """Read verified complete deliveries and tested single-product bootstrap assets."""
    pages = json.loads(
        github(
            "--paginate", "--slurp", f"repos/{event.repository}/releases?per_page=100"
        )
    )
    deliveries = []
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / MANIFEST
        for release in (release for page in pages for release in page):
            if release["draft"] or release["id"] == event.release_id:
                continue
            assets = {
                asset["name"]: asset
                for asset in release["assets"]
                if asset["state"] == "uploaded"
            }
            products = {
                product
                for product in PRODUCT_PACKAGES
                if f"{product}-productie.zip" in assets
            }
            if MANIFEST not in assets or not products:
                continue
            if release["prerelease"] and TESTED not in assets:
                continue
            if not release["prerelease"] and products != set(PRODUCT_PACKAGES):
                continue
            download_asset(event.repository, assets[MANIFEST], path)
            manifest = json.loads(path.read_bytes())
            if (
                manifest["release_tag"] != release["tag_name"]
                or not re.fullmatch(STABLE_CALVER, manifest["revision"])
                or not {f"{product}-productie.zip" for product in products}.issubset(
                    manifest["assets"]
                )
            ):
                raise ValueError(
                    f"Invalid production manifest on {release['tag_name']}"
                )
            if release["prerelease"]:
                # Only a successfully finished single-product bootstrap can seed another release.
                if set(manifest.get("products", {})) == set(PRODUCT_PACKAGES):
                    continue
                marker = path.with_name(TESTED)
                download_asset(event.repository, assets[TESTED], marker)
                if json.loads(marker.read_bytes())["manifest_sha256"] != file_digest(
                    path
                ):
                    raise ValueError(
                        "Bootstrap manifest differs from the tested delivery"
                    )
            deliveries.append((release, manifest, assets))
    return deliveries


def _previous_product(
    event: ReleaseEvent,
    product: str,
    deliveries: list[tuple[dict, dict, dict]],
    directory: Path,
) -> tuple[Path, dict] | None:
    name = f"{product}-productie.zip"
    candidates = [
        (manifest, assets)
        for _, manifest, assets in deliveries
        if name in assets and name in manifest["assets"]
    ]
    if not candidates:
        return None
    manifest, assets = max(
        candidates, key=lambda pair: _release_order(pair[0]["revision"])
    )
    path = directory / name
    download_asset(event.repository, assets[name], path)
    if file_digest(path) != manifest["assets"][name]:
        raise ValueError(
            f"Previous production archive differs from its manifest: {name}"
        )
    metadata = archive_metadata(path)
    expected = manifest.get("products", {}).get(product, manifest)
    if any(
        metadata[key] != expected[key]
        for key in (
            "versions",
            "lock_sha256",
            "release_tag",
            "commit",
            "revision",
        )
    ):
        raise ValueError(
            f"Previous production profile differs from its manifest: {name}"
        )
    return path, metadata


def new_product_entry(
    event: ReleaseEvent,
    plan: PackagePlan,
    product: str,
    fingerprint: str,
) -> dict:
    name = PRODUCT_PACKAGES[product]
    waterlagen, package = plan.packages["waterlagen"], plan.packages[name]
    if waterlagen is None or package is None or not package.publish:
        raise ValueError(f"No selected release package for {product}")
    return {
        "release_tag": event.tag,
        "commit": event.commit,
        "revision": event.revision,
        "versions": {"waterlagen": waterlagen.version, name: package.version},
        "package_releases": {
            name: {"tag": release.tag, "commit": release.commit}
            for name, release in (("waterlagen", waterlagen), (name, package))
        },
        "runmaker_sha256": fingerprint,
    }


def assemble(
    event: ReleaseEvent,
    plan: PackagePlan,
    output: Path,
    previous_products: dict[str, tuple[Path, dict]],
    *,
    wheel_dir: Path | None = None,
) -> None:
    """Build selected packages and preserve or repackage earlier product archives."""
    fingerprint = runmaker_fingerprint(event.commit)
    output.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "tools/code_bijwerken.py", output / UPDATER)
    stable = not is_prerelease(event.version)
    for product, name in PRODUCT_PACKAGES.items():
        selected = name in plan.selected()
        if selected:
            entry = new_product_entry(event, plan, product, fingerprint)
            if stable:
                path = build_product(product, entry, output, wheel_dir=wheel_dir)
                if product == "wswo":
                    if wheel_dir is None:
                        with ZipFile(path) as archive:
                            zip_files(
                                output / TRIAL_ASSET,
                                {
                                    name: archive.read(name)
                                    for name in ("pixi.toml", "pixi.lock", METADATA)
                                },
                            )
                    else:
                        build_product(
                            product, entry, output, wheel_dir=wheel_dir, trial=True
                        )
            elif product == "wswo":
                build_product(product, entry, output, wheel_dir=wheel_dir, trial=True)
        elif stable and (saved := previous_products.get(product)):
            path, entry = saved
            previous_fingerprint = entry.get("runmaker_sha256") or runmaker_fingerprint(
                entry["commit"]
            )
            if fingerprint == previous_fingerprint:
                shutil.copyfile(path, output / path.name)
            else:
                rebuilt = {
                    **{
                        key: entry[key]
                        for key in ("versions", "package_releases")
                        if key in entry
                    },
                    "release_tag": event.tag,
                    "commit": event.commit,
                    "revision": event.revision,
                    "runmaker_sha256": fingerprint,
                }
                build_product(product, rebuilt, output, previous=path)
    write_manifest(output, event.revision, event.tag, event.commit)


def prepare(event: ReleaseEvent, directory: Path) -> dict:
    """Restore frozen production bytes or assemble them once for platform probes."""
    live_release(event)
    assets = release_assets(event)
    if RECORD not in assets:
        raise ValueError("Package releases have not been verified")
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as temporary:
        workspace = Path(temporary)
        payload = workspace / CANDIDATE
        if CANDIDATE not in assets or assets[CANDIDATE]["state"] != "uploaded":
            path = workspace / RECORD
            download_asset(event.repository, assets[RECORD], path)
            plan = read_plan(json.loads(path.read_bytes())["plan"], event)
            previous = {}
            if not is_prerelease(event.version) and set(event.packages) != set(
                PRODUCT_PACKAGES.values()
            ) | {"waterlagen"}:
                deliveries = read_deliveries(event)
                for product, name in PRODUCT_PACKAGES.items():
                    if name not in plan.selected():
                        saved = _previous_product(event, product, deliveries, workspace)
                        if saved is not None:
                            previous[product] = saved
            assemble(event, plan, directory, previous)
            zip_files(
                payload,
                {
                    name: (directory / name).read_bytes()
                    for name in ASSETS
                    if (directory / name).is_file()
                },
            )
            upload_asset(event, payload, assets.get(CANDIDATE))
        else:
            download_asset(event.repository, assets[CANDIDATE], payload)
            with ZipFile(payload) as archive:
                if set(archive.namelist()) - ASSETS:
                    raise ValueError("Unexpected production release files")
                archive.extractall(directory)
    return json.loads((directory / MANIFEST).read_bytes())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset-dir", type=Path, default=Path("dist"))
    args = parser.parse_args()
    prepare(read_event(), args.asset_dir)


if __name__ == "__main__":
    main()
