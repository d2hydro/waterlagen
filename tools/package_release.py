"""Freeze package selections and verified build bytes before uploading to PyPI."""

import argparse
import json
import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

import tomllib
import yaml
from packaging.version import Version

from tools.check_waterlagen_compatibility import (
    download_waterlagen_wheel,
    probe_product,
    project_releases,
)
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
from tools.release_metadata import (
    PACKAGES,
    RELEASE_VERSION,
    STABLE_CALVER,
    distribution_filenames,
    is_prerelease,
    release_url,
)
from tools.release_package import build_distribution
from tools.verify_pypi_release import PyPIFile, published_metadata, verify_release

PAYLOAD = "release-distributions.zip"
RECORD = "package-release.json"
PLAN = "release-plan.json"
PROBES = "release-probes.json"


@dataclass(frozen=True)
class Package:
    version: str
    tag: str
    commit: str
    publish: bool
    waterlagen: str | None = None
    wheel_sha256: str | None = None


@dataclass(frozen=True)
class PackagePlan:
    release_id: int
    tag: str
    commit: str
    packages: dict[str, Package | None]

    def selected(self) -> dict[str, Package]:
        return {
            name: package
            for name in PACKAGES
            if (package := self.packages[name]) is not None and package.publish
        }


def package_contents(commit: str, package: str) -> dict:
    """Compare Git package inputs while excluding generated citation/version fields."""
    prefix = f"packages/{package}"
    tree = subprocess.check_output(["git", "ls-tree", "-r", "-z", commit, "--", prefix])
    contents = {}
    for entry in tree.split(b"\0"):
        if not entry:
            continue
        blob, raw_path = entry.split(b"\t", 1)
        path = raw_path.decode()
        name = path.removeprefix(prefix + "/")
        if name not in {"pyproject.toml", "CITATION.cff", "README.md"}:
            contents[name] = blob
            continue
        source = subprocess.check_output(["git", "show", f"{commit}:{path}"]).decode()
        if name == "pyproject.toml":
            metadata = tomllib.loads(source)
            metadata["project"].pop("version", None)
            metadata["project"].get("urls", {}).pop("Release", None)
        elif name == "CITATION.cff":
            metadata = yaml.safe_load(source)
            for key in ("version", "url", "preferred-citation", "date-released"):
                metadata.pop(key, None)
        else:
            metadata = re.sub(
                r"<!-- citation:start -->.*?<!-- citation:end -->",
                "",
                source,
                flags=re.S,
            ).rstrip()
        contents[name] = metadata
    if "pyproject.toml" not in contents:
        raise ValueError(f"{commit} has no source for {package}")
    return contents


def published_waterlagen(event: ReleaseEvent) -> Package | None:
    """Find the newest complete stable or RC Waterlagen release allowed by the tag."""
    allowed = RELEASE_VERSION if is_prerelease(event.version) else STABLE_CALVER
    versions = [
        version
        for version, files in project_releases("waterlagen").items()
        if re.fullmatch(allowed, version)
        and {file["filename"] for file in files if not file["yanked"]}
        == distribution_filenames("waterlagen", version)
        and len(files) == 2
    ]
    for version in sorted(versions, key=Version, reverse=True):
        if source := _waterlagen_source(event, version):
            return source
    return None


def _waterlagen_source(event: ReleaseEvent, version: str) -> Package | None:
    release = published_metadata("waterlagen", version)
    source = (release["info"].get("project_urls") or {}).get("Release")
    if source:
        tag = source.removeprefix(release_url(""))
    else:
        tags = subprocess.check_output(
            ["git", "tag", "--list", f"waterlagen-v{version}", version, f"v{version}"],
            text=True,
        ).splitlines()
        tag = next(
            (
                name
                for name in (f"waterlagen-v{version}", version, f"v{version}")
                if name in tags
            ),
            None,
        )
        if tag is None:
            return None
    tags = {version, f"v{version}", *(f"{name}-v{version}" for name in PACKAGES)}
    if tag not in tags or (source and source != release_url(tag)):
        raise ValueError(f"Unknown source release for Waterlagen {version}")
    commit = json.loads(github(f"repos/{event.repository}/commits/tags/{tag}"))["sha"]
    if source:
        published = json.loads(github(f"repos/{event.repository}/releases/tags/{tag}"))
        asset = next(
            (
                asset
                for asset in published["assets"]
                if asset["name"] == RECORD and asset["state"] == "uploaded"
            ),
            None,
        )
        if asset is None:
            return None
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / RECORD
            download_asset(event.repository, asset, path)
            record = json.loads(path.read_bytes())
        plan = record["plan"]
        entry = plan["packages"]["waterlagen"]
        if (
            published["draft"]
            or published["tag_name"] != tag
            or plan["release_id"] != published["id"]
            or plan["tag"] != tag
            or plan["commit"] != commit
            or entry != asdict(Package(version, tag, commit, True))
            or any(
                record["sha256"].get(f"waterlagen/{file['filename']}")
                != file["digests"]["sha256"]
                for file in release["urls"]
            )
        ):
            raise ValueError(f"Conflicting source release for Waterlagen {version}")
    wheel = next(file for file in release["urls"] if file["filename"].endswith(".whl"))
    return Package(version, tag, commit, False, wheel_sha256=wheel["digests"]["sha256"])


def _reused_waterlagen_files(waterlagen: Package) -> list[PyPIFile]:
    files = published_metadata("waterlagen", waterlagen.version).get("urls", [])
    usable = {file["filename"] for file in files if not file["yanked"]}
    if len(files) != 2 or usable != distribution_filenames(
        "waterlagen", waterlagen.version
    ):
        raise ValueError(
            f"Frozen Waterlagen {waterlagen.version} is no longer available"
        )
    wheel = next(file for file in files if file["filename"].endswith(".whl"))
    if wheel["digests"]["sha256"] != waterlagen.wheel_sha256:
        raise ValueError(f"Frozen Waterlagen {waterlagen.version} wheel changed")
    return files


def select_plan(event: ReleaseEvent, previous: Package | None) -> PackagePlan:
    """Publish Waterlagen with a product only when eligible identical content is absent."""
    packages: dict[str, Package | None] = dict.fromkeys(PACKAGES)
    if "waterlagen" not in event.packages and previous is not None:
        if not is_prerelease(event.version) and is_prerelease(previous.version):
            previous = None
        if previous is not None and package_contents(
            previous.commit, "waterlagen"
        ) != package_contents(event.commit, "waterlagen"):
            previous = None
    else:
        previous = None
    waterlagen = previous or Package(event.version, event.tag, event.commit, True)
    packages["waterlagen"] = waterlagen
    for name in event.packages:
        if name != "waterlagen":
            packages[name] = Package(
                event.version, event.tag, event.commit, True, waterlagen.version
            )
    return PackagePlan(event.release_id, event.tag, event.commit, packages)


def read_plan(data: dict, event: ReleaseEvent) -> PackagePlan:
    """Validate a saved plan against the immutable package selections and event."""
    plan = PackagePlan(
        data["release_id"],
        data["tag"],
        data["commit"],
        {
            name: Package(**value) if value is not None else None
            for name, value in data["packages"].items()
        },
    )
    waterlagen = plan.packages.get("waterlagen")
    if (
        (plan.release_id, plan.tag, plan.commit)
        != (event.release_id, event.tag, event.commit)
        or set(plan.packages) != set(PACKAGES)
        or waterlagen is None
        or waterlagen.waterlagen is not None
        or not re.fullmatch(RELEASE_VERSION, waterlagen.version)
        or (not is_prerelease(event.version) and is_prerelease(waterlagen.version))
        or (not waterlagen.publish and "waterlagen" in event.packages)
    ):
        raise ValueError("Frozen package plan does not match the release")
    for name, entry in plan.packages.items():
        if name == "waterlagen" and not waterlagen.publish:
            continue
        expected = (
            Package(
                event.version,
                event.tag,
                event.commit,
                True,
                waterlagen.version if name != "waterlagen" else None,
            )
            if name in event.packages or name == "waterlagen"
            else None
        )
        if entry != expected:
            raise ValueError(f"Unexpected package selection for {name}")
    return plan


def build_plan(
    plan: PackagePlan,
    directory: Path,
    *,
    publication: bool = True,
    isolation: bool = True,
    source_date_epoch: str | None = None,
) -> None:
    """Build and inspect all planned wheels and sdists."""
    for name, package in plan.selected().items():
        build_distribution(
            name,
            package.version,
            package.tag,
            directory / name,
            waterlagen=package.waterlagen,
            publication=publication,
            isolation=isolation,
            source_date_epoch=source_date_epoch,
        )


def probe_plan(plan: PackagePlan, directory: Path) -> None:
    """Probe each selected product against its exact Waterlagen wheel."""
    waterlagen = plan.packages["waterlagen"]
    assert waterlagen is not None
    for name, package in plan.selected().items():
        if name == "waterlagen":
            continue
        with TemporaryDirectory(prefix="release-probe-") as temporary:
            project = Path(temporary).resolve()
            wheel = next((directory / name).glob("*.whl"))
            wheel = Path(shutil.copyfile(wheel, project / wheel.name))
            if waterlagen.publish:
                core = next((directory / "waterlagen").glob("*.whl"))
                core = Path(shutil.copyfile(core, project / core.name))
            else:
                files = _reused_waterlagen_files(waterlagen)
                core = download_waterlagen_wheel(waterlagen.version, files, project)
            probe_product(name, package.version, waterlagen.version, wheel, core)


def _record(plan: PackagePlan, directory: Path) -> dict:
    return {
        "plan": asdict(plan),
        "sha256": {
            f"{name}/{filename}": file_digest(directory / name / filename)
            for name, package in plan.selected().items()
            for filename in sorted(distribution_filenames(name, package.version))
        },
    }


def _freeze_payload(
    event: ReleaseEvent, plan: PackagePlan, directory: Path, assets: dict
) -> None:
    path = directory / PAYLOAD
    if PAYLOAD in assets and assets[PAYLOAD]["state"] == "uploaded":
        download_asset(event.repository, assets[PAYLOAD], path)
        with ZipFile(path) as archive:
            record = json.loads(archive.read(RECORD))
            if read_plan(record["plan"], event) != plan:
                raise ValueError("Frozen distributions name a different release plan")
            expected = {
                f"{name}/{filename}"
                for name, package in plan.selected().items()
                for filename in distribution_filenames(name, package.version)
            }
            if set(archive.namelist()) != {RECORD, *expected}:
                raise ValueError("Frozen archive does not match the package plan")
            archive.extractall(directory)
        if record != _record(plan, directory):
            raise ValueError("Frozen distribution hashes differ")
        return

    if not live_release(event)["prerelease"]:
        raise ValueError("Cannot build a missing package plan on a completed delivery")
    source_date_epoch = subprocess.check_output(
        ["git", "show", "-s", "--format=%ct", event.commit],
        text=True,
    ).strip()
    build_plan(plan, directory, source_date_epoch=source_date_epoch)
    record = _record(plan, directory)
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(RECORD, json.dumps(record, sort_keys=True))
        for name in record["sha256"]:
            archive.write(directory / name, name)
    upload_asset(event, path, assets.get(PAYLOAD))


def _freeze_plan(event: ReleaseEvent, directory: Path, assets: dict) -> PackagePlan:
    path = directory / PLAN
    if PLAN in assets and assets[PLAN]["state"] == "uploaded":
        download_asset(event.repository, assets[PLAN], path)
        return read_plan(json.loads(path.read_bytes()), event)
    if PAYLOAD in assets or not live_release(event)["prerelease"]:
        raise ValueError("A frozen release plan is required for these distributions")
    previous = None if "waterlagen" in event.packages else published_waterlagen(event)
    plan = select_plan(event, previous)
    path.write_text(json.dumps(asdict(plan), sort_keys=True), encoding="utf-8")
    upload_asset(event, path, assets.get(PLAN))
    return plan


def _verify_probes(
    event: ReleaseEvent, plan: PackagePlan, directory: Path, assets: dict
) -> None:
    path = directory / PROBES
    record = {"sha256": file_digest(directory / PAYLOAD)}
    if PROBES in assets and assets[PROBES]["state"] == "uploaded":
        download_asset(event.repository, assets[PROBES], path)
        if json.loads(path.read_bytes()) != record:
            raise ValueError("Probe results do not match the frozen distributions")
    else:
        probe_plan(plan, directory)
        path.write_text(json.dumps(record), encoding="utf-8")
        upload_asset(event, path, assets.get(PROBES))


def stage(event: ReleaseEvent, directory: Path) -> list[str]:
    """Freeze the plan and distributions, then preflight and probe before PyPI."""
    live_release(event)
    directory.mkdir(parents=True, exist_ok=True)
    assets = release_assets(event)
    plan = _freeze_plan(event, directory, assets)
    _freeze_payload(event, plan, directory, assets)
    waterlagen = plan.packages["waterlagen"]
    if waterlagen is not None and not waterlagen.publish:
        _reused_waterlagen_files(waterlagen)
    record = _record(plan, directory)
    outputs = []
    products = []
    for name, package in plan.selected().items():
        complete = verify_release(name, package.version, directory / name)
        outputs.append(f"{name}={'false' if complete else 'true'}")
        if not complete and name != "waterlagen":
            products.append(name)
    _verify_probes(event, plan, directory, assets)
    (directory / RECORD).write_text(
        json.dumps(record, sort_keys=True), encoding="utf-8"
    )
    return [
        *outputs,
        f"version={event.version}",
        f"products={json.dumps(products)}",
        f"prerelease={str(is_prerelease(event.version)).lower()}",
    ]


def complete(event: ReleaseEvent, directory: Path) -> PackagePlan:
    """Record completion only once all frozen PyPI files have been verified."""
    live_release(event)
    path = directory / RECORD
    record = json.loads(path.read_bytes())
    plan = read_plan(record["plan"], event)
    if record != _record(plan, directory):
        raise ValueError("Built distributions changed after the preflight")
    for name, package in plan.selected().items():
        verify_release(name, package.version, directory / name, after_upload=True)
    upload_asset(event, path, release_assets(event).get(RECORD))
    return plan


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("stage", "complete"))
    parser.add_argument("--asset-dir", type=Path, default=Path("dist"))
    args = parser.parse_args()
    if args.step == "stage":
        outputs = "\n".join(stage(read_event(), args.asset_dir)) + "\n"
        if destination := os.environ.get("GITHUB_OUTPUT"):
            with Path(destination).open("a", encoding="utf-8") as file:
                file.write(outputs)
        else:
            print(outputs, end="")
    else:
        complete(read_event(), args.asset_dir)


if __name__ == "__main__":
    main()
