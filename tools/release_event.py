"""Bind release operations to the GitHub publication event and its assets."""

import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from tools.release_metadata import RC_CALVER, is_prerelease, select_package


@dataclass(frozen=True)
class ReleaseEvent:
    repository: str
    release_id: int
    tag: str
    commit: str
    package: str
    version: str
    revision: str

    @property
    def endpoint(self) -> str:
        return f"repos/{self.repository}/releases/{self.release_id}"


def published_event(
    payload: dict, repository: str, commit: str, run_number: int
) -> ReleaseEvent:
    """Validate the original public prerelease and derive its stable identity."""
    release = payload["release"]
    tag = release["tag_name"]
    package, version = select_package(tag)
    if (
        payload["action"] != "published"
        or payload["repository"]["full_name"] != repository
        or release["draft"] is not False
        or release["prerelease"] is not True
        or type(release["id"]) is not int
        or release["id"] <= 0
        or re.fullmatch(r"[a-f0-9]{40}", commit) is None
        or run_number <= 0
    ):
        raise ValueError("Expected the publication of a public GitHub prerelease")
    published = datetime.fromisoformat(release["published_at"])
    if published.utcoffset() is None:
        raise ValueError("Expected a GitHub publication timestamp with timezone")
    # December 2026 legacy production used patch 1. GitHub keeps the workflow
    # run number on retries and assigns each new publication a higher number.
    revision = f"{published.year}.{published.month}.{run_number + 1}"
    return ReleaseEvent(
        repository, release["id"], tag, commit, package, version, revision
    )


def read_event() -> ReleaseEvent:
    """Load the original Actions event and verify the checked-out Git commit."""
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    event = published_event(
        payload,
        os.environ["GITHUB_REPOSITORY"],
        os.environ["GITHUB_SHA"],
        int(os.environ["GITHUB_RUN_NUMBER"]),
    )
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if head != event.commit:
        raise ValueError("Checkout does not match the publication event SHA")
    return event


def github(*arguments: str, payload: dict | None = None) -> str:
    """Read GitHub API output or send a structured update."""
    headers = [] if payload is None else ["--header", "Content-Type: application/json"]
    result = subprocess.run(
        ["gh", "api", *headers, *arguments],
        input=None if payload is None else json.dumps(payload).encode(),
        stdout=subprocess.PIPE,
        check=True,
    )
    return result.stdout.decode("utf-8")


def live_release(event: ReleaseEvent) -> dict:
    """Verify that the original release ID and Git tag still identify the source."""
    release = json.loads(github(event.endpoint))
    if (
        release["id"] != event.release_id
        or release["tag_name"] != event.tag
        or release["draft"] is not False
    ):
        raise ValueError("GitHub release no longer matches the original publication")
    tag = json.loads(github(f"repos/{event.repository}/commits/tags/{event.tag}"))
    if tag["sha"] != event.commit:
        raise ValueError("The GitHub release tag moved after publication")
    if release["prerelease"] and release.get("immutable"):
        raise ValueError("Release assets must remain editable during production")
    return release


def release_assets(event: ReleaseEvent) -> dict[str, dict]:
    """List release assets by name for the original release ID."""
    pages = json.loads(
        github("--paginate", "--slurp", f"{event.endpoint}/assets?per_page=100")
    )
    return {asset["name"]: asset for page in pages for asset in page}


def file_digest(path: Path) -> str:
    """Return a SHA-256 digest without loading a production archive into memory."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def asset_matches(asset: dict, path: Path) -> bool:
    return asset["state"] == "uploaded" and asset.get("digest") == (
        "sha256:" + file_digest(path)
    )


def download_asset(repository: str, asset: dict, path: Path) -> None:
    """Download a GitHub asset by ID and validate its recorded hash."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("wb") as stream:
            subprocess.run(
                [
                    "gh",
                    "api",
                    "--header",
                    "Accept: application/octet-stream",
                    f"repos/{repository}/releases/assets/{asset['id']}",
                ],
                stdout=stream,
                check=True,
            )
        if not asset_matches(asset, path):
            raise ValueError(f"GitHub asset failed verification: {path.name}")
    except (OSError, ValueError, subprocess.CalledProcessError):
        path.unlink(missing_ok=True)
        raise


def upload_asset(
    event: ReleaseEvent, path: Path, existing: dict | None, *, replace: bool = False
) -> None:
    """Upload to the original release ID, preserving a successfully frozen asset."""
    if existing is not None:
        if asset_matches(existing, path):
            return
        if existing["state"] == "uploaded" and not replace:
            raise ValueError(f"Refusing to replace frozen GitHub asset: {path.name}")
        github(
            "--method",
            "DELETE",
            f"repos/{event.repository}/releases/assets/{existing['id']}",
        )
    asset = json.loads(
        github(
            "--method",
            "POST",
            "--header",
            "Content-Type: application/octet-stream",
            "--input",
            str(path),
            f"https://uploads.github.com/{event.endpoint}/assets?name={path.name}",
        )
    )
    if not asset_matches(asset, path):
        raise ValueError(f"Upload failed verification: {path.name}")


def main() -> None:
    event = read_event()
    release = live_release(event)
    prerelease = is_prerelease(event.version)
    complete = not release["prerelease"]
    if complete:
        if prerelease:
            raise ValueError(
                "The live GitHub release must still be a prerelease for this tag"
            )
        from tools.finalize_release import verify_completed_release

        verify_completed_release(event)
        print(f"GitHub release {event.tag} is already complete", file=sys.stderr)
    print(f"package={event.package}")
    print(f"prerelease={str(prerelease).lower()}")
    print(f"complete={str(complete).lower()}")
    if event.package == "waterlagen" and re.fullmatch(RC_CALVER, event.version):
        print(f"waterlagen_rc={event.version}")


if __name__ == "__main__":
    main()
