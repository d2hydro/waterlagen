"""Uitgiftebesluiten en vaste gegevens uit een gekozen publicatie.toml."""

import re
import tomllib
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints

from waterlagen.source_provenance import Sha256

Dataset = Literal["functioneel_landgebruik", "dem", "inwoners", "autos"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def validate_web_address(value: str) -> str:
    """Valideer een absolute openbare HTTP(S)-IRI zonder gegevens weg te filteren."""
    if re.search(
        r'[\s\x00-\x1f\x7f-\x9f\ud800-\udfff<>"{}|\^\x60\\]', value
    ) or re.search(r"%(?![0-9a-fA-F]{2})", value):
        raise ValueError("Ongeldige openbare IRI: gebruik geldige tekencodering.")
    parts = urlsplit(value)
    if re.search(r"[\[\]#]", parts.path + parts.fragment):
        raise ValueError(
            "Ongeldige openbare IRI: codeer gereserveerde tekens in het pad of fragment."
        )
    host = parts.hostname
    if (
        parts.scheme not in {"https", "http"}
        or not host
        or "@" in parts.netloc
        or parts.netloc.endswith(":")
        or "?" in value.split("#", 1)[0]
        or (parts.port is not None and parts.port == 0)
    ):
        raise ValueError(
            "Gebruik een geldige openbare IRI zonder inlog- of querygegevens."
        )
    try:
        address = ip_address(host)
    except ValueError:
        try:
            dns_name = host.encode("idna").decode("ascii").removesuffix(".")
        except UnicodeError:
            raise ValueError("Gebruik een geldige openbare hostnaam.") from None
        labels = dns_name.split(".")
        if (
            len(labels) < 2
            or len(dns_name) > 253
            or labels[-1] in {"local", "internal", "localhost"}
            or all(label.isdecimal() for label in labels)
            or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label, re.I)
                for label in labels
            )
        ):
            raise ValueError("Gebruik een geldige openbare hostnaam.") from None
    else:
        if not address.is_global:
            raise ValueError("Gebruik een openbaar IP-adres.")
    return value


WebAddress = Annotated[str, AfterValidator(validate_web_address)]


class _ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Decision(_ConfigModel):
    """Interne vastlegging van een uitgiftebesluit."""

    status: Literal["confirmed", "unconfirmed", "conflict"]
    reference: Text | None = None
    rationale: Text | None = None
    open_issues: tuple[Text, ...] = ()


class Publisher(_ConfigModel):
    """Gegevens van de organisatie die de productie en uitgifte draagt."""

    name: Text
    abbreviation: Text
    uri: WebAddress | None = None
    contact_point: WebAddress | None = None
    decision: Decision


class Credit(_ConfigModel):
    """Toeschrijving voor methodiek of software."""

    name: Text
    roles: tuple[Text, ...]
    uri: WebAddress | None = None

    def agent_uri(self, version_uri: str, index: int) -> str:
        """Geef de IRI waarmee deze ontwikkelaar in de metadata verschijnt."""
        return self.uri or f"{version_uri}#ontwikkelaar-{index}"


class License(_ConfigModel):
    """Publiceerbare identificatie van een licentie."""

    identifier: Text
    uri: WebAddress


class RegulatoryPolicy(_ConfigModel):
    """Toepasselijkheid van wetgeving en hoogwaardige datasets per uitgifte."""

    decision: Decision
    legislation_applies: bool | None = None
    hvd_applies: bool | None = None
    applicable_legislation: tuple[WebAddress, ...] = ()
    hvd_categories: tuple[WebAddress, ...] = ()


class DatasetPolicy(_ConfigModel):
    """Publicatiegegevens en besluit voor één laag."""

    title: Text
    description: Text
    themes: tuple[WebAddress, ...]
    keywords: tuple[Text, ...]
    license: License
    rights_statement: Text | None = None
    attribution: tuple[Text, ...] = ()
    processing: tuple[Text, ...]
    citation_preference: Text
    decision: Decision
    regulation: RegulatoryPolicy


class SourceUse(_ConfigModel):
    """Besluit over een bron in deze specifieke laag en onder deze productlicentie."""

    decision: Decision
    product_license: License | None = None
    required_product_license: License | None = None
    attribution: tuple[Text, ...] = ()
    conditions: tuple[Text, ...] = ()


class SourcePolicy(_ConfigModel):
    """Verwachte bronfeiten en afzonderlijke uitgiftebesluiten per laag."""

    source: Text
    supplier: Text
    version: Text | None = None
    reference_date: Text | None = None
    sha256: Sha256 | None = None
    license: License | None = None
    recorded_rights: Text | None = None
    evidence_urls: tuple[WebAddress, ...] = ()
    uses: dict[Dataset, SourceUse]


class PublicationConfig(_ConfigModel):
    """Vaste publicatiegegevens, centraal beheerd buiten de software."""

    publisher: Publisher
    base_url: WebAddress | None = None
    credits: tuple[Credit, ...]
    datasets: dict[Dataset, DatasetPolicy]
    sources: tuple[SourcePolicy, ...] = ()


def load_publication_config(path: Path) -> PublicationConfig:
    """Lees een expliciet gekozen TOML-bestand zonder externe opvragingen.

    Parameters
    ----------
    path : pathlib.Path
        Het te gebruiken publicatieprofiel.

    Returns
    -------
    PublicationConfig
        De instellingen en besluiten, ook als bevestiging nog ontbreekt.
    """
    with path.open("rb") as stream:
        return PublicationConfig.model_validate(tomllib.load(stream))
