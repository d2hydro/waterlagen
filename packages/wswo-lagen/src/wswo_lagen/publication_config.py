"""Uitgiftebesluiten en vaste gegevens uit een gekozen publicatie.toml."""

import re
import tomllib
from ipaddress import IPv6Address, ip_address
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints

from waterlagen.source_provenance import Sha256

Dataset = Literal["functioneel_landgebruik", "dem", "inwoners", "autos"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]

# RFC 3987 §2.2, inclusief de toegestane gebieden in de aanvullende Unicode-vlakken.
_UCSCHAR = (
    r"\u00a0-\ud7ff\uf900-\ufdcf\ufdf0-\uffef"
    + "".join(
        f"{chr(plane << 16)}-{chr((plane << 16) + 0xFFFD)}" for plane in range(1, 14)
    )
    + r"\U000e1000-\U000efffd"
)
_IPCHAR = rf"A-Za-z0-9._~!$&'()*+,;=:@\-{_UCSCHAR}"
_PCT_ENCODED = r"%[0-9a-fA-F]{2}"
_IRI_PATH = re.compile(rf"(?:[{_IPCHAR}/]|{_PCT_ENCODED})*")
_IRI_FRAGMENT = re.compile(rf"(?:[{_IPCHAR}/?]|{_PCT_ENCODED})*")
_AUTHORITY = re.compile(
    rf"(?:\[(?P<ipv6>[0-9a-fA-F:.]+)\]|(?P<host>[A-Za-z0-9.\-{_UCSCHAR}]+))"
    r"(?::(?P<port>[0-9]+))?"
)


def validate_web_address(value: str) -> str:
    """Valideer een absolute openbare HTTP(S)-IRI zonder gegevens weg te filteren."""
    # urlsplit verwijdert sommige controletekens vóór het splitsen.
    if re.search(r"[\x00-\x20\x7f-\x9f]", value):
        raise ValueError("Ongeldige openbare IRI: gebruik geldige tekencodering.")
    try:
        parts = urlsplit(value)
    except ValueError as error:
        raise ValueError("Ongeldige openbare IRI: ongeldige host of poort.") from error
    if not _IRI_PATH.fullmatch(parts.path) or not _IRI_FRAGMENT.fullmatch(
        parts.fragment
    ):
        raise ValueError(
            "Ongeldige openbare IRI: gebruik toegestane tekens in het pad en fragment."
        )
    authority = _AUTHORITY.fullmatch(parts.netloc)
    if (
        parts.scheme not in {"https", "http"}
        or authority is None
        or "?" in value.split("#", 1)[0]
    ):
        raise ValueError(
            "Ongeldige openbare IRI: gebruik een geldige host zonder inlog- of querygegevens."
        )
    if (port := authority["port"]) is not None:
        digits = port.lstrip("0")
        if not digits or len(digits) > 5 or int(digits) > 65535:
            raise ValueError("Ongeldige openbare IRI: gebruik een geldige poort.")
    ipv6 = authority["ipv6"]
    host = (ipv6 or authority["host"]).lower()
    try:
        address = ip_address(host)
    except ValueError:
        if ipv6:
            raise ValueError(
                "Ongeldige openbare IRI: gebruik een geldig IPv6-adres."
            ) from None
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
        if ipv6 and not isinstance(address, IPv6Address):
            raise ValueError("Ongeldige openbare IRI: gebruik een geldig IPv6-adres.")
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
    allow_transfer: bool = False

    @property
    def pending_transfer(self) -> bool:
        return self.allow_transfer and self.status == "unconfirmed"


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
    defer_assessment: bool = False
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
    use_run_evidence: bool = False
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
