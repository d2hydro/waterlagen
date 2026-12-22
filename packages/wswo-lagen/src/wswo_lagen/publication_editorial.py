"""Vastgelegde redactie voor bestaande, nog niet vrijgegeven overdrachten."""

from __future__ import annotations

import json
import re
from contextlib import closing
from datetime import date
from pathlib import Path
import sqlite3
from html import escape
from importlib.resources import files
from math import sqrt, isclose
from typing import TYPE_CHECKING, Literal

from jinja2 import ChoiceLoader, Environment, PackageLoader, StrictUndefined
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
)
from waterlagen.official_releases import validate_wheel_identity
from waterlagen.source_provenance import Sha256

from wswo_lagen.publication_config import License, Text
from wswo_lagen.publication_rights import ResolvedSourceRights
from wswo_lagen.quality import (
    CBSQuality,
    CellCounts,
    MethodQuality,
    QualityReport,
    RasterQuality,
)

if TYPE_CHECKING:
    from wswo_lagen.publication_provenance import PublicationInputs

_DIRECTORY = "templates/publicatie/overdracht-v1"
_MONTHS = "januari februari maart april mei juni juli augustus september oktober november december".split()
_MISSING = "Niet beschikbaar"
_ADDITIONAL = {
    "landgebruik_met_code.csv": "Codetabel voor het functioneel landgebruik",
    "drinkwater_beoordelingen.json": "Beoordelingen van drinkwaterlocaties",
}
_LICENSES = {
    "CC-BY-4.0": ("CC BY 4.0", "Creative Commons Naamsvermelding 4.0 Internationaal"),
    "CC-BY-SA-4.0": (
        "CC BY-SA 4.0",
        "Creative Commons Naamsvermelding-GelijkDelen 4.0 Internationaal",
    ),
    "CC0-1.0": ("CC0 1.0", "Creative Commons CC0 1.0 Universal"),
    "PDM-1.0": ("PDM 1.0", "Public Domain Mark 1.0 (rechtenstatus)"),
    "ODbL-1.0": ("ODbL 1.0", "Open Data Commons Open Database License 1.0"),
    "MIT": ("MIT", "MIT License"),
}


class DecisionUpdate(BaseModel):
    """Bewaar de bevestigde overdracht, open vragen en technische blokkades."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    reference: Text
    staging_manifest_sha256: Sha256
    regulatory_question: Text | None
    technical_holds: tuple[Text, ...] = ()


class PointEvidence(BaseModel):
    """Oorzaken uit de bestaande controlelaag en velden uit beide bestandskoppen."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    has_pand: bool
    missing_vbos: int = Field(ge=0)
    missing_households: int = Field(ge=0)
    shortage_without_vbos: float = Field(ge=0)


def point_evidence(directory: Path, report: QualityReport) -> PointEvidence:
    """Lees de schema's en de bestaande buurtcontrole zonder de puntdata in te lezen."""
    import pyarrow.parquet as pq
    from wswo_lagen.inwoners import build as people
    from wswo_lagen.autos import build as cars

    dataset = report.dataset
    measure = report.measurement
    if dataset not in {"autos", "inwoners"} or not isinstance(measure, CBSQuality):
        raise ValueError("Puntlaag met CBS-kwaliteit vereist.")
    primary = (
        cars.PERSONENAUTOS_COLUMN
        if dataset == "autos"
        else people.INWONERS_OBV_WOONVBO_COLUMN
    )
    required = {
        people.VBO_ID_COLUMN,
        people.CBS_BUURTCODE_COLUMN,
        people.AANTAL_WOONVBO_COLUMN,
        primary,
    }
    if dataset == "autos":
        required.add(cars.PERSONENAUTOS_TOTAAL_COLUMN)
    else:
        required.update(
            {
                people.AANTAL_INWONERS_COLUMN,
                people.AANTAL_HUISHOUDENS_COLUMN,
                people.INWONERS_OBV_HUISHOUDENS_COLUMN,
            }
        )

    def connect(name: str) -> sqlite3.Connection:
        path = (directory / name).resolve(strict=True)
        return sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)

    with closing(connect(dataset + ".gpkg")) as db:
        fields = {r[1] for r in db.execute(f'PRAGMA table_info("{dataset}")')}
    parquet = set(pq.read_schema(directory / (dataset + ".parquet")).names)
    has_pand = people.PAND_ID_COLUMN in fields
    if not required <= fields & parquet or has_pand != (
        people.PAND_ID_COLUMN in parquet
    ):
        raise ValueError("Veld ontbreekt in het GeoPackage of GeoParquet.")
    with closing(connect("controle.gpkg")) as db:
        counts = {}
        for method, result in measure.methods.items():
            rows, unknown, empty, total, households, invalid = db.execute(
                """
                SELECT count(*),sum(reden='onbekend_cbs'),
                  sum(reden='zonder_woonvbo'),
                  sum(CASE WHEN reden='zonder_woonvbo' THEN referentie ELSE 0 END),
                  sum(reden='zonder_huishoudennoemer'),
                  sum(CASE WHEN reden='zonder_woonvbo' AND
                     (referentie>0 AND woonvbos=0 AND uitgevoerde_woonvbos=0 AND berekende_som=0 AND verschil=-referentie) IS NOT TRUE THEN 1 ELSE 0 END)
                FROM cbs_buurtcontrole WHERE methode=?
            """,
                (method,),
            ).fetchone()
            if (
                rows != measure.neighbourhoods
                or unknown != result.unknown_reference_neighbourhoods
                or invalid
            ):
                raise ValueError(
                    "Oorzaak of buurtcontrole wijkt af van het kwaliteitsbewijs."
                )
            counts[method] = (empty, total, households)
    return PointEvidence(
        has_pand=has_pand,
        missing_vbos=counts[primary][0],
        shortage_without_vbos=counts[primary][1],
        missing_households=counts.get(
            people.INWONERS_OBV_HUISHOUDENS_COLUMN, (0, 0, 0)
        )[2],
    )


class PublicAccess(BaseModel):
    """Expliciete opdracht voor de toegangsaanduiding van de lokale levering."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    reference: Text
    previous_manifest_sha256: Sha256


class ProductLicenseDecision(BaseModel):
    """Bevestiging van de productlicentie, los van de voorwaarden per bron."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    reference: Text
    previous_manifest_sha256: Sha256
    license: License

    @property
    def label(self) -> str:
        return _license(self.license)["naam"]


class Delivery(BaseModel):
    """Eindredactie met optionele hash van de interne OSM-invoer."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    previous_manifest_sha256: Sha256
    osm_sha256: Sha256 | None = None


class TransferRevision(BaseModel):
    """Bewaar het vorige manifest en de aanvullende, uit de bestanden gelezen feiten."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    template: Literal["overdracht-v1", "overdracht-v2"] = "overdracht-v2"
    corrected_manifest_sha256: Sha256 | None = None
    points: PointEvidence | None = None
    public_access: PublicAccess | None = None
    product_license: ProductLicenseDecision | None = None
    delivery: Delivery | None = None
    previous_manifest_sha256: Sha256
    previous_version_notes: Text
    epsg: Literal[28992, 7415]
    dem_scale: float | None = Field(default=None, gt=0)
    liwo_resolution_m: float | None = Field(default=None, gt=0)
    mit_notices: dict[Text, Text] = Field(default_factory=dict)
    decisions: DecisionUpdate | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        fields = dict(handler(self))
        if self.delivery is None:
            fields.pop("delivery", None)
        if self.product_license is None:
            fields.pop("product_license", None)
        if self.public_access is None:
            fields.pop("public_access", None)
        if self.points is None:
            fields.pop("points", None)
        if self.corrected_manifest_sha256 is None:
            fields.pop("corrected_manifest_sha256", None)
        if self.decisions is None:
            fields.pop("decisions", None)
        return fields


def _date(value: date) -> str:
    return f"{value.day} {_MONTHS[value.month - 1]} {value.year}"


def _number(value: float | None, decimals: int = 0) -> str:
    if value is None:
        return _MISSING
    return f"{value:,.{decimals}f}".translate(str.maketrans(",.", ".,"))


def _percentage(value: float | None) -> str:
    return _MISSING if value is None else _number(value, 2) + "%"


def _area(counts: CellCounts) -> dict[str, object]:
    pct = counts.nodata_percentage
    return {
        "nodata_cellen": counts.nodata_cells,
        "nodata_percentage": _percentage(pct),
        "nodata_km2": _number(counts.nodata_area_m2 / 1_000_000, 2),
        "dekking_percentage": _percentage(None if pct is None else 100 - pct),
    }


def _method(method: MethodQuality) -> dict[str, str]:
    return {
        "aantal": _number(method.result),
        "vergelijkbaar": _number(method.comparable_reference),
        "afwijking_met_teken": (
            ("+" if method.difference_percentage > 0 else "")
            + _percentage(method.difference_percentage)
            if method.difference_percentage is not None and method.comparable_reference
            else ""
        ),
        "afwijking_percentage": _percentage(method.difference_percentage),
        "tekort": _number(method.shortage),
    }


def _counts(report: QualityReport, measurement: CBSQuality) -> dict[str, object]:
    """Formatteer uitsluitend de resultaten en expliciete bevindingen van de run."""
    methods = measurement.methods
    main = methods.get("personenautos") or methods["inwoners_obv_woonvbo"]
    warnings = {}
    for item in report.findings:
        match = re.match(r"(\d+) CBS-buurt(?:en)?:", item.message)
        if match:
            warnings[item.code] = int(match[1])
    missing = warnings.get("zonder_woonvbo", 0)
    if (
        missing != main.different_neighbourhoods
        or main.shortage is None
        or main.excess is None
        or main.excess > measurement.absolute_tolerance
    ):
        # Een landelijk saldo alleen bewijst de oorzaak niet.
        missing = 0
    difference = main.difference_percentage
    return {
        "aantal_buurten": _number(measurement.neighbourhoods),
        "referentie": _number(main.reference),
        "ontbrekende_buurtcijfers": main.unknown_reference_neighbourhoods,
        "buurten_zonder_woonvbo": missing,
        "buurten_zonder_huishoudens": warnings.get("zonder_huishoudennoemer", 0),
        "woonvbo": _method(main),
        "huishoudens": _method(methods["inwoners_obv_huishoudens"])
        if "inwoners_obv_huishoudens" in methods
        else None,
        "toegekend": _number(main.result),
        "tekort": _number(main.shortage),
        "dekking_percentage": _percentage(100 + difference)
        if main.reference and difference is not None
        else None,
    }


def _point_counts(
    measure: CBSQuality, points: PointEvidence | None
) -> dict[str, object]:
    main = (
        measure.methods.get("personenautos") or measure.methods["inwoners_obv_woonvbo"]
    )
    household = measure.methods.get("inwoners_obv_huishoudens")
    covered = (
        100 * main.result / main.reference
        if main.reference and main.result is not None
        else None
    )
    supported = bool(
        points
        and points.missing_vbos
        and main.shortage is not None
        and main.excess is not None
        and main.excess <= measure.absolute_tolerance
        and main.different_neighbourhoods == points.missing_vbos
        and isclose(
            main.shortage,
            points.shortage_without_vbos,
            abs_tol=measure.absolute_tolerance,
            rel_tol=0,
        )
    )
    return {
        "aantal_buurten": measure.neighbourhoods,
        "referentie": _number(main.reference),
        "ontbrekende_buurtcijfers": main.unknown_reference_neighbourhoods,
        "buurten_zonder_woonvbo": points.missing_vbos if points else 0,
        "buurten_zonder_huishoudens": points.missing_households if points else 0,
        "woonvbo": _method(main),
        "huishoudens": _method(household) if household else None,
        "toegekend": _number(main.result),
        "tekort": _number(main.shortage),
        "tekort_onderbouwd": supported,
        "dekking_percentage": _percentage(covered) if covered is not None else None,
    }


def _join(values: list[str]) -> str:
    if len(values) < 2:
        return "".join(values)
    return ", ".join(values[:-1]) + " en " + values[-1]


def _decimal(value: float) -> str:
    return _number(value, 6).rstrip("0").rstrip(",")


def _dem_details(
    inputs: PublicationInputs, generations: list[str]
) -> dict[str, object]:
    from wswo_lagen.production_parameters import _dem_config
    from wswo_lagen.dem import herkomst

    parameters = inputs.software.parameters

    if not isinstance(parameters.get("ahn_m_to_cm"), bool):
        raise ValueError("Opslag van het DEM ontbreekt in het runbewijs.")
    versions = parameters.get("ahn_versions", [])
    if not isinstance(versions, list) or any(
        type(v) is not int or herkomst.LABELS.get(v) != f"AHN{v} DTM" for v in versions
    ):
        raise ValueError("Onbekende AHN-generatie voor de DEM-legenda.")
    labels = {0: "Geen hoogte beschikbaar"}
    if generations and not set(generations) <= {f"AHN{v}" for v in versions}:
        raise ValueError("AHN-generaties wijken af van de bronvermeldingen.")
    for generation in versions:
        if not generations or f"AHN{generation}" in generations:
            labels[generation] = f"Oorspronkelijke maaiveldhoogte AHN{generation}"
    settings = _dem_config(inputs.software)
    if not versions:
        labels[herkomst.EXTERNAL] = herkomst.LABELS[herkomst.EXTERNAL]
    if settings.interpolation_max_distance_m:
        labels[herkomst.INTERPOLATED] = "Geïnterpoleerde maaiveldhoogte"
    labels[herkomst.BUILDING] = herkomst.LABELS[herkomst.BUILDING]
    return {
        "herkomstlegenda": [
            (e.value, labels[e.value]) for e in herkomst.PALETTE if e.value in labels
        ],
        "opslag": "Int16" if parameters.get("ahn_m_to_cm") else "Float32",
        "schaal_toepassen": bool(parameters.get("ahn_m_to_cm")),
        "horizontale_epsg": 28992,
        "interpolatie_toegepast": settings.interpolation_max_distance_m > 0,
        "vloerpeil": {
            "percentiel": _decimal(settings.building_percentile),
            "absolute_cm": _decimal(abs(settings.building_offset_m) * 100),
            "toeslag_cm": settings.building_offset_m * 100,
            "start_m": _decimal(settings.building_initial_buffer_m),
            "stap_m": _decimal(settings.building_buffer_step_m),
            "maximum_m": _decimal(settings.building_max_search_distance_m),
            "uitbreiden": settings.building_initial_buffer_m
            < settings.building_max_search_distance_m,
        },
    }


def _landuse_details(parameters: dict[str, object]) -> dict[str, object]:
    from wswo_lagen.functioneel_landgebruik.aanvullen import SOURCE_LAYERS
    from wswo_lagen.functioneel_landgebruik.legenda import SOURCE_PALETTE

    distance = parameters.get("gap_fill_distance_m")
    if (
        isinstance(distance, bool)
        or not isinstance(distance, (int, float))
        or distance < 0
    ):
        raise ValueError("Ongeldige zoekafstand voor landgebruik.")
    return {
        "bronlegenda": [
            (
                e.value,
                f"{SOURCE_LAYERS[e.value].split(':')[0]} – {e.label}"
                if e.value
                else e.label,
            )
            for e in SOURCE_PALETTE
        ],
        "aangevuld": distance > 0,
    }


def _map(inputs: PublicationInputs, revision: TransferRevision) -> dict[str, object]:
    measurement = inputs.quality.measurement
    parameters = inputs.software.parameters
    concept = revision.template == "overdracht-v2"
    dem = inputs.rights.dataset == "dem"
    scaled = dem and (not concept or parameters.get("ahn_m_to_cm") is True)
    expected_scale = 0.01 if scaled else 1.0 if dem else None
    if (
        revision.epsg != (7415 if dem else 28992)
        or revision.dem_scale != expected_scale
    ):
        raise ValueError("Coördinatenstelsel of schaalfactor past niet bij de laag.")
    if isinstance(measurement, CBSQuality):
        if concept and parameters.get("cbs_year") != measurement.year:
            raise ValueError("CBS-jaar wijkt af van het kwaliteitsbewijs.")
        rows = json.loads(
            files("wswo_lagen")
            .joinpath("templates/publicatie", revision.template, "attributen.json")
            .read_text(encoding="utf-8")
        )
        if concept and (not revision.points or not revision.points.has_pand):
            rows = [r for r in rows if r["naam"] != "pand_identificatie"]
        return {
            "attributen": [
                r for r in rows if r["laag"] in {"beide", inputs.rights.dataset}
            ],
            "kwaliteit": _point_counts(measurement, revision.points)
            if concept
            else _counts(inputs.quality, measurement),
            "cbs_jaar": measurement.year,
            "epsg": revision.epsg,
        }
    assert isinstance(measurement, RasterQuality)
    details: dict[str, object] = {}
    size = sqrt(measurement.cell_area_m2)
    if concept and not dem and parameters.get("resolution_m") != size:
        raise ValueError("Resolutie wijkt af van het kwaliteitsbewijs.")
    generations = sorted(
        {s.source for s in inputs.rights.sources if re.fullmatch(r"AHN\d+", s.source)}
    )
    if concept:
        details = (
            _dem_details(inputs, generations) if dem else _landuse_details(parameters)
        )
    years = set()
    if concept and dem:
        for record in inputs.source_files.get("ahn_selection", {}).values():
            metadata = record.get("details")
            if isinstance(metadata, dict) and metadata.get("survey_year"):
                years.add(str(metadata["survey_year"]))
    liwo = any(s.source.startswith("LIWO ") for s in inputs.rights.sources)
    resolution = revision.liwo_resolution_m
    if resolution is not None and not liwo:
        raise ValueError("LIWO-resolutie zonder gebruikte LIWO-bron.")
    quality = _area(measurement.inside_landgebied)
    quality["open_water"] = (
        _area(measurement.open_water) if measurement.open_water else None
    )
    quality["overig_land"] = (
        _area(measurement.other_land) if measurement.other_land else None
    )
    return {
        **details,
        "attributen": [],
        "kwaliteit": quality,
        "resolutie": _number(size, 6).rstrip("0").rstrip(","),
        "epsg": revision.epsg,
        "schaalfactor": _number(revision.dem_scale, 2),
        "hoogtebron": "een extern terreinmodel"
        if concept and dem and not parameters.get("ahn_versions")
        else "het Actueel Hoogtebestand Nederland (AHN)",
        "ahn_generaties": _join(generations),
        "meerdere_inwinjaren": len(years) > 1 if concept else len(generations) > 1,
        "liwo_gebruikt": liwo,
        "liwo_resolutie": _number(resolution, 6).rstrip("0").rstrip(",")
        if resolution
        else None,
        "liwo_grover": resolution is not None and resolution > size,
    }


def _license(value: License, text: str = "") -> dict[str, str]:
    short, name = _LICENSES.get(value.identifier, (value.identifier, value.identifier))
    return {
        "naam": short,
        "volledige_naam": name,
        "url": value.uri,
        "verplichte_licentietekst": text,
    }


def _source_dates(source: ResolvedSourceRights) -> dict[str, str | None]:
    version = source.version or ""
    reference = source.reference_date
    dates = re.search(r"(\d{4}-\d{2}-\d{2})", version)
    file_date = download_date = None
    if dates and (
        "gpkg_contents.last_change" in version or "ZIP-bestandsdatum" in version
    ):
        file_date = _date(date.fromisoformat(dates[1]))
        version = ""
    elif dates and version.startswith(("WCS-momentopname ", "ZIP-momentopname ")):
        download_date = _date(date.fromisoformat(dates[1]))
        version = ""
    if reference and re.match(r"^\d{4}-\d{2}-\d{2}", reference):
        reference = _date(date.fromisoformat(reference[:10]))
    return {
        "versie": version,
        "peildatum": reference,
        "bestandsdatum": file_date,
        "leveringsdatum": None,
        "downloaddatum": download_date,
    }


def _rights(inputs: PublicationInputs, revision: TransferRevision) -> dict[str, object]:
    rights = inputs.rights
    notices = revision.mit_notices
    required = {
        s.source for s in rights.sources if s.license and s.license.identifier == "MIT"
    }
    if set(notices) != required or any(
        "Copyright " not in body or "Permission is hereby granted" not in body
        for body in notices.values()
    ):
        raise ValueError("De MIT-vermeldingen passen niet bij de gebruikte bronnen.")
    licenses = {rights.license.uri: _license(rights.license)}
    additional = []
    sources = []
    seen = set()
    reviews = (
        [f"Overdracht aan {rights.publisher.abbreviation}"]
        if rights.transfer_pending
        else []
    )
    if rights.regulatory_review_pending:
        reviews.append(
            f"{rights.publisher.abbreviation} beoordeelt de toepasselijke wetgeving en hoogwaardige datasets (HVD)."
            if revision.public_access
            else "Toepasselijke wetgeving en hoogwaardige datasets (HVD)"
        )
        if revision.decisions and revision.decisions.regulatory_question:
            reviews.append(revision.decisions.regulatory_question)
    reviews.extend(sorted({s.source for s in rights.sources if s.review_pending}))
    for s in rights.sources:
        # Bundel tegels alleen als alle weer te geven bronfeiten gelijk zijn.
        key = (
            s.source,
            s.version,
            s.supplier,
            s.reference_date,
            s.via_landuse,
            s.attribution,
            s.conditions,
            s.license.identifier if s.license else None,
            s.license.uri if s.license else None,
        )
        if key in seen:
            continue
        seen.add(key)
        license_info = None
        status = None
        if s.license:
            notice = ""
            if s.license.identifier == "MIT":
                notice = "\n\n".join(
                    f"{name}\n{body}" for name, body in sorted(notices.items())
                )
            license_info = _license(s.license, notice)
            licenses[s.license.uri] = license_info
            if s.license.identifier == "PDM-1.0":
                status = "Public Domain Mark 1.0"
        common = {
            "naam": s.source,
            "licentie": license_info,
            "verplichte_vermeldingen": s.attribution,
            "voorwaarden": s.conditions,
        }
        if s.source in _ADDITIONAL:
            additional.append(
                {
                    **common,
                    "omschrijving": _ADDITIONAL[s.source],
                    "herkomst": s.version or _MISSING,
                    "rechthebbende": s.supplier
                    if any(
                        line.startswith("Copyright ")
                        and line.endswith(" " + s.supplier)
                        for line in notices.get(s.source, "").splitlines()
                    )
                    else None,
                }
            )
        else:
            sources.append(
                {
                    **common,
                    **_source_dates(s),
                    "via_landgebruik": s.via_landuse,
                    "bronhouder": None,
                    "leverancier": s.supplier,
                    "rechtenstatus": status,
                }
            )
    return {
        "bronnen": sources,
        "aanvullende_gegevens": additional,
        "gebruikte_licenties": list(licenses.values()),
        "verplichte_productvermeldingen": rights.attribution,
        "openstaande_beoordelingen": reviews,
    }


def _markdown(text: str) -> str:
    return re.sub(r"([\\\x60*{}\[\]_#|!])", r"\\\1", escape(text, quote=False))


def osm_references(inputs: PublicationInputs) -> dict[str, str]:
    """Koppel de bronverwijzingen aan de release van de gebruikte OSM-omzetting."""
    delivery = inputs.editorial.delivery if inputs.editorial else None
    if not delivery:
        return {}
    key = "landuse_inputs/drinking_water_gpkg"
    source_hash = inputs.software.inputs.get(key)
    if delivery.osm_sha256 is not None and delivery.osm_sha256 != source_hash:
        raise ValueError("De interne OSM-hash wijkt af van de productie-invoer.")
    if inputs.rights.dataset != "functioneel_landgebruik" or not any(
        s.source == "OpenStreetMap" for s in inputs.rights.sources
    ):
        return {}
    steps = [
        step
        for name, step in inputs.software.dependencies.items()
        if name.startswith(key + "/")
        and step is not None
        and source_hash
        and step.outputs.get("file") == source_hash
    ]
    if len(steps) != 1:
        raise ValueError("Geen eenduidige omzetting voor de gebruikte OSM-invoer.")
    step = steps[0]
    package = step.software.packages.get("waterlagen")
    if not package or not package.release:
        raise ValueError("De versiegebonden broncode van de OSM-omzetting ontbreekt.")
    release = package.release
    validate_wheel_identity(release, "waterlagen", package.version)
    filename = "drinkwater_beoordelingen.json"
    if not any(
        s.source == filename and s.sha256 in step.inputs.values()
        for s in inputs.rights.sources
    ):
        raise ValueError("Drinkwaterbeoordelingen wijken af van de OSM-omzetting.")
    url = (
        release.release_url.replace("/releases/tag/", "/blob/")
        + "/packages/waterlagen/src/waterlagen/osm_drinkwater/"
    )
    return {"code": url + "download.py", "beoordelingen": url + filename}


def render_transfer_document(
    inputs: PublicationInputs, filename: Literal["README.md", "RIGHTS.txt"]
) -> str:
    """Render alleen een landelijke overdracht. Een vrijgave vergt een eigen besluit."""
    rights = inputs.rights
    revision = inputs.editorial
    if (
        revision is None
        or (
            revision.product_license
            and (
                not revision.public_access
                or revision.product_license.license != rights.license
            )
        )
        or (
            revision.public_access
            and (
                revision.template != "overdracht-v2"
                or rights.transfer_pending
                or revision.decisions is None
            )
        )
        or (not rights.transfer_pending and not revision.decisions)
        or (
            revision.decisions is not None
            and (
                rights.transfer_pending
                or bool(revision.decisions.regulatory_question)
                != rights.regulatory_review_pending
                or not (
                    revision.public_access
                    or rights.regulatory_review_pending
                    or rights.pending_reviews
                    or revision.decisions.technical_holds
                )
            )
        )
        or inputs.production.trial is not None
        or inputs.production.scope != "nederland"
    ):
        raise ValueError(
            "Deze redactie vereist een nog niet vrijgegeven landelijke overdracht."
        )
    delivery = revision.delivery
    if delivery and not revision.product_license:
        raise ValueError("Eindredactie vereist de vastgestelde productlicentie.")
    concept = revision.template == "overdracht-v2"
    loaders = [PackageLoader("wswo_lagen", _DIRECTORY)]
    if concept:
        loaders.insert(
            0, PackageLoader("wswo_lagen", "templates/publicatie/overdracht-v2")
        )
    env = Environment(
        loader=ChoiceLoader(loaders),
        undefined=StrictUndefined,
        trim_blocks=True,
        keep_trailing_newline=filename == "README.md",
        lstrip_blocks=True,
        autoescape=False,
    )
    env.filters["buurten"] = lambda n: _number(n) + (" buurt" if n == 1 else " buurten")
    fmt = _markdown if filename == "README.md" else str
    publisher = rights.publisher
    context = {
        "laag": rights.dataset,
        "titel": fmt(rights.title),
        "versie": rights.version,
        "publicatiedatum": _date(rights.issued),
        "publicatiejaar": rights.issued.year,
        "proef": False,
        "vrijgegeven": False,
        "licentie_vastgesteld": revision.product_license is not None
        or not rights.pending_reviews,
        "productbesluit": revision.product_license is not None,
        "eindredactie": delivery is not None,
        "osm": osm_references(inputs),
        "interne_overdracht": revision.public_access is None,
        "publieke_toegang": revision.public_access is not None,
        "uitgever": {
            "naam": fmt(publisher.name),
            "afkorting": fmt(publisher.abbreviation),
            "url": publisher.uri,
            "contact_url": publisher.contact_point,
        },
        "versietoelichting": fmt(inputs.version_notes),
        "licentie": _license(rights.license),
        "documentatie_url": inputs.documentation_uri,
        "versie_url": rights.version_uri,
        "ontwikkelaars": _join(
            [
                fmt(c.name)
                for c in rights.credits
                if set(c.roles) & {"methodiek", "software"}
            ]
        ),
        **_map(inputs, revision),
    }
    if filename == "RIGHTS.txt":
        context.update(_rights(inputs, revision))
    text = env.get_template(filename + ".j2").render(context)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def render_internal_reviews(inputs: PublicationInputs) -> str:
    """Render het afzonderlijke hoofdstuk voor het interne overdrachtsrapport."""
    revision = inputs.editorial
    if not revision or revision.template != "overdracht-v2":
        raise ValueError("Het overdrachtsrapport vereist de tweede tekstversie.")
    reviews = _rights(inputs, revision)["openstaande_beoordelingen"]
    if not reviews:
        return ""
    env = Environment(
        loader=PackageLoader("wswo_lagen", "templates/publicatie/overdracht-v2"),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        autoescape=False,
    )
    return (
        env.get_template("beoordelingen.txt.j2")
        .render(openstaande_beoordelingen=reviews)
        .strip()
        + "\n"
    )


def render_concept_html(inputs: PublicationInputs) -> str:
    """Maak de offline landingspagina uit dezelfde gecontroleerde Markdown."""
    from markdown_it import MarkdownIt
    from markupsafe import Markup

    if inputs.editorial is None or inputs.editorial.template != "overdracht-v2":
        raise ValueError("Voor deze tekstversie is geen HTML vastgelegd.")
    text = render_transfer_document(inputs, "README.md")
    renderer = MarkdownIt("commonmark", {"html": False}).enable("table")
    env = Environment(
        loader=PackageLoader("wswo_lagen", "templates/publicatie/overdracht-v2"),
        undefined=StrictUndefined,
        autoescape=True,
        keep_trailing_newline=True,
    )
    return env.get_template("index.html.j2").render(
        titel=inputs.rights.title,
        versie=inputs.rights.version,
        inhoud=Markup(renderer.render(text)),
    )
