"""Reproduceer tekstwijzigingen zonder code uit de patch of wheel uit te voeren."""

import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Annotated
from urllib.request import urlopen
from zipfile import ZipFile

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

from waterlagen._run_lock import cache_lock
from waterlagen.datastore import DataStore
from waterlagen.official_releases import (
    PackageName,
    Sha256,
    WheelRelease,
    _reference_directory,
)

_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
_Commit = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]


class FileEdit(BaseModel):
    """Een aaneengesloten wijziging per module, met een bytepositie in UTF-8."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    member: str
    before_sha256: Sha256
    after_sha256: Sha256
    offset: int = Field(ge=0, strict=True)
    remove: str
    insert: str

    def apply(self, source: bytes) -> bytes:
        """Controleer en wijzig uitsluitend de opgegeven bytes in het geheugen."""
        old = self.remove.encode()
        if (
            hashlib.sha256(source).hexdigest() != self.before_sha256
            or not source.startswith(old, self.offset)
            or self.remove == self.insert
        ):
            raise ValueError(f"Ongeldig begin van softwarepatch voor {self.member}")
        result = (
            source[: self.offset]
            + self.insert.encode()
            + source[self.offset + len(old) :]
        )
        if hashlib.sha256(result).hexdigest() != self.after_sha256:
            raise ValueError(
                f"Afwijkend resultaat van softwarepatch voor {self.member}"
            )
        return result


class WheelPatch(BaseModel):
    """Openbare wijziging ten opzichte van een onveranderlijke basisrelease."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    package: PackageName
    version: str
    wheel_sha256: Sha256
    base_content_sha256: Sha256
    result_content_sha256: Sha256
    edits: tuple[FileEdit, ...] = Field(min_length=1)

    def canonical_bytes(self) -> bytes:
        """Geef de exacte, ook in het pakket opgenomen patch als JSON."""
        return (
            json.dumps(self.model_dump(mode="json"), sort_keys=True, indent=2) + "\n"
        ).encode()


def cache_public_patch(store: DataStore, *, commit: str, sha256: str) -> WheelPatch:
    """Haal de openbare patch op via een vaste commit en bewaar de exacte bytes."""
    commit = TypeAdapter(_Commit).validate_python(commit)
    sha256 = TypeAdapter(Sha256).validate_python(sha256)
    url = patch_url(commit, sha256)
    target = _reference_directory(store) / "patches" / commit / f"{sha256}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    with cache_lock(target):
        with urlopen(url, timeout=30) as response:
            payload = response.read(1024 * 1024 + 1)
        if len(payload) > 1024 * 1024 or hashlib.sha256(payload).hexdigest() != sha256:
            raise ValueError("Ongeldige grootte of SHA-256 van openbare softwarepatch.")
        change = WheelPatch.model_validate_json(payload)
        if change.canonical_bytes() != payload:
            raise ValueError("Softwarepatch heeft geen canonieke JSON-vorm.")
        if target.exists():
            if target.read_bytes() != payload:
                raise ValueError("Bestaande patchreferentie wijkt af.")
        else:
            with target.open("xb") as file:
                file.write(payload)
    return change


def patch_url(commit: str, sha256: str) -> str:
    """Geef de onveranderlijke openbare bron van een softwarepatch."""
    return (
        "https://raw.githubusercontent.com/d2hydro/waterlagen/"
        f"{commit}/docs/reference/patches/{sha256}.json"
    )


class PatchEvidence(BaseModel):
    """Koppel de openbare patch aan de historische run en de controlekaart."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    patch: WheelPatch
    sha256: Sha256
    commit: _Commit
    url: str
    impact: _Text
    quality_control_sha256: Sha256
    original_run_sha256: Sha256

    def verify_identity(self, release: WheelRelease, result: str) -> None:
        """Controleer de ingesloten patch en de vaste openbare vindplaats offline."""
        change = self.patch
        url = patch_url(self.commit, self.sha256)
        if (
            self.url != url
            or self.sha256 != hashlib.sha256(change.canonical_bytes()).hexdigest()
            or change.package != release.package
            or change.version != release.version
            or change.wheel_sha256 != release.sha256
            or change.result_content_sha256 != result
            or change.base_content_sha256 == result
        ):
            raise ValueError(
                "Softwarepatch wijkt af van release, inhoud of openbare referentie."
            )
        members: set[str] = set()
        for edit in change.edits:
            path = PurePosixPath(edit.member)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "\\" in edit.member
                or ":" in edit.member
                or path.suffix != ".py"
                or path.as_posix() != edit.member
                or edit.member in members
                or edit.before_sha256 == edit.after_sha256
            ):
                raise ValueError("Ongeldig of dubbel modulepad in softwarepatch.")
            members.add(edit.member)

    def reconstruct(
        self, root: Path, wheel: Path, inventory: dict[str, str]
    ) -> dict[str, str]:
        """Verifieer de onafhankelijke kopie en reconstrueer de module-inventaris."""
        cached = root / "patches" / self.commit / f"{self.sha256}.json"
        if cached.read_bytes() != self.patch.canonical_bytes():
            raise ValueError(
                "Openbare softwarepatch wijkt af van de lokale referentie."
            )
        result = inventory.copy()
        with ZipFile(wheel) as archive:
            for edit in self.patch.edits:
                if inventory.get(edit.member) != edit.before_sha256:
                    raise ValueError(
                        "Module in softwarepatch wijkt af van de basiswheel."
                    )
                content = edit.apply(archive.read(edit.member))
                result[edit.member] = hashlib.sha256(content).hexdigest()
        return result
