"""Prepare independent release references for offline production verification."""

import json
import re
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from urllib.parse import urlsplit
from urllib.request import urlopen
from zipfile import ZipFile

from pydantic import BaseModel, StringConstraints

from waterlagen._filesystem import replace_file, sha256_file, write_json
from waterlagen._run_lock import cache_lock
from waterlagen.datastore import DataStore

PackageName = Literal["waterlagen", "wswo-lagen"]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
_REPOSITORY = "https://github.com/d2hydro/waterlagen/releases"
_API = "https://api.github.com/repos/d2hydro/waterlagen"
_CALVER = r"[1-9][0-9]{3}\.(?:[1-9]|1[0-2])\.(?:0|[1-9][0-9]*)"
_PACKAGE_VERSION = rf"{_CALVER}(?:rc(?:0|[1-9][0-9]*)|\.dev(?:0|[1-9][0-9]*))?"
_WSWO_ZIP = "wswo-productie.zip"


class WheelRelease(BaseModel):
    """Official wheel identity obtained independently of the installed package."""

    package: PackageName
    version: str
    filename: str
    sha256: Sha256
    release_url: str


class BundleRelease(BaseModel):
    """Fields used from the independently obtained production release manifest."""

    release_tag: str
    revision: str
    commit: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
    versions: dict[str, str]
    lock_sha256: Sha256
    assets: dict[str, Sha256]


def _reference_directory(store: DataStore) -> Path:
    return store.software_reference_dir or store.source_data_dir / "_software_releases"


def _wheel_directory(store: DataStore, package: PackageName, version: str) -> Path:
    if package not in ("waterlagen", "wswo-lagen") or not re.fullmatch(
        _PACKAGE_VERSION, version
    ):
        raise ValueError(f"Ongeldige officiële releaseversie voor {package}: {version}")
    return _reference_directory(store) / "wheels" / package / version


def _bundle_directory(store: DataStore, tag: str) -> Path:
    _check_bundle_tag(tag)
    return _reference_directory(store) / "bundles" / tag


def _check_bundle_tag(tag: str) -> None:
    if not re.fullmatch(
        rf"(?:(?:waterlagen|wswo-lagen|afwateringseenheden)-v)?{_CALVER}", tag
    ):
        raise ValueError(f"Ongeldige productiereleasetag: {tag}")


def _wheel_filename(package: PackageName, version: str) -> str:
    return f"{package.replace('-', '_')}-{version}-py3-none-any.whl"


def _release_url(tag: str) -> str:
    return f"{_REPOSITORY}/tag/{tag}"


def validate_wheel_identity(
    metadata: WheelRelease, package: PackageName, version: str
) -> None:
    """Controleer de identiteit zonder een officiële wheel op te vragen."""
    tags = {f"{package}-v{version}", version}
    if package == "waterlagen":
        tags.update(
            {f"wswo-lagen-v{version}", f"afwateringseenheden-v{version}", f"v{version}"}
        )
    if (
        not re.fullmatch(_PACKAGE_VERSION, version)
        or metadata.package != package
        or metadata.version != version
        or metadata.filename != _wheel_filename(package, version)
        or metadata.release_url not in {_release_url(tag) for tag in tags}
    ):
        raise ValueError(f"PyPI-referentie wijkt af voor {package} {version}")


def validate_bundle_identity(tag: str, revision: str) -> None:
    """Controleer de releasetag en bundelrevisie zonder de ZIP te openen."""
    _check_bundle_tag(tag)
    if not re.fullmatch(_CALVER, revision):
        raise ValueError(f"Ongeldig productiemanifest voor {tag}")


def bundle_reference(store: DataStore, tag: str) -> tuple[BundleRelease, Path, str]:
    """Open de onafhankelijk bewaarde manifest- en ZIP-referentie offline."""
    directory = _bundle_directory(store, tag)
    manifest_path = directory / "production-manifest.json"
    manifest = _read_bundle_manifest(manifest_path.read_bytes(), tag)
    archive = directory / _WSWO_ZIP
    if sha256_file(archive) != manifest.assets.get(_WSWO_ZIP):
        raise ValueError(f"SHA-256 van de officiële productiezip wijkt af voor {tag}")
    return manifest, archive, sha256_file(manifest_path)


def _read_bundle_manifest(content: bytes, tag: str) -> BundleRelease:
    data = json.loads(content)
    if data["release_tag"] != tag:
        raise ValueError(f"Ongeldig productiemanifest voor {tag}")
    validate_bundle_identity(tag, data["revision"])
    if data.get("schema") == 2:
        product = data["products"]["wswo"]
        validate_bundle_identity(product["release_tag"], product["revision"])
        data = product | {"assets": data["assets"]}
    return BundleRelease.model_validate(data)


def wheel_reference(
    store: DataStore,
    package: PackageName,
    version: str,
) -> tuple[WheelRelease, Path]:
    """Lees een lokale PyPI-referentie en verifieer de bewaarde wheel."""
    directory = _wheel_directory(store, package, version)
    metadata = WheelRelease.model_validate_json(
        (directory / "release.json").read_bytes()
    )
    validate_wheel_identity(metadata, package, version)
    wheel = directory / metadata.filename
    if sha256_file(wheel) != metadata.sha256:
        raise ValueError(
            f"SHA-256 van de officiële wheel wijkt af voor {package} {version}"
        )
    return metadata, wheel


def _download_verified(url: str, target: Path, sha256: str) -> None:
    # Gebruik voor onafhankelijke releasereferenties altijd HTTPS-certificaatcontrole.
    with NamedTemporaryFile(dir=target.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        with urlopen(url, timeout=30) as response, temporary.open("wb") as file:
            shutil.copyfileobj(response, file, length=1024 * 1024)
        if sha256_file(temporary) != sha256:
            raise ValueError(f"SHA-256 van releasebestand wijkt af: {url}")
        replace_file(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def cache_official_wheel(
    store: DataStore, package: PackageName, version: str
) -> WheelRelease:
    """Download de enige officiële wheel uit de PyPI-versiecatalogus met SHA-256."""
    directory = _wheel_directory(store, package, version)
    filename = _wheel_filename(package, version)
    with urlopen(
        f"https://pypi.org/pypi/{package}/{version}/json", timeout=15
    ) as response:
        release = json.load(response)
    files = [item for item in release["urls"] if item["packagetype"] == "bdist_wheel"]
    if len(files) != 1 or files[0]["filename"] != filename:
        raise ValueError(f"PyPI vermeldt geen unieke wheel voor {package} {version}")
    url = files[0]["url"]
    address = urlsplit(url)
    if address.scheme != "https" or address.netloc != "files.pythonhosted.org":
        raise ValueError(f"Onverwachte wheelbron voor {package} {version}")
    source = (release.get("info", {}).get("project_urls") or {}).get("Release")
    reference = WheelRelease(
        package=package,
        version=version,
        filename=filename,
        sha256=files[0]["digests"]["sha256"],
        release_url=source or _release_url(f"{package}-v{version}"),
    )
    validate_wheel_identity(reference, package, version)
    if source:
        _verify_wheel_release(reference)
    target = directory / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    with cache_lock(target):
        _download_verified(url, target, reference.sha256)
        write_json(directory / "release.json", reference.model_dump(mode="json"))
    return reference


def _verify_wheel_release(reference: WheelRelease) -> None:
    tag = reference.release_url.removeprefix(_release_url(""))
    with urlopen(f"{_API}/releases/tags/{tag}", timeout=15) as response:
        release = json.load(response)
    with urlopen(f"{_API}/commits/tags/{tag}", timeout=15) as response:
        commit = json.load(response)["sha"]
    with urlopen(
        f"{_REPOSITORY}/download/{tag}/package-release.json", timeout=15
    ) as response:
        record = json.load(response)
    plan = record["plan"]
    entry = plan["packages"][reference.package]
    if (
        release["draft"]
        or release["tag_name"] != tag
        or plan["release_id"] != release["id"]
        or plan["tag"] != tag
        or plan["commit"] != commit
        or entry["publish"] is not True
        or entry["tag"] != tag
        or entry["commit"] != commit
        or entry["version"] != reference.version
        or record["sha256"].get(f"{reference.package}/{reference.filename}")
        != reference.sha256
    ):
        raise ValueError(
            f"GitHub-release wijkt af voor {reference.package} {reference.version}"
        )


def cache_official_bundle(store: DataStore, tag: str) -> BundleRelease:
    """Download het officiële GitHub-manifest en de gecontroleerde WSWO-productiezip."""
    directory = _bundle_directory(store, tag)
    base = f"{_REPOSITORY}/download/{tag}"
    with urlopen(f"{base}/production-manifest.json", timeout=15) as response:
        content = response.read()
    manifest = _read_bundle_manifest(content, tag)
    target = directory / _WSWO_ZIP
    target.parent.mkdir(parents=True, exist_ok=True)
    with cache_lock(target):
        _download_verified(f"{base}/{_WSWO_ZIP}", target, manifest.assets[_WSWO_ZIP])
        with ZipFile(target) as archive:
            if "productiepakket.json" not in archive.namelist():
                raise ValueError(
                    f"De productiezip voor {tag} bevat geen pakketgegevens"
                )
        # Bewaar de officiële manifestbytes zodat ook het manifest een vaste SHA-256 heeft.
        with NamedTemporaryFile(dir=directory, delete=False) as file:
            temporary = Path(file.name)
            file.write(content)
        try:
            replace_file(temporary, directory / "production-manifest.json")
        finally:
            temporary.unlink(missing_ok=True)
    return manifest
