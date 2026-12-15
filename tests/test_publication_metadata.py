import json
from copy import deepcopy
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path

import pytest

from waterlagen.source_provenance import (
    FileReference,
    SourceFile,
    SourceOrigin,
    public_source_file,
)
from wswo_lagen.publication_config import load_publication_config
from wswo_lagen.publication_inventory import publication_inventory
from wswo_lagen.publication_metadata import (
    render_publication_metadata,
    validate_publication_metadata,
    write_publication_metadata,
)
from wswo_lagen.publication_provenance import (
    PublicationInputs,
    build_publication_provenance,
)
from wswo_lagen.publication_rights import resolve_publication_rights, write_rights_file
from wswo_lagen.quality import cell_counts

VERSION = "2026.12.0"
ISSUED = date(2026, 12, 15)
NAMES = ("functioneel_landgebruik", "dem", "inwoners", "autos")
LAYER_PATHS = ("functioneel_landgebruik", "hydrodem", "inwoners", "autos")
_PROFILE = (
    Path(__file__).resolve().parents[1] / "docs/reference/voorbeelden/publicatie.toml"
)
_SOURCE_BYTES = b"Gebruikte gegevens in de offline testfixture\n"
_SOURCE_HASH = sha256(_SOURCE_BYTES).hexdigest()


def _source_groups(dataset, origin):
    source = SourceFile(
        operation="use",
        reference=FileReference(
            datastore_key="source_archive",
            relative_path=_SOURCE_HASH,
            sha256=_SOURCE_HASH,
        ),
        origin=origin,
    )
    serialized = public_source_file(source)
    if dataset == "functioneel_landgebruik":
        return {
            "landuse_selection": {
                key: serialized
                for key in ("classification", "land_boundary", "area_boundary")
            },
            "landuse_inputs": {
                key: serialized
                for key in (
                    "bag_gpkg",
                    "bgt_gpkg",
                    "brp_gpkg",
                    "top10nl_gpkg",
                    "buitendijks_gpkg",
                )
            },
        }
    if dataset == "dem":
        return {
            "ahn_mosaic": {"mosaic": serialized},
            "dem_boundaries": {"land": serialized},
            "landuse_upstream": {"landuse_inputs/bag_gpkg": serialized},
            "landuse_dependency": {
                key: serialized
                for key in ("tile_index", "mapping", "grid", "landuse_0")
            },
        }
    return {
        "cbs_inputs": {key: serialized for key in ("bag", "buurtkaart", "cbs")},
        "vbo_buurt": {key: serialized for key in ("bag_vbo", "cbs_buurt")},
    }


def _quality(dataset, original_hashes, control_hash):
    if dataset in {"functioneel_landgebruik", "dem"}:
        inside = cell_counts(4, 1, 0.25)
        outside = cell_counts(0, 0, 0.25)
        measurement = dict(
            kind="raster",
            cell_area_m2=0.25,
            total=inside,
            inside_landgebied=inside,
            outside_landgebied=outside,
        )
        if dataset == "dem":
            measurement.update(
                open_water=outside, other_land=inside, same_dem_coverage=True
            )
        layers = {"raster_nodata": 1}
    else:
        method = {
            "reference": 3.0,
            "result": 2.0,
            "comparable_reference": 2.0,
            "shortage": 0.0,
            "excess": 0.0,
            "difference": 0.0,
            "shortage_percentage": 0.0,
            "excess_percentage": 0.0,
            "difference_percentage": 0.0,
            "different_neighbourhoods": 0,
            "unknown_reference_neighbourhoods": 1,
            "unusable_neighbourhoods": 0,
        }
        methods = (
            {
                "inwoners_obv_woonvbo": method,
                "inwoners_obv_huishoudens": {
                    **method,
                    "comparable_reference": None,
                    "difference_percentage": None,
                },
            }
            if dataset == "inwoners"
            else {"personenautos": method}
        )
        measurement = dict(
            kind="cbs",
            year=2025,
            neighbourhoods=2,
            absolute_tolerance=1e-9,
            relative_tolerance=1e-9,
            methods=methods,
        )
        layers = {"cbs_buurtcontrole": 2}
    return {
        "dataset": dataset,
        "scope": "nederland",
        "run_id": "test_metadata",
        "products": original_hashes,
        "inputs": {},
        "layers": layers,
        "control_sha256": control_hash,
        "findings": [],
        "measurement": measurement,
    }


def _software(dataset, groups, outputs):
    return {
        "name": dataset,
        "software": {
            "packages": {
                name: {
                    "version": VERSION,
                    "content_sha256": "1" * 64,
                    "release": {
                        "package": name,
                        "version": VERSION,
                        "sha256": "2" * 64,
                        "filename": f"{name}-{VERSION}-py3-none-any.whl",
                        "release_url": f"https://github.com/d2hydro/waterlagen/releases/tag/{name}-v{VERSION}",
                    },
                }
                for name in ("waterlagen", "wswo-lagen")
            },
            "runtime": {
                name: "1.0"
                for name in ("python", "gdal", "proj", "rasterio_gdal", "rasterio_proj")
            },
        },
        "inputs": {
            f"{group}/{name}": _SOURCE_HASH
            for group, files in groups.items()
            for name in files
        },
        "outputs": outputs,
    }


def prepare_metadata_fixture(directory, dataset, *, with_hvd=False):
    """Create test-only payload bytes and a complete metadata input fixture."""
    origin = SourceOrigin(
        source="Testbron",
        supplier="Fictieve bronhouder",
        version="testlevering-A",
        reference_date="2025-01-01",
        license="CC-BY-4.0",
        rights="Voorwaarden in de fixture",
        original_filename="testbron.bin",
    )
    groups = _source_groups(dataset, origin)
    config = load_publication_config(_PROFILE)
    decided = {"status": "confirmed", "reference": "Uitsluitend fixture"}
    layer = config.datasets[dataset]
    regulation = {
        "decision": {**decided, "rationale": "Fictief besluit voor de validatieproef."},
        "legislation_applies": with_hvd,
        "hvd_applies": with_hvd,
        "applicable_legislation": ["http://data.europa.eu/eli/reg_impl/2023/138/oj"]
        if with_hvd
        else [],
        "hvd_categories": ["http://data.europa.eu/bna/c_ac64a52d"] if with_hvd else [],
    }
    config = type(config).model_validate(
        {
            **config.model_dump(),
            "publisher": {
                **config.publisher.model_dump(),
                "uri": "https://www.rijkswaterstaat.nl/",
                "contact_point": "https://www.rijkswaterstaat.nl/contact",
                "decision": decided,
            },
            "base_url": "https://www.rijkswaterstaat.nl/wswo-proeffixture/",
            "datasets": {
                dataset: {
                    **layer.model_dump(),
                    "decision": decided,
                    "regulation": regulation,
                    "rights_statement": "Synthetische gegevens voor de metadataproef.",
                }
            },
            "sources": [
                {
                    "source": origin.source,
                    "supplier": origin.supplier,
                    "version": origin.version,
                    "license": layer.license,
                    "recorded_rights": origin.rights,
                    "uses": {
                        dataset: {
                            "decision": decided,
                            "product_license": layer.license,
                            "attribution": ["Vermeld dat dit een fictieve bron is."],
                        }
                    },
                }
            ],
        }
    )
    rights = resolve_publication_rights(config, dataset, VERSION, ISSUED, groups)
    directory.mkdir(parents=True, exist_ok=True)
    text = "Metadataproef. De bestanden bevatten synthetische gegevens."
    outputs = {}
    checked = {}
    for spec in publication_inventory(dataset):
        if spec.role == "manifest" or spec.name == "RIGHTS.txt":
            continue
        data = (
            _SOURCE_BYTES
            if spec.name == "landgebruik_met_code.csv"
            else f"{text} {spec.name}\n".encode()
        )
        (directory / spec.name).write_bytes(data)
        if spec.role in {"data", "distribution"}:
            outputs[spec.name] = sha256(data).hexdigest()
        if spec.role == "distribution":
            # A different (original) hash models embedding in a staged copy.
            digest = sha256(f"Origineel {spec.name}".encode()).hexdigest()
            checked[spec.name] = digest
            outputs[spec.name] = digest
    control_hash = outputs.pop("controle.gpkg")
    write_rights_file(directory, rights)
    moment = datetime(2026, 12, 14, tzinfo=UTC)
    return PublicationInputs.model_validate(
        {
            "rights": rights,
            "production": {
                "run_id": "test_metadata",
                "scope": "nederland",
                "created": moment,
                "recorded_at": moment,
            },
            "version_notes": "Synthetisch voorbeeld voor validatie van het publicatiecontract.",
            "software": _software(dataset, groups, outputs),
            "source_files": groups,
            "quality": _quality(dataset, checked, control_hash),
        }
    )


@pytest.mark.parametrize(
    ("dataset", "layer", "count", "distributions"),
    list(
        zip(
            NAMES,
            LAYER_PATHS,
            (13, 16, 8, 8),
            (
                ("functioneel_landgebruik.tif",),
                ("dem.tif", "dem_float.tif"),
                ("inwoners.gpkg", "inwoners.parquet"),
                ("autos.gpkg", "autos.parquet"),
            ),
            strict=True,
        )
    ),
)
def test_metadata_examples(dataset, layer, count, distributions, tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, dataset)
    proof = write_publication_metadata(tmp_path, inputs)
    public = json.loads((tmp_path / "METADATA.jsonld").read_bytes())
    assert validate_publication_metadata(tmp_path) == proof
    base = f"https://www.rijkswaterstaat.nl/wswo-proeffixture/{layer}/{VERSION}/"
    assert public["@id"] == public["dct:identifier"] == base
    assert [
        item["dcat:downloadURL"]["@id"] for item in public["dcat:distribution"]
    ] == [base + name for name in distributions]
    assert len(publication_inventory(dataset)) == count
    assert {item["@id"] for item in public["dct:relation"]} == {
        base + item.name
        for item in publication_inventory(dataset)
        if item.name not in (*distributions, "METADATA.jsonld")
    }
    provenance_sha = sha256((tmp_path / "PROVENANCE.json").read_bytes()).hexdigest()
    relation = next(
        item
        for item in public["dct:relation"]
        if item["@id"].endswith("PROVENANCE.json")
    )
    assert relation["spdx:checksum"]["spdx:checksumValue"]["@value"] == provenance_sha
    for item in proof.files:
        if item.name in distributions:
            assert item.production_sha256 != item.sha256
            assert item.license == inputs.rights.license.uri
    assert str(tmp_path) not in (tmp_path / "PROVENANCE.json").read_text(
        encoding="utf-8"
    )
    example_directory = _PROFILE.parent / "metadata" / layer
    for filename in ("METADATA.jsonld", "PROVENANCE.json"):
        assert (tmp_path / filename).read_bytes() == (
            example_directory / filename
        ).read_bytes()
    measurements = public["dqv:hasQualityMeasurement"]
    assert any(
        item.get("dqv:value", {}).get("@value") == "0.0" for item in measurements
    )
    states = {item["wswo:status"] for item in measurements}
    if dataset in {"functioneel_landgebruik", "dem"}:
        assert "dcat:spatialResolutionInMeters" in public
        assert "niet-van-toepassing" in states
    else:
        assert public["dct:temporal"]["dcat:startDate"]["@value"] == "2025-01-01"
    if dataset == "inwoners":
        assert "onbekend" in states


@pytest.mark.parametrize(
    "required",
    [
        "dct:identifier",
        "dct:title",
        "dct:description",
        "dct:accessRights",
        "dct:creator",
        "dct:publisher",
        "dcat:contactPoint",
        "dcat:theme",
    ],
)
def test_missing_dcat_field_is_rejected(required, tmp_path):
    write_publication_metadata(tmp_path, prepare_metadata_fixture(tmp_path, "dem"))
    path = tmp_path / "METADATA.jsonld"
    document = json.loads(path.read_bytes())
    del document[required]
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ValueError, match="wijkt af van DCAT-AP-NL"):
        validate_publication_metadata(tmp_path)


def test_independent_metadata_verifier_rejects_context_and_distribution_tampering(
    tmp_path,
):
    write_publication_metadata(tmp_path, prepare_metadata_fixture(tmp_path, "dem"))
    path = tmp_path / "METADATA.jsonld"
    document = json.loads(path.read_bytes())
    for key, value in (
        ("@context", "https://host.example/context.jsonld"),
        (
            "dcat:distribution",
            [
                {
                    "@context": "https://host.example/embedded.jsonld",
                    "@id": "https://host.example/dem_bron.tif",
                }
            ],
        ),
        ("dcat:distribution", [{"@id": "https://host.example/dem_bron.tif"}]),
    ):
        path.write_text(json.dumps({**document, key: value}), encoding="utf-8")
        with pytest.raises(ValueError, match="context|wijkt af"):
            validate_publication_metadata(tmp_path)
    for malformed in ('{"@context": {}, "@context": {}}', '{"metric": NaN}'):
        path.write_text(malformed, encoding="utf-8")
        with pytest.raises(ValueError, match="JSON"):
            validate_publication_metadata(tmp_path)


def test_provenance_requires_classification_source_and_original_output_hashes(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "functioneel_landgebruik")
    proof = write_publication_metadata(tmp_path, inputs)
    table = next(
        item for item in proof.files if item.name == "landgebruik_met_code.csv"
    )
    assert table.source_inputs == ("landuse_selection/classification",)
    assert table.sha256 == table.production_sha256 == _SOURCE_HASH
    sources = deepcopy(inputs.source_files)
    del sources["landuse_selection"]["classification"]
    software = inputs.software.model_copy(
        update={
            "inputs": {
                key: value
                for key, value in inputs.software.inputs.items()
                if key != "landuse_selection/classification"
            }
        }
    )
    with pytest.raises(ValueError, match="Vereist bronbestand.*classification"):
        build_publication_provenance(
            tmp_path,
            inputs.model_copy(update={"source_files": sources, "software": software}),
        )
    software = inputs.software.model_copy(
        update={
            "outputs": {
                key: value
                for key, value in inputs.software.outputs.items()
                if key != "functioneel_landgebruik.tif"
            }
        }
    )
    with pytest.raises(ValueError, match="productiehash ontbreekt"):
        build_publication_provenance(
            tmp_path, inputs.model_copy(update={"software": software})
        )
    (tmp_path / "landgebruik_met_code.csv").write_bytes(b"gewijzigde codetabel")
    with pytest.raises(ValueError, match="codetabel wijkt af"):
        validate_publication_metadata(tmp_path)


def test_hvd_requires_actual_code_and_corresponding_law(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "dem", with_hvd=True)
    proof = write_publication_metadata(tmp_path, inputs)
    assert proof.applicability.hvd_applies
    metadata = render_publication_metadata(proof, "a" * 64)
    assert (
        metadata["dcatap:hvdCategory"][0]["@id"]
        == "http://data.europa.eu/bna/c_ac64a52d"
    )
    assert metadata["dcatap:applicableLegislation"][0]["@id"].endswith("/2023/138/oj")
    for update in (
        {"applicable_legislation": ()},
        {"hvd_categories": ()},
        {"hvd_categories": ("http://data.europa.eu/bna/onbekend",)},
    ):
        with pytest.raises(ValueError, match="HVD-categorie"):
            build_publication_provenance(
                tmp_path,
                inputs.model_copy(
                    update={"rights": inputs.rights.model_copy(update=update)}
                ),
            )


def test_independent_verification_rejects_conflicting_bytes_and_private_paths(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "dem")
    write_publication_metadata(tmp_path, inputs)
    software = inputs.software.model_copy(
        update={"parameters": {"persoonlijk": r"Q:\beheer\interne-run"}}
    )
    with pytest.raises(ValueError, match="intern pad"):
        build_publication_provenance(
            tmp_path, inputs.model_copy(update={"software": software})
        )
    manifest = tmp_path / "PROVENANCE.json"
    proof = json.loads(manifest.read_bytes())
    (tmp_path / "dem.tif").write_bytes(b"gewijzigde bytes")
    with pytest.raises(ValueError, match="definitieve bestanden"):
        validate_publication_metadata(tmp_path)
    manifest.write_text(json.dumps({**proof, "schema_version": 2}), encoding="utf-8")
    with pytest.raises(ValueError, match="schema_version"):
        validate_publication_metadata(tmp_path)


def test_public_field_contract_requires_hydrodem_landuse_step(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "dem")
    software = inputs.software.model_copy(
        update={
            "dependencies": {
                name: step
                for name, step in inputs.software.dependencies.items()
                if name != "functioneel_landgebruik"
            },
            "dependency_inputs": {
                name: used
                for name, used in inputs.software.dependency_inputs.items()
                if name != "functioneel_landgebruik"
            },
        }
    )
    with pytest.raises(ValueError):
        write_publication_metadata(
            tmp_path, inputs.model_copy(update={"software": software})
        )
        validate_publication_metadata(tmp_path)


def test_public_field_contract_rejects_conflicting_intermediate_hash(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "inwoners")
    original = inputs.software.model_copy(
        update={
            "name": "vbo_buurt",
            "outputs": {"bag_vbo.gpkg": "1" * 64},
            "dependencies": {},
            "dependency_inputs": {},
            "required_dependencies": [],
        }
    )
    software = inputs.software.model_copy(
        update={
            "dependencies": {"vbo_buurt": original},
            "dependency_inputs": {"vbo_buurt": {"bag_vbo.gpkg": "2" * 64}},
            "required_dependencies": ["vbo_buurt"],
        }
    )
    with pytest.raises(ValueError):
        write_publication_metadata(
            tmp_path, inputs.model_copy(update={"software": software})
        )
        validate_publication_metadata(tmp_path)


@pytest.mark.parametrize("missing", ["developer_credits", "source_conditions"])
def test_public_field_contract_requires_public_rights_fields(tmp_path, missing):
    inputs = prepare_metadata_fixture(tmp_path, "autos")
    if missing == "developer_credits":
        rights = inputs.rights.model_copy(update={"credits": ()})
    else:
        source = inputs.rights.sources[0].model_copy(
            update={"attribution": (), "conditions": ()}
        )
        rights = inputs.rights.model_copy(update={"sources": (source,)})
    write_rights_file(tmp_path, rights)
    with pytest.raises(ValueError):
        write_publication_metadata(
            tmp_path, inputs.model_copy(update={"rights": rights})
        )
        validate_publication_metadata(tmp_path)


def test_public_field_contract_rejects_invalid_version_iri(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "autos")
    with pytest.raises(ValueError):
        rights = type(inputs.rights).model_validate(
            {
                **inputs.rights.model_dump(),
                "base_url": "https://data.rijkswaterstaat.nl/WSWO lagen/",
            }
        )
        write_rights_file(tmp_path, rights)
        write_publication_metadata(
            tmp_path, inputs.model_copy(update={"rights": rights})
        )
        validate_publication_metadata(tmp_path)
