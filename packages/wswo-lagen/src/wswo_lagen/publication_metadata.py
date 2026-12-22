"""Vaste DCAT-AP-NL 3.0 JSON-LD-weergave en netwerkvrije terugleescontrole."""

import math
from decimal import Decimal
from pathlib import Path

import pyogrio
import rasterio
from rasterio.warp import transform_bounds
from shapely import MultiPoint
from waterlagen._filesystem import sha256_file, write_json
from waterlagen.source_provenance import Sha256

from wswo_lagen.publication_dqv import quality_measurements
from wswo_lagen.publication_inventory import (
    ODBL,
    OSM_DATABASE,
    PublicationFile,
    publication_inventory,
)
from wswo_lagen.publication_provenance import (
    DCAT_AP_NL,
    PublicationInputs,
    PublicationProvenance,
    PublishedFileEvidence,
    build_publication_provenance,
    canonical_json,
    read_publication_json,
    validate_provenance,
)
from wswo_lagen.quality import CBSQuality, RasterQuality

_CONTEXT = {
    "adms": "http://www.w3.org/ns/adms#",
    "dcat": "http://www.w3.org/ns/dcat#",
    "dcatap": "http://data.europa.eu/r5r/",
    "dct": "http://purl.org/dc/terms/",
    "dqv": "http://www.w3.org/ns/dqv#",
    "eli": "http://data.europa.eu/eli/ontology#",
    "foaf": "http://xmlns.com/foaf/0.1/",
    "owl": "http://www.w3.org/2002/07/owl#",
    "prov": "http://www.w3.org/ns/prov#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "sdmx-attribute": "http://purl.org/linked-data/sdmx/2009/attribute#",
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "spdx": "http://spdx.org/rdf/terms#",
    "vcard": "http://www.w3.org/2006/vcard/ns#",
    "wswo": "https://d2hydro.github.io/waterlagen/produceren/publicatiemetadata/#",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
}
_EU = "http://publications.europa.eu/resource/authority"
_THEMES = {
    "AGRI": "Landbouw, visserij, bosbouw en voeding",
    "ECON": "Economie en financiën",
    "EDUC": "Onderwijs, cultuur en sport",
    "ENER": "Energie",
    "ENVI": "Milieu",
    "GOVE": "Overheid en publieke sector",
    "HEAL": "Gezondheid",
    "INTR": "Internationale kwesties",
    "JUST": "Justitie, rechtsstelsel en openbare veiligheid",
    "REGI": "Regio’s en steden",
    "SOCI": "Bevolking en samenleving",
    "TECH": "Wetenschap en technologie",
    "TRAN": "Vervoer",
}
_SCHEMES = {
    "access-right": "Toegangsrechten",
    "country": "Landen",
    "data-theme": "Gegevensthema’s",
    "file-type": "Bestandsformaten",
    "language": "Talen",
}
_HVD_LABELS = {
    "c_164e0bf5": "Meteorologie",
    "c_a9135398": "Bedrijven en eigendom van bedrijven",
    "c_ac64a52d": "Geospatiale gegevens",
    "c_b79e35eb": "Mobiliteit",
    "c_dd313021": "Aardobservatie en milieu",
    "c_e1da4e07": "Statistiek",
}
_LAYER_THEME = {
    "functioneel_landgebruik": "ENVI",
    "dem": "ENVI",
    "inwoners": "SOCI",
    "autos": "TRAN",
}
_KEYWORDS = {
    "WSWO",
    "WaterSchadeSchatter",
    "overstromingsschade",
    "waterveiligheid",
    "Nederland",
}
_LAYER_KEYWORDS = {
    "functioneel_landgebruik": {"landgebruik", "grondgebruik"},
    "dem": {"hoogte", "maaiveld", "vloerpeil", "AHN"},
    "inwoners": {"inwoners", "bevolking", "woonadressen"},
    "autos": {"personenauto’s", "autobezit"},
}
_TRIAL_KEYWORDS = {"WSWO", "proefpublicatie"}
_TRIAL_CONTEXT = {**_CONTEXT, "geo": "http://www.opengis.net/ont/geosparql#"}


def _iri(value: str, kind: str | None = None) -> dict[str, object]:
    node: dict[str, object] = {"@id": value}
    if kind is not None:
        node["@type"] = kind
    return node


def _nl(value: str) -> dict[str, str]:
    return {"@value": value, "@language": "nl"}


def _literal(value: str, datatype: str) -> dict[str, str]:
    return {"@value": value, "@type": datatype}


def _eu(scheme: str, code: str, kind: str = "skos:Concept") -> dict[str, object]:
    node = {
        **_iri(f"{_EU}/{scheme}/{code}", kind),
        "skos:inScheme": {
            **_iri(f"{_EU}/{scheme}", "skos:ConceptScheme"),
            "dct:title": _nl(_SCHEMES[scheme]),
        },
    }
    if scheme == "data-theme":
        node["skos:prefLabel"] = _nl(_THEMES[code])
    return node


def _checksum(digest: Sha256) -> dict[str, object]:
    return {
        "@type": "spdx:Checksum",
        "spdx:algorithm": {
            **_iri(
                "https://spdx.org/rdf/terms#checksumAlgorithm_sha256",
                "spdx:ChecksumAlgorithm",
            ),
            "owl:sameAs": _iri("http://spdx.org/rdf/terms#checksumAlgorithm_sha256"),
        },
        "spdx:checksumValue": _literal(digest, "xsd:hexBinary"),
    }


def _distribution(
    spec: PublicationFile,
    evidence: PublishedFileEvidence,
    provenance: PublicationProvenance,
) -> dict[str, object]:
    rights = provenance.rights
    uri = rights.version_uri + spec.name
    assert spec.format is not None and spec.media_type is not None
    result: dict[str, object] = {
        **_iri(uri + "#distributie", "dcat:Distribution"),
        "dct:title": _nl(spec.title),
        "dct:description": _nl(evidence.meaning),
        "dcat:accessURL": _iri(rights.version_uri),
        "dcat:downloadURL": _iri(uri),
        "dct:format": _eu("file-type", spec.format, "dct:MediaTypeOrExtent"),
        "dcat:mediaType": _iri(
            f"https://www.iana.org/assignments/media-types/{spec.media_type}",
            "dct:MediaType",
        ),
        "dcat:byteSize": _literal(str(evidence.size_bytes), "xsd:decimal"),
        "spdx:checksum": _checksum(evidence.sha256),
        "dct:license": _iri(rights.license.uri, "dct:LicenseDocument"),
        "dct:rights": _iri(rights.version_uri + "RIGHTS.txt", "dct:RightsStatement"),
    }
    if spec == OSM_DATABASE:
        result["dct:license"] = {
            **_iri(ODBL, "dct:LicenseDocument"),
            "rdfs:label": _nl("ODbL 1.0"),
        }
        return result
    if (
        provenance.editorial is not None
        and provenance.editorial.template == "overdracht-v2"
        and rights.pending_reviews
        and provenance.editorial.product_license is None
    ):
        # Een voorgenomen licentie is nog geen licentieverlening.
        del result["dct:license"]
        result["dct:rights"] = {
            **_iri(rights.version_uri + "RIGHTS.txt", "dct:RightsStatement"),
            "rdfs:label": _nl(f"Beoogde licentie · {rights.license.identifier}"),
        }
    if isinstance(provenance.quality.measurement, RasterQuality):
        result["dcat:spatialResolutionInMeters"] = _resolution(
            provenance.quality.measurement
        )
    if rights.applicable_legislation:
        result["dcatap:applicableLegislation"] = [
            _iri(uri, "eli:LegalResource") for uri in rights.applicable_legislation
        ]
    return result


def _resolution(report: RasterQuality) -> dict[str, str]:
    # De gemeten WSWO-rastercellen zijn vierkant.
    resolution = Decimal(str(math.sqrt(report.cell_area_m2)))
    return _literal(format(resolution, "f"), "xsd:decimal")


def _source_summary(provenance: PublicationProvenance) -> list[dict[str, object]]:
    sources = {
        (source.source, source.supplier, source.version, source.reference_date)
        for source in provenance.rights.sources
    }
    result: list[dict[str, object]] = []
    for index, (name, supplier, version, reference) in enumerate(
        sorted(sources, key=lambda source: tuple(value or "" for value in source)),
        start=1,
    ):
        item: dict[str, object] = {
            **_iri(f"{provenance.rights.version_uri}#bron-{index}", "prov:Entity"),
            "dct:title": _nl(name),
            "wswo:supplier": supplier,
        }
        if version:
            item["wswo:sourceVersion"] = version
        if reference:
            item["wswo:referenceDate"] = reference
        result.append(item)
    return result


def _findability(
    provenance: PublicationProvenance,
) -> tuple[list[dict[str, object]], list[dict[str, str]]]:
    rights = provenance.rights
    thesaurus = {f"{_EU}/data-theme/{code}" for code in _THEMES}
    if f"{_EU}/data-theme/{_LAYER_THEME[rights.dataset]}" not in rights.themes or (
        set(rights.themes) - thesaurus or len(set(rights.themes)) != len(rights.themes)
    ):
        raise ValueError(
            "Het verplichte DCAT-thema ontbreekt of de thema's wijken af van de EU-waardelijst."
        )
    required = (
        _KEYWORDS | _LAYER_KEYWORDS[rights.dataset]
        if provenance.production.trial is None
        else _TRIAL_KEYWORDS
    )
    if not required <= set(rights.keywords):
        raise ValueError("Verplichte WSWO-trefwoorden ontbreken.")
    return (
        [_eu("data-theme", value.rsplit("/", 1)[-1]) for value in rights.themes],
        [_nl(keyword) for keyword in rights.keywords],
    )


def _attributions(provenance: PublicationProvenance) -> list[dict[str, object]]:
    rights = provenance.rights
    result = []
    for index, credit in enumerate(rights.credits, start=1):
        result.append(
            {
                **_iri(
                    f"{rights.version_uri}#toeschrijving-{index}", "prov:Attribution"
                ),
                "prov:agent": {
                    **_iri(
                        credit.agent_uri(rights.version_uri, index),
                        "foaf:Agent",
                    ),
                    "foaf:name": _nl(credit.name),
                },
                "dcat:hadRole": [
                    {
                        **_iri(
                            f"{rights.version_uri}#rol-{index}-{position}", "dcat:Role"
                        ),
                        "rdfs:label": _nl(role),
                    }
                    for position, role in enumerate(credit.roles, start=1)
                ],
            }
        )
    return result


def _production_activity(provenance: PublicationProvenance) -> dict[str, object]:
    production = provenance.production
    packages = provenance.software.software.packages
    uri = provenance.rights.version_uri
    return {
        **_iri(uri + "#productie", "prov:Activity"),
        "dct:identifier": production.run_id,
        "prov:startedAtTime": _literal(production.created.isoformat(), "xsd:dateTime"),
        "wswo:recordedAt": _literal(production.recorded_at.isoformat(), "xsd:dateTime"),
        "prov:wasAssociatedWith": [
            {
                **_iri(uri + "#software-" + name, "prov:SoftwareAgent"),
                "foaf:name": name,
                "wswo:softwareVersion": evidence.version,
                "rdfs:seeAlso": _iri(evidence.release.release_url),
            }
            for name, evidence in sorted(packages.items())
            if evidence.release is not None
        ],
    }


def _trial_spatial(
    directory: Path, provenance: PublicationProvenance
) -> dict[str, object]:
    dataset = provenance.rights.dataset
    if dataset in {"functioneel_landgebruik", "dem"}:
        with rasterio.open(directory / f"{dataset}.tif") as raster:
            bounds, crs = raster.bounds, raster.crs
    else:
        info = pyogrio.read_info(directory / f"{dataset}.gpkg", force_total_bounds=True)
        bounds, crs = info["total_bounds"], info["crs"]
    if bounds is None or crs is None or not all(map(math.isfinite, bounds)):
        raise ValueError("De ruimtelijke dekking van het proefpakket ontbreekt.")
    west, south, east, north = transform_bounds(crs, "OGC:CRS84", *bounds)
    if not all(map(math.isfinite, (west, south, east, north))):
        raise ValueError("De ruimtelijke dekking van het proefpakket is ongeldig.")
    envelope = MultiPoint(((west, south), (east, north))).envelope
    return {
        "@type": "dct:Location",
        "dcat:bbox": _literal(envelope.wkt, "geo:wktLiteral"),
    }


def render_publication_metadata(
    provenance: PublicationProvenance,
    provenance_sha256: Sha256,
    *,
    directory: Path | None = None,
) -> dict[str, object]:
    """Render het WSWO-record volgens de vastgelegde DCAT-AP-NL 3.0-serialisatie."""
    rights = provenance.rights
    uri = rights.version_uri
    publisher = {
        **_iri(rights.publisher.uri, "foaf:Agent"),
        "foaf:name": _nl(rights.publisher.name),
    }
    proof = {
        **_iri(uri + "PROVENANCE.json", "dct:ProvenanceStatement"),
        "dct:title": _nl("Productieherkomst en bestandsidentiteiten"),
        "spdx:checksum": _checksum(provenance_sha256),
    }
    inventory = publication_inventory(
        rights.dataset, html=provenance.has_html, osm=provenance.has_osm
    )
    files = {item.name: item for item in provenance.files}
    theme, keywords = _findability(provenance)
    document: dict[str, object] = {
        "@context": _CONTEXT.copy(),
        **_iri(uri, "dcat:Dataset"),
        "dct:identifier": uri,
        "dct:title": _nl(rights.title),
        "dct:description": _nl(rights.description),
        "dct:conformsTo": _iri(DCAT_AP_NL, "dct:Standard"),
        "dct:accessRights": _eu("access-right", "PUBLIC", "dct:RightsStatement"),
        "dct:creator": publisher,
        "dct:publisher": publisher,
        "dcat:contactPoint": {
            **_iri(rights.publisher.contact_point, "vcard:Kind"),
            "vcard:fn": _nl(rights.publisher.name),
            "vcard:hasURL": _iri(rights.publisher.contact_point),
        },
        "dcat:theme": theme,
        "dcat:keyword": keywords,
        "dcat:version": rights.version,
        "adms:versionNotes": _nl(provenance.version_notes),
        "dct:issued": _literal(rights.issued.isoformat(), "xsd:date"),
        "dct:language": _eu("language", "NLD", "dct:LinguisticSystem"),
        "dct:spatial": _eu("country", "NLD", "dct:Location"),
        "dcat:landingPage": _iri(uri, "foaf:Document"),
        "foaf:page": _iri(provenance.documentation_uri, "foaf:Document"),
        "dct:bibliographicCitation": _nl(rights.citation),
        "prov:qualifiedAttribution": _attributions(provenance),
        "prov:wasGeneratedBy": _production_activity(provenance),
        "prov:wasDerivedFrom": _source_summary(provenance),
        "dct:provenance": _iri(uri + "PROVENANCE.json", "dct:ProvenanceStatement"),
        "dcat:distribution": [
            _distribution(spec, files[spec.name], provenance)
            for spec in inventory
            if spec.role == "distribution"
        ],
        "dct:relation": [
            proof
            if spec.name == "PROVENANCE.json"
            else {
                **_iri(uri + spec.name),
                "dct:title": _nl(spec.title),
            }
            for spec in inventory
            if spec.role != "distribution" and spec.name != "METADATA.jsonld"
        ],
        "dqv:hasQualityMeasurement": quality_measurements(provenance.quality, uri),
    }
    if provenance.editorial and provenance.editorial.product_license:
        if (
            not provenance.editorial.public_access
            or provenance.editorial.product_license.license != rights.license
        ):
            raise ValueError("Het productlicentiebesluit wijkt af van het pakket.")
        document["dct:license"] = {
            **_iri(rights.license.uri, "dct:LicenseDocument"),
            "rdfs:label": _nl(provenance.editorial.product_license.label),
        }
    if provenance.editorial is not None and provenance.editorial.public_access is None:
        document["dct:accessRights"] = _eu(
            "access-right", "NON_PUBLIC", "dct:RightsStatement"
        )
    if provenance.production.trial is not None:
        if directory is None:
            raise ValueError("Kies de pakketmap voor de ruimtelijke proefdekking.")
        document["@context"] = _TRIAL_CONTEXT.copy()
        document["dct:spatial"] = _trial_spatial(directory, provenance)
        document["dct:accessRights"] = _eu(
            "access-right", "NON_PUBLIC", "dct:RightsStatement"
        )
        document["dct:created"] = document.pop("dct:issued")
    measure = provenance.quality.measurement
    if isinstance(measure, RasterQuality):
        document["dcat:spatialResolutionInMeters"] = _resolution(measure)
    elif isinstance(measure, CBSQuality):
        # Dit is het verslagjaar, zonder aanname over de peildag van één variabele.
        document["dct:temporal"] = {
            "@type": "dct:PeriodOfTime",
            "dcat:startDate": _literal(f"{measure.year:04d}-01-01", "xsd:date"),
            "dcat:endDate": _literal(f"{measure.year:04d}-12-31", "xsd:date"),
            "rdfs:label": _nl(f"CBS-verslagjaar {measure.year}"),
        }
    if rights.applicable_legislation:
        document["dcatap:applicableLegislation"] = [
            _iri(value, "eli:LegalResource") for value in rights.applicable_legislation
        ]
    if rights.hvd_categories:
        document["dcatap:hvdCategory"] = [
            {
                **_iri(category, "skos:Concept"),
                "skos:prefLabel": _nl(_HVD_LABELS[category.rsplit("/", 1)[-1]]),
                "skos:inScheme": {
                    **_iri(
                        "http://data.europa.eu/bna/asd487ae75", "skos:ConceptScheme"
                    ),
                    "dct:title": _nl("Categorieën van hoogwaardige datasets"),
                },
            }
            for category in rights.hvd_categories
        ]
    return document


def write_publication_metadata(
    directory: Path, inputs: PublicationInputs
) -> PublicationProvenance:
    """Schrijf PROVENANCE.json en METADATA.jsonld nadat de pakketbytes vaststaan."""
    provenance = build_publication_provenance(directory, inputs)
    _findability(provenance)
    payload = provenance.model_dump(mode="json")
    canonical_json(payload)
    proof = directory / "PROVENANCE.json"
    write_json(proof, payload, newline="\n")
    document = render_publication_metadata(
        provenance, sha256_file(proof), directory=directory
    )
    write_json(directory / "METADATA.jsonld", document, newline="\n")
    return provenance


def validate_publication_metadata(directory: Path) -> PublicationProvenance:
    """Toets canonieke JSON-LD, profielvelden en bestandsbewijs zonder netwerk.

    De validator ondersteunt de vaste WSWO-serialisatie. Hij expandeert geen
    willekeurige JSON-LD en raadpleegt geen context- of bron-URL's.
    """
    payload = read_publication_json(directory / "METADATA.jsonld")
    if not isinstance(payload, dict) or payload.get("@context") not in (
        _CONTEXT,
        _TRIAL_CONTEXT,
    ):
        raise ValueError(
            "METADATA.jsonld heeft een onbekende of ontbrekende JSON-LD-context."
        )
    proof = directory / "PROVENANCE.json"
    provenance = validate_provenance(directory, read_publication_json(proof))
    expected_names = {
        item.name
        for item in publication_inventory(
            provenance.rights.dataset, html=provenance.has_html, osm=provenance.has_osm
        )
    }
    if {path.name for path in directory.iterdir()} - expected_names:
        raise ValueError("De publicatiemap bevat bestanden buiten de vaste inventaris.")
    expected = render_publication_metadata(
        provenance, sha256_file(proof), directory=directory
    )
    if canonical_json(payload) != canonical_json(expected):
        raise ValueError(
            "METADATA.jsonld wijkt af van DCAT-AP-NL, provenance of bestandskenmerken."
        )
    return provenance
