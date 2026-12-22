"""Vastleggen en offline verifiëren welke software een productie heeft gebruikt."""

import hashlib
import json
import platform
import sys
from collections.abc import Iterator, Mapping
from importlib.metadata import version
from importlib.util import find_spec
from pathlib import Path, PurePosixPath
from zipfile import BadZipFile, ZipFile, ZipInfo

import pyproj
import rasterio
import tomllib
from osgeo import gdal
from pydantic import BaseModel, SerializerFunctionWrapHandler, model_serializer

from waterlagen._filesystem import sha256_file
from waterlagen.datastore import DataStore
from waterlagen.official_releases import (
    PackageName,
    Sha256,
    WheelRelease,
    _reference_directory,
    bundle_reference,
    validate_bundle_identity,
    validate_wheel_identity,
    wheel_reference,
)
from waterlagen.software_patch import PatchEvidence

_MODULES = {
    "waterlagen": ("waterlagen", "waterlagen_paths", "waterlagen_run_script"),
    "wswo-lagen": ("wswo_lagen", "wswo_lagen_entry"),
}


class PackageEvidence(BaseModel):
    """Vingerafdruk van de geladen modulebestanden en de bijbehorende wheel."""

    version: str
    content_sha256: Sha256 | None = None
    release: WheelRelease | None = None
    patch: PatchEvidence | None = None
    problem: str | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        fields = dict(handler(self))
        if self.patch is None:
            fields.pop("patch", None)
        return fields


class RuntimeVersions(BaseModel):
    """Versies van de daadwerkelijk gebruikte Python- en GIS-runtime."""

    python: str
    gdal: str
    proj: str
    rasterio_gdal: str
    rasterio_proj: str


class BundleEvidence(BaseModel):
    """Vingerafdruk van releasebestanden bij productie vanuit een uitgepakte zip."""

    tag: str
    revision: str
    commit: str
    lock_sha256: Sha256 | None = None
    manifest_sha256: Sha256 | None = None
    archive_sha256: Sha256 | None = None
    versions: dict[str, str] = {}
    problem: str | None = None


class SoftwareEnvironment(BaseModel):
    """Bind pakketten, bibliotheken en het eventuele productiepakket aan een stap."""

    packages: dict[PackageName, PackageEvidence]
    runtime: RuntimeVersions
    bundle: BundleEvidence | None = None


class SoftwareStep(BaseModel):
    """Software, instellingen, invoer en eerdere stappen van één bewerking."""

    name: str
    software: SoftwareEnvironment
    parameters: dict[str, object] = {}
    inputs: dict[str, Sha256] = {}
    outputs: dict[str, Sha256] = {}
    dependencies: dict[str, "SoftwareStep | None"] = {}
    dependency_inputs: dict[str, dict[str, Sha256]] = {}
    required_dependencies: list[str] = []


def _inventory_hash(files: Mapping[str, str]) -> str:
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def _archive_file_hash(archive: ZipFile, item: ZipInfo) -> str:
    digest = hashlib.sha256()
    with archive.open(item) as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _wheel_content(wheel: Path, package: PackageName) -> str:
    return _inventory_hash(_wheel_inventory(wheel, package))


def _wheel_inventory(wheel: Path, package: PackageName) -> dict[str, str]:
    root, *modules = _MODULES[package]
    files = {}
    with ZipFile(wheel) as archive:
        for item in archive.infolist():
            path = PurePosixPath(item.filename)
            if item.is_dir() or not (
                path.parts[0] == root
                or item.filename in {f"{name}.py" for name in modules}
            ):
                continue
            if ".." in path.parts or item.filename in files or "\\" in item.filename:
                raise ValueError(f"Ongeldig wheel-bestandspad: {item.filename}")
            files[item.filename] = _archive_file_hash(archive, item)
    if not {f"{root}/__init__.py", *(f"{name}.py" for name in modules)} <= files.keys():
        raise ValueError(f"Wheel voor {package} mist pakketbestanden")
    return files


def _module_path(name: str) -> Path:
    loaded = sys.modules.get(name)
    if loaded is not None:
        path = getattr(loaded, "__file__", None)
    else:
        spec = find_spec(name)
        path = spec.origin if spec is not None else None
    if not path or not Path(path).is_file():
        raise ValueError(f"Geen controleerbaar bronbestand voor module {name}")
    return Path(path).resolve()


def _installed_content(package: PackageName) -> str:
    root, *modules = _MODULES[package]
    root_path = _module_path(root).parent
    files = {
        f"{root}/{path.relative_to(root_path).as_posix()}": sha256_file(path)
        for path in root_path.rglob("*")
        if path.is_file()
        and "__pycache__" not in path.relative_to(root_path).parts
        and path.suffix not in {".pyc", ".pyo"}
    }
    files.update({f"{name}.py": sha256_file(_module_path(name)) for name in modules})
    for name in tuple(sys.modules):
        if not name.startswith(root + "."):
            continue
        loaded = _module_path(name)
        module_path = "/".join(name.split("."))
        member = (
            f"{module_path}/__init__.py"
            if loaded.name == "__init__.py"
            else f"{module_path}.py"
        )
        if loaded != (root_path.parent / member).resolve() or member not in files:
            raise ValueError(
                f"Module {name} is buiten het geïnstalleerde pakket geladen"
            )
    return _inventory_hash(files)


def _package_evidence(store: DataStore, package: PackageName) -> PackageEvidence:
    installed = version(package)
    content = None
    release = None
    try:
        content = _installed_content(package)
        release, wheel = wheel_reference(store, package, installed)
        if content != _wheel_content(wheel, package):
            raise ValueError("de geladen bestanden wijken af van de officiële wheel")
    except (OSError, ValueError, BadZipFile) as error:
        return PackageEvidence(
            version=installed,
            content_sha256=content,
            release=release,
            problem="officiële wheel ontbreekt in het referentiearchief"
            if isinstance(error, FileNotFoundError)
            else str(error),
        )
    return PackageEvidence(version=installed, content_sha256=content, release=release)


def _bundle_root() -> Path | None:
    candidates = [Path.cwd()]
    # Ook Python-aanroepen vanuit een andere werkmap kunnen Pixi uit de zip gebruiken.
    prefix = Path(sys.prefix).resolve()
    for parent in prefix.parents:
        if parent.name == ".pixi":
            candidates.append(parent.parent)
            break
    for folder in dict.fromkeys(candidates):
        if (folder / ".wswo-proef-selectie.json").exists():
            continue
        if (folder / "productiepakket.json").exists():
            return folder
        pixi = folder / "pixi.toml"
        if pixi.is_file():
            try:
                workspace = tomllib.loads(pixi.read_text(encoding="utf-8")).get(
                    "workspace", {}
                )
                if workspace.get("name") == "waterlagen-productie":
                    return folder
            except (OSError, ValueError):
                continue
    return None


def _bundle_evidence(store: DataStore, root: Path) -> BundleEvidence:
    tag, revision, commit = "", "", ""
    lock_hash = None
    try:
        metadata = json.loads((root / "productiepakket.json").read_bytes())
        tag, revision, commit = (
            metadata["release_tag"],
            metadata["revision"],
            metadata["commit"],
        )
        lock_hash = sha256_file(root / "pixi.lock")
        official, archive, manifest_hash = bundle_reference(store, tag)
        if (
            tag != official.release_tag
            or revision != official.revision
            or commit != official.commit
            or lock_hash != official.lock_sha256
            or metadata["versions"] != official.versions
            or metadata["product"] != "wswo"
        ):
            raise ValueError(
                "productierevisie, commit, pakketversies of pixi.lock wijkt af"
            )
        with ZipFile(archive) as release:
            for entry in release.infolist():
                if entry.is_dir() or entry.filename == ".datastore":
                    continue
                path = (root / entry.filename).resolve()
                if not path.is_relative_to(root.resolve()):
                    raise ValueError(f"Ongeldig pad in productiezip: {entry.filename}")
                if sha256_file(path) != _archive_file_hash(release, entry):
                    raise ValueError(f"Productiebestand wijkt af: {entry.filename}")
        return BundleEvidence(
            tag=tag,
            revision=revision,
            commit=commit,
            lock_sha256=lock_hash,
            manifest_sha256=manifest_hash,
            archive_sha256=official.assets["wswo-productie.zip"],
            versions=official.versions,
        )
    except (OSError, ValueError, KeyError, TypeError, BadZipFile) as error:
        return BundleEvidence(
            tag=tag,
            revision=revision,
            commit=commit,
            lock_sha256=lock_hash,
            problem=str(error),
        )


def capture_software(
    store: DataStore,
    *packages: PackageName,
) -> SoftwareEnvironment:
    """Meet de gebruikte software en lees eventuele officiële referenties offline."""
    bundle_root = _bundle_root()
    installed = {name: _package_evidence(store, name) for name in packages}
    bundle = _bundle_evidence(store, bundle_root) if bundle_root else None
    if (
        bundle
        and not bundle.problem
        and any(
            bundle.versions.get(name) != package.version
            for name, package in installed.items()
        )
    ):
        bundle = bundle.model_copy(
            update={"problem": "geladen pakketversies wijken af van de productiezip"}
        )
    return SoftwareEnvironment(
        packages=installed,
        runtime=RuntimeVersions(
            python=platform.python_version(),
            gdal=str(gdal.VersionInfo("RELEASE_NAME")),
            proj=pyproj.proj_version_str,
            rasterio_gdal=rasterio.__gdal_version__,
            rasterio_proj=rasterio.__proj_version__,
        ),
        bundle=bundle,
    )


def verified_patch_package(
    store: DataStore,
    run: Path,
    evidence: PatchEvidence,
    *,
    dependency: tuple[str, ...] = (),
) -> PackageEvidence:
    """Maak aanvullend pakketbewijs uit de originele run zonder die te wijzigen."""
    original = (run / "run.json").read_bytes()
    if hashlib.sha256(original).hexdigest() != evidence.original_run_sha256:
        raise ValueError("Softwarepatch hoort bij een andere productie.")
    metadata = json.loads(original)
    quality = (run / "kwaliteit.json").read_bytes()
    control = metadata["quality_control"]
    if (
        control["status"] != "complete"
        or hashlib.sha256(quality).hexdigest() != control["report_sha256"]
        or json.loads(quality)["control_sha256"] != evidence.quality_control_sha256
    ):
        raise ValueError("Afwijkende kwaliteitscontrole voor softwarepatch.")
    step = metadata["software_provenance"]
    for role in dependency:
        step = step["dependencies"][role]
    name = evidence.patch.package
    package = PackageEvidence.model_validate(step["software"]["packages"][name])
    release, wheel = wheel_reference(store, name, package.version)
    if (
        package.content_sha256 is None
        or package.release not in (None, release)
        or package.patch not in (None, evidence)
    ):
        raise ValueError("Afwijkend pakketbewijs voor softwarepatch.")
    evidence.verify_identity(release, package.content_sha256)
    inventory = _wheel_inventory(wheel, name)
    rebuilt = _reconstructed_content(store, evidence, wheel, inventory)
    if rebuilt != package.content_sha256:
        raise ValueError("Gereconstrueerde inhoud wijkt af van de productierun.")
    return package.model_copy(
        update={"release": release, "patch": evidence, "problem": None}
    )


def _reconstructed_content(
    store: DataStore, evidence: PatchEvidence, wheel: Path, inventory: dict[str, str]
) -> str:
    if evidence.patch.base_content_sha256 != _inventory_hash(inventory):
        raise ValueError("Basisinhoud van softwarepatch wijkt af.")
    rebuilt = evidence.reconstruct(_reference_directory(store), wheel, inventory)
    return _inventory_hash(rebuilt)


def _validated_environments(
    step: SoftwareStep | None,
    *,
    stable_only: bool = False,
) -> list[tuple[list[str], SoftwareEnvironment]]:
    environments: dict[str, tuple[list[str], SoftwareEnvironment]] = {}

    def verify(item: SoftwareStep | None, path: str) -> None:
        if item is None:
            raise ValueError(
                f"{path}: softwarebewijs ontbreekt. Bereken deze stap opnieuw."
            )
        env = item.software
        expected = set(item.required_dependencies)
        if missing := expected - item.dependencies.keys():
            raise ValueError(
                f"{path}: softwarebewijs ontbreekt voor {', '.join(sorted(missing))}. Bereken deze stap opnieuw."
            )
        key = json.dumps(env.model_dump(mode="json"), sort_keys=True)
        if key not in environments:
            if not env.packages:
                raise ValueError(
                    f"{path}: pakketbewijs ontbreekt. Bereken deze stap opnieuw."
                )
            for name, package in env.packages.items():
                if (
                    package.problem
                    or package.release is None
                    or package.content_sha256 is None
                ):
                    raise ValueError(
                        f"{path}, {name} {package.version}: {package.problem or 'wheelbewijs ontbreekt'}. "
                        "Gebruik een aantoonbare release en bereken deze stap opnieuw."
                    )
                validate_wheel_identity(package.release, name, package.version)
                if package.patch is not None:
                    package.patch.verify_identity(
                        package.release, package.content_sha256
                    )
                if stable_only and (
                    "rc" in package.version or ".dev" in package.version
                ):
                    raise ValueError(
                        f"{path}, {name} {package.version}: reguliere uitgifte vereist stabiele software."
                    )
            if bundle := env.bundle:
                validate_bundle_identity(bundle.tag, bundle.revision)
                if (
                    bundle.problem
                    or not bundle.manifest_sha256
                    or not bundle.archive_sha256
                    or not bundle.lock_sha256
                    or any(
                        bundle.versions.get(name) != pkg.version
                        for name, pkg in env.packages.items()
                    )
                ):
                    raise ValueError(
                        f"{path}: productiezip onbewezen. Installeer de officiële zip."
                    )
            environments[key] = ([], env)
        environments[key][0].append(path)
        if item.dependency_inputs.keys() - item.dependencies.keys():
            raise ValueError(
                f"{path}: gebruikte tussenuitvoer verwijst naar een ontbrekende stap."
            )
        for dependency_name, dependency in item.dependencies.items():
            dependency_path = f"{path}/{dependency_name}"
            verify(dependency, dependency_path)
            if dependency is None:
                continue
            if not (used := item.dependency_inputs.get(dependency_name)):
                raise ValueError(
                    f"{dependency_path}: de gebruikte tussenuitvoer ontbreekt in het bewijs."
                )
            if any(
                dependency.outputs.get(name) != digest for name, digest in used.items()
            ):
                raise ValueError(
                    f"{dependency_path}: de tussenuitvoer wijkt af van de gebruikte invoer."
                )

    if step is None:
        raise ValueError(
            "Softwarebewijs van de productie ontbreekt. Maak een nieuwe run."
        )
    verify(step, step.name)
    return list(environments.values())


def validate_software_record(step: SoftwareStep, *, stable_only: bool = False) -> None:
    """Controleer de structuur en hashrelaties van het vastgelegde softwarebewijs."""
    _validated_environments(step, stable_only=stable_only)


def check_release_references(
    store: DataStore, step: SoftwareStep | None
) -> Iterator[tuple[str, Path, Exception | None]]:
    """Controleer elke release lokaal en vermeld alle stappen die ernaar verwijzen."""
    root = _reference_directory(store)
    wheel_uses: dict[
        tuple[PackageName, str], dict[str, tuple[PackageEvidence, list[str]]]
    ] = {}
    bundle_uses: dict[str, dict[str, tuple[BundleEvidence, list[str]]]] = {}
    for paths, environment in _validated_environments(step):
        for name, package in environment.packages.items():
            claims = wheel_uses.setdefault((name, package.version), {})
            _, affected = claims.setdefault(package.model_dump_json(), (package, []))
            affected.extend(paths)
        if bundle := environment.bundle:
            claims_for_tag = bundle_uses.setdefault(bundle.tag, {})
            fingerprint = json.dumps(bundle.model_dump(mode="json"), sort_keys=True)
            _, affected = claims_for_tag.setdefault(fingerprint, (bundle, []))
            affected.extend(paths)

    for (name, package_version), claims in wheel_uses.items():
        location = root / "wheels" / name / package_version
        try:
            official, wheel = wheel_reference(store, name, package_version)
            inventory = _wheel_inventory(wheel, name)
            content_sha256 = _inventory_hash(inventory)
        except (OSError, ValueError, BadZipFile) as error:
            paths = [path for _, affected in claims.values() for path in affected]
            yield f"{', '.join(paths)}, {name} {package_version}", location, error
            continue
        for package, paths in claims.values():
            label = f"{', '.join(paths)}, {name} {package_version}"
            expected = content_sha256
            if package.patch is not None:
                try:
                    expected = _reconstructed_content(
                        store, package.patch, wheel, inventory
                    )
                except (OSError, ValueError, BadZipFile) as error:
                    yield label, location, error
                    continue
            if official != package.release or expected != package.content_sha256:
                yield label, location, ValueError("wheel of bestandsinhoud wijkt af")
            else:
                yield label, wheel, None

    for tag, claims_for_tag in bundle_uses.items():
        location = root / "bundles" / tag
        try:
            official_bundle, archive, manifest_hash = bundle_reference(store, tag)
        except (OSError, ValueError, KeyError) as error:
            paths = [
                path for _, affected in claims_for_tag.values() for path in affected
            ]
            yield f"{', '.join(paths)}, {tag}", location, error
            continue
        for bundle, paths in claims_for_tag.values():
            label = f"{', '.join(paths)}, {tag}"
            if (
                manifest_hash != bundle.manifest_sha256
                or official_bundle.release_tag != tag
                or official_bundle.assets.get("wswo-productie.zip")
                != bundle.archive_sha256
                or official_bundle.lock_sha256 != bundle.lock_sha256
                or official_bundle.revision != bundle.revision
                or official_bundle.commit != bundle.commit
                or official_bundle.versions != bundle.versions
            ):
                yield (
                    label,
                    location,
                    ValueError("zip, manifest, revisie, commit of pixi.lock wijkt af"),
                )
            else:
                yield label, archive, None


def verify_software_steps(
    store: DataStore,
    step: SoftwareStep | None,
) -> dict[str, object]:
    """Verifieer structuur en officiële wheel- en ZIP-referenties offline."""
    errors = []
    first_error = None
    for label, location, error in check_release_references(store, step):
        if error is not None:
            if first_error is None:
                first_error = error
            reference = (
                "productiezipreferentie"
                if "bundles" in location.parts[-2:]
                else "wheelreferentie"
            )
            errors.append(f"{label}: herstel de officiële {reference}. {error}")
    if errors:
        raise ValueError("\n".join(errors)) from first_error
    assert step is not None
    return step.model_dump(mode="json")
