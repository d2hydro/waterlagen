"""Identiteit van de gepubliceerde, vergrendelde WSWO-releaseproef."""

import json
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict
from waterlagen._filesystem import sha256_file
from waterlagen.datastore import DataStore
from waterlagen.official_releases import (
    PackageName,
    cache_official_wheel,
    wheel_reference,
)
from waterlagen.software_provenance import SoftwareStep, capture_software
from waterlagen.source_provenance import Sha256

_VERSION = r"[1-9][0-9]{3}\.(?:[1-9]|1[0-2])\.(?:0|[1-9][0-9]*)(?:rc(?:0|[1-9][0-9]*))?"
_TAG = re.compile(rf"(?:(?:waterlagen|wswo-lagen|afwateringseenheden)-v)?({_VERSION})")


class PublicationTrial(BaseModel):
    """Koppel een lokaal proefpakket aan de geselecteerde release en Pixi-lock."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    tag: str
    profile_sha256: Sha256
    lock_sha256: Sha256
    versions: dict[PackageName, str]

    def check_selection(self) -> None:
        """Controleer de release-identiteit en de twee exacte wheelversies."""
        tag = _TAG.fullmatch(self.tag)
        if tag is None or self.versions.keys() != {"waterlagen", "wswo-lagen"}:
            raise ValueError("Ongeldige WSWO-proefselectie.")
        if any(
            not re.fullmatch(_VERSION, version)
            or ("rc" in version and "rc" not in tag[1])
            for version in self.versions.values()
        ):
            raise ValueError("Ongeldige wheelversies in de WSWO-proefselectie.")

    def check_production(
        self, scope: str, run_id: object, software: SoftwareStep
    ) -> None:
        """Koppel de regionale hoofdproductie aan de vastgelegde profielkeuze."""
        self.check_selection()
        if not scope or scope == "nederland" or run_id != self.run_id:
            raise ValueError(
                "Kies een afgeronde regionale productie van deze proefselectie."
            )
        if {
            name: package.version
            for name, package in software.software.packages.items()
        } != self.versions or software.software.bundle is not None:
            raise ValueError("Het softwarebewijs hoort bij een andere proefselectie.")

    @property
    def run_id(self) -> str:
        """Geef de run-ID van deze tag."""
        return f"wswo-dordrecht-{self.tag.replace('.', '-')}"

    @property
    def dataset_version(self) -> str:
        """Geef de technische datasetversie binnen de tagmap."""
        tag = _TAG.fullmatch(self.tag)
        if tag is None:
            raise ValueError("Ongeldige WSWO-proeftag.")
        year, month, revision = tag[1].split("rc", 1)[0].split(".")
        return f"{year}.{int(month):02d}.{revision}"


def load_publication_trial(profile: Path, versions: dict[str, str]) -> PublicationTrial:
    """Lees de vastgelegde selectie en vergelijk de werkelijke profiel- en lockbytes."""
    marker = profile.with_name(".wswo-proef-selectie.json")
    selected = json.loads(marker.read_bytes())
    trial = PublicationTrial.model_validate(
        {key: selected.get(key) for key in PublicationTrial.model_fields}
    )
    trial.check_selection()
    if (
        trial.versions != versions
        or trial.profile_sha256 != sha256_file(profile)
        or trial.lock_sha256 != sha256_file(profile.with_name("pixi.lock"))
    ):
        raise ValueError(
            "Het actieve profiel, de lock of de wheels wijken af van de proefselectie."
        )
    return trial


def cache_trial_wheels(store: DataStore, trial: PublicationTrial) -> None:
    """Zet onafhankelijk wheelbewijs klaar voordat een productie dat vastlegt."""
    for name, version in trial.versions.items():
        try:
            wheel_reference(store, name, version)
        except FileNotFoundError:
            cache_official_wheel(store, name, version)
    captured = capture_software(store, *trial.versions)
    for package, evidence in captured.packages.items():
        if evidence.problem:
            raise ValueError(f"{package}: {evidence.problem}")
    if captured.bundle is not None:
        raise ValueError("De releaseproef vereist een geselecteerd profiel met wheels.")
