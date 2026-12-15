"""Open a pull request to test both products with a published Waterlagen RC."""

import argparse
import os
import subprocess
import tomllib
from pathlib import Path

from packaging.version import Version

from tools.check_waterlagen_compatibility import (
    PRODUCT_ENVIRONMENTS,
    waterlagen_band,
    waterlagen_rc,
)
from tools.product_waterlagen import (
    product_waterlagen_dependency,
    replace_waterlagen_dependency,
)
from tools.release_event import github
from tools.release_metadata import replace_toml_value
from tools.verify_pypi_release import published_waterlagen_rc

WATERLAGEN = Path("packages/waterlagen/pyproject.toml")
PRODUCTS = tuple(
    Path("packages") / package / "pyproject.toml" for package in PRODUCT_ENVIRONMENTS
)
LOCK = Path("pixi.lock")
MAIN_REF = "refs/heads/main"


def updated_manifests(version: str) -> dict[Path, str]:
    """Keep local provenance and block a decrease from any current version."""
    candidate = Version(version)
    original = WATERLAGEN.read_text("utf-8")
    local_version = Version(tomllib.loads(original)["project"]["version"])
    if candidate < Version(local_version.public):
        raise ValueError(
            f"Waterlagen {version} is older than the checkout's {local_version}"
        )
    updated = {
        WATERLAGEN: replace_toml_value(
            original, "project", "version", f"{version}+local"
        )
    }
    for path in PRODUCTS:
        manifest = path.read_text("utf-8")
        requirement = product_waterlagen_dependency(manifest)
        rc, band = waterlagen_rc(requirement), waterlagen_band(requirement)
        if rc is not None:
            current = Version(rc)
        elif band is not None:
            current = band[1]
        else:
            raise ValueError(
                f"{path} needs stable Waterlagen bounds or an exact RC pin"
            )
        if candidate < current:
            raise ValueError(f"Waterlagen {version} is older than {current} in {path}")
        updated[path] = replace_waterlagen_dependency(manifest, f"=={version}")
    return updated


def _git(*arguments: str) -> str:
    return subprocess.check_output(["git", *arguments], text=True).strip()


def _remote_head(ref: str) -> str:
    record = _git("ls-remote", "--refs", "origin", ref)
    return record.split()[0] if record else ""


def _check_remote(base: str, ref: str, head: str) -> None:
    if _remote_head(MAIN_REF) != base:
        raise ValueError("Main changed while preparing the update. Rerun from main.")
    if _remote_head(ref) != head:
        raise ValueError(f"{ref} changed while preparing the update. Rerun from main.")


def _validate_existing_update(
    base: str, ref: str, head: str, expected: set[str]
) -> None:
    """Reuse only a single existing commit with the requested manifests and lock."""
    _git("fetch", "--no-tags", "origin", ref)
    if _git("rev-parse", "FETCH_HEAD") != head:
        raise ValueError(f"{ref} changed while fetching the update")
    _, *parents = _git("rev-list", "--parents", "--max-count=1", head).split()
    if len(parents) == 1:
        parent = parents[0]
        changes = set(_git("diff", "--name-only", parent, head).splitlines())
        if (
            _git("merge-base", base, head) == parent
            and changes == expected
            and not _git("diff", "--name-only", head, "--", *sorted(changes))
        ):
            return
    raise ValueError(
        f"The existing update branch {ref} differs from the intended update"
    )


def _push_new_branch(ref: str) -> None:
    """Create the branch only when the remote ref is still absent."""
    _git("push", f"--force-with-lease={ref}:", "origin", f"HEAD:{ref}")


def open_product_update(version: str, repository: str) -> None:
    """Prepare a locked update on current main and open its sole pull request."""
    published_waterlagen_rc(version)
    if _git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("The Waterlagen RC update requires a clean checkout of main")
    base = _git("rev-parse", "HEAD")
    branch = f"automation/waterlagen-rc-{version}"
    ref = f"refs/heads/{branch}"
    head = _remote_head(ref)
    _check_remote(base, ref, head)
    manifests = updated_manifests(version)
    for path, manifest in manifests.items():
        if path.read_text("utf-8") != manifest:
            path.write_text(manifest, encoding="utf-8", newline="\n")
    subprocess.run(["pixi", "lock"], check=True)
    changed = set(_git("diff", "--name-only", "HEAD").splitlines())
    if not changed:
        print(f"Both products and the editable lock already use Waterlagen {version}")
        return
    allowed = {path.as_posix() for path in (*manifests, LOCK)}
    if not changed <= allowed:
        raise ValueError(
            f"Unexpected changes in the checkout: {sorted(changed - allowed)}"
        )

    if head:
        _validate_existing_update(base, ref, head, changed)
    owner = repository.split("/")[0]
    existing = github(
        "--method",
        "GET",
        f"repos/{repository}/pulls",
        "-f",
        f"head={owner}:{branch}",
        "-f",
        "base=main",
        "-f",
        "state=all",
        "--jq",
        ".[].html_url",
    ).strip()
    if existing:
        print(existing)
        return

    subprocess.run(
        [
            "pixi",
            "run",
            "--locked",
            "python",
            "-I",
            "-c",
            "import json; from importlib.metadata import distribution; "
            "waterlagen = distribution('waterlagen'); "
            f"assert waterlagen.version == {version + '+local'!r}; "
            "assert json.loads(waterlagen.read_text('direct_url.json'))['dir_info']['editable']",
        ],
        check=True,
    )
    title = f"Gebruik Waterlagen {version} voor beide producten"
    if not head:
        _git("config", "user.name", "github-actions[bot]")
        _git(
            "config",
            "user.email",
            "41898282+github-actions[bot]@users.noreply.github.com",
        )
        _git("add", "--", *sorted(changed))
        _git("commit", "-m", title)
        subprocess.run(["gh", "auth", "setup-git"], check=True)
        _check_remote(base, ref, "")
        _push_new_branch(ref)
        head = _git("rev-parse", "HEAD")

    _check_remote(base, ref, head)
    subprocess.run(
        [
            "gh",
            "pr",
            "create",
            "--repo",
            repository,
            "--head",
            branch,
            "--base",
            "main",
            "--title",
            title,
            "--body",
            f"De producten gebruiken exact `waterlagen=={version}`. De PyPI-bestanden en "
            "de vergrendelde editable ontwikkelomgeving zijn gecontroleerd. De PR-controles "
            "toetsen beide productwheels met de gepubliceerde RC.",
        ],
        check=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    try:
        open_product_update(args.version, os.environ["GITHUB_REPOSITORY"])
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
