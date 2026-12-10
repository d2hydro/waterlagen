"""Publish a draft as latest only after both tested production assets are present."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

from tools.code_bijwerken import PRODUCTION_ASSETS, _release_order


def github(*arguments: str, payload: dict | None = None) -> str:
    """Run GitHub CLI with structured JSON input where required."""
    result = subprocess.run(
        ["gh", *arguments],
        input=None if payload is None else json.dumps(payload),
        text=True,
        capture_output=True,
        check=True,
    )
    return result.stdout


def finalize(tag: str, directory: Path, repository: str) -> None:
    """Verify local and uploaded assets before the single publication mutation."""
    manifest = json.loads((directory / "production-manifest.json").read_bytes())
    if manifest["release_tag"] != tag:
        raise ValueError("Production manifest belongs to another release")
    if set(manifest["assets"]) != {
        "wswo-productie.zip",
        "afwateringseenheden-productie.zip",
    }:
        raise ValueError("Production manifest must identify both product archives")
    for name in PRODUCTION_ASSETS:
        if not (directory / name).is_file():
            raise ValueError(f"Missing release asset: {name}")
    hashes = {**manifest["assets"], "pixi.lock": manifest["lock_sha256"]}
    for name, digest in hashes.items():
        if (
            name not in PRODUCTION_ASSETS
            or hashlib.sha256((directory / name).read_bytes()).hexdigest() != digest
        ):
            raise ValueError(f"Release asset differs from the tested delivery: {name}")
    endpoint = f"repos/{repository}/releases"
    release = json.loads(github("api", f"{endpoint}/tags/{tag}"))
    if not release["draft"] or release["prerelease"]:
        raise ValueError("Only a draft stable release may be finalized")
    releases = json.loads(
        github("api", "--paginate", "--slurp", endpoint + "?per_page=100")
    )
    make_latest = True
    for page in releases:
        for previous in page:
            if previous["draft"] or previous["prerelease"]:
                continue
            names = {asset["name"] for asset in previous["assets"]}
            if not PRODUCTION_ASSETS.issubset(names):
                continue
            content = github(
                "release",
                "download",
                previous["tag_name"],
                "--repo",
                repository,
                "--pattern",
                "production-manifest.json",
                "--output",
                "-",
            )
            revision = json.loads(content)["revision"]
            if _release_order(revision) == _release_order(manifest["revision"]):
                raise ValueError("A production revision may belong to only one release")
            if _release_order(revision) > _release_order(manifest["revision"]):
                make_latest = False
    github(
        "release",
        "upload",
        tag,
        *(str(directory / name) for name in sorted(PRODUCTION_ASSETS)),
        "--repo",
        repository,
        "--clobber",
    )
    uploaded = json.loads(github("api", f"{endpoint}/{release['id']}/assets"))
    by_name = {asset["name"]: asset for asset in uploaded}
    for name in PRODUCTION_ASSETS:
        asset = by_name.get(name)
        expected = (
            "sha256:" + hashlib.sha256((directory / name).read_bytes()).hexdigest()
        )
        if (
            asset is None
            or asset.get("digest") != expected
            or asset.get("state") != "uploaded"
        ):
            raise ValueError(f"Uploaded asset failed verification: {name}")
    # This is the only operation that changes latest; failures above keep the old release.
    github(
        "api",
        "--method",
        "PATCH",
        f"{endpoint}/{release['id']}",
        "--input",
        "-",
        payload={"draft": False, "make_latest": "true" if make_latest else "false"},
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--asset-dir", required=True, type=Path)
    parser.add_argument("--repository", required=True)
    args = parser.parse_args()
    finalize(args.tag, args.asset_dir, args.repository)


if __name__ == "__main__":
    main()
