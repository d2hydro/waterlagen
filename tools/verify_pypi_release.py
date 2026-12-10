"""Verify that PyPI serves the exact wheel and sdist built for the release tag."""

import argparse
import hashlib
import json
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from tools.release_metadata import distribution_filenames, select_package

# Allow for delayed visibility in the public index after a successful upload.
POST_ATTEMPTS = 31
RETRY_SECONDS = 10


def _published_hashes(package: str, version: str) -> dict[str, str]:
    request = Request(
        f"https://pypi.org/pypi/{package}/{version}/json",
        headers={"Accept": "application/json", "Cache-Control": "no-cache"},
    )
    try:
        with urlopen(request, timeout=15) as response:
            files = json.load(response)["urls"]
    except HTTPError as error:
        if error.code == 404:
            return {}
        raise ValueError(
            f"PyPI returned HTTP {error.code} for {package} {version}"
        ) from error
    except URLError as error:
        raise ValueError(
            f"Cannot read PyPI release {package} {version}: {error.reason}"
        ) from error
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise ValueError(
            f"Invalid PyPI release metadata for {package} {version}"
        ) from error
    try:
        return {file["filename"]: file["digests"]["sha256"] for file in files}
    except (KeyError, TypeError) as error:
        raise ValueError(
            f"Invalid PyPI file metadata for {package} {version}"
        ) from error


def verify_release(tag: str, directory: Path, *, after_upload: bool = False) -> None:
    """Fail on any conflicting file, and after upload require both published hashes."""
    package, version = select_package(tag)
    expected = distribution_filenames(package, version)
    if {path.name for path in directory.iterdir()} != expected:
        raise ValueError(
            "PyPI verification requires exactly the wheel and sdist built for the tag"
        )
    local_hashes = {}
    for filename in expected:
        with (directory / filename).open("rb") as stream:
            local_hashes[filename] = hashlib.file_digest(stream, "sha256").hexdigest()

    attempts = POST_ATTEMPTS if after_upload else 1
    for attempt in range(attempts):
        published = _published_hashes(package, version)
        for filename, digest in published.items():
            if filename not in local_hashes:
                raise ValueError(
                    f"Unexpected file already on PyPI for {tag}: {filename}"
                )
            if local_hashes[filename] != digest:
                raise ValueError(f"PyPI already has a different SHA-256 for {filename}")
        missing = expected - published.keys()
        if not after_upload or not missing:
            print(
                f"Verified {len(published)}/{len(expected)} distribution hashes on PyPI for {tag}"
            )
            return
        if attempt + 1 < attempts:
            time.sleep(RETRY_SECONDS)
    raise ValueError(
        f"PyPI did not list both files for {tag}: {', '.join(sorted(missing))}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--artifact-dir", required=True, type=Path)
    parser.add_argument("--after-upload", action="store_true")
    args = parser.parse_args()
    try:
        verify_release(args.tag, args.artifact_dir, after_upload=args.after_upload)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
