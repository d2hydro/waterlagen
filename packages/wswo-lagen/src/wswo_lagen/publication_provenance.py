"""Vast publicatiecontract voor de volledige productieherkomst."""

import json
import re
from collections.abc import Mapping
from datetime import date
from math import isclose
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    TypeAdapter,
    model_serializer,
)
from waterlagen._filesystem import sha256_file
from waterlagen.datastore import DataStore
from waterlagen.software_provenance import SoftwareStep, validate_software_record
from waterlagen.source_provenance import (
    Sha256,
    SourceFile,
    public_source_file,
    validate_public_source_fields,
)

from wswo_lagen.production_chain import landuse_cell_area, validate_production_links
from wswo_lagen.production_evidence import verify_production_evidence
from wswo_lagen.publication_config import PublicationConfig, Text, WebAddress
from wswo_lagen.publication_editorial import TransferRevision, render_transfer_document
from wswo_lagen.publication_inventory import (
    ODBL,
    OSM_DATABASE,
    OSM_INPUT,
    publication_inventory,
)
from wswo_lagen.publication_rights import (
    ResolvedPublicationRights,
    render_rights_text,
    resolve_publication_rights,
    trial_publication_rights,
    validate_resolved_source_rights,
)
from wswo_lagen.publication_trial_profile import PublicationTrial
from wswo_lagen.quality import (
    CBSQuality,
    QualityReport,
    RasterQuality,
    validate_quality_totals,
    verify_quality_for_publication,
)

DCAT_AP_NL: Final = "https://docs.geostandaarden.nl/dcat/def-st-dcat-ap-nl30-20250526"
_DOCUMENTATION_ROOT = "https://d2hydro.github.io/waterlagen/bewerkte-lagen/"
_DOCUMENTATION = {
    "functioneel_landgebruik": "functioneel-landgebruik/",
    "dem": "dem/",
    "inwoners": "inwoners/",
    "autos": "autos/",
}
_TOP_LEVEL_HVD = {
    f"http://data.europa.eu/bna/{code}"
    for code in (
        "c_164e0bf5",
        "c_a9135398",
        "c_ac64a52d",
        "c_b79e35eb",
        "c_dd313021",
        "c_e1da4e07",
    )
}
_HVD_LEGISLATION = "http://data.europa.eu/eli/reg_impl/2023/138/oj"
_PRIVATE_PATH = re.compile(
    r"""(?:^|[\s"'(=])(?:[a-z]:[\\/]|\\\\|/(?!/)[^\s/]|file:)""", re.I
)
_SOURCE_GROUPS = TypeAdapter(dict[str, dict[str, SourceFile]])


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PublishedProduction(_Record):
    """Logische runidentiteit en tijdstippen, zonder locaties op schijf."""

    run_id: Text
    scope: Text
    created: AwareDatetime
    recorded_at: AwareDatetime
    trial: PublicationTrial | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        fields = dict(handler(self))
        if self.trial is None:
            fields.pop("trial", None)
        return fields


class Applicability(_Record):
    """Vastgelegde uitkomst van de beoordeling van het resultaat zelf."""

    legislation_applies: bool | None
    hvd_applies: bool | None


class PublicationInputs(_Record):
    """Gecontroleerde gegevens vóór het bepalen van definitieve bestandsbytes."""

    rights: ResolvedPublicationRights
    production: PublishedProduction
    version_notes: Text
    software: SoftwareStep
    source_files: dict[str, dict[str, dict[str, object]]]
    quality: QualityReport
    editorial: TransferRevision | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        fields = dict(handler(self))
        if self.editorial is None:
            fields.pop("editorial", None)
        return fields

    @property
    def has_html(self) -> bool:
        """Alleen de nieuwe tekstversie bevat een landingspagina."""
        return self.editorial is not None and self.editorial.template == "overdracht-v2"

    @property
    def has_osm(self) -> bool:
        return bool(
            self.editorial
            and self.editorial.delivery
            and self.editorial.delivery.osm_sha256
        )

    @property
    def documentation_uri(self) -> str:
        """Geef de functionele documentatie van de laag."""
        return _DOCUMENTATION_ROOT + _DOCUMENTATION[self.rights.dataset]


class PublishedFileEvidence(_Record):
    """Definitieve bytes en hun koppeling aan oorspronkelijke productiegegevens."""

    name: Text
    meaning: Text
    size_bytes: Annotated[int, Field(gt=0, strict=True)]
    sha256: Sha256
    production_sha256: Sha256 | None
    source_inputs: tuple[str, ...]
    derived_from_files: tuple[str, ...]
    software_step: Text | None
    license: WebAddress | None


class PublicationProvenance(PublicationInputs):
    """Publiek bewijs dat zonder oorspronkelijke runmap kan worden gelezen."""

    schema_version: Literal[1]
    profile: Literal["https://docs.geostandaarden.nl/dcat/def-st-dcat-ap-nl30-20250526"]
    applicability: Applicability
    files: tuple[PublishedFileEvidence, ...]


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Dubbele JSON-sleutel: {key}")
        result[key] = value
    return result


def _invalid_constant(token: str) -> object:
    raise ValueError(f"Ongeldige JSON-waarde: {token}")


def read_publication_json(path: Path) -> object:
    """Lees strikt UTF-8 JSON, zonder contexten of andere bestanden op te vragen."""
    if path.is_symlink() or not path.is_file():
        raise ValueError(
            f"Publicatiebestand ontbreekt of is een verwijzing: {path.name}"
        )
    return json.loads(
        path.read_text(encoding="utf-8"),
        object_pairs_hook=_unique_pairs,
        parse_constant=_invalid_constant,
    )


def canonical_json(value: object) -> bytes:
    """Vergelijk JSON met behoud van verschillen tussen numerieke typen en booleans."""
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _assert_public_values(value: object) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            _assert_public_values(key)
            _assert_public_values(child)
    elif isinstance(value, (tuple, list)):
        for child in value:
            _assert_public_values(child)
    elif isinstance(value, str) and (_PRIVATE_PATH.search(value) or "\\" in value):
        raise ValueError(
            "Openbare provenance bevat een intern pad of bestandsverwijzing."
        )


def _verify_source_contract(inputs: PublicationInputs) -> None:
    groups = _SOURCE_GROUPS.validate_python(inputs.source_files)
    trial = inputs.production.trial
    validate_public_source_fields(groups, for_trial=trial is not None)
    sha_by_input = {}
    checked: dict[str, dict[str, dict[str, object]]] = {}
    for group, files in groups.items():
        checked[group] = {}
        for key, source in files.items():
            checked[group][key] = public_source_file(source)
            for ancestor in source.files():
                reference = ancestor.reference
                if reference and (
                    reference.datastore_key != "source_archive"
                    or reference.relative_path != reference.sha256
                ):
                    raise ValueError(
                        "Provenance moet logische archiefverwijzingen gebruiken."
                    )
            if source.reference:
                sha_by_input[f"{group}/{key}"] = source.reference.sha256
    if not sha_by_input or sha_by_input != inputs.software.inputs:
        raise ValueError("Bronbestanden wijken af van de vastgelegde software-invoer.")
    if canonical_json(checked) != canonical_json(inputs.source_files):
        raise ValueError(
            "Het openbare bronbewijs bevat afwijkende velden of verwijzingen."
        )
    validate_production_links(inputs.software, groups, scope=inputs.production.scope)
    if trial is None:
        validate_resolved_source_rights(inputs.rights, inputs.source_files)
    elif inputs.rights != trial_publication_rights(
        trial, inputs.rights.dataset, inputs.rights.issued, inputs.source_files
    ):
        raise ValueError(
            "De proefvoorwaarden of vastgelegde bronverklaringen wijken af."
        )


def _verify_inputs(inputs: PublicationInputs) -> None:
    rights = inputs.rights
    quality = inputs.quality
    production = inputs.production
    if (
        inputs.production.run_id != quality.run_id
        or quality.scope != inputs.production.scope
        or rights.dataset != quality.dataset
        or inputs.software.name != rights.dataset
        or inputs.production.recorded_at < inputs.production.created
    ):
        raise ValueError("De gegevens horen niet bij dezelfde productie.")
    if production.trial is None:
        if production.scope != "nederland":
            raise ValueError(
                "Alleen een landelijke productie komt in aanmerking voor publicatie."
            )
        validate_software_record(inputs.software, stable_only=True)
    else:
        production.trial.check_production(
            production.scope, production.run_id, inputs.software
        )
        validate_software_record(inputs.software)
    if any(finding.severity == "block" for finding in quality.findings):
        raise ValueError("Kwaliteitsbevinding blokkeert publicatie.")
    steps = [inputs.software]
    while steps:
        current = steps.pop()
        steps.extend(
            child for child in current.dependencies.values() if child is not None
        )
        for package in current.software.packages.values():
            if (
                package.patch
                and package.patch.quality_control_sha256 != quality.control_sha256
            ):
                raise ValueError(
                    "Softwarepatch hoort bij een andere kwaliteitscontrole."
                )
    missing_outputs = quality.products.keys() - inputs.software.outputs.keys()
    if missing_outputs:
        raise ValueError(
            f"Oorspronkelijke productiehash ontbreekt voor {', '.join(sorted(missing_outputs))}."
        )
    if any(
        inputs.software.outputs[name] != digest
        for name, digest in quality.products.items()
    ):
        raise ValueError(
            "Het kwaliteitsbewijs wijkt af van de oorspronkelijke productie-uitvoer."
        )
    if rights.dataset in {"functioneel_landgebruik", "dem"}:
        if not isinstance(quality.measurement, RasterQuality):
            raise ValueError("Het kwaliteitsbewijs bevat geen rastermeting.")
        expected = (
            {"dem.tif", "dem_float.tif"}
            if rights.dataset == "dem"
            else {"functioneel_landgebruik.tif"}
        )
        if not expected <= quality.products.keys():
            raise ValueError("Het kwaliteitsbewijs van de rasteruitvoer is onvolledig.")
    else:
        if (
            not isinstance(quality.measurement, CBSQuality)
            or not {rights.dataset + ".gpkg", rights.dataset + ".parquet"}
            <= quality.products.keys()
        ):
            raise ValueError("Het kwaliteitsbewijs van de CBS-uitvoer is onvolledig.")
    if rights.regulatory_review_pending and (
        rights.hvd_categories or rights.applicable_legislation
    ):
        raise ValueError("Open beoordeling bevat al wetgeving of HVD-categorieën.")
    if set(rights.hvd_categories) - _TOP_LEVEL_HVD:
        raise ValueError("HVD-categorie ontbreekt in de vastgelegde EU-waardelijst.")
    if bool(rights.hvd_categories) != (
        _HVD_LEGISLATION in rights.applicable_legislation
    ):
        raise ValueError(
            "HVD-categorie en toepasselijke uitvoeringsverordening horen bij elkaar."
        )
    _verify_source_contract(inputs)
    validate_quality_totals(quality)
    if isinstance(quality.measurement, RasterQuality):
        landuse = (
            inputs.software.dependencies["functioneel_landgebruik"]
            if rights.dataset == "dem"
            else inputs.software
        )
        assert landuse is not None
        if not isclose(
            quality.measurement.cell_area_m2,
            landuse_cell_area(landuse),
            rel_tol=1e-9,
        ):
            raise ValueError(
                "Rasterresolutie van de landgebruikrun wijkt af van de celoppervlakte in de kwaliteitscontrole."
            )
    if isinstance(quality.measurement, CBSQuality) and (
        quality.measurement.year != inputs.software.parameters.get("cbs_year")
    ):
        raise ValueError(
            "CBS-verslagjaar van de kwaliteitscontrole wijkt af van dat van de productie. "
            "Bereken de kwaliteitscontrole opnieuw met dezelfde verslagjaargang."
        )
    validate_quality_input_links(quality, inputs.software.inputs)
    _assert_public_values(inputs.model_dump(mode="json"))


def validate_quality_input_links(
    report: QualityReport, sources: Mapping[str, str]
) -> None:
    """Koppel de bronrollen van de meting aan de vastgelegde productie-invoer."""
    if report.dataset == "functioneel_landgebruik":
        expected = {"landgebied": sources.get("landuse_selection/land_boundary")}
    elif report.dataset == "dem":
        expected = {
            "landgebied": sources.get("dem_boundaries/land"),
            **{
                "landgebruik_" + key.removeprefix("landuse_dependency/landuse_"): digest
                for key, digest in sources.items()
                if key.startswith("landuse_dependency/landuse_")
            },
        }
    else:
        group = "vbo_buurt" if report.scope == "nederland" else "selected_vbo_buurt"
        expected = {
            "statline": sources.get("cbs_inputs/cbs"),
            "buurtkaart": sources.get("cbs_inputs/buurtkaart"),
            "woonvbos": sources.get(f"{group}/bag_vbo"),
        }
    if report.inputs != expected:
        raise ValueError(
            "De kwaliteitscontrole verwijst naar andere bronbestanden dan de productie."
        )


def prepare_publication_inputs(
    run_directory: Path,
    store: DataStore,
    config: PublicationConfig | None,
    *,
    version: str,
    issued: date,
    version_notes: str,
    trial: PublicationTrial | None = None,
) -> PublicationInputs:
    """Controleer de run, rechten en kwaliteit vóór het voorbereiden van bestanden."""
    metadata = read_publication_json(run_directory / "run.json")
    if not isinstance(metadata, dict):
        raise ValueError("run.json bevat geen productiegegevens.")
    evidence = verify_production_evidence(
        store, metadata, run_directory=run_directory, trial=trial
    )
    quality = verify_quality_for_publication(run_directory)
    if trial is None:
        if config is None:
            raise ValueError(
                "Een reguliere publicatie vereist een publicatieconfiguratie."
            )
        rights = resolve_publication_rights(
            config, quality.dataset, version, issued, evidence["source_files"]
        )
    else:
        if config is not None or version != trial.dataset_version:
            raise ValueError("Gebruik de vastgelegde proefversie en proefvoorwaarden.")
        rights = trial_publication_rights(
            trial, quality.dataset, issued, evidence["source_files"]
        )
    inputs = PublicationInputs.model_validate(
        {
            "rights": rights,
            "production": {
                "run_id": metadata["run_id"],
                "scope": metadata["scope"],
                "created": metadata["created"],
                "recorded_at": metadata["updated"],
                "trial": trial,
            },
            "version_notes": version_notes,
            "quality": quality,
            **evidence,
        }
    )
    _verify_inputs(inputs)
    return inputs


def render_package_rights(inputs: PublicationInputs) -> str:
    """Kies de vastgelegde tekstversie zonder de rechten zelf te wijzigen."""
    if inputs.editorial is not None:
        return render_transfer_document(inputs, "RIGHTS.txt")
    return render_rights_text(inputs.rights)


def osm_evidence(
    inputs: PublicationInputs, digest: str, size: int
) -> PublishedFileEvidence:
    """Bind de afzonderlijke databank aan de aantoonbaar gebruikte productie-invoer."""
    if (
        inputs.rights.dataset != "functioneel_landgebruik"
        or not inputs.editorial
        or not inputs.editorial.delivery
        or inputs.editorial.delivery.osm_sha256 != digest
        or inputs.software.inputs.get(OSM_INPUT) != digest
    ):
        raise ValueError("OSM-databank wijkt af van de productie-invoer.")
    return PublishedFileEvidence(
        name=OSM_DATABASE.name,
        meaning=OSM_DATABASE.title,
        size_bytes=size,
        sha256=digest,
        production_sha256=digest,
        source_inputs=(OSM_INPUT,),
        derived_from_files=(),
        software_step=None,
        license=ODBL,
    )


def _files(
    directory: Path, inputs: PublicationInputs
) -> tuple[PublishedFileEvidence, ...]:
    result = []
    for item in publication_inventory(
        inputs.rights.dataset, html=inputs.has_html, osm=inputs.has_osm
    ):
        if item.role == "manifest":
            continue
        path = directory / item.name
        if path.is_symlink() or not path.is_file():
            raise ValueError(
                f"Verplicht publicatiebestand ontbreekt of is een verwijzing: {item.name}"
            )
        data = item.role in {"data", "distribution"}
        original = None
        source_inputs: tuple[str, ...] = ()
        derived_from: tuple[str, ...] = ()
        digest = sha256_file(path)
        if item == OSM_DATABASE:
            result.append(osm_evidence(inputs, digest, path.stat().st_size))
            continue
        if data:
            original = inputs.software.outputs.get(item.name)
            source_inputs = tuple(sorted(inputs.software.inputs))
        if item.name == "controle.gpkg":
            original = inputs.quality.control_sha256
            derived_from = tuple(sorted(inputs.quality.products))
        elif item.name == "landgebruik_met_code.csv":
            source_inputs = ("landuse_selection/classification",)
            if digest != inputs.software.inputs[source_inputs[0]] or digest != original:
                raise ValueError(
                    "De gepubliceerde codetabel wijkt af van het gebruikte bronbestand."
                )
        if data and not original:
            raise ValueError(
                f"Oorspronkelijke productiehash ontbreekt voor {item.name}."
            )
        result.append(
            PublishedFileEvidence(
                name=item.name,
                meaning=item.title,
                size_bytes=path.stat().st_size,
                sha256=digest,
                production_sha256=original,
                source_inputs=source_inputs,
                derived_from_files=derived_from,
                software_step=inputs.software.name if data else None,
                license=inputs.rights.license.uri if data else None,
            )
        )
    if (directory / "RIGHTS.txt").read_bytes() != render_package_rights(inputs).encode(
        "utf-8"
    ):
        raise ValueError("RIGHTS.txt wijkt af van de vastgestelde openbare rechten.")
    if inputs.has_html:
        from wswo_lagen.publication_editorial import render_concept_html

        if (directory / "index.html").read_bytes() != render_concept_html(
            inputs
        ).encode():
            raise ValueError("index.html wijkt af van de vastgestelde toelichting.")
    return tuple(result)


def build_publication_provenance(
    directory: Path, inputs: PublicationInputs
) -> PublicationProvenance:
    """Bind de gecontroleerde productie aan de definitieve bestanden in het pakket."""
    _verify_inputs(inputs)
    return PublicationProvenance(
        **inputs.model_dump(),
        schema_version=1,
        profile=DCAT_AP_NL,
        applicability=Applicability(
            legislation_applies=None
            if inputs.rights.regulatory_review_pending
            else bool(inputs.rights.applicable_legislation),
            hvd_applies=None
            if inputs.rights.regulatory_review_pending
            else bool(inputs.rights.hvd_categories),
        ),
        files=_files(directory, inputs),
    )


def validate_provenance(directory: Path, payload: object) -> PublicationProvenance:
    """Herleid de publieke provenance offline uit hetzelfde contract en de bestanden."""
    if not isinstance(payload, Mapping):
        raise ValueError("PROVENANCE.json bevat geen object.")
    recorded = PublicationProvenance.model_validate(payload)
    inputs = PublicationInputs.model_validate(
        recorded.model_dump(
            exclude={"schema_version", "profile", "applicability", "files"}
        )
    )
    expected = build_publication_provenance(directory, inputs)
    comparison = expected.model_dump(mode="json")
    if canonical_json(payload) != canonical_json(comparison):
        hashes = {item.name: item.sha256 for item in recorded.files}
        for item in expected.files:
            if hashes.get(item.name) != item.sha256:
                raise ValueError(
                    f"PROVENANCE.json wijkt af van de definitieve bestanden voor {item.name}. "
                    f"SHA-256 vastgelegd {hashes.get(item.name)}, gemeten {item.sha256}."
                )
        differing = sorted(
            name
            for name in comparison.keys() | payload.keys()
            if name not in comparison
            or name not in payload
            or canonical_json(payload[name]) != canonical_json(comparison[name])
        )
        raise ValueError(
            "PROVENANCE.json wijkt af van het veldcontract of de definitieve bestanden. "
            + "Controleer de volgende velden: "
            + ", ".join(differing)
        )
    return expected
