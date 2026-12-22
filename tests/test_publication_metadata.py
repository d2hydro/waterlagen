import json
from copy import deepcopy
from dataclasses import asdict
from datetime import UTC, date, datetime
from hashlib import sha256
from math import inf, nextafter
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from waterlagen._download_conversion import (
    CBS_STATLINE_CONVERSION,
    GEOPACKAGE_CRS_CONVERSION,
    GEOPACKAGE_ZIP_CRS_CONVERSION,
)
from waterlagen.bgt.prepare import SURFACE_LAYERS
from waterlagen.cbs.buurtgegevens import CBS_KERNCIJFERS_2025_TABLE, CBS_MEASURES
from waterlagen.source_provenance import (
    FileReference,
    SourceFile,
    SourceOrigin,
    public_source_file,
)
from wswo_lagen.dem.config import DemConfig
from wswo_lagen.functioneel_landgebruik.landgebruik_berekenen import (
    FunctioneelLandgebruikLayers,
)
from test_software_provenance import TEST_AREA
from wswo_lagen.publication_config import (
    load_publication_config,
    validate_web_address,
)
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
from wswo_lagen.quality import cbs_percentage, cell_counts

VERSION = "2026.12.0"
ISSUED = date(2026, 12, 15)
NAMES = ("functioneel_landgebruik", "dem", "inwoners", "autos")
LAYER_PATHS = ("functioneel_landgebruik", "hydrodem", "inwoners", "autos")
_PROFILE = (
    Path(__file__).resolve().parents[1] / "docs/reference/voorbeelden/publicatie.toml"
)
_SOURCE_BYTES = b"Gebruikte gegevens in de offline testfixture\n"
_SOURCE_HASH = sha256(_SOURCE_BYTES).hexdigest()


def _fixture_source(name, origin=None, *, parents=None, upstream_output=None):
    digest = (
        _SOURCE_HASH
        if name == "landgebruik_met_code.csv"
        else sha256(name.encode()).hexdigest()
    )
    details = (
        {"upstream_group": "landuse_upstream", "upstream_output": upstream_output}
        if upstream_output
        else {}
    )
    return SourceFile(
        operation="conversion"
        if parents
        else "selection"
        if upstream_output
        else "use",
        reference=FileReference(
            datastore_key="source_archive", relative_path=digest, sha256=digest
        ),
        origin=origin.model_copy(update={"original_filename": name})
        if origin
        else SourceOrigin(),
        parents=parents or {},
        details=details,
    )


def _download_origin(origin, name):
    return origin.model_copy(
        update={
            "download_url": "https://example.invalid/bronnen/" + name,
            "downloaded_at": datetime(2026, 12, 14, tzinfo=UTC),
        }
    )


def _direct_source(name, origin):
    source = _fixture_source(name, _download_origin(origin, name))
    return source.model_copy(
        update={
            "parents": {
                "acquisition": source.model_copy(update={"operation": "download"})
            },
            "details": {"acquisition_mode": "download"},
        }
    )


def _converted_source(
    name, origin, *, operation="use", conversion=GEOPACKAGE_CRS_CONVERSION
):
    source = _fixture_source(name, origin)
    received = _fixture_source(
        "origineel-" + name, _download_origin(origin, name)
    ).model_copy(update={"operation": "download"})
    receipt = source.model_copy(
        update={
            "operation": "conversion",
            "parents": {"input_1": received},
            "details": {"conversion": conversion},
        }
    )
    return source.model_copy(
        update={
            "operation": operation,
            "parents": {"acquisition": receipt},
            "details": {"acquisition_mode": "conversion"},
        }
    )


_DEM_OUTPUTS = {
    "tile_index": "tiles.gpkg",
    "mapping": "landgebruik_met_code.csv",
    "grid": "grid.gpkg",
    "landuse_0": "tiles/testtegel/functioneel_landgebruik.tif",
    "sources_0": "tiles/testtegel/functioneel_landgebruik_bronnen.tif",
    "ids_0": "tiles/testtegel/gebouw_ids.tif",
    "buildings_0": "tiles/testtegel/gebouwen.gpkg",
}


def _source_groups(dataset, origin):
    if dataset == "functioneel_landgebruik":
        bgt = _direct_source("bgt-light.zip", origin)
        liwo = _direct_source("liwo.tif", origin)
        local = {"details": {"acquisition_mode": "local"}}
        bag = _fixture_source("bag.gpkg", origin).model_copy(update=local)
        bag_index = bag.reference.sha256 + ".sqlite"
        groups = {
            "landuse_selection": {
                "area_boundary": SourceFile(operation="selection"),
                "classification": _fixture_source("landgebruik_met_code.csv", origin),
                "land_boundary": _converted_source(
                    "landgebied.gpkg", origin, operation="selection"
                ),
            },
            "landuse_inputs": {
                "bag_gpkg": bag,
                "bgt_gpkg": _fixture_source(
                    "bgt.gpkg",
                    parents={
                        "conversion": SourceFile(
                            operation="conversion", parents={"archive": bgt}
                        ),
                    },
                ).model_copy(update={"operation": "use"}),
                "brp_gpkg": _fixture_source("brp.gpkg", origin).model_copy(
                    update=local
                ),
                "top10nl_gpkg": _direct_source("top10nl.gpkg", origin),
                "rwzi_gpkg": SourceFile(operation="use"),
                "drinking_water_gpkg": SourceFile(operation="use"),
                "gemalen_gpkg": SourceFile(operation="use"),
                "buitendijks_gpkg": _fixture_source(
                    "buitendijks_gebied_uit_liwo.gpkg",
                    parents={
                        "conversion": SourceFile(
                            operation="conversion", parents={"raster": liwo}
                        ),
                    },
                ).model_copy(update={"operation": "use"}),
            },
            "bgt_gpkg_original": {"archive": bgt},
            "buitendijks_gpkg_original": {"raster": liwo},
            "bag_indexes": {
                "pand_vbo": _fixture_source(bag_index, parents={"bag": bag}),
                "building_ids": _fixture_source(
                    "gebouw_index.sqlite", parents={"bag": bag}
                ),
            },
        }
    elif dataset == "dem":
        upstream = {
            f"{group}/{name}": SourceFile.model_validate(file)
            for group, files in _source_groups(
                "functioneel_landgebruik", origin
            ).items()
            for name, file in files.items()
        }
        groups = {
            "ahn_mosaic": {"mosaic": _fixture_source("ahn.tif", origin)},
            "dem_boundaries": {
                "area": SourceFile(operation="selection"),
                "accepted_coverage": SourceFile(operation="selection"),
                "land": _converted_source(
                    "landgebied.gpkg", origin, operation="selection"
                ),
            },
            "landuse_upstream": upstream,
            "landuse_dependency": {
                role: _fixture_source(Path(name).name, upstream_output=name)
                for role, name in _DEM_OUTPUTS.items()
            },
        }
    else:
        cbs = {
            "bag": _fixture_source("bag.bin", origin).model_copy(
                update={"details": {"acquisition_mode": "local"}}
            ),
            "buurtkaart": _converted_source(
                "buurtkaart.gpkg", origin, conversion=GEOPACKAGE_ZIP_CRS_CONVERSION
            ),
            "cbs": _converted_source(
                "cbs.bin", origin, conversion=CBS_STATLINE_CONVERSION
            ),
        }
        groups = {
            "area_selection": {"boundary": SourceFile(operation="selection")},
            "cbs_inputs": cbs,
            "vbo_buurt": {
                name: _fixture_source(name + ".gpkg", parents=cbs)
                for name in ("bag_vbo", "cbs_buurt")
            },
        }
    return {
        group: {name: public_source_file(file) for name, file in files.items()}
        for group, files in groups.items()
    }


def _quality(dataset, original_hashes, control_hash, source_hashes):
    findings = []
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
        findings.append(
            {
                "severity": "warning",
                "code": "nodata_binnen_landgebied",
                "message": "1 NoData-cel binnen landgebied.",
            }
        )
    else:
        method = {
            "reference": 2.0,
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
            "unusable_neighbourhoods": 1,
        }
        methods = (
            {
                "inwoners_obv_woonvbo": method,
                "inwoners_obv_huishoudens": {
                    **method,
                    "comparable_reference": None,
                    "shortage": None,
                    "excess": None,
                    "difference": None,
                    "shortage_percentage": None,
                    "excess_percentage": None,
                    "difference_percentage": None,
                    "unusable_neighbourhoods": 2,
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
        layers = {"cbs_buurtcontrole": 2 * len(methods)}
    return {
        "dataset": dataset,
        "scope": "nederland",
        "run_id": "test_metadata",
        "products": original_hashes,
        "inputs": (
            {"landgebied": source_hashes["landuse_selection/land_boundary"]}
            if dataset == "functioneel_landgebruik"
            else {
                "landgebied": source_hashes["dem_boundaries/land"],
                "landgebruik_0": source_hashes["landuse_dependency/landuse_0"],
            }
            if dataset == "dem"
            else {
                "statline": source_hashes["cbs_inputs/cbs"],
                "buurtkaart": source_hashes["cbs_inputs/buurtkaart"],
                "woonvbos": source_hashes["vbo_buurt/bag_vbo"],
            }
        ),
        "layers": layers,
        "control_sha256": control_hash,
        "findings": findings,
        "measurement": measurement,
    }


def _step(
    name,
    version,
    inputs,
    outputs,
    dependencies,
    used=None,
    *,
    wswo=True,
    parameters=None,
):
    return {
        "name": name,
        "software": {
            "packages": {
                name: {
                    "version": version,
                    "content_sha256": "1" * 64,
                    "release": {
                        "package": name,
                        "version": version,
                        "sha256": "2" * 64,
                        "filename": f"{name.replace('-', '_')}-{version}-py3-none-any.whl",
                        "release_url": f"https://github.com/d2hydro/waterlagen/releases/tag/{name}-v{version}",
                    },
                }
                for name in (("waterlagen", "wswo-lagen") if wswo else ("waterlagen",))
            },
            "runtime": {
                name: "1.0"
                for name in ("python", "gdal", "proj", "rasterio_gdal", "rasterio_proj")
            },
        },
        "inputs": inputs,
        "outputs": outputs,
        "parameters": parameters or {},
        "dependencies": dependencies,
        "dependency_inputs": used
        if used is not None
        else {name: step["outputs"] for name, step in dependencies.items()},
        "required_dependencies": sorted(dependencies),
    }


def _fixture_receipts(record):
    for role, parent in record["parents"].items():
        if role == "acquisition":
            yield parent
        else:
            yield from _fixture_receipts(parent)


def _receipt_parameters(receipt):
    conversion = receipt["details"].get("conversion")
    parameters = {"conversion": conversion}
    if conversion in (GEOPACKAGE_CRS_CONVERSION, GEOPACKAGE_ZIP_CRS_CONVERSION):
        parameters["expected_crs"] = "EPSG:28992"
    if conversion == GEOPACKAGE_ZIP_CRS_CONVERSION:
        parameters["member"] = receipt["origin"]["original_filename"]
    elif conversion == CBS_STATLINE_CONVERSION:
        parameters.update(
            table_identifier=CBS_KERNCIJFERS_2025_TABLE,
            report_year=2025,
            measure_codes=list(CBS_MEASURES),
        )
    return parameters


def _software(dataset, groups, outputs, version=VERSION):
    inputs = {
        f"{group}/{name}": file["reference"]["sha256"]
        for group, files in groups.items()
        for name, file in files.items()
        if file["reference"] is not None
    }
    parameters = {}
    if dataset == "functioneel_landgebruik":
        parameters = {
            "area": TEST_AREA,
            "building_ids": True,
            "tile_layout_version": 2,
            "bgt_road_order": "local_id_then_code",
            "building_context_m": 5.0,
            "resolution_m": 0.5,
            "crs": "EPSG:28992",
            "gap_fill_distance_m": 1.0,
            "tile_size_m": 200,
            "diagnostics": True,
            "csv_sha256": inputs["landuse_selection/classification"],
            "local_bgt": False,
        }
        dependencies = {
            "bgt_gpkg": _step(
                "BGT-vlakken voorbereiden",
                version,
                {"archive": inputs["bgt_gpkg_original/archive"]},
                {"bgt.gpkg": inputs["landuse_inputs/bgt_gpkg"]},
                {},
                wswo=False,
                parameters={"layers": list(SURFACE_LAYERS), "crs": "EPSG:28992"},
            ),
            "buitendijks_gpkg": _step(
                "LIWO-klassen polygoniseren",
                version,
                {"raster": inputs["buitendijks_gpkg_original/raster"]},
                {
                    "buitendijks_gebied_uit_liwo.gpkg": inputs[
                        "landuse_inputs/buitendijks_gpkg"
                    ]
                },
                {},
                wswo=False,
                parameters={"classes": [1, 6], "crs": "EPSG:28992"},
            ),
            "bag_zoekindex": _step(
                "BAG pand-VBO-index",
                version,
                {"bag": inputs["landuse_inputs/bag_gpkg"]},
                {
                    inputs["landuse_inputs/bag_gpkg"] + ".sqlite": inputs[
                        "bag_indexes/pand_vbo"
                    ]
                },
                {},
                parameters={"layer": "verblijfsobject"},
            ),
        }
    elif dataset == "dem":
        parameters = {
            "area": TEST_AREA,
            "config": json.loads(json.dumps(asdict(DemConfig()))),
            "workflow_version": 4,
            "ahn_m_to_cm": True,
        }
        upstream = {}
        for key, file in groups["landuse_upstream"].items():
            group, role = key.split("/", 1)
            upstream.setdefault(group, {})[role] = file
        used = {
            filename: inputs[f"landuse_dependency/{role}"]
            for role, filename in _DEM_OUTPUTS.items()
        }
        dependencies = {
            "functioneel_landgebruik": _software(
                "functioneel_landgebruik",
                upstream,
                used,
                version="2026.11.0",
            )
        }
    else:
        parameters = {
            "area": TEST_AREA,
            "cbs_year": 2025,
            "crs": "EPSG:28992",
            "write_geoparquet": True,
        }
        dependencies = {
            "vbo_buurt": _step(
                "BAG-woonverblijfsobjecten aan CBS-buurten koppelen",
                version,
                {name: inputs[f"cbs_inputs/{name}"] for name in groups["cbs_inputs"]},
                {
                    name + ".gpkg": inputs[f"vbo_buurt/{name}"]
                    for name in groups["vbo_buurt"]
                },
                {},
                parameters={"cbs_year": 2025, "crs": "EPSG:28992"},
            )
        }
    receipts = set()
    for group, files in groups.items():
        for role, record in files.items():
            for number, receipt in enumerate(_fixture_receipts(record), 1):
                digest = receipt["reference"]["sha256"]
                if digest in receipts:
                    continue
                receipts.add(digest)
                dependencies[f"{group}/{role}/ontvangst-{number}"] = _step(
                    "Ontvangst " + receipt["origin"]["source"],
                    "2026.10.0",
                    {
                        name: parent["reference"]["sha256"]
                        for name, parent in receipt["parents"].items()
                    },
                    {"file": digest},
                    {},
                    wswo=False,
                    parameters=_receipt_parameters(receipt),
                )
    return _step(dataset, version, inputs, outputs, dependencies, parameters=parameters)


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
    software = _software(dataset, groups, outputs)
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
            "software": software,
            "source_files": groups,
            "quality": _quality(dataset, checked, control_hash, software["inputs"]),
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
        update={
            "parameters": {
                **inputs.software.parameters,
                "persoonlijk": r"Q:\beheer\interne-run",
            }
        }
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


@pytest.mark.parametrize(
    "address",
    [
        "https://data.rijkswaterstaat.nl/WSWO lagen",
        "https://data.rijkswaterstaat.nl/WSWO\tlagen",
        "https://data.rijkswaterstaat.nl/WSWO%2",
        "https://data.rijkswaterstaat.nl:/wswo",
        "https://data.rijkswaterstaat.nl:65536/wswo",
        "https://data.rijkswaterstaat.nl/WSWO\\lagen",
        "https://data.rijkswaterstaat.nl/WSWO[lagen]",
        "https://data.rijkswaterstaat.nl/wswo#een#twee",
        "https://user@data.rijkswaterstaat.nl/wswo",
        "https://data.rijkswaterstaat.nl/wswo?token=waarde",
        "https://test..rijkswaterstaat.nl/wswo",
        "https://data.rijkswaterstaat.nl/\ufdd0",
        "https://data.rijkswaterstaat.nl/wswo#\U000f0000",
        "https://data.rijkswaterstaat.nl/\U0001ffff",
        "https://\ue000.rijkswaterstaat.nl/wswo",
        "https://[2606:4700:4700::1111]suffix/wswo",
        "https://[2606:4700:4700::1111]suffix:443/wswo",
        "https://[2606:4700:4700::1111]:４４３/wswo",
        "https://[2606:4700:4700::1111%25zone]/wswo",
    ],
)
def test_public_address_rejects_invalid_or_private_syntax(address):
    with pytest.raises(ValueError):
        validate_web_address(address)


@pytest.mark.parametrize(
    "address",
    [
        "https://data.rijkswaterstaat.nl/WSWO%20lagen#toelichting",
        "https://data.rijkswaterstaat.nl./wswo",
        "https://méta.rijkswaterstaat.nl/wswo",
        "https://méta.rijkswaterstaat.nl/café/🌊#toelichting?",
        "https://data.rijkswaterstaat.nl/%EE%80%80",
        "https://[2606:4700:4700::1111]:443/wswo",
    ],
)
def test_public_address_preserves_valid_iri(address):
    assert validate_web_address(address) == address


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("dependency", "softwarebewijs hoort bij een andere tussenstap"),
        ("cache", "tussenuitvoer wijkt af"),
        ("credits", "Toeschrijving voor methodiek en software ontbreekt"),
        ("source_conditions", "vastgestelde openbare bronvoorwaarden ontbreken"),
        ("publisher", "Na overdracht is LVO creator en publisher"),
        ("quality", "kwaliteitscontrole verwijst naar andere bronbestanden"),
        ("iri", "Ongeldige openbare IRI"),
        ("empty_dns_label", "geldige openbare hostnaam"),
        ("publisher_collision", "afzonderlijke agent-IRI"),
        ("generated_agent_collision", "afzonderlijke agent-IRI"),
    ],
)
def test_public_verification_rejects_coherently_rewritten_package(
    tmp_path, defect, message
):
    dataset = "inwoners" if defect == "cache" else "dem"
    inputs = prepare_metadata_fixture(tmp_path, dataset)
    proof = write_publication_metadata(tmp_path, inputs)
    assert validate_publication_metadata(tmp_path) == proof
    change = {}
    if defect == "dependency":
        software = proof.software.model_dump()
        software["dependencies"]["functioneel_landgebruik"].update(
            name="onbekende-stap",
            dependencies={},
            dependency_inputs={},
            required_dependencies=[],
        )
        change["software"] = type(proof.software).model_validate(software)
    elif defect == "cache":
        software = proof.software.model_dump()
        software["dependencies"]["vbo_buurt"]["outputs"]["bag_vbo.gpkg"] = "1" * 64
        software["dependency_inputs"]["vbo_buurt"]["bag_vbo.gpkg"] = "1" * 64
        change["software"] = type(proof.software).model_validate(software)
    elif defect == "quality":
        change["quality"] = proof.quality.model_copy(
            update={"inputs": {**proof.quality.inputs, "landgebruik_0": "0" * 64}}
        )
    else:
        rights = proof.rights
        if defect == "credits":
            rights = rights.model_copy(update={"credits": ()})
        elif defect == "source_conditions":
            source, *other = rights.sources
            source = source.model_copy(update={"attribution": (), "conditions": ()})
            rights = rights.model_copy(update={"sources": (source, *other)})
        elif defect == "publisher":
            publisher = rights.publisher.model_copy(update={"name": "Andere uitgever"})
            rights = rights.model_copy(update={"publisher": publisher})
        elif defect in {"publisher_collision", "generated_agent_collision"}:
            first, second = rights.credits
            agent = (
                rights.publisher.uri
                if defect == "publisher_collision"
                else second.agent_uri(rights.version_uri, 2)
            )
            rights = rights.model_copy(
                update={"credits": (first.model_copy(update={"uri": agent}), second)}
            )
        elif defect == "empty_dns_label":
            rights = rights.model_copy(
                update={"base_url": "https://data.rijkswaterstaat.nl../wswo"}
            )
        else:
            rights = rights.model_copy(
                update={"base_url": "https://data.rijkswaterstaat.nl/WSWO lagen"}
            )
        updated_text = write_rights_file(tmp_path, rights).read_bytes()
        change.update(
            rights=rights,
            files=tuple(
                file.model_copy(
                    update={
                        "size_bytes": len(updated_text),
                        "sha256": sha256(updated_text).hexdigest(),
                    }
                )
                if file.name == "RIGHTS.txt"
                else file
                for file in proof.files
            ),
        )
    tampered = proof.model_copy(update=change)
    raw_proof = tampered.model_dump_json().encode()
    (tmp_path / "PROVENANCE.json").write_bytes(raw_proof)
    (tmp_path / "METADATA.jsonld").write_text(
        json.dumps(
            render_publication_metadata(tampered, sha256(raw_proof).hexdigest())
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=message):
        validate_publication_metadata(tmp_path)


@pytest.mark.parametrize("missing", ["wswo-lagen", "bag_parent"])
def test_pub06_requires_complete_cbs_cache_proof(tmp_path, missing):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, "inwoners")
    )
    assert validate_publication_metadata(tmp_path) == proof
    payload = proof.model_dump()
    if missing == "wswo-lagen":
        step = payload["software"]["dependencies"]["vbo_buurt"]
        del step["software"]["packages"]["wswo-lagen"]
    else:
        parents = payload["source_files"]["vbo_buurt"]["bag_vbo"]["parents"]
        del parents["bag"]
    updated = type(proof).model_validate(payload)
    data = updated.model_dump_json().encode()
    (tmp_path / "PROVENANCE.json").write_bytes(data)
    metadata = render_publication_metadata(updated, sha256(data).hexdigest())
    (tmp_path / "METADATA.jsonld").write_text(json.dumps(metadata), encoding="utf-8")
    with pytest.raises(ValueError):
        validate_publication_metadata(tmp_path)


def test_pub06_requires_distinct_developer_identities(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "autos")
    write_publication_metadata(tmp_path, inputs)
    metadata = json.loads((tmp_path / "METADATA.jsonld").read_bytes())
    agents = {
        attribution["prov:agent"]["@id"]
        for attribution in metadata["prov:qualifiedAttribution"]
    }
    assert len(agents) == 2
    developers = tuple(
        credit.model_copy(update={"uri": "https://www.rijkswaterstaat.nl/een-agent"})
        for credit in inputs.rights.credits
    )
    rights = inputs.rights.model_copy(update={"credits": developers})
    write_rights_file(tmp_path, rights)
    with pytest.raises(ValueError):
        write_publication_metadata(
            tmp_path, inputs.model_copy(update={"rights": rights})
        )
        validate_publication_metadata(tmp_path)
        metadata = json.loads((tmp_path / "METADATA.jsonld").read_bytes())
        assert {
            record["prov:agent"]["@id"]
            for record in metadata["prov:qualifiedAttribution"]
        } == {"https://www.rijkswaterstaat.nl/een-agent"}


def test_pub06_rejects_version_address_with_empty_dns_label(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "autos")
    with pytest.raises(ValueError):
        rights = type(inputs.rights).model_validate(
            {
                **inputs.rights.model_dump(),
                "base_url": "https://www.rijkswaterstaat.nl../wswo",
            }
        )
        write_rights_file(tmp_path, rights)
        write_publication_metadata(
            tmp_path, inputs.model_copy(update={"rights": rights})
        )
        validate_publication_metadata(tmp_path)
        metadata = json.loads((tmp_path / "METADATA.jsonld").read_bytes())
        assert urlsplit(metadata["@id"]).hostname == "www.rijkswaterstaat.nl.."


def _update_package(directory, proof, *, payload=None):
    data = proof.model_dump_json() if payload is None else json.dumps(payload)
    raw = data.encode("utf-8")
    (directory / "PROVENANCE.json").write_bytes(raw)
    document = render_publication_metadata(proof, sha256(raw).hexdigest())
    (directory / "METADATA.jsonld").write_text(json.dumps(document), encoding="utf-8")
    return document


def _remove_download_field(record, digest, field):
    if record["reference"] and record["reference"]["sha256"] == digest:
        assert record["operation"] == "download"
        assert record["origin"][field] is not None
        record["origin"][field] = None
    for parent in record["parents"].values():
        _remove_download_field(parent, digest, field)


@pytest.mark.parametrize("field", ["downloaded_at", "original_filename"])
def test_pub06_r4_public_download_origin_fields_are_required(tmp_path, field):
    inputs = prepare_metadata_fixture(tmp_path, "inwoners")
    proof = write_publication_metadata(tmp_path, inputs)
    assert validate_publication_metadata(tmp_path) == proof

    groups = proof.model_dump()["source_files"]
    receipt = groups["cbs_inputs"]["cbs"]["parents"]["acquisition"]
    digest = receipt["parents"]["input_1"]["reference"]["sha256"]
    for group in groups.values():
        for record in group.values():
            _remove_download_field(record, digest, field)
    incomplete = proof.model_copy(update={"source_files": groups})
    _update_package(tmp_path, incomplete)

    with pytest.raises(ValueError):
        validate_publication_metadata(tmp_path)


def test_pub06_nested_download_can_have_a_redacted_url(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "inwoners")
    proof = write_publication_metadata(tmp_path, inputs)
    groups = proof.model_dump()["source_files"]
    receipt = groups["cbs_inputs"]["cbs"]["parents"]["acquisition"]
    digest = receipt["parents"]["input_1"]["reference"]["sha256"]
    for group in groups.values():
        for record in group.values():
            _remove_download_field(record, digest, "download_url")
    redacted = proof.model_copy(update={"source_files": groups})
    _update_package(tmp_path, redacted)
    assert validate_publication_metadata(tmp_path) == redacted


def test_pub06_top10nl_needs_download_or_explicit_local_input(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "functioneel_landgebruik")
    proof = write_publication_metadata(tmp_path, inputs)
    assert validate_publication_metadata(tmp_path) == proof
    payload = proof.model_dump(mode="json")
    top10nl = payload["source_files"]["landuse_inputs"]["top10nl_gpkg"]
    del top10nl["parents"]["acquisition"]
    del top10nl["details"]["acquisition_mode"]
    software = payload["software"]
    role = "landuse_inputs/top10nl_gpkg"
    key = f"{role}/ontvangst-1"
    del software["dependencies"][key]
    del software["dependency_inputs"][key]
    software["required_dependencies"].remove(key)
    _update_package(tmp_path, proof, payload=payload)
    with pytest.raises(ValueError, match=role):
        validate_publication_metadata(tmp_path)

    top10nl["details"]["acquisition_mode"] = "local"
    _update_package(tmp_path, proof, payload=payload)
    assert validate_publication_metadata(tmp_path) == type(proof).model_validate(
        payload
    )


def test_pub06_r3_cbs_cache_matches_published_year(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "inwoners")
    software = inputs.software.model_dump()
    year = inputs.quality.measurement.year
    cbs_step = software["dependencies"]["vbo_buurt"]
    software["parameters"]["cbs_year"] = year
    cbs_step["parameters"]["cbs_year"] = year
    inputs = inputs.model_copy(
        update={"software": type(inputs.software).model_validate(software)}
    )
    proof = write_publication_metadata(tmp_path, inputs)
    assert validate_publication_metadata(tmp_path) == proof

    cbs_step["parameters"]["cbs_year"] = year - 1
    inconsistent = proof.model_copy(
        update={"software": type(proof.software).model_validate(software)}
    )
    document = _update_package(tmp_path, inconsistent)
    assert document["dct:temporal"]["dcat:startDate"]["@value"] == f"{year}-01-01"
    with pytest.raises(ValueError):
        validate_publication_metadata(tmp_path)


def test_pub06_r3_rejects_private_use_character_in_version_path(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "autos")
    proof = write_publication_metadata(tmp_path, inputs)
    assert validate_publication_metadata(tmp_path) == proof

    # RFC 3987 §2.2 laat U+E000 toe in iquery, buiten ipath en ifragment.
    address = inputs.rights.base_url.rstrip("/") + "/\ue000"
    rights = inputs.rights.model_copy(update={"base_url": address})
    rendered_rights = write_rights_file(tmp_path, rights).read_bytes()
    files = tuple(
        file.model_copy(
            update={
                "size_bytes": len(rendered_rights),
                "sha256": sha256(rendered_rights).hexdigest(),
            }
        )
        if file.name == "RIGHTS.txt"
        else file
        for file in proof.files
    )
    amended = proof.model_copy(update={"rights": rights, "files": files})
    document = _update_package(tmp_path, amended)
    assert "\ue000" in document["@id"]
    with pytest.raises(ValueError):
        validate_publication_metadata(tmp_path)


@pytest.mark.parametrize("dataset", ["inwoners", "autos"])
@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("missing_production", "CBS-verslagjaar"),
        ("missing_cache", "CBS-verslagjaar"),
        ("invalid_cache", "CBS-verslagjaar"),
        ("missing_measurement", "Field required"),
        ("different_measurement", "CBS-verslagjaar van de kwaliteitscontrole"),
    ],
)
def test_pub06_cbs_year_is_required_in_entire_chain(tmp_path, dataset, defect, message):
    inputs = prepare_metadata_fixture(tmp_path, dataset)
    software = inputs.software.model_dump()
    year = 2024
    software["parameters"]["cbs_year"] = year
    cache_parameters = software["dependencies"]["vbo_buurt"]["parameters"]
    cache_parameters["cbs_year"] = year
    cbs_receipt = software["dependencies"]["cbs_inputs/cbs/ontvangst-1"]["parameters"]
    cbs_receipt["report_year"] = year
    cbs_receipt["table_identifier"] = "TEST2024"
    inputs = inputs.model_copy(
        update={
            "software": type(inputs.software).model_validate(software),
            "quality": inputs.quality.model_copy(
                update={
                    "measurement": inputs.quality.measurement.model_copy(
                        update={"year": year}
                    )
                }
            ),
        }
    )
    proof = write_publication_metadata(tmp_path, inputs)
    assert validate_publication_metadata(tmp_path) == proof
    payload = proof.model_dump(mode="json")
    if defect == "missing_production":
        del payload["software"]["parameters"]["cbs_year"]
    elif defect == "missing_cache":
        del payload["software"]["dependencies"]["vbo_buurt"]["parameters"]["cbs_year"]
    elif defect == "invalid_cache":
        payload["software"]["dependencies"]["vbo_buurt"]["parameters"]["cbs_year"] = (
            "2024"
        )
    elif defect == "missing_measurement":
        del payload["quality"]["measurement"]["year"]
    else:
        payload["quality"]["measurement"]["year"] = 2025
    document = _update_package(tmp_path, proof, payload=payload)
    assert document["dct:temporal"]["dcat:startDate"]["@value"] == f"{year}-01-01"
    with pytest.raises(ValueError, match=message):
        validate_publication_metadata(tmp_path)


def test_pub02_r5_hydrodem_requires_inherited_brp_source(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "dem")
    write_publication_metadata(tmp_path, inputs)
    validate_publication_metadata(tmp_path)

    role = "landuse_inputs/brp_gpkg"
    payload = inputs.model_dump(mode="json")
    source = payload["source_files"]["landuse_upstream"].pop(role)
    digest = source["reference"]["sha256"]
    software = payload["software"]
    del software["inputs"]["landuse_upstream/" + role]
    del software["dependencies"]["functioneel_landgebruik"]["inputs"][role]
    payload["rights"]["sources"] = [
        claim for claim in payload["rights"]["sources"] if claim["sha256"] != digest
    ]
    incomplete = PublicationInputs.model_validate(payload)
    (tmp_path / "RIGHTS.txt").unlink()
    write_rights_file(tmp_path, incomplete.rights)

    with pytest.raises(ValueError, match=role):
        write_publication_metadata(tmp_path, incomplete)
        validate_publication_metadata(tmp_path)


@pytest.mark.parametrize("dataset", ("functioneel_landgebruik", "dem"))
def test_pub02_r6_public_evidence_requires_bgt_layers(tmp_path, dataset):
    inputs = prepare_metadata_fixture(tmp_path, dataset)
    write_publication_metadata(tmp_path, inputs)
    validate_publication_metadata(tmp_path)

    changed = inputs.model_dump(mode="json")
    landuse = changed["software"]
    if dataset == "dem":
        landuse = landuse["dependencies"]["functioneel_landgebruik"]
    del landuse["dependencies"]["bgt_gpkg"]["parameters"]["layers"]
    incomplete = PublicationInputs.model_validate(changed)

    with pytest.raises(ValueError, match="bgt_gpkg"):
        write_publication_metadata(tmp_path, incomplete)


@pytest.mark.parametrize(
    ("dataset", "method_name"),
    [("autos", "personenautos"), ("inwoners", "inwoners_obv_woonvbo")],
)
@pytest.mark.parametrize(
    "comparable",
    [False, True],
    ids=["alles-onvergelijkbaar", "een-vergelijkbare-buurt"],
)
def test_pub06_r6_cbs_totals_match_comparable_neighbourhoods(
    tmp_path, dataset, method_name, comparable
):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, dataset)
    )
    assert validate_publication_metadata(tmp_path) == proof
    payload = proof.model_dump(mode="json")
    measurement = payload["quality"]["measurement"]
    method = measurement["methods"][method_name]
    assert method["unusable_neighbourhoods"] == 1
    assert measurement["neighbourhoods"] == 2
    assert method["comparable_reference"] == 2.0
    assert method["difference"] == 0.0

    if comparable:
        # Eén vergelijkbare buurt, maar ineens geen referentie of verschillen.
        method.update(
            comparable_reference=None,
            shortage=None,
            excess=None,
            difference=None,
            shortage_percentage=None,
            excess_percentage=None,
            difference_percentage=None,
        )
    else:
        # Geen vergelijkbare buurten, maar een gemeten verschil van nul.
        method["unusable_neighbourhoods"] = measurement["neighbourhoods"]

    amended = type(proof).model_validate(payload)
    _update_package(tmp_path, amended)
    with pytest.raises(ValueError):
        validate_publication_metadata(tmp_path)


@pytest.mark.parametrize(
    ("dataset", "method_name"),
    [("autos", "personenautos"), ("inwoners", "inwoners_obv_woonvbo")],
)
@pytest.mark.parametrize(
    "defect", ["afwijking-zonder-verschil", "verschil-zonder-afwijking"]
)
def test_pub06_r7_cbs_rejects_inconsistent_deviating_neighbourhood_count(
    tmp_path, dataset, method_name, defect
):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, dataset)
    )
    assert validate_publication_metadata(tmp_path) == proof
    payload = proof.model_dump(mode="json")
    measurement = payload["quality"]["measurement"]
    method = measurement["methods"][method_name]
    assert measurement["neighbourhoods"] - method["unusable_neighbourhoods"] == 1
    assert method["different_neighbourhoods"] == 0
    assert method["shortage"] == method["excess"] == method["difference"] == 0.0
    assert (
        method["reference"] == method["comparable_reference"] == method["result"] == 2.0
    )
    if defect == "afwijking-zonder-verschil":
        method["different_neighbourhoods"] = 1
    else:
        # Eén vergelijkbare buurt heeft één voor de CBS-tolerantie te groot overschot.
        method.update(
            result=3.0,
            excess=1.0,
            difference=1.0,
            excess_percentage=50.0,
            difference_percentage=50.0,
        )
    amended = type(proof).model_validate(payload)
    _update_package(tmp_path, amended)

    with pytest.raises(ValueError):
        validate_publication_metadata(tmp_path)


@pytest.mark.parametrize(
    ("dataset", "method_name"),
    [("autos", "personenautos"), ("inwoners", "inwoners_obv_woonvbo")],
)
def test_pub06_r8_tegengestelde_afwijkingen_vergen_twee_buurten(
    tmp_path, dataset, method_name
):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, dataset)
    )
    payload = proof.model_dump(mode="json")
    measurement = payload["quality"]["measurement"]
    assert measurement["neighbourhoods"] == 2
    for method in measurement["methods"].values():
        method.update(
            reference=2.0,
            comparable_reference=2.0,
            result=2.0,
            shortage=1.0,
            excess=1.0,
            difference=0.0,
            shortage_percentage=50.0,
            excess_percentage=50.0,
            difference_percentage=0.0,
            unknown_reference_neighbourhoods=0,
            unusable_neighbourhoods=0,
            different_neighbourhoods=2,
        )
    max_tolerance = (
        measurement["absolute_tolerance"] + 2.0 * measurement["relative_tolerance"]
    )
    assert 1.0 > max_tolerance
    control = type(proof).model_validate(payload)
    _update_package(tmp_path, control)
    assert validate_publication_metadata(tmp_path) == control

    # Een buurt levert per methode maar één verschil en dus hoogstens één teken.
    measurement["methods"][method_name]["different_neighbourhoods"] = 1
    amended = type(proof).model_validate(payload)
    _update_package(tmp_path, amended)
    with pytest.raises(ValueError, match="aantal afwijkende CBS-buurten wijkt af"):
        validate_publication_metadata(tmp_path)


@pytest.mark.parametrize(
    ("comparable", "reference", "shortage", "excess", "consistent", "inconsistent"),
    [
        (2, 20.0, 0.0, 2.0**-26, (0, 1), 2),
        (2, 20.0, 1.0, 1.0, (2,), 0),
        (2, 0.0, 0.0, 2.0**-30, (0,), 1),
        (2, 3.0, 4.5e-9, 0.2e-9, (1,), 0),
        (3, 0.2, 1.5e-9, 1.6e-9, (1, 2), 0),
        (2, 2.0, 1.0, 0.3e-9, (1,), 2),
        (4, 1.0, 1.6e-9, 1.8e-9, (2,), 3),
        (2, 10.0, 4.0e-9, 4.0e-9, (0, 1), 2),
        (2, 1.0, 1.0, 0.0, (1, 2), 0),
        (2, 0.0, 0.0, 0.0, (0,), 1),
        (2, 0.0, 0.0, 1e-9, (0,), 1),
        (1, 0.0, 0.0, nextafter(1e-9, inf), (1,), 0),
        (10**400, 0.0, 0.0, 2e-9, (0, 1), 10**400),
    ],
    ids=[
        "zelfde-totalen-andere-telling",
        "tegengestelde-afwijkingen",
        "onder-tolerantie",
        "stil-tekort-heeft-een-eigen-buurt-nodig",
        "stil-tekort-en-overschot-delen-het-relatieve-budget",
        "alle-buurten-afwijkend-sluit-een-klein-ander-teken-uit",
        "beide-tekens-hebben-een-begrensd-aantal-afwijkingen",
        "alle-afwijkingen-moeten-het-relatieve-budget-overschrijden",
        "geen-referentie-over-na-tekort",
        "nul-in-beide-richtingen",
        "gelijk-aan-absolute-tolerantie",
        "een-buurt-net-boven-de-tolerantie",
        "zeer-groot-aantal-buurten",
    ],
)
def test_public_cbs_counts_respect_bounds_from_gross_differences(
    tmp_path, comparable, reference, shortage, excess, consistent, inconsistent
):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, "autos")
    )
    payload = proof.model_dump(mode="json")
    measurement = payload["quality"]["measurement"]
    measurement["neighbourhoods"] = comparable
    payload["quality"]["layers"]["cbs_buurtcontrole"] = comparable
    method = measurement["methods"]["personenautos"]
    difference = excess - shortage
    method.update(
        reference=reference,
        comparable_reference=reference,
        result=reference + difference,
        shortage=shortage,
        excess=excess,
        difference=difference,
        shortage_percentage=cbs_percentage(shortage, reference),
        excess_percentage=cbs_percentage(excess, reference),
        difference_percentage=cbs_percentage(difference, reference),
        unknown_reference_neighbourhoods=0,
        unusable_neighbourhoods=0,
    )
    for different in consistent:
        method["different_neighbourhoods"] = different
        amended = type(proof).model_validate(payload)
        _update_package(tmp_path, amended)
        assert validate_publication_metadata(tmp_path) == amended

    method["different_neighbourhoods"] = inconsistent
    amended = type(proof).model_validate(payload)
    _update_package(tmp_path, amended)
    with pytest.raises(ValueError, match="aantal afwijkende CBS-buurten wijkt af"):
        validate_publication_metadata(tmp_path)


def test_public_cbs_one_comparable_neighbourhood_has_one_exact_difference(tmp_path):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, "autos")
    )
    payload = proof.model_dump(mode="json")
    measurement = payload["quality"]["measurement"]
    method = measurement["methods"]["personenautos"]
    assert measurement["neighbourhoods"] - method["unusable_neighbourhoods"] == 1
    tolerance = (
        measurement["absolute_tolerance"]
        + measurement["relative_tolerance"] * method["comparable_reference"]
    )
    excess = nextafter(tolerance, inf)
    method.update(
        different_neighbourhoods=1,
        result=method["reference"] + excess,
        excess=excess,
        difference=excess,
        excess_percentage=cbs_percentage(excess, method["comparable_reference"]),
        difference_percentage=cbs_percentage(excess, method["comparable_reference"]),
    )
    amended = type(proof).model_validate(payload)
    _update_package(tmp_path, amended)
    assert validate_publication_metadata(tmp_path) == amended

    method.update(
        different_neighbourhoods=0,
        difference=tolerance,
        difference_percentage=cbs_percentage(tolerance, method["comparable_reference"]),
    )
    _update_package(tmp_path, type(proof).model_validate(payload))
    with pytest.raises(ValueError, match="aantal afwijkende CBS-buurten wijkt af"):
        validate_publication_metadata(tmp_path)


@pytest.mark.parametrize("masked", ["shortage", "excess"])
def test_public_cbs_large_differences_cannot_hide_an_impossible_sign(tmp_path, masked):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, "autos")
    )
    payload = proof.model_dump(mode="json")
    method = payload["quality"]["measurement"]["methods"]["personenautos"]
    reference = 0.0 if masked == "shortage" else 1e16
    result = 1e16 - reference
    difference = result - reference
    method.update(
        reference=reference,
        comparable_reference=reference,
        result=result,
        shortage=reference,
        excess=result,
        difference=difference,
        shortage_percentage=cbs_percentage(reference, reference),
        excess_percentage=cbs_percentage(result, reference),
        difference_percentage=cbs_percentage(difference, reference),
        unknown_reference_neighbourhoods=0,
        unusable_neighbourhoods=0,
        different_neighbourhoods=1,
    )
    amended = type(proof).model_validate(payload)
    _update_package(tmp_path, amended)
    assert validate_publication_metadata(tmp_path) == amended

    method[masked] = 1.0
    method[f"{masked}_percentage"] = cbs_percentage(1.0, reference)
    method["different_neighbourhoods"] = 2
    assert method["excess"] - method["shortage"] == difference
    _update_package(tmp_path, type(proof).model_validate(payload))
    with pytest.raises(ValueError, match="vergelijkbare waarden wijken af"):
        validate_publication_metadata(tmp_path)


@pytest.mark.parametrize(
    ("dataset", "role_path", "missing"),
    [
        ("dem", "dem_boundaries/land", "expected_crs"),
        ("autos", "cbs_inputs/buurtkaart", "expected_crs"),
        ("autos", "cbs_inputs/buurtkaart", "member"),
        ("autos", "cbs_inputs/cbs", "table_identifier"),
        ("autos", "cbs_inputs/cbs", "report_year"),
        ("autos", "cbs_inputs/cbs", "measure_codes"),
    ],
)
def test_public_converted_sources_require_recorded_receipt_options(
    tmp_path, dataset, role_path, missing
):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, dataset)
    )
    assert validate_publication_metadata(tmp_path) == proof
    payload = proof.model_dump(mode="json")
    name = f"{role_path}/ontvangst-1"
    del payload["software"]["dependencies"][name]["parameters"][missing]
    _update_package(tmp_path, proof, payload=payload)
    with pytest.raises(ValueError, match=f"{name}.*{missing}"):
        validate_publication_metadata(tmp_path)


def test_public_receipt_must_be_the_same_receipt_to_reuse_its_settings(tmp_path):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, "dem")
    )
    assert validate_publication_metadata(tmp_path) == proof
    payload = proof.model_dump(mode="json")
    inherited = payload["source_files"]["landuse_upstream"][
        "landuse_selection/land_boundary"
    ]
    original = inherited["parents"]["acquisition"]["parents"]["input_1"]
    original["origin"]["downloaded_at"] = "2026-12-13T00:00:00Z"
    _update_package(tmp_path, proof, payload=payload)

    with pytest.raises(
        ValueError, match="land_boundary/ontvangst-1.*eenduidig softwarebewijs"
    ):
        validate_publication_metadata(tmp_path)


@pytest.mark.parametrize(
    ("dataset", "dependency", "parameter", "value", "message"),
    [
        (
            "functioneel_landgebruik",
            "bgt_gpkg",
            "layers",
            ["geen_basislaag"],
            "bgt_gpkg.*layers",
        ),
        ("functioneel_landgebruik", "bgt_gpkg", "crs", "EPSG:4326", "bgt_gpkg.*crs"),
        (
            "functioneel_landgebruik",
            "bag_zoekindex",
            "layer",
            "foute_laag",
            "bag_zoekindex.*BAG-laag",
        ),
        ("autos", "vbo_buurt", "crs", "EPSG:4326", "vbo_buurt.*crs"),
        (
            "functioneel_landgebruik",
            "landuse_inputs/top10nl_gpkg/ontvangst-1",
            "conversion",
            None,
            "ontvangst-1.*ongeldig",
        ),
        ("autos", None, "write_geoparquet", False, "write_geoparquet"),
    ],
)
def test_public_evidence_rejects_wrong_step_parameters(
    tmp_path, dataset, dependency, parameter, value, message
):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, dataset)
    )
    payload = proof.model_dump(mode="json")
    root = payload["software"]
    step = root if dependency is None else root["dependencies"][dependency]
    if value is None:
        del step["parameters"][parameter]
    else:
        step["parameters"][parameter] = value
    _update_package(tmp_path, type(proof).model_validate(payload))
    with pytest.raises(ValueError, match=message):
        validate_publication_metadata(tmp_path)


def test_public_bgt_allows_old_compatible_layer_selection(tmp_path):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, "functioneel_landgebruik")
    )
    payload = proof.model_dump(mode="json")
    bgt = payload["software"]["dependencies"]["bgt_gpkg"]
    layers = FunctioneelLandgebruikLayers().required_bgt_layers
    bgt["parameters"].update(
        layers=sorted(layer.removeprefix("bgt_") for layer in layers), crs=28992
    )
    amended = type(proof).model_validate(payload)
    _update_package(tmp_path, amended)
    assert validate_publication_metadata(tmp_path) == amended


def test_public_dem_requires_sufficient_building_context(tmp_path):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, "dem")
    )
    payload = proof.model_dump(mode="json")
    payload["software"]["dependencies"]["functioneel_landgebruik"]["parameters"][
        "building_context_m"
    ] = 4
    _update_package(tmp_path, type(proof).model_validate(payload))
    with pytest.raises(ValueError, match="building_context_m"):
        validate_publication_metadata(tmp_path)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [("tolerance", 17.0, "toleranties"), ("reference", 10.0, "vergelijkbare waarden")],
)
def test_public_cbs_totals_require_consistent_tolerance_and_reference(
    tmp_path, field, value, message
):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, "autos")
    )
    payload = proof.model_dump(mode="json")
    measurement = payload["quality"]["measurement"]
    if field == "tolerance":
        measurement["absolute_tolerance"] = value
    else:
        measurement["methods"]["personenautos"]["reference"] = value
    _update_package(tmp_path, type(proof).model_validate(payload))
    with pytest.raises(ValueError, match=message):
        validate_publication_metadata(tmp_path)


@pytest.mark.parametrize("comparable", [False, True])
def test_public_cbs_distinguishes_unknown_and_zero_denominator(tmp_path, comparable):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, "autos")
    )
    payload = proof.model_dump(mode="json")
    measurement = payload["quality"]["measurement"]
    method = measurement["methods"]["personenautos"]
    method.update(
        shortage_percentage=None, excess_percentage=None, difference_percentage=None
    )
    if comparable:
        method.update(reference=0.0, comparable_reference=0.0, result=0.0)
    else:
        method.update(
            reference=None,
            comparable_reference=None,
            shortage=None,
            excess=None,
            difference=None,
            unusable_neighbourhoods=measurement["neighbourhoods"],
            unknown_reference_neighbourhoods=measurement["neighbourhoods"],
        )
    amended = type(proof).model_validate(payload)
    document = _update_package(tmp_path, amended)
    assert validate_publication_metadata(tmp_path) == amended
    metrics = {
        entry["@id"].rsplit("-", 1)[-1]: entry
        for entry in document["dqv:hasQualityMeasurement"]
    }
    assert metrics["difference"]["wswo:status"] == (
        "gemeten" if comparable else "onbekend"
    )
    assert metrics["difference_percentage"]["wswo:status"] == (
        "niet-van-toepassing" if comparable else "onbekend"
    )


def test_public_population_methods_share_original_cbs_reference(tmp_path):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, "inwoners")
    )
    payload = proof.model_dump(mode="json")
    methods = payload["quality"]["measurement"]["methods"]
    methods["inwoners_obv_huishoudens"]["reference"] += 1
    _update_package(tmp_path, type(proof).model_validate(payload))
    with pytest.raises(
        ValueError, match="methodes gebruiken verschillende oorspronkelijke"
    ):
        validate_publication_metadata(tmp_path)


def test_public_hydrodem_verifier_requires_inherited_building_index(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "dem")
    proof = write_publication_metadata(tmp_path, inputs)
    assert validate_publication_metadata(tmp_path) == proof
    payload = proof.model_dump(mode="json")
    role = "bag_indexes/building_ids"
    del payload["source_files"]["landuse_upstream"][role]
    del payload["software"]["inputs"]["landuse_upstream/" + role]
    del payload["software"]["dependencies"]["functioneel_landgebruik"]["inputs"][role]
    amended = type(proof).model_validate(payload)
    _update_package(tmp_path, amended)
    with pytest.raises(ValueError, match=role):
        validate_publication_metadata(tmp_path)


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("wrong_resolution", "Rasterresolutie"),
        ("wrong_csv_hash", "codetabel wijkt af"),
        ("wrong_liwo_classes", "LIWO-klassen wijken af"),
        ("wrong_liwo_crs", "LIWO-CRS wijkt af"),
        ("wrong_nodata_percentage", "Celnoemer, percentages"),
    ],
)
def test_public_hydrodem_verifier_rejects_inconsistent_proof(tmp_path, defect, message):
    inputs = prepare_metadata_fixture(tmp_path, "dem")
    proof = write_publication_metadata(tmp_path, inputs)
    assert validate_publication_metadata(tmp_path) == proof
    payload = proof.model_dump(mode="json")
    landuse = payload["software"]["dependencies"]["functioneel_landgebruik"]
    liwo = landuse["dependencies"]["buitendijks_gpkg"]
    if defect == "wrong_resolution":
        landuse["parameters"]["resolution_m"] = 17
    elif defect == "wrong_csv_hash":
        landuse["parameters"]["csv_sha256"] = "0" * 64
    elif defect == "wrong_liwo_classes":
        liwo["parameters"]["classes"] = [99]
    elif defect == "wrong_liwo_crs":
        liwo["parameters"]["crs"] = "EPSG:3035"
    else:
        payload["quality"]["measurement"]["total"]["nodata_percentage"] = 72.3
    amended = type(proof).model_validate(payload)
    _update_package(tmp_path, amended)
    with pytest.raises(ValueError, match=message):
        validate_publication_metadata(tmp_path)


def test_public_liwo_allows_equivalent_crs_and_class_order(tmp_path):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, "functioneel_landgebruik")
    )
    payload = proof.model_dump(mode="json")
    liwo = payload["software"]["dependencies"]["buitendijks_gpkg"]
    liwo["parameters"].update(classes=[6, 1], crs=28992)
    amended = type(proof).model_validate(payload)
    _update_package(tmp_path, amended)
    assert validate_publication_metadata(tmp_path) == amended


def test_public_cbs_totals_require_percentages_of_comparable_neighbourhoods(tmp_path):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, "autos")
    )
    payload = proof.model_dump(mode="json")
    method = payload["quality"]["measurement"]["methods"]["personenautos"]
    method["shortage_percentage"] = 10.0
    amended = type(proof).model_validate(payload)
    _update_package(tmp_path, amended)
    with pytest.raises(ValueError, match="CBS-percentages wijken af"):
        validate_publication_metadata(tmp_path)


def test_public_cbs_totals_disagree_despite_high_measurement_tolerance(tmp_path):
    proof = write_publication_metadata(
        tmp_path, prepare_metadata_fixture(tmp_path, "autos")
    )
    payload = proof.model_dump(mode="json")
    measurement = payload["quality"]["measurement"]
    measurement["absolute_tolerance"] = 100.0
    method = measurement["methods"]["personenautos"]
    method.update(difference=1.0, difference_percentage=50.0)
    amended = type(proof).model_validate(payload)
    _update_package(tmp_path, amended)
    with pytest.raises(ValueError, match="netto verschil wijken af"):
        validate_publication_metadata(tmp_path)


def test_dem_keeps_equal_tile_hashes_tied_to_all_output_roles(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "dem")
    group = inputs.source_files["landuse_dependency"]
    software = inputs.software.model_dump()
    parent = software["dependencies"]["functioneel_landgebruik"]
    used = software["dependency_inputs"]["functioneel_landgebruik"]
    for role, name in _DEM_OUTPUTS.items():
        if role.endswith("_0"):
            paired_name = name.replace("testtegel/", "testtegel-tweede/")
            paired_role = f"{role.removesuffix('_0')}_1"
            record = group[role]
            group[paired_role] = {
                **record,
                "details": {
                    **record["details"],
                    "upstream_output": paired_name,
                },
            }
            digest = software["inputs"][f"landuse_dependency/{role}"]
            used[paired_name] = parent["outputs"][paired_name] = digest
            software["inputs"][f"landuse_dependency/{paired_role}"] = digest
    inputs = inputs.model_copy(
        update={
            "software": type(inputs.software).model_validate(software),
            "quality": inputs.quality.model_copy(
                update={
                    "inputs": {
                        **inputs.quality.inputs,
                        "landgebruik_1": inputs.quality.inputs["landgebruik_0"],
                    }
                }
            ),
        }
    )
    proof = write_publication_metadata(tmp_path, inputs)
    assert validate_publication_metadata(tmp_path) == proof
    sources_0 = group["sources_0"]["details"]
    sources_1 = group["sources_1"]["details"]
    sources_0["upstream_output"], sources_1["upstream_output"] = (
        sources_1["upstream_output"],
        sources_0["upstream_output"],
    )
    with pytest.raises(ValueError, match="verschillende tegels"):
        write_publication_metadata(tmp_path, inputs)
    sources_0["upstream_output"], sources_1["upstream_output"] = (
        sources_1["upstream_output"],
        sources_0["upstream_output"],
    )
    group["landuse_1"]["details"]["upstream_output"] = _DEM_OUTPUTS["landuse_0"]
    with pytest.raises(ValueError, match="bronrol landuse_1"):
        write_publication_metadata(tmp_path, inputs)


def test_provenance_diagnoses_mismatched_hash_and_fields(tmp_path):
    inputs = prepare_metadata_fixture(tmp_path, "dem")
    proof = write_publication_metadata(tmp_path, inputs)
    raster = tmp_path / "dem_float.tif"
    digest = next(entry.sha256 for entry in proof.files if entry.name == raster.name)
    original = raster.read_bytes()
    raster.write_bytes(b"andere bytes")
    with pytest.raises(
        ValueError, match="PROVENANCE.json wijkt af.*dem_float.tif"
    ) as error:
        validate_publication_metadata(tmp_path)
    assert digest in str(error.value)
    assert sha256(raster.read_bytes()).hexdigest() in str(error.value)
    raster.write_bytes(original)
    path = tmp_path / "PROVENANCE.json"
    payload = json.loads(path.read_bytes())
    payload["version_notes"] = " " + payload["version_notes"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="version_notes"):
        validate_publication_metadata(tmp_path)
