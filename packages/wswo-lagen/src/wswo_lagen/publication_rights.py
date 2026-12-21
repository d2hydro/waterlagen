"""Uitgiftebesluiten toetsen aan de werkelijk gebruikte bronnen."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    SerializerFunctionWrapHandler,
    StringConstraints,
    TypeAdapter,
    model_serializer,
)
from waterlagen.datastore import DataStore
from waterlagen.source_provenance import Sha256, SourceFile, SourceOrigin

from wswo_lagen.production_evidence import verify_production_evidence
from wswo_lagen.publication_config import (
    Credit,
    Dataset,
    DatasetPolicy,
    Decision,
    License,
    PublicationConfig,
    Publisher,
    SourcePolicy,
    SourceUse,
    Text,
    WebAddress,
    validate_web_address,
)
from wswo_lagen.publication_inventory import (
    LAYER_DIRECTORIES,
    PUBLICATION_VERSION_PATTERN,
)
from wswo_lagen.publication_trial_profile import PublicationTrial

PublicationVersion = Annotated[
    str, StringConstraints(pattern=PUBLICATION_VERSION_PATTERN)
]
_SOURCE_GROUPS = TypeAdapter(dict[str, dict[str, SourceFile]])
_TRIAL_SITE = "https://wswo-proefpublicatie.invalid"
_TRIAL_LAYERS: dict[Dataset, tuple[str, str]] = {
    "functioneel_landgebruik": ("Functioneel landgebruik", "ENVI"),
    "dem": ("HydroDEM", "ENVI"),
    "inwoners": ("Inwoners", "SOCI"),
    "autos": ("Personenauto’s", "TRAN"),
}
_TRIAL_RIGHTS = "Lokale releaseproef. Verspreiding en gebruik als officiële uitgifte zijn uitgesloten."


class PublicationRightsError(ValueError):
    """Een of meer besluiten blokkeren uitgifte."""

    def __init__(self, findings: list[str]) -> None:
        self.findings = tuple(findings)
        super().__init__("Uitgifte geblokkeerd. " + " | ".join(findings))


class _PublicModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PublicPublisher(_PublicModel):
    """De bevestigde creator en publisher van het datapakket."""

    name: Text
    abbreviation: Text
    uri: WebAddress
    contact_point: WebAddress


class ResolvedSourceRights(_PublicModel):
    """Uit te geven bronvermelding voor een vastgesteld bronbestand."""

    source: Text
    supplier: Text
    version: Text | None
    reference_date: Text | None
    sha256: Sha256
    license: License | None
    review_pending: bool = False
    attribution: tuple[Text, ...]
    conditions: tuple[Text, ...]
    operations: tuple[Text, ...]
    via_landuse: bool


class ResolvedPublicationRights(_PublicModel):
    """Publieke gegevens voor RIGHTS.txt, README, metadata en provenance."""

    dataset: Dataset
    version: PublicationVersion
    issued: date
    base_url: WebAddress
    publisher: PublicPublisher
    credits: tuple[Credit, ...]
    title: Text
    description: Text
    themes: tuple[WebAddress, ...]
    keywords: tuple[Text, ...]
    license: License
    rights_statement: Text
    attribution: tuple[Text, ...]
    processing: tuple[Text, ...]
    citation_preference: Text
    applicable_legislation: tuple[WebAddress, ...]
    hvd_categories: tuple[WebAddress, ...]
    sources: tuple[ResolvedSourceRights, ...]
    regulatory_review_pending: bool = False
    transfer_pending: bool = False

    @property
    def pending_reviews(self) -> tuple[str, ...]:
        pending = sorted({s.source for s in self.sources if s.review_pending})
        if self.transfer_pending:
            pending.insert(0, "Overdracht aan LVO")
        return tuple(pending)

    @model_serializer(mode="wrap")
    def serialize_rights(self, handler: SerializerFunctionWrapHandler) -> dict:
        """Behoud de canonieke bytes van bestaande, beoordeelde pakketten."""
        data = handler(self)
        if not self.regulatory_review_pending:
            data.pop("regulatory_review_pending", None)
        if not self.transfer_pending:
            data.pop("transfer_pending", None)
        for source in data.get("sources", ()):
            if not source.get("review_pending"):
                source.pop("review_pending", None)
        return data

    @property
    def version_uri(self) -> str:
        """Geef de vaste URI van de uitgifte."""
        return _version_uri(self.base_url, self.dataset, self.version)

    @property
    def citation(self) -> str:
        """Geef de datasetcitatie van deze uitgifte."""
        return (
            f"{self.publisher.name} ({self.issued.year}). {self.title} "
            f"(versie {self.version}) [Dataset]. {self.version_uri}"
        )


def _version_uri(base_url: str, dataset: Dataset, version: str) -> str:
    return f"{base_url.rstrip('/')}/{LAYER_DIRECTORIES[dataset]}/{version}/"


def _decision_findings(decision: Decision, subject: str) -> list[str]:
    findings = []
    if decision.status == "conflict":
        findings.append(f"{subject}: conflicterend uitgiftebesluit.")
    elif (
        decision.status != "confirmed"
        or not decision.reference
        or decision.reference.casefold() in {"todo", "tbd", "voorbeeld", "n.v.t."}
        or decision.reference.startswith("<")
    ):
        findings.append(f"{subject}: bevestiging met besluitreferentie ontbreekt.")
    findings.extend(f"{subject}: {issue}" for issue in decision.open_issues)
    return findings


def _is_definitive_url(value: str | None, *, allow_fragment: bool = False) -> bool:
    if value is None:
        return False
    try:
        validate_web_address(value)
    except ValueError:
        return False
    address = urlsplit(value)
    host = address.hostname or ""
    placeholders = {"example", "voorbeeld", "invalid", "test", "localhost"}
    return not placeholders.intersection(host.rstrip(".").split(".")) and (
        allow_fragment or "#" not in value
    )


def _publisher_findings(
    publisher: Publisher | PublicPublisher,
    base_url: str | None,
    credits: tuple[Credit, ...],
    version_uri: str,
) -> list[str]:
    findings = []
    if (
        publisher.name != "Landelijke Voorziening Overstromingsinformatie"
        or publisher.abbreviation != "LVO"
    ):
        findings.append("Na overdracht is LVO creator en publisher.")
    for label, value in (
        ("organisatie-URI LVO", publisher.uri),
        ("contactpunt LVO", publisher.contact_point),
        ("basis-URL", base_url),
    ):
        if not _is_definitive_url(value):
            findings.append(f"Een definitieve {label} ontbreekt.")
    roles = {credit.name: set(credit.roles) for credit in credits}
    for name in ("D2Hydro", "Hoes Wateradvies"):
        if not {"methodiek", "software"} <= roles.get(name, set()):
            findings.append(
                f"Toeschrijving voor methodiek en software ontbreekt voor {name}."
            )
    organizations = {publisher.uri: publisher.name}
    for index, credit in enumerate(credits, 1):
        if credit.uri is not None and not _is_definitive_url(
            credit.uri, allow_fragment=True
        ):
            findings.append(
                f"Toeschrijving voor {credit.name} bevat een voorbeeld-URI."
            )
        agent = credit.agent_uri(version_uri, index)
        other = organizations.setdefault(agent, credit.name)
        if other != credit.name:
            findings.append(
                f"Gebruik afzonderlijke agent-IRI's voor {other} en {credit.name}."
            )
    return findings


def _regulatory_findings(layer: DatasetPolicy) -> list[str]:
    regulation = layer.regulation
    label = f"{layer.title} — wetgeving en HVD"
    if regulation.defer_assessment:
        if (
            regulation.decision.status == "unconfirmed"
            and regulation.legislation_applies is None
            and regulation.hvd_applies is None
            and not regulation.applicable_legislation
            and not regulation.hvd_categories
        ):
            return []
        return [f"{label}: uitstel vereist een open beoordeling zonder uitkomst."]
    findings = _decision_findings(regulation.decision, label)
    if (
        regulation.legislation_applies != bool(regulation.applicable_legislation)
        or regulation.hvd_applies != bool(regulation.hvd_categories)
        or not regulation.decision.rationale
    ):
        findings.append(
            f"{label}: toepasselijkheid, onderbouwing of bijbehorende URI's ontbreken."
        )
    return findings


@dataclass
class _SourceClaim:
    origin: SourceOrigin
    sha256: str
    operations: set[str] = field(default_factory=set)
    via_landuse: bool = False


def _source_claims(
    groups: Mapping[str, Mapping[str, SourceFile]],
    *,
    for_trial: bool = False,
) -> tuple[list[_SourceClaim], list[str]]:
    claims: dict[tuple[str, ...], _SourceClaim] = {}
    findings: list[str] = []
    examined: dict[tuple[str, frozenset[str], bool], bool] = {}
    visiting: set[str] = set()

    def visit_group(group: str, operations: frozenset[str], via_landuse: bool) -> bool:
        via_landuse |= group == "landuse_upstream"
        key = (group, operations, via_landuse)
        if key in examined:
            return examined[key]
        if group not in groups or group in visiting:
            raise PublicationRightsError(
                [f"Ongeldige verwijzing naar brongroep {group}."]
            )
        visiting.add(group)
        has_source = False
        for source in groups[group].values():
            has_source |= visit(source, operations, via_landuse)
        visiting.remove(group)
        examined[key] = has_source
        return has_source

    def visit(
        source: SourceFile, operations: frozenset[str], via_landuse: bool
    ) -> bool:
        conversion = source.details.get("conversion")
        if isinstance(conversion, str) and conversion.strip():
            operations |= {conversion}
        elif source.operation == "conversion":
            operations |= {"Brongegevens omzetten"}
        elif source.operation == "selection":
            operations |= {"Gegevens selecteren"}
        traced = False
        for parent in source.parents.values():
            traced |= visit(parent, operations, via_landuse)
        if "upstream_group" in source.details:
            group = source.details["upstream_group"]
            if not isinstance(group, str):
                raise PublicationRightsError(
                    ["Ongeldige verwijzing naar een brongroep."]
                )
            upstream = visit_group(group, operations, via_landuse)
            if not upstream and source.reference is not None:
                findings.append(
                    f"Brongroep {group} bevat geen gebruikte bronbestanden."
                )
            traced |= upstream
        if traced or source.reference is None:
            return traced
        origin = source.origin
        digest = source.reference.sha256
        if not for_trial and not (
            origin.source
            and origin.supplier
            and (origin.version or origin.reference_date)
        ):
            findings.append(f"Onvolledige bronidentiteit voor {digest}.")
            return True
        key = (
            origin.source or "",
            origin.supplier or "",
            origin.version or "",
            origin.reference_date or "",
            digest,
        )
        claim = claims.setdefault(key, _SourceClaim(origin, digest))
        if (
            _license_key(claim.origin.license) != _license_key(origin.license)
            or claim.origin.rights != origin.rights
        ):
            findings.append(
                f"{origin.source} ({digest}): tegenstrijdige bronlicenties of rechten."
            )
        claim.operations.update(operations)
        claim.via_landuse |= via_landuse
        return True

    for group in groups:
        visit_group(group, frozenset(), False)
    if not claims:
        findings.append(
            "Er zijn geen gebruikte bronbestanden aangetoond voor uitgifte."
        )
    return [claims[key] for key in sorted(claims)], sorted(set(findings))


def _license_from_uri(normalized: str) -> str | None:
    cc = re.fullmatch(
        r"https?://(?:www\.)?creativecommons\.org/(licenses/(by(?:-sa|-nc|-nc-sa|-nd|-nc-nd)?)|publicdomain/(zero|mark))/([0-9]+\.[0-9]+)(?:/.*)?",
        normalized,
    )
    if cc:
        return (
            f"cc-{cc[2]}-{cc[4]}"
            if cc[2]
            else f"{'cc0' if cc[3] == 'zero' else 'pdm'}-{cc[4]}"
        )
    if normalized.rstrip("/") in {
        "https://opendatacommons.org/licenses/odbl/1-0",
        "http://opendatacommons.org/licenses/odbl/1-0",
    }:
        return "odbl-1.0"
    spdx = re.fullmatch(r"https?://spdx\.org/licenses/([a-z0-9.+-]+)\.html", normalized)
    if spdx:
        return spdx[1]
    if normalized.rstrip("/") in {
        "https://opensource.org/license/mit",
        "https://opensource.org/licenses/mit",
    }:
        return "mit"
    return None


def _license_key(value: str | None) -> str:
    if not value:
        return ""
    normalized = value.strip().casefold()
    if license_id := _license_from_uri(normalized):
        return license_id
    if normalized == "public domain mark 1.0":
        return "pdm-1.0"
    return normalized.replace(" ", "-")


def _license_findings(license: License, subject: str) -> list[str]:
    findings = []
    if not _is_definitive_url(license.uri, allow_fragment=True):
        findings.append(f"{subject}: een definitieve licentie-URI ontbreekt.")
    if (known := _license_from_uri(license.uri.casefold())) and known != _license_key(
        license.identifier
    ):
        findings.append(
            f"{subject}: licentie-identificatie en licentie-URI spreken elkaar tegen."
        )
    return findings


def _public_dataset_findings(
    layer: DatasetPolicy | ResolvedPublicationRights,
    legislation: tuple[str, ...],
    hvd: tuple[str, ...],
) -> list[str]:
    findings = _license_findings(layer.license, layer.title)
    if not layer.rights_statement:
        findings.append(
            f"{layer.title}: bevestigde openbare rechtenverklaring ontbreekt."
        )
    if not (layer.themes and layer.keywords and layer.processing):
        findings.append(
            f"{layer.title}: thema's, trefwoorden of bewerkingen ontbreken."
        )
    if _license_key(layer.license.identifier) == "mit":
        findings.append(
            f"{layer.title}: de MIT-softwarelicentie geldt niet als productlicentie."
        )
    if any(
        not _is_definitive_url(uri, allow_fragment=True)
        for uri in (*layer.themes, *legislation, *hvd)
    ):
        findings.append(
            f"{layer.title}: thema of wettelijk gegeven bevat een voorbeeld-URI."
        )
    return findings


def _public_source_findings(
    license: License | None, use: SourceUse | ResolvedSourceRights, label: str
) -> list[str]:
    findings = _license_findings(license, label) if license is not None else []
    if not (use.conditions or use.attribution):
        findings.append(f"{label}: vastgestelde openbare bronvoorwaarden ontbreken.")
    return findings


def _matches(policy: SourcePolicy, claim: _SourceClaim) -> bool:
    origin = claim.origin
    return (
        (policy.source, policy.supplier) == (origin.source, origin.supplier)
        and (policy.version is None or policy.version == origin.version)
        and (
            policy.reference_date is None
            or policy.reference_date == origin.reference_date
        )
        and (policy.sha256 is None or policy.sha256 == claim.sha256)
    )


def _check_source(
    policy: SourcePolicy,
    use: SourceUse,
    layer: DatasetPolicy,
    claim: _SourceClaim,
    label: str,
) -> list[str]:
    if use.decision.pending_transfer:
        findings = []
        if policy.license is not None:
            findings.extend(_license_findings(policy.license, label))
            if claim.origin.license and _license_key(claim.origin.license) not in {
                _license_key(policy.license.identifier),
                _license_key(policy.license.uri),
            }:
                findings.append(f"{label}: tegenstrijdige bronlicentie.")
        if policy.recorded_rights and policy.recorded_rights != claim.origin.rights:
            findings.append(f"{label}: afwijkende rechtenverklaring.")
        for required in (use.product_license, use.required_product_license):
            if required is not None and required != layer.license:
                findings.append(f"{label}: strijdige productlicentie.")
        return findings
    findings = _decision_findings(use.decision, label)
    if use.decision.status != "confirmed":
        return findings
    if not (
        policy.use_run_evidence
        or policy.version
        or policy.reference_date
        or policy.sha256
    ):
        findings.append(
            f"{label}: bevestiging hoort bij een versie, peildatum of SHA-256."
        )
    findings.extend(_public_source_findings(policy.license, use, label))
    if (
        policy.license is None
        or not claim.origin.license
        or _license_key(claim.origin.license)
        not in {
            _license_key(policy.license.identifier),
            _license_key(policy.license.uri),
        }
        or not (claim.origin.rights or "").strip()
        or (not policy.use_run_evidence and not policy.recorded_rights)
        or (
            policy.recorded_rights is not None
            and policy.recorded_rights != claim.origin.rights
        )
    ):
        findings.append(
            f"{label}: bronlicentie of rechten wijken af van het besluit of ontbreken."
        )
    if use.product_license != layer.license:
        findings.append(
            f"{label}: verenigbaarheid met deze productlicentie is niet bevestigd."
        )
    if (
        use.required_product_license is not None
        and use.required_product_license != layer.license
    ):
        findings.append(
            f"{label}: vereiste productlicentie is strijdig met het uitgiftebesluit."
        )
    return findings


def _resolve_source(
    policies: tuple[SourcePolicy, ...],
    dataset: Dataset,
    layer: DatasetPolicy,
    claim: _SourceClaim,
) -> tuple[ResolvedSourceRights | None, list[str]]:
    origin = claim.origin
    label = (
        f"{origin.source} ({origin.version or origin.reference_date}, {claim.sha256})"
    )
    matches = [
        (policy, use)
        for policy in policies
        if _matches(policy, claim) and (use := policy.uses.get(dataset)) is not None
    ]
    if not matches:
        return None, [f"{label}: uitgiftebesluit voor {dataset} ontbreekt."]
    first, use = matches[0]
    findings = [
        message
        for policy, approval in matches
        for message in _check_source(policy, approval, layer, claim, label)
    ]
    if any(
        (other.license, other.recorded_rights, other_use)
        != (first.license, first.recorded_rights, use)
        for other, other_use in matches[1:]
    ):
        findings.append(
            f"{label}: overlappende uitgiftebesluiten spreken elkaar tegen."
        )
    if findings:
        return None, sorted(set(findings))
    return ResolvedSourceRights(
        source=first.source,
        supplier=first.supplier,
        version=origin.version,
        reference_date=origin.reference_date,
        sha256=claim.sha256,
        license=first.license,
        review_pending=use.decision.pending_transfer,
        attribution=use.attribution,
        conditions=use.conditions,
        operations=tuple(sorted(claim.operations)),
        via_landuse=claim.via_landuse,
    ), []


def publication_config_findings(
    config: PublicationConfig, dataset: Dataset, version: str
) -> list[str]:
    """Toets uitgiftebesluiten die onafhankelijk zijn van het bronbewijs."""
    findings: list[str] = []
    if not config.publisher.decision.pending_transfer:
        findings.extend(
            _decision_findings(
                config.publisher.decision, "Productieverantwoordelijkheid LVO"
            )
        )
    findings.extend(
        _publisher_findings(
            config.publisher,
            config.base_url,
            config.credits,
            _version_uri(config.base_url or "", dataset, version),
        )
    )
    layer = config.datasets.get(dataset)
    if layer is None:
        findings.append(f"Publicatieconfiguratie voor {dataset} ontbreekt.")
        return findings
    findings.extend(_decision_findings(layer.decision, layer.title))
    findings.extend(_regulatory_findings(layer))
    findings.extend(
        _public_dataset_findings(
            layer,
            layer.regulation.applicable_legislation,
            layer.regulation.hvd_categories,
        )
    )
    return findings


def resolve_publication_rights(
    config: PublicationConfig,
    dataset: Dataset,
    version: str,
    issued: date,
    verified_source_files: object,
) -> ResolvedPublicationRights:
    """Toets uitgiftebesluiten aan het geverifieerde bronbewijs van deze laag.

    Parameters
    ----------
    config : PublicationConfig
        Centraal geautoriseerd uitgifteprofiel.
    dataset : Dataset
        Productnaam uit de geverifieerde run.
    version : str
        Publicatieversie in de vorm YYYY.MM.revisie.
    issued : datetime.date
        Uitgiftedatum.
    verified_source_files : object
        Openbaar bronbewijs uit de geverifieerde productie.

    Returns
    -------
    ResolvedPublicationRights
        Eén gecontroleerd contract voor alle openbare bestanden.

    Raises
    ------
    PublicationRightsError
        Een besluit, bronvoorwaarde of uitgiftegegeven ontbreekt of conflicteert.
    """
    findings = publication_config_findings(config, dataset, version)
    layer = config.datasets.get(dataset)
    if layer is None:
        raise PublicationRightsError(findings)
    claims, source_findings = _source_claims(
        _SOURCE_GROUPS.validate_python(verified_source_files)
    )
    findings.extend(source_findings)
    sources = []
    for claim in claims:
        source, reasons = _resolve_source(config.sources, dataset, layer, claim)
        findings.extend(reasons)
        if source is not None:
            sources.append(source)
    if findings:
        raise PublicationRightsError(findings)
    assert config.base_url and config.publisher.uri and config.publisher.contact_point
    assert layer.rights_statement is not None
    return ResolvedPublicationRights(
        dataset=dataset,
        version=version,
        issued=issued,
        base_url=config.base_url,
        publisher=PublicPublisher(
            name=config.publisher.name,
            abbreviation=config.publisher.abbreviation,
            uri=config.publisher.uri,
            contact_point=config.publisher.contact_point,
        ),
        credits=config.credits,
        title=layer.title,
        description=layer.description,
        themes=layer.themes,
        keywords=layer.keywords,
        license=layer.license,
        rights_statement=layer.rights_statement,
        attribution=layer.attribution,
        processing=layer.processing,
        citation_preference=layer.citation_preference,
        applicable_legislation=layer.regulation.applicable_legislation,
        hvd_categories=layer.regulation.hvd_categories,
        regulatory_review_pending=layer.regulation.defer_assessment,
        transfer_pending=config.publisher.decision.pending_transfer,
        sources=tuple(sources),
    )


def verify_publication_rights(
    store: DataStore,
    metadata: Mapping[str, object],
    config: PublicationConfig,
    *,
    version: str,
    issued: date,
) -> ResolvedPublicationRights:
    """Verifieer eerst de productie en toets vervolgens de rechten voor uitgifte."""
    dataset: Dataset = TypeAdapter(Dataset).validate_python(metadata.get("dataset"))
    evidence = verify_production_evidence(store, metadata)
    return resolve_publication_rights(
        config, dataset, version, issued, evidence["source_files"]
    )


def trial_publication_rights(
    trial: PublicationTrial,
    dataset: Dataset,
    issued: date,
    source_files: object,
) -> ResolvedPublicationRights:
    """Beschrijf de proef en neem de vastgelegde bronverklaringen over."""
    claims, findings = _source_claims(
        _SOURCE_GROUPS.validate_python(source_files), for_trial=True
    )
    sources = []
    for claim in claims:
        origin = claim.origin
        identifier = origin.license or "Bronlicentie niet vastgelegd"
        try:
            uri = validate_web_address(identifier)
        except ValueError:
            uri = f"{_TRIAL_SITE}/bronlicentie/{claim.sha256}"
        sources.append(
            ResolvedSourceRights(
                source=origin.source
                or origin.original_filename
                or "Bronnaam niet vastgelegd",
                supplier=origin.supplier or "Leverancier niet vastgelegd",
                version=origin.version,
                reference_date=origin.reference_date,
                sha256=claim.sha256,
                license=License(identifier=identifier, uri=uri),
                attribution=(),
                conditions=(origin.rights or "Bronvoorwaarden niet vastgelegd.",),
                operations=tuple(sorted(claim.operations)),
                via_landuse=claim.via_landuse,
            )
        )
    if findings:
        raise PublicationRightsError(findings)
    name, theme = _TRIAL_LAYERS[dataset]
    return ResolvedPublicationRights(
        dataset=dataset,
        version=trial.dataset_version,
        issued=issued,
        base_url=f"{_TRIAL_SITE}/{trial.tag}",
        publisher=PublicPublisher(
            name="WSWO-releaseproef",
            abbreviation="WSWO-proef",
            uri=f"{_TRIAL_SITE}/releaseproef",
            contact_point=f"{_TRIAL_SITE}/contact",
        ),
        credits=(),
        title=f"Proefpublicatie · {name}",
        description=f"{name} uit een regionale WSWO-releaseproef. {_TRIAL_RIGHTS}",
        themes=(
            f"http://publications.europa.eu/resource/authority/data-theme/{theme}",
        ),
        keywords=("WSWO", "proefpublicatie"),
        license=License(
            identifier="Uitsluitend voor de releaseproef",
            uri=f"{_TRIAL_SITE}/proefvoorwaarden",
        ),
        rights_statement=_TRIAL_RIGHTS,
        attribution=(),
        processing=("Pakket samenstellen uit de gecontroleerde regionale productie.",),
        citation_preference="Gebruik deze verwijzing alleen binnen de releaseproef.",
        applicable_legislation=(),
        hvd_categories=(),
        sources=tuple(sources),
    )


def validate_resolved_source_rights(
    rights: ResolvedPublicationRights, source_files: object
) -> None:
    """Controleer dat gepubliceerde verklaringen precies de gebruikte bronnen dekken."""
    rights = ResolvedPublicationRights.model_validate(rights.model_dump())
    claims, findings = _source_claims(_SOURCE_GROUPS.validate_python(source_files))
    findings.extend(
        _publisher_findings(
            rights.publisher, rights.base_url, rights.credits, rights.version_uri
        )
    )
    findings.extend(
        _public_dataset_findings(
            rights,
            rights.applicable_legislation,
            rights.hvd_categories,
        )
    )
    expected = {
        (
            claim.origin.source,
            claim.origin.supplier,
            claim.origin.version,
            claim.origin.reference_date,
            claim.sha256,
        ): claim
        for claim in claims
    }
    checked = set()
    for source in rights.sources:
        key = (
            source.source,
            source.supplier,
            source.version,
            source.reference_date,
            source.sha256,
        )
        claim = expected.get(key)
        if (
            claim is None
            or key in checked
            or (
                not source.review_pending
                and (source.license is None or not claim.origin.license)
            )
            or (
                source.license is not None
                and claim.origin.license
                and _license_key(claim.origin.license)
                not in {
                    _license_key(source.license.identifier),
                    _license_key(source.license.uri),
                }
            )
            or tuple(sorted(claim.operations)) != source.operations
            or claim.via_landuse != source.via_landuse
        ):
            findings.append(
                f"Openbare bronrechten wijken af voor {source.source} ({source.sha256})."
            )
        checked.add(key)
        if not source.review_pending:
            findings.extend(
                _public_source_findings(source.license, source, source.source)
            )
        elif source.license is not None:
            findings.extend(_license_findings(source.license, source.source))
    if checked != expected.keys():
        findings.append(
            "De openbare bronrechten dekken niet alle gebruikte bronbestanden."
        )
    if findings:
        raise PublicationRightsError(findings)


def render_rights_text(rights: ResolvedPublicationRights) -> str:
    """Geef de inhoud van RIGHTS.txt met alle toepasselijke publieke voorwaarden."""
    trial = rights.publisher.uri == f"{_TRIAL_SITE}/releaseproef"
    date_label = "Proefdatum" if trial else "Uitgegeven op"
    publisher_label = "Proefprofiel" if trial else "Creator en uitgever"
    license_label = "Proefvoorwaarden" if trial else "Productlicentie"
    lines = [
        f"{rights.title} — versie {rights.version}",
        f"{date_label} {rights.issued.isoformat()}",
        rights.version_uri,
        "",
        f"{publisher_label}: {rights.publisher.name} ({rights.publisher.abbreviation})",
        f"{license_label}: {rights.license.identifier} ({rights.license.uri})",
        rights.rights_statement,
    ]
    if rights.pending_reviews:
        lines.append("Niet vrijgegeven. Open beoordeling voor overdracht:")
        lines.extend(f"- {review}" for review in rights.pending_reviews)
    if rights.regulatory_review_pending:
        lines.append("Niet vrijgegeven. Beoordeling van wetgeving en HVD staat open.")
    if rights.attribution:
        lines.extend(("", "Verplichte productvermelding", *rights.attribution))
    lines.extend(
        ("", "Bewerkingen", *(f"- {operation}" for operation in rights.processing))
    )
    lines.extend(
        (
            "",
            "Vastgelegde bronverklaringen"
            if trial
            else "Bronnen, verplichte vermeldingen en doorwerkende voorwaarden",
        )
    )
    # Verschillende bestanden met dezelfde verklaring krijgen één leesbaar tekstblok.
    shown: set[tuple[str, ...]] = set()
    for source in rights.sources:
        title = f"{source.source} — {source.supplier}"
        for detail in dict.fromkeys((source.version, source.reference_date)):
            if detail:
                title += f" — {detail}"
        if source.via_landuse:
            title += " (via functioneel landgebruik)"
        note = (
            title,
            f"Licentie: {source.license.identifier} ({source.license.uri})"
            if source.license is not None
            else "Bronlicentie nog te beoordelen",
            *source.attribution,
            *source.conditions,
            *(f"Bewerking: {operation}" for operation in source.operations),
        )
        if note not in shown:
            lines.extend(("", *note))
            shown.add(note)
    return "\n".join(lines) + "\n"


def write_rights_file(directory: Path, rights: ResolvedPublicationRights) -> Path:
    """Schrijf RIGHTS.txt in UTF-8 in de map van de voorbereide versie."""
    path = directory / "RIGHTS.txt"
    path.write_bytes(render_rights_text(rights).encode("utf-8"))
    return path
