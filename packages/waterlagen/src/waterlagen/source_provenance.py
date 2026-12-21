"""Vastgelegde bronbestanden voor productie en offline verificatie."""

import json
import shutil
from collections.abc import Callable, Collection, Iterator, Mapping
from datetime import datetime
from ipaddress import ip_address
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, StringConstraints

from waterlagen._download_conversion import (
    GEOPACKAGE_ZIP_CONVERSION,
    GEOPACKAGE_ZIP_CRS_CONVERSION,
    incomplete_conversion_parameter,
)
from waterlagen._filesystem import (
    replace_file,
)
from waterlagen._filesystem import (
    sha256_file as sha256_file,
)
from waterlagen._filesystem import (
    write_json as write_json,
)
from waterlagen._run_lock import cache_lock
from waterlagen.datastore import DataStore
from waterlagen.software_provenance import SoftwareStep

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
ACQUISITION_MODE = "acquisition_mode"
ARCHIVED_MEMBER = "archived_geopackage_sha256"
ReceiptOperation = Literal["download", "conversion"]


class SourceOrigin(BaseModel):
    """Herkomst voor de bytes van één bestand."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    source: str | None = None
    supplier: str | None = None
    version: str | None = None
    reference_date: str | None = None
    original_filename: str | None = None
    download_url: str | None = None
    downloaded_at: datetime | None = None
    license: str | None = None
    rights: str | None = None
    archive_allowed: bool | None = None


class FileReference(BaseModel):
    """Logische vindplaats en de verwachte inhoud."""

    datastore_key: str
    relative_path: str
    sha256: Sha256


class SourceFile(BaseModel):
    """Bewijs van één bestand of een expliciet ontbrekende invoer."""

    operation: Literal["download", "conversion", "selection", "use"]
    reference: FileReference | None = None
    origin: SourceOrigin = SourceOrigin()
    parents: dict[str, "SourceFile"] = {}
    details: dict[str, str | int] = {}
    software: SoftwareStep | None = None
    problem: (
        Literal[
            "legacy",
            "unknown_conversion",
            "missing_download",
            "archive_denied",
            "archive_failed",
        ]
        | None
    ) = None

    def files(self) -> Iterator["SourceFile"]:
        """Geef deze invoer en alle voorgangers in de keten."""
        yield self
        for parent in self.parents.values():
            yield from parent.files()

    def with_verified_location(self, reference: FileReference) -> "SourceFile":
        """Gebruik een geverifieerde vindplaats voor bestanden met dezelfde SHA-256."""
        current = self.reference
        if current is not None and current.sha256 == reference.sha256:
            current = reference
        return self.model_copy(
            update={
                "reference": current,
                "parents": {
                    name: parent.with_verified_location(reference)
                    for name, parent in self.parents.items()
                },
            }
        )


def has_source_receipt(receipt: SourceFile | None, operation: ReceiptOperation) -> bool:
    """Controleer de ontvangstvorm en bij omzetting de oorspronkelijke download."""
    if receipt is None or receipt.reference is None or receipt.operation != operation:
        return False
    return operation == "download" or any(
        parent.operation == "download" and parent.reference is not None
        for parent in receipt.parents.values()
    )


def archive_directory(store: DataStore) -> Path:
    """Geef de interne archiefmap van de geselecteerde datastore."""
    return store.source_archive_dir or store.source_data_dir / "_source_archive"


def _archive_path(store: DataStore, sha256: str) -> Path:
    return archive_directory(store) / sha256[:2] / sha256


def _archive_locations(store: DataStore, digest: str) -> list[Path]:
    """Lees het primaire en eventueel een aanvullend archief op hash."""
    paths = [_archive_path(store, digest)]
    if extra := store.source_archive_extra_dir:
        paths.append(extra / digest[:2] / digest)
    return paths


def _archive_file(store: DataStore, path: Path, digest: str) -> None:
    target = _archive_path(store, digest)
    target.parent.mkdir(parents=True, exist_ok=True)
    with cache_lock(target):
        if target.is_file() and sha256_file(target) == digest:
            return
        with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
        try:
            shutil.copyfile(path, temporary)
            if sha256_file(temporary) != digest:
                raise ValueError(f"Bronbestand veranderde tijdens archiveren: {path}")
            replace_file(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


def archive_local_source(store: DataStore, path: Path, *, sha256: Sha256) -> Path:
    """Neem een lokaal origineel met aantoonbare archieftoestemming op."""
    origin = complete_origin(store, sha256, SourceOrigin())
    if origin.archive_allowed is not True:
        raise ValueError(f"Toestemming voor intern archiveren ontbreekt voor {sha256}.")
    if sha256_file(path) != sha256:
        raise ValueError(f"Lokaal bronbestand heeft afwijkende SHA-256: {path}")
    _archive_file(store, path, sha256)
    return _archive_path(store, sha256)


def _roots(store: DataStore) -> dict[str, Path]:
    roots = {
        **{
            key: value
            for key, value in store.model_dump().items()
            if key.endswith("_dir") and isinstance(value, Path)
        },
        "ahn_download_dir": store.ahn_download_directory,
        **{f"ahn{v}_tiles": store.ahn_tiles(v) for v in (4, 5, 6)},
        **{f"ahn{v}_generation": store.ahn_generation(v) for v in (4, 5, 6)},
    }
    return dict(sorted(roots.items(), key=lambda item: -len(item[1].resolve().parts)))


def _reference(store: DataStore, path: Path, digest: str) -> FileReference:
    for key, root in _roots(store).items():
        if path.is_relative_to(root.resolve()) and path != root.resolve():
            return FileReference(
                datastore_key=key,
                relative_path=path.relative_to(root.resolve()).as_posix(),
                sha256=digest,
            )
    for key in ("bag_file", "bgt_file", "brp_file", "top10nl_file"):
        configured = getattr(store, key)
        if configured and path == configured.resolve():
            return FileReference(
                datastore_key=key, relative_path=path.name, sha256=digest
            )
    return FileReference(
        datastore_key="source_archive", relative_path=digest, sha256=digest
    )


def resolve_source_file(
    store: DataStore,
    reference: FileReference,
    *,
    reject_changed_source: bool = False,
) -> Path:
    """Vind het bestand via de datastore of het archief en controleer SHA-256."""
    relative = PurePosixPath(reference.relative_path)
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or any("\\" in part or ":" in part for part in relative.parts)
    ):
        raise ValueError("Ongeldig relatief pad voor bronbestand")
    key = reference.datastore_key
    root = _roots(store).get(key)
    candidates = []
    if root is not None:
        candidate = root.joinpath(*relative.parts).resolve()
        if candidate.is_relative_to(root.resolve()):
            candidates.append(candidate)
    elif key in ("bag_file", "bgt_file", "brp_file", "top10nl_file"):
        if (path := getattr(store, key)) is not None:
            candidates.append(path)
    candidates.extend(_archive_locations(store, reference.sha256))
    changed = False
    for path in candidates:
        if path.is_file():
            if sha256_file(path) == reference.sha256:
                return path
            changed = True
            if reject_changed_source:
                break
    if changed:
        raise ValueError(f"Bronbestand heeft afwijkende SHA-256: {reference.sha256}")
    raise FileNotFoundError(f"Bronbestand ontbreekt: {reference.sha256}")


def _supplement(store: DataStore, digest: str, source: str | None) -> SourceOrigin:
    path = store.source_metadata_file or store.source_data_dir / "source_metadata.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return SourceOrigin()
    if not isinstance(payload, dict):
        raise ValueError(f"Verwacht een bronregister met SHA-256-sleutels: {path}")
    policy = payload.get(f"source:{source}", {}) if source else {}
    fields = {**policy, **payload.get(digest, {})}
    if policy.get("archive_allowed") is False:
        fields["archive_allowed"] = False
    return SourceOrigin.model_validate(fields)


def complete_origin(
    store: DataStore, digest: str, origin: SourceOrigin
) -> SourceOrigin:
    """Vul onbekende bronvelden aan met gegevens voor precies deze SHA-256."""
    supplement = _supplement(store, digest, origin.source)
    return SourceOrigin.model_validate(
        {
            **supplement.model_dump(exclude_none=True),
            **origin.model_dump(exclude_none=True),
            # Een expliciet archiefverbod heeft voorrang.
            **(
                {"archive_allowed": False}
                if supplement.archive_allowed is False
                else {}
            ),
        }
    )


def derived_origin(sources: Collection[SourceFile]) -> SourceOrigin:
    """Neem de toestemming voor intern kopiëren over van alle gebruikte ouders."""
    permissions = [
        file.origin.archive_allowed
        for source in sources
        for file in source.files()
        if file.reference is not None
    ]
    return SourceOrigin(
        archive_allowed=all(permissions)
        if permissions and None not in permissions
        else (False if False in permissions else None)
    )


def capture_source_file(
    store: DataStore,
    path: Path,
    *,
    origin: SourceOrigin = SourceOrigin(),
    operation: Literal["download", "conversion", "selection", "use"] = "use",
    parents: dict[str, SourceFile] | None = None,
    details: dict[str, str | int] | None = None,
    unknown_conversion: bool = False,
    archive: bool = True,
    reference_path: Path | None = None,
) -> SourceFile:
    """Leg bestandsinhoud vast en archiveer alleen met toestemming.

    Geef bij voorbereide bytes met `reference_path` de definitieve locatie op.
    """
    path = path.resolve()
    digest = sha256_file(path)
    origin = complete_origin(store, digest, origin)
    problem: (
        Literal["unknown_conversion", "archive_denied", "archive_failed"] | None
    ) = "unknown_conversion" if unknown_conversion else None
    if archive and origin.archive_allowed is True:
        try:
            _archive_file(store, path, digest)
        except OSError:
            problem = problem or "archive_failed"
    elif archive and origin.archive_allowed is False:
        problem = problem or "archive_denied"
    location = path
    if reference_path is not None:
        location = reference_path.parent.resolve() / reference_path.name
    return SourceFile(
        operation=operation,
        reference=_reference(store, location, digest),
        origin=origin,
        parents=parents or {},
        details=details or {},
        problem=problem,
    )


def public_download_url(url: str) -> str | None:
    """Verwijder authenticatie, queryparameters en fragmenten uit een bron-URL."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("https", "http") or not parsed.hostname:
            return None
        if "." not in parsed.hostname or parsed.hostname.endswith(
            (".local", ".internal")
        ):
            return None
        try:
            address = ip_address(parsed.hostname)
        except ValueError:
            pass
        else:
            if not address.is_global:
                return None
        return urlunsplit((parsed.scheme, parsed.hostname, parsed.path, "", ""))
    except ValueError:
        return None


def _original_basename(value: str) -> str:
    return value.replace("\\", "/").rsplit("/", 1)[-1]


def public_source_file(source: SourceFile) -> dict[str, object]:
    """Maak openbaar bewijs met hashverwijzingen en toegestane bronvelden."""
    origin = source.origin.model_dump(mode="json", exclude={"archive_allowed"})
    if url := source.origin.download_url:
        origin["download_url"] = public_download_url(url)
    if filename := source.origin.original_filename:
        origin["original_filename"] = _original_basename(filename)
    return {
        "operation": source.operation,
        "reference": (
            FileReference(
                datastore_key="source_archive",
                relative_path=source.reference.sha256,
                sha256=source.reference.sha256,
            ).model_dump()
            if source.reference
            else None
        ),
        "origin": origin,
        "details": source.details,
        "parents": {
            name: public_source_file(parent) for name, parent in source.parents.items()
        },
    }


def public_receipt_identity(receipt: SourceFile) -> str:
    """Identificeer een hergebruikte ontvangst aan de hand van het openbare bronbewijs."""
    return json.dumps(public_source_file(receipt), sort_keys=True)


def evidence_path(path: Path) -> Path:
    """Geef de korte locatie van het interne ontvangstbewijs naast het bronbestand."""
    return path.with_name(path.name + ".src.json")


def _read_receipt(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def _match_receipt(payload: object, digest: str) -> SourceFile | None:
    if isinstance(payload, dict) and isinstance(payload.get("receipts"), dict):
        payload = payload["receipts"].get(digest)
    if payload is None:
        return None
    try:
        record = SourceFile.model_validate(payload)
    except ValueError:
        return None
    if record.reference and record.reference.sha256 == digest:
        return record
    return None


def _receipt_for_digest(path: Path, digest: str, payload: object) -> SourceFile | None:
    if record := _match_receipt(payload, digest):
        return record
    previous_directory = path.with_name(path.name + ".source")
    if previous_directory.is_dir():
        previous = previous_directory / f"{digest}.json"
        if record := _match_receipt(_read_receipt(previous), digest):
            return record
    legacy = path.with_name(path.name + ".source.json")
    return _match_receipt(_read_receipt(legacy), digest)


def read_evidence(
    path: Path, *, verified_sha256: str | None = None
) -> SourceFile | None:
    """Lees het bewijs voor de aanwezige bytes, ook uit een oud ontvangstbestand."""
    try:
        receipt = evidence_path(path)
        if (
            not receipt.is_file()
            and not path.with_name(path.name + ".source.json").is_file()
            and not path.with_name(path.name + ".source").is_dir()
        ):
            return None
        digest = verified_sha256 or sha256_file(path)
        return _receipt_for_digest(path, digest, _read_receipt(receipt))
    except OSError:
        return None


def _has_download_release_evidence(record: SourceFile) -> bool:
    if record.problem in {"legacy", "unknown_conversion"} or record.software is None:
        return False
    parameters = record.software.parameters
    if (
        "conversion" not in parameters
        or parameters["conversion"] != record.details.get("conversion")
        or incomplete_conversion_parameter(parameters) is not None
    ):
        return False
    environment = record.software.software
    package = environment.packages.get("waterlagen")
    return (
        package is not None
        and package.release is not None
        and package.content_sha256 is not None
        and not package.problem
        and (environment.bundle is None or not environment.bundle.problem)
    )


def archive_extracted_geopackage(store: DataStore, receipt: SourceFile) -> Path:
    """Archiveer het gebruikte GeoPackage uit een aantoonbare ZIP-ontvangst.

    De hash hoort bij het gebruikte bestand na de eventuele CRS-controle.
    Dit bewijst niet dat de oorspronkelijke ZIP nog reproduceerbaar is.
    """
    from waterlagen.software_provenance import (
        validate_software_record,
        verify_software_steps,
    )

    step = receipt.software
    used = receipt.reference
    original = receipt.parents.get("input_1")
    if (
        used is None
        or receipt.operation != "conversion"
        or not _has_download_release_evidence(receipt)
        or step is None
        or step.parameters.get("conversion")
        not in (GEOPACKAGE_ZIP_CONVERSION, GEOPACKAGE_ZIP_CRS_CONVERSION)
        or step.outputs != {"file": used.sha256}
        or PurePosixPath(str(step.parameters["member"])).name
        != receipt.origin.original_filename
        or len(receipt.parents) != 1
        or original is None
        or original.reference is None
        or original.operation != "download"
        or original.problem in {"legacy", "unknown_conversion", "missing_download"}
        or original.parents
        or not original.origin.download_url
        or original.origin.downloaded_at is None
        or original.reference.sha256 == used.sha256
        or step.inputs != {"input_1": original.reference.sha256}
    ):
        raise ValueError("Onvolledig of afwijkend bewijs voor de ZIP-extractie.")
    validate_software_record(step, stable_only=True)
    verify_software_steps(store, step)
    origin = complete_origin(store, original.reference.sha256, original.origin)
    result = complete_origin(store, used.sha256, receipt.origin)
    if (
        origin.archive_allowed is not True
        or result.archive_allowed is False
        or original.problem == "archive_denied"
        or receipt.problem == "archive_denied"
    ):
        raise ValueError("Toestemming voor intern archiveren ontbreekt.")
    _validate_source_fields(
        original, origin, "ZIP", traced=False, internal=True, for_trial=False
    )
    target = _archive_path(store, used.sha256)
    if target.exists():
        if sha256_file(target) != used.sha256:
            raise ValueError("Het archiefexemplaar heeft een afwijkende SHA-256.")
        return target
    path = resolve_source_file(store, used, reject_changed_source=True)
    _archive_file(store, path, used.sha256)
    return target


def _prefer_existing_evidence(previous: SourceFile, download: SourceFile) -> bool:
    return previous.problem not in {"legacy", "unknown_conversion"} and not (
        _has_download_release_evidence(download)
        and not _has_download_release_evidence(previous)
    )


def prepare_download_receipt(
    path: Path,
    download: SourceFile,
    *,
    write: Callable[[Path, object], None],
) -> bool:
    """Schrijf het ontvangstbewijs en geef aan of de bytes al op het doel staan."""
    if download.reference is None:
        raise ValueError(f"Bronverwijzing ontbreekt: {path}")
    digest = download.reference.sha256
    receipt = evidence_path(path)
    # Leesfouten anders dan een ontbrekend bestand mogen bestaand bewijs niet wissen.
    payload = _read_receipt(receipt)
    try:
        current_digest = sha256_file(path)
    except FileNotFoundError:
        current_digest = None
    previous = (
        _receipt_for_digest(path, current_digest, payload) if current_digest else None
    )
    same_bytes = current_digest == digest
    if (
        same_bytes
        and previous is not None
        and _prefer_existing_evidence(previous, download)
    ):
        return True

    prepared = download.model_dump(mode="json")
    if previous is not None and current_digest is not None and not same_bytes:
        prepared = {
            "receipts": {
                current_digest: previous.model_dump(mode="json"),
                digest: prepared,
            }
        }
    write(receipt, prepared)
    return same_bytes


def relocate_evidence(
    store: DataStore,
    staged: Path,
    target: Path,
    *,
    verified_sha256: str,
    previous_path: Path | None = None,
) -> None:
    """Bereid het ontvangstbewijs voor op de definitieve locatie van deze bytes."""
    record = _receipt_for_digest(
        staged, verified_sha256, _read_receipt(evidence_path(staged))
    )
    if record is None:
        raise ValueError(
            f"Ontvangstbewijs voor te verplaatsen bron ontbreekt: {staged}"
        )
    if previous_path is not None and previous_path != target:
        previous = read_evidence(previous_path)
        if (
            previous is not None
            and previous.reference is not None
            and previous.reference.sha256 == verified_sha256
            and _prefer_existing_evidence(previous, record)
        ):
            record = previous
    final = record.with_verified_location(
        _reference(store, target.parent.resolve() / target.name, verified_sha256)
    )
    prepare_download_receipt(target, final, write=write_json)


def _validate_source_fields(
    source: SourceFile,
    origin: SourceOrigin,
    context: str,
    *,
    traced: bool,
    internal: bool,
    for_trial: bool = False,
) -> None:
    if source.operation == "conversion" and not traced:
        raise ValueError(f"{context}: bewijs van eerdere verwerking ontbreekt.")
    if not traced and not for_trial:
        version = (
            origin.version if (origin.version or "").strip() else origin.reference_date
        )
        fields = {
            "source": origin.source,
            "supplier": origin.supplier,
            "version of reference_date": version,
            "original_filename": _original_basename(origin.original_filename or ""),
            "license": origin.license,
            "rights": origin.rights,
        }
        missing = [
            field for field, value in fields.items() if not value or not value.strip()
        ]
        if missing:
            assert source.reference is not None
            raise ValueError(
                f"{context}: bronherkomst is onvolledig voor {source.reference.sha256} "
                f"({', '.join(missing)})."
            )
    if source.operation == "download":
        if origin.downloaded_at is None:
            raise ValueError(f"{context}: downloadherkomst ontbreekt (downloaded_at).")
        if for_trial and not (origin.original_filename or "").strip():
            raise ValueError(
                f"{context}: downloadherkomst ontbreekt (original_filename)."
            )
        if internal and not (origin.download_url or "").strip():
            raise ValueError(f"{context}: downloadherkomst ontbreekt (download_url).")


def _checked_source_groups(
    groups: Mapping[str, Mapping[str, SourceFile]],
    *,
    store: DataStore | None,
    check_archive_path: Callable[[Path], Path] | None = None,
    for_trial: bool = False,
) -> dict[str, dict[str, SourceFile]]:
    if not groups:
        raise ValueError("In deze run ontbreekt bronbewijs. Maak een nieuwe productie.")
    verified_archive: set[str] = set()
    verified_groups: dict[str, dict[str, SourceFile]] = {}
    checking: set[str] = set()

    def prepare_group(group: str) -> dict[str, SourceFile]:
        if group in checking or group not in groups:
            raise ValueError(f"Ongeldige verwijzing naar brongroep {group}.")
        if group not in verified_groups:
            checking.add(group)
            verified_groups[group] = {
                name: prepare(source, f"{group}/{name}")
                for name, source in groups[group].items()
            }
            checking.remove(group)
        return verified_groups[group]

    def prepare(
        source: SourceFile, context: str, extracted: SourceFile | None = None
    ) -> SourceFile:
        if ARCHIVED_MEMBER in source.details and (
            store is not None
            or for_trial
            or extracted is None
            or extracted.reference is None
            or source.operation != "download"
            or source.reference is None
            or source.parents
            or source.details[ARCHIVED_MEMBER] != extracted.reference.sha256
            or source.reference.sha256 == extracted.reference.sha256
        ):
            raise ValueError(
                f"{context}: ongeldige verwijzing naar uitgepakt archiefexemplaar."
            )
        if source.problem in {"legacy", "unknown_conversion"}:
            raise ValueError(f"{context}: bewijs van eerdere verwerking ontbreekt.")
        if source.problem == "missing_download":
            raise ValueError(f"{context}: ontvangstbewijs van de download ontbreekt.")
        extraction = (
            source.operation == "conversion"
            and source.details.get("conversion")
            in (GEOPACKAGE_ZIP_CONVERSION, GEOPACKAGE_ZIP_CRS_CONVERSION)
            and source.parents.keys() == {"input_1"}
        )
        parents = {
            name: prepare(parent, f"{context}/{name}", source if extraction else None)
            for name, parent in source.parents.items()
        }
        reference = source.reference
        if reference is None:
            return (
                source
                if store is None
                else source.model_copy(update={"parents": parents})
            )
        origin = (
            source.origin
            if store is None
            else complete_origin(store, reference.sha256, source.origin)
        )
        upstream = source.details.get("upstream_group")
        if upstream is not None:
            if not isinstance(upstream, str):
                raise ValueError(f"{context}: ongeldige verwijzing naar een brongroep.")
            upstream_files = list(prepare_group(upstream).values())
        else:
            upstream_files = []
        ancestors = [*parents.values(), *upstream_files]
        traced = any(
            file.reference for ancestor in ancestors for file in ancestor.files()
        )
        _validate_source_fields(
            source,
            origin,
            context,
            traced=traced,
            internal=store is not None,
            for_trial=for_trial,
        )
        if store is None:
            return source
        if for_trial:
            return source.model_copy(update={"origin": origin, "parents": parents})
        if origin.archive_allowed is None and ancestors:
            origin = origin.model_copy(
                update={"archive_allowed": derived_origin(ancestors).archive_allowed}
            )
        if origin.archive_allowed is not True:
            raise ValueError(
                f"{context}: toestemming voor intern archiveren ontbreekt."
            )
        if reference.sha256 not in verified_archive:
            archived = _archive_path(store, reference.sha256)
            if not any(
                location.is_file() and sha256_file(location) == reference.sha256
                for location in _archive_locations(store, reference.sha256)
            ):
                if check_archive_path is not None:
                    check_archive_path(archived)
                try:
                    path = resolve_source_file(store, reference)
                except FileNotFoundError:
                    # Alleen een ontbrekende transport-ZIP kan worden verantwoord
                    # met het daadwerkelijk gebruikte lid. Een hashfout blijft fataal.
                    if extracted is None or extracted.reference is None:
                        raise
                    digest = extracted.reference.sha256
                    if check_archive_path is not None:
                        check_archive_path(_archive_path(store, digest))
                    archive_extracted_geopackage(store, extracted)
                    verified_archive.add(digest)
                    return source.model_copy(
                        update={
                            "origin": origin,
                            "details": {**source.details, ARCHIVED_MEMBER: digest},
                        }
                    )
                _archive_file(store, path, reference.sha256)
            verified_archive.add(reference.sha256)
        return source.model_copy(update={"origin": origin, "parents": parents})

    return {group: prepare_group(group) for group in groups}


def validate_public_source_fields(
    groups: Mapping[str, Mapping[str, SourceFile]],
    *,
    for_trial: bool = False,
) -> None:
    """Controleer bronvelden en voorouders zonder toegang tot het interne archief."""
    _checked_source_groups(groups, store=None, for_trial=for_trial)


def prepare_public_source_files(
    store: DataStore,
    groups: Mapping[str, Mapping[str, SourceFile]],
    *,
    check_archive_path: Callable[[Path], Path] | None = None,
) -> dict[str, dict[str, dict[str, object]]]:
    """Controleer bronbewijs offline en geef de openbare gegevens bij volledig bewijs.

    Ontbrekende verklaringen mogen worden aangevuld voor de geregistreerde SHA-256.
    Herstel archiefkopieën alleen uit een lokale, inhoudelijk geverifieerde vindplaats.
    Een opgegeven padcontrole kan het schrijven van een archiefkopie weigeren.
    """
    return {
        group: {name: public_source_file(source) for name, source in files.items()}
        for group, files in _checked_source_groups(
            groups,
            store=store,
            check_archive_path=check_archive_path,
        ).items()
    }


def prepare_trial_source_files(
    store: DataStore, groups: Mapping[str, Mapping[str, SourceFile]]
) -> dict[str, dict[str, dict[str, object]]]:
    """Beschrijf apart gecontroleerde proefbronnen zonder archiefkopieën te maken."""
    return {
        group: {name: public_source_file(source) for name, source in files.items()}
        for group, files in _checked_source_groups(
            groups, store=store, for_trial=True
        ).items()
    }
