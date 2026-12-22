import json
import sys
from collections import Counter
from dataclasses import asdict
from datetime import date
from hashlib import sha256
from importlib import import_module
from io import BytesIO
from pathlib import Path
from types import ModuleType
from zipfile import ZipFile

import geopandas as gpd
import pytest
import rasterio
import requests
from shapely import box
from test_ahn_tegelkeuze import write_tile
from test_download_evidence import _write_tile
from waterlagen import _production, official_releases, software_provenance
from waterlagen._download_conversion import (
    AHN_TIFF_CONVERSION,
    CBS_STATLINE_CONVERSION,
    GEOPACKAGE_CRS_CONVERSION,
    GEOPACKAGE_ZIP_CRS_CONVERSION,
)
from waterlagen._download_evidence import (
    collect_download,
    install_download,
    record_download_input,
)
from waterlagen._filesystem import sha256_file, write_json
from waterlagen._production import production_run
from waterlagen._sources import SourcePreparation, cached_software, prepare_cached
from waterlagen.ahn import productie
from waterlagen.ahn.provenance import (
    AHNPublicationSelection,
    AHNSelection,
    AHNSheet,
    register_ahn_mosaic,
)
from waterlagen.areas import ProductionArea
from waterlagen.bgt.prepare import SURFACE_LAYERS
from waterlagen.cbs.buurtgegevens import CBS_KERNCIJFERS_2025_TABLE, CBS_MEASURES
from waterlagen.datastore import DataStore
from waterlagen.software_provenance import (
    SoftwareStep,
    capture_software,
    check_release_references,
    verify_software_steps,
)
from waterlagen.source_provenance import (
    ARCHIVED_MEMBER,
    SourceFile,
    SourceOrigin,
    archive_directory,
    archive_extracted_geopackage,
    evidence_path,
    read_evidence,
    relocate_evidence,
)
from wswo_lagen.dem.config import DemConfig
from wswo_lagen.functioneel_landgebruik.paths import building_paths, source_path
from wswo_lagen.production_chain import validate_production_links
from wswo_lagen.production_evidence import verify_production_evidence
from wswo_lagen.publication_config import PublicationConfig, load_publication_config
from wswo_lagen.publication_rights import verify_publication_rights

TEST_AREA = ProductionArea("nederland", box(0, 0, 2, 1), "EPSG:28992").identity


@pytest.fixture
def release_fixtures(tmp_path, monkeypatch):
    return make_release_fixtures(tmp_path, monkeypatch)


def make_release_fixtures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    versions: dict[str, str] | None = None,
) -> tuple[DataStore, dict[str, str]]:
    store = DataStore(
        _env_file=(),
        data_dir=tmp_path / "data",
        software_reference_dir=tmp_path / "references",
    )
    if versions is None:
        versions = {"waterlagen": "2026.1.1", "wswo-lagen": "2026.1.2"}
    for package, version in (
        *versions.items(),
        ("waterlagen", "2026.2.1"),
        ("wswo-lagen", "2026.2.2"),
    ):
        wheel = _write_fixture_wheel(store.software_reference_dir, package, version)
        write_json(
            wheel.parent / "release.json",
            {
                "package": package,
                "version": version,
                "filename": wheel.name,
                "sha256": sha256_file(wheel),
                "release_url": f"https://github.com/d2hydro/waterlagen/releases/tag/{package}-v{version}",
            },
        )
    monkeypatch.setattr(software_provenance, "version", versions.__getitem__)
    monkeypatch.setattr(_production, "version", versions.__getitem__)
    return store, versions


def _write_fixture_wheel(directory, package, version):
    roots = {
        "waterlagen": ("waterlagen", "waterlagen_paths", "waterlagen_run_script"),
        "wswo-lagen": ("wswo_lagen", "wswo_lagen_entry"),
    }
    root, *modules = roots[package]
    source = software_provenance._module_path(root).parent
    dist = f"{package.replace('-', '_')}-{version}"
    wheel = directory / "wheels" / package / version / f"{dist}-py3-none-any.whl"
    wheel.parent.mkdir(parents=True)
    with ZipFile(wheel, "w") as archive:
        for path in source.rglob("*"):
            if (
                not path.is_file()
                or "__pycache__" in path.parts
                or path.suffix in {".pyc", ".pyo"}
            ):
                continue
            archive.write(path, f"{root}/{path.relative_to(source).as_posix()}")
        for module in modules:
            archive.write(software_provenance._module_path(module), f"{module}.py")
        archive.writestr(
            f"{dist}.dist-info/METADATA", f"Name: {package}\nVersion: {version}\n"
        )
    return wheel


def test_identical_redownload_can_supply_missing_release_evidence(release_fixtures):
    store, versions = release_fixtures
    target = store.source_data_dir / "bron.bin"
    target.parent.mkdir(parents=True)
    staging = target.with_name("received.bin")
    origin = SourceOrigin(source="Fixturebron")

    def download(label, software=None):
        staging.write_bytes(b"vastgelegde bron")
        with collect_download(store, origin, software):
            install_download(staging, target, url=f"https://example.org/{label}.bin")
        staging.unlink(missing_ok=True)

    download("historisch")
    digest = sha256_file(target)
    receipt = evidence_path(target)
    receipt.replace(target.with_name(target.name + ".source.json"))
    historical = read_evidence(target)
    assert historical is not None and historical.software is None

    download("eerste-release", capture_software(store, "waterlagen"))
    proven = read_evidence(target)
    assert proven is not None and proven.software is not None
    assert proven.origin.download_url == "https://example.org/eerste-release.bin"
    assert sha256_file(target) == digest
    verified = verify_software_steps(store, proven.software)
    assert verified["software"]["packages"]["waterlagen"]["version"] == "2026.1.1"

    versions["waterlagen"] = "2026.2.1"
    download("tweede-release", capture_software(store, "waterlagen"))
    assert read_evidence(target) == proven


@pytest.mark.parametrize("revision", [False, True])
def test_identical_ahn_redownload_repairs_incomplete_conversion_evidence(
    release_fixtures, revision
):
    store, versions = release_fixtures
    target = store.source_data_dir / "M_01.tif"
    target.parent.mkdir(parents=True)
    original = target.with_name("original.tif")
    _write_tile(original, 1.234)
    url = "https://example.invalid/M_01.tif"
    origin = SourceOrigin(source="AHN4", archive_allowed=True)
    download = import_module("waterlagen.ahn.download")

    def convert(path, m_to_cm, *, record_setting):
        temporary = path.with_suffix(".tmp")
        download._write_ahn_tile(temporary, original.read_bytes(), m_to_cm=m_to_cm)
        with collect_download(store, origin, capture_software(store, "waterlagen")):
            record_download_input(original, url=url)
            install_download(
                temporary,
                path,
                url=url,
                filename=target.name,
                conversion=AHN_TIFF_CONVERSION,
                parameters={"m_to_cm": m_to_cm} if record_setting else None,
            )
        temporary.unlink(missing_ok=True)

    convert(target, True, record_setting=False)
    digest = sha256_file(target)
    historical = read_evidence(target)
    assert historical.software.parameters == {"conversion": AHN_TIFF_CONVERSION}
    versions["waterlagen"] = "2026.2.1"

    if revision:
        staged = target.with_name("staged.tif")
        revised = target.with_name("revision.tif")
        convert(staged, True, record_setting=True)
        relocate_evidence(
            store, staged, revised, verified_sha256=digest, previous_path=target
        )
        staged.replace(revised)
        assert read_evidence(target) == historical
        target = revised
    else:
        convert(target, True, record_setting=True)

    repaired = read_evidence(target)
    assert sha256_file(target) == digest
    assert repaired.software.parameters == {
        "conversion": AHN_TIFF_CONVERSION,
        "m_to_cm": True,
    }
    assert repaired.software.software.packages["waterlagen"].version == "2026.2.1"

    versions["waterlagen"] = "2026.1.1"
    convert(target, True, record_setting=True)
    assert read_evidence(target) == repaired


@pytest.fixture
def mixed_release_dem(release_fixtures):
    store, versions = release_fixtures
    store.source_data_dir.mkdir(parents=True)
    source = store.source_data_dir / "bgt.zip"
    raster = store.source_data_dir / "liwo.tif"
    top10nl = store.source_data_dir / "top10nl.gpkg"
    boundary = store.source_data_dir / "landgebied.gpkg"
    bag = store.source_data_dir / "bag.gpkg"
    brp = store.source_data_dir / "brp.gpkg"
    bag.write_bytes(bag.name.encode())
    brp.write_bytes(brp.name.encode())
    classification = b"fixture-codetabel"
    target = store.processed_data_dir / "bgt.gpkg"
    liwo = store.processed_data_dir / "buitendijks_gebied_uit_liwo.gpkg"
    bag_index = store.processed_data_dir / f"{sha256_file(bag)}.sqlite"
    origin = SourceOrigin(
        source="Landgebruik",
        supplier="Fixture",
        version="a",
        license="CC-BY-4.0",
        rights="Intern archiveren toegestaan",
        archive_allowed=True,
    )
    environment = capture_software(store, "waterlagen")
    for path in (source, raster, top10nl):
        received = path.with_suffix(".received")
        received.write_bytes(path.name.encode())
        with collect_download(store, origin, environment):
            install_download(received, path, url=f"https://example.invalid/{path.name}")
    _install_converted_fixture_source(store, origin, environment, boundary)
    builder = SoftwareStep(
        name="BGT-vlakken voorbereiden",
        software=environment,
        parameters={"crs": "EPSG:28992", "layers": list(SURFACE_LAYERS)},
    )
    prepare_cached(
        target,
        {"archive": source},
        lambda: target.write_bytes(b"afgeleid"),
        software=builder,
    )
    original_cache = cached_software(target)
    assert original_cache is not None
    for filename, role, raw, name in (
        (liwo, "raster", raster, "LIWO-klassen polygoniseren"),
        (bag_index, "bag", bag, "BAG pand-VBO-index"),
    ):
        prepare_cached(
            filename,
            {role: raw},
            lambda: filename.write_bytes(filename.name.encode()),
            software=SoftwareStep(
                name=name,
                software=capture_software(store, "waterlagen", "wswo-lagen")
                if role == "bag"
                else builder.software,
                parameters={"classes": [1, 6], "crs": "EPSG:28992"}
                if role == "raster"
                else {"layer": "verblijfsobject"},
            ),
        )
    with production_run(
        store.processed_data_dir,
        "functioneel_landgebruik",
        "nederland",
        run_id="a",
        parameters={
            "area": TEST_AREA,
            "building_ids": True,
            "tile_layout_version": 1,
            "bgt_road_order": "local_id_then_code",
            "building_context_m": 5.0,
            "resolution_m": 0.5,
            "crs": "EPSG:28992",
            "gap_fill_distance_m": 1.0,
            "tile_size_m": 200,
            "diagnostics": True,
            "csv_sha256": sha256(classification).hexdigest(),
        },
        producer="wswo-lagen",
        track_source_files=True,
        software_store=store,
        software_parameters={"local_bgt": False},
    ) as landuse:
        mapping = landuse.path / "landgebruik_met_code.csv"
        mapping.write_bytes(classification)
        landuse.record_source_files(
            store,
            "landuse_selection",
            {
                "classification": mapping,
                "land_boundary": boundary,
                "area_boundary": None,
            },
            origins={
                "classification": origin.model_copy(
                    update={"original_filename": mapping.name}
                )
            },
            download_conversions={"land_boundary"},
        )
        originals = {}
        for group, role, path in (
            ("bgt_gpkg_original", "archive", source),
            ("buitendijks_gpkg_original", "raster", raster),
        ):
            originals[role] = landuse.record_source_files(
                store,
                group,
                {role: path},
                origins={
                    role: origin.model_copy(update={"original_filename": path.name})
                },
                direct_downloads={role},
            )[role]
        used_sources = landuse.record_source_files(
            store,
            "landuse_inputs",
            {
                "bag_gpkg": bag,
                "bgt_gpkg": target,
                "brp_gpkg": brp,
                "buitendijks_gpkg": liwo,
                "top10nl_gpkg": top10nl,
                "rwzi_gpkg": None,
                "drinking_water_gpkg": None,
                "gemalen_gpkg": None,
            },
            local_sources={"bag_gpkg", "brp_gpkg"},
            direct_downloads={"top10nl_gpkg"},
            origins={
                "bag_gpkg": origin.model_copy(
                    update={"source": "BAG-fixture", "original_filename": bag.name}
                ),
                "brp_gpkg": origin.model_copy(update={"original_filename": brp.name}),
            },
            parents={
                "bgt_gpkg": {
                    "conversion": SourceFile(
                        operation="conversion",
                        parents={"archive": originals["archive"]},
                    ),
                },
                "buitendijks_gpkg": {
                    "conversion": SourceFile(
                        operation="conversion", parents={"raster": originals["raster"]}
                    ),
                },
            },
        )
        for name, path in (
            ("bgt_gpkg", target),
            ("buitendijks_gpkg", liwo),
            ("bag_zoekindex", bag_index),
        ):
            landuse.record_software_dependency(name, cached_software(path))
        building_index = landuse.path / "gebouw_index.sqlite"
        building_index.write_bytes(b"BAG-gebouwidentificaties")
        landuse.record_source_files(
            store,
            "bag_indexes",
            {"pand_vbo": bag_index, "building_ids": building_index},
            operation="conversion",
            parents={
                role: {"bag": used_sources["bag_gpkg"]}
                for role in ("pand_vbo", "building_ids")
            },
        )
        tile = landuse.path / "tiles" / "tegel.tif"
        tile.parent.mkdir()
        tile.write_bytes(b"originele tegel")
        ids, buildings = building_paths(tile)
        landuse_outputs = {
            "tile_index": landuse.path / "tiles.gpkg",
            "mapping": mapping,
            "grid": landuse.path / "grid.gpkg",
            "landuse_0": tile,
            "sources_0": source_path(tile),
            "ids_0": ids,
            "buildings_0": buildings,
        }
        for role, path in landuse_outputs.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.is_file():
                path.write_bytes(role.encode())
        landuse.record_output_hashes(landuse_outputs.values())
    landuse_metadata = json.loads(
        (landuse.path / "run.json").read_text(encoding="utf-8")
    )
    landuse_step = SoftwareStep.model_validate(landuse_metadata["software_provenance"])
    versions.update({"waterlagen": "2026.2.1", "wswo-lagen": "2026.2.2"})
    prepare_cached(
        target,
        {"archive": source},
        lambda: pytest.fail("De nieuwe release mag de cache niet herbouwen."),
        software=SoftwareStep(
            name=builder.name, software=capture_software(store, "waterlagen")
        ),
    )
    assert cached_software(target) == original_cache
    with production_run(
        store.processed_data_dir,
        "dem",
        "nederland",
        run_id="b",
        parameters={
            "area": TEST_AREA,
            "config": asdict(DemConfig()),
            "workflow_version": 4,
        },
        producer="wswo-lagen",
        track_source_files=True,
        software_store=store,
        software_parameters={"ahn_m_to_cm": True},
    ) as dem:
        dem.metadata["source_files"]["landuse_upstream"] = {
            f"{group}/{name}": proof
            for group, records in landuse_metadata["source_files"].items()
            for name, proof in records.items()
        }
        outputs = {
            role: path.relative_to(landuse.path).as_posix()
            for role, path in landuse_outputs.items()
        }
        held = dem.record_source_files(
            store,
            "landuse_dependency",
            landuse_outputs,
            origins={
                role: origin.model_copy(update={"original_filename": path.name})
                for role, path in landuse_outputs.items()
            },
            details={
                role: {
                    "upstream_group": "landuse_upstream",
                    "upstream_output": output,
                }
                for role, output in outputs.items()
            },
        )["landuse_0"]
        dem.record_software_dependency(
            "functioneel_landgebruik",
            landuse_step,
            used={output: landuse_step.outputs[output] for output in outputs.values()},
        )
        terrain = dem.path / "ahn.tif"
        terrain.write_bytes(b"eigen AHN-mozaiek")
        dem.record_source_files(
            store,
            "ahn_mosaic",
            {"mosaic": terrain},
            local_sources={"mosaic"},
            origins={
                "mosaic": origin.model_copy(update={"original_filename": terrain.name})
            },
        )
        dem.record_source_files(
            store,
            "dem_boundaries",
            {"land": boundary, "area": None, "accepted_coverage": None},
            operation="selection",
            download_conversions={"land"},
        )
    (landuse.path / "run.json").unlink()
    tile.unlink()
    metadata = json.loads((dem.path / "run.json").read_text(encoding="utf-8"))
    return store, metadata, held


def test_two_releases_keep_original_cache_and_landuse_proof(
    tmp_path, mixed_release_dem
):
    store, metadata, held = mixed_release_dem
    public = verify_production_evidence(store, metadata)["software"]
    assert (
        public["software"]["packages"]["wswo-lagen"]["release"]["version"] == "2026.2.2"
    )
    original = public["dependencies"]["functioneel_landgebruik"]
    assert (
        original["software"]["packages"]["wswo-lagen"]["release"]["version"]
        == "2026.1.2"
    )
    assert (
        original["dependencies"]["bgt_gpkg"]["software"]["packages"]["waterlagen"][
            "version"
        ]
        == "2026.1.1"
    )
    assert original["outputs"]["tiles/tegel.tif"] == held.reference.sha256
    assert public["software"]["runtime"]["gdal"]
    assert public["software"]["runtime"]["proj"]
    assert public["software"]["runtime"]["python"]
    assert str(tmp_path) not in json.dumps(public)

    profile = (
        Path(__file__).resolve().parents[1]
        / "docs/reference/voorbeelden/publicatie.toml"
    )
    config_data = load_publication_config(profile).model_dump()
    decision = {"status": "confirmed", "reference": "uitsluitend testbewijs"}
    config_data["publisher"].update(
        uri="https://www.rijkswaterstaat.nl/",
        contact_point="https://www.rijkswaterstaat.nl/contact",
        decision=decision,
    )
    config_data["base_url"] = "https://www.rijkswaterstaat.nl/wswo"
    layer = config_data["datasets"]["dem"]
    layer["decision"] = decision
    layer["rights_statement"] = "Uitgiftevoorwaarden uit de testfixture."
    layer["regulation"] = {
        "decision": {**decision, "rationale": "Besluit in de testfixture."},
        "legislation_applies": False,
        "hvd_applies": False,
    }
    config_data["sources"] = [
        {
            "source": "Landgebruik",
            "supplier": "Fixture",
            "version": "a",
            "license": layer["license"],
            "recorded_rights": "Intern archiveren toegestaan",
            "uses": {
                "dem": {
                    "decision": decision,
                    "product_license": layer["license"],
                    "attribution": ["Vermeld de gebruikte landgebruikrun."],
                }
            },
        },
        {
            "source": "BAG-fixture",
            "supplier": "Fixture",
            "sha256": original["inputs"]["landuse_inputs/bag_gpkg"],
            "license": layer["license"],
            "recorded_rights": "Intern archiveren toegestaan",
            "uses": {
                "dem": {
                    "decision": decision,
                    "product_license": layer["license"],
                    "attribution": ["Vermeld de gebruikte BAG-levering."],
                }
            },
        },
    ]
    config = PublicationConfig.model_validate(config_data)
    rights = verify_publication_rights(
        store, metadata, config, version="2026.12.0", issued=date(2026, 12, 15)
    )
    bag_rights = next(item for item in rights.sources if item.source == "BAG-fixture")
    assert bag_rights.sha256 == original["inputs"]["landuse_inputs/bag_gpkg"]
    assert bag_rights.attribution == ("Vermeld de gebruikte BAG-levering.",)
    assert any(
        item.attribution == ("Vermeld de gebruikte landgebruikrun.",)
        for item in rights.sources
    )

    mismatched = json.loads(json.dumps(metadata))
    changed = mismatched["software_provenance"]
    changed["dependency_inputs"]["functioneel_landgebruik"]["tiles/tegel.tif"] = (
        "0" * 64
    )
    with pytest.raises(ValueError, match="tussenuitvoer wijkt af"):
        verify_production_evidence(store, mismatched)
    with pytest.raises(ValueError, match="tussenuitvoer wijkt af"):
        verify_publication_rights(
            store, mismatched, config, version="2026.12.0", issued=date(2026, 12, 15)
        )
    del changed["dependencies"]["functioneel_landgebruik"]
    with pytest.raises(ValueError, match="ontbreekt voor functioneel_landgebruik"):
        verify_production_evidence(store, mismatched)
    del changed["software"]["packages"]["waterlagen"]
    changed["dependencies"]["functioneel_landgebruik"] = original
    with pytest.raises(
        ValueError, match="pakketbewijs voor waterlagen en wswo-lagen vereist"
    ):
        verify_production_evidence(store, mismatched)


def test_production_requires_nested_landuse_step_identity(mixed_release_dem):
    store, metadata, _ = mixed_release_dem
    verify_production_evidence(store, metadata)

    landuse = metadata["software_provenance"]["dependencies"]["functioneel_landgebruik"]
    landuse.update(
        name="onbekende-stap",
        dependencies={},
        dependency_inputs={},
        required_dependencies=[],
    )
    with pytest.raises(ValueError):
        verify_production_evidence(store, metadata)


def test_production_pins_landuse_intermediate_filename(mixed_release_dem):
    store, metadata, _ = mixed_release_dem
    verify_production_evidence(store, metadata)

    software = metadata["software_provenance"]
    landuse = software["dependencies"]["functioneel_landgebruik"]
    used = software["dependency_inputs"]["functioneel_landgebruik"]
    for files in (landuse["outputs"], used):
        files["verkeerd-gebouw.gpkg"] = files.pop("tiles/tegel.tif")
    with pytest.raises(ValueError):
        verify_production_evidence(store, metadata)


@pytest.mark.parametrize(
    ("group", "role"),
    [
        ("bgt_gpkg_original", "archive"),
        ("buitendijks_gpkg_original", "raster"),
    ],
)
def test_pub02_r4_original_download_is_required(mixed_release_dem, group, role):
    store, metadata, _ = mixed_release_dem
    proof = metadata["software_provenance"]
    landuse = proof["dependencies"]["functioneel_landgebruik"]
    role_path = f"{group}/{role}"
    inherited = metadata["source_files"]["landuse_upstream"]
    source = inherited[role_path]
    cache_role = group.removesuffix("_original")
    cache_parent = inherited[f"landuse_inputs/{cache_role}"]["parents"]["conversion"][
        "parents"
    ][role]
    assert source == cache_parent
    assert source["details"]["acquisition_mode"] == "download"
    assert source["parents"]["acquisition"]["operation"] == "download"
    verify_production_evidence(store, metadata)

    for instance in (source, cache_parent):
        del instance["details"]["acquisition_mode"]
        del instance["parents"]["acquisition"]
    for key_prefix, step in (("landuse_upstream/", proof), ("", landuse)):
        key = f"{key_prefix}{role_path}/ontvangst-1"
        del step["dependencies"][key]
        del step["dependency_inputs"][key]
        step["required_dependencies"].remove(key)

    with pytest.raises(ValueError, match=role_path):
        verify_production_evidence(store, metadata)


@pytest.mark.parametrize("missing", ("layers", "crs"))
def test_pub02_r6_reused_bgt_requires_source_parameters(mixed_release_dem, missing):
    store, metadata, _ = mixed_release_dem
    verify_production_evidence(store, metadata)

    landuse = metadata["software_provenance"]["dependencies"]["functioneel_landgebruik"]
    del landuse["dependencies"]["bgt_gpkg"]["parameters"][missing]

    with pytest.raises(ValueError, match="bgt_gpkg"):
        verify_production_evidence(store, metadata)


def test_pub02_explicit_local_bgt_does_not_require_an_archive(mixed_release_dem):
    store, metadata, _ = mixed_release_dem
    proof = metadata["software_provenance"]
    landuse = proof["dependencies"]["functioneel_landgebruik"]
    inherited = metadata["source_files"]["landuse_upstream"]
    archive = "bgt_gpkg_original/archive"
    original = inherited.pop(archive)
    source = inherited["landuse_inputs/bgt_gpkg"]
    source.update(
        origin={
            **original["origin"],
            "original_filename": "bgt.gpkg",
            "download_url": None,
            "downloaded_at": None,
        },
        details={"acquisition_mode": "local"},
        parents={},
    )
    landuse["parameters"]["local_bgt"] = True
    for step, prefix in ((proof, "landuse_upstream/"), (landuse, "")):
        del step["inputs"][prefix + archive]
        receipt = f"{prefix}{archive}/ontvangst-1"
        del step["dependencies"][receipt]
        del step["dependency_inputs"][receipt]
        step["required_dependencies"].remove(receipt)
    del landuse["dependencies"]["bgt_gpkg"]
    del landuse["dependency_inputs"]["bgt_gpkg"]
    landuse["required_dependencies"].remove("bgt_gpkg")
    verify_production_evidence(store, metadata)


def test_pub02_inherited_top10nl_role_cannot_be_removed(mixed_release_dem):
    store, metadata, _ = mixed_release_dem
    proof = metadata["software_provenance"]
    landuse = proof["dependencies"]["functioneel_landgebruik"]
    verify_production_evidence(store, metadata)

    role = "landuse_inputs/top10nl_gpkg"
    del metadata["source_files"]["landuse_upstream"][role]
    for step, prefix in ((proof, "landuse_upstream/"), (landuse, "")):
        del step["inputs"][prefix + role]
        receipt = f"{prefix}{role}/ontvangst-1"
        del step["dependencies"][receipt]
        del step["dependency_inputs"][receipt]
        step["required_dependencies"].remove(receipt)

    with pytest.raises(ValueError, match=role):
        verify_production_evidence(store, metadata)


@pytest.mark.parametrize(
    "role",
    [
        "landuse_inputs/brp_gpkg",
        "bag_indexes/building_ids",
        "landuse_inputs/gemalen_gpkg",
    ],
)
def test_pub02_requires_inherited_source_records(mixed_release_dem, role):
    store, metadata, _ = mixed_release_dem
    verify_production_evidence(store, metadata)
    inherited = metadata["source_files"]["landuse_upstream"].pop(role)
    proof = metadata["software_provenance"]
    landuse = proof["dependencies"]["functioneel_landgebruik"]
    if inherited["reference"] is not None:
        del proof["inputs"]["landuse_upstream/" + role]
        del landuse["inputs"][role]

    with pytest.raises(ValueError, match=role):
        verify_production_evidence(store, metadata)


@pytest.fixture
def dem_with_ahn_normalization(tmp_path, monkeypatch, mixed_release_dem):
    store, original, _ = mixed_release_dem
    monkeypatch.setattr(productie.settings, "m_to_cm", True)
    environment = capture_software(store, "waterlagen")
    origin = SourceOrigin(
        source="AHN-fixture",
        supplier="Fixture",
        version="2026",
        license="CC0-1.0",
        rights="Intern archiveren toegestaan",
        archive_allowed=True,
    )
    sheets = []
    for number, m_to_cm in enumerate((False, True), 1):
        name = f"M_01AA{number}"
        path = tmp_path / f"{name}.tif"
        value = 500 if m_to_cm else 5
        received = write_tile(
            tmp_path / f"{name}.src.tif",
            number - 1,
            [value, value],
            dtype="int16" if m_to_cm else "float32",
            scale=0.01 if m_to_cm else 1.0,
            nodata=-32768 if m_to_cm else -9999,
        )
        url = f"https://example.invalid/ahn/{path.name}"
        with collect_download(store, origin, environment):
            record_download_input(received, url=url, filename=path.name)
            install_download(
                received,
                path,
                url=url,
                conversion=AHN_TIFF_CONVERSION,
                filename=path.name,
                parameters={"m_to_cm": m_to_cm},
            )
        sheets.append(
            AHNSheet.from_file(path, location=name, name=name, download_url=url)
        )

    selection = AHNSelection(
        publications=[AHNPublicationSelection.from_index(4, sheets)]
    )
    monkeypatch.setattr(
        productie, "prepare_ahn_selection", lambda *args, **kwargs: selection
    )
    with production_run(
        store.processed_data_dir,
        "dem",
        "nederland",
        run_id="ahn",
        parameters={
            "area": TEST_AREA,
            "config": asdict(DemConfig()),
            "workflow_version": 5,
            "ahn_versions": [4],
        },
        producer="wswo-lagen",
        track_source_files=True,
        software_store=store,
        software_parameters={"ahn_m_to_cm": True},
    ) as run:
        run.metadata["source_files"].update(
            {
                group: records
                for group, records in original["source_files"].items()
                if group != "ahn_mosaic"
            }
        )
        proof = run.metadata["software_provenance"]
        previous = original["software_provenance"]
        proof["dependencies"].update(previous["dependencies"])
        proof["dependency_inputs"].update(previous["dependency_inputs"])
        index = productie.prepare_ahn(
            store,
            box(0, 0, 2, 1),
            run.path / "ahn.vrt",
            SourcePreparation(offline=True, store=store),
            include_version_raster=True,
            run=run,
        )
        assert index.is_file()
        register_ahn_mosaic(run, store, index)
    metadata = json.loads((run.path / "run.json").read_bytes())
    proof = metadata["software_provenance"]
    key = "ahn4_M_01AA1_normalisatie"
    assert key in proof["required_dependencies"]
    assert "ahn_normalization/ahn4_M_01AA1_tif" in proof["inputs"]
    assert (
        proof["dependencies"][key]["outputs"]["M_01AA1.tif"]
        == proof["inputs"]["ahn_normalization/ahn4_M_01AA1_tif"]
    )
    verify_production_evidence(store, metadata)
    return store, metadata, key


@pytest.mark.parametrize("change", ["missing_step", "conflicting_output_hash"])
def test_pub02_requires_original_ahn_normalization(dem_with_ahn_normalization, change):
    store, metadata, key = dem_with_ahn_normalization
    proof = metadata["software_provenance"]
    if change == "missing_step":
        del proof["dependencies"][key]
        del proof["dependency_inputs"][key]
        proof["required_dependencies"].remove(key)
    else:
        replacement = sha256(b"andere genormaliseerde tegel").hexdigest()
        proof["dependencies"][key]["outputs"]["M_01AA1.tif"] = replacement
        proof["dependency_inputs"][key]["M_01AA1.tif"] = replacement
    with pytest.raises(ValueError):
        verify_production_evidence(store, metadata)


def test_pub02_ahn_mosaic_preserves_required_normalizations(dem_with_ahn_normalization):
    store, metadata, key = dem_with_ahn_normalization
    proof = metadata["software_provenance"]
    prefix = key.removesuffix("normalisatie")
    mosaic = metadata["source_files"]["ahn_mosaic"]["mosaic"]
    assert mosaic["details"]["normalized_sheets"] == prefix + "tif"
    del proof["dependencies"][key]
    del proof["dependency_inputs"][key]
    proof["required_dependencies"].remove(key)
    for role in list(metadata["source_files"]["ahn_normalization"]):
        if role.startswith(prefix):
            del metadata["source_files"]["ahn_normalization"][role]
            proof["inputs"].pop("ahn_normalization/" + role, None)
    with pytest.raises(ValueError, match="AHN-mozaïek"):
        verify_production_evidence(store, metadata)


def test_pub02_r3_rejects_ahn_sheet_without_acquisition(dem_with_ahn_normalization):
    store, metadata, _ = dem_with_ahn_normalization
    role = "ahn4_M_01AA2_tif"
    source = metadata["source_files"]["ahn_selection"][role]
    proof = metadata["software_provenance"]
    key = f"ahn_selection/{role}/ontvangst-1"

    assert source["parents"]["acquisition"]["operation"] == "conversion"
    assert proof["inputs"][f"ahn_selection/{role}"] == source["reference"]["sha256"]
    assert key in proof["required_dependencies"]
    verify_production_evidence(store, metadata)

    del source["parents"]["acquisition"]
    del proof["dependencies"][key]
    del proof["dependency_inputs"][key]
    proof["required_dependencies"].remove(key)

    with pytest.raises(ValueError):
        verify_production_evidence(store, metadata)


def test_pub02_r7_ahn_receipt_captures_the_raster_conversion_setting(
    tmp_path, monkeypatch, release_fixtures
):
    store, versions = release_fixtures
    original = tmp_path / "ontvangen.tif"
    _write_tile(original, 1.234)
    original_hash = sha256_file(original)
    url = "https://example.invalid/M_01.tif"
    area = box(12000, 377000, 12016, 377016)
    tiles = gpd.GeoDataFrame({"url": [url]}, geometry=[area], index=["M_01"], crs=28992)

    def get(requested, **kwargs):
        assert requested == url
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "image/tiff"
        response._content = original.read_bytes()
        return response

    def reject_network(*args, **kwargs):
        pytest.fail("Deze proef gebruikt geen netwerk.")

    download = import_module("waterlagen.ahn.download")
    monkeypatch.setattr(productie, "get_tiles_features", lambda **kwargs: tiles)
    monkeypatch.setattr(download, "http_get", get)
    monkeypatch.setattr("requests.sessions.Session.request", reject_network)

    snapshots = []
    for centimetres, version in ((True, "2026.1.1"), (False, "2026.2.1")):
        versions["waterlagen"] = version
        monkeypatch.setattr(download.settings, "m_to_cm", centimetres)
        selection = productie._prepare_version(
            store, area, SourcePreparation(store=store, refresh=True), 4
        )
        [sheet] = selection.sheets
        receipt = read_evidence(sheet.path)
        assert receipt is not None and receipt.software is not None
        step = receipt.software
        assert step.inputs == {"input_1": original_hash}
        assert step.outputs == {"file": sha256_file(sheet.path)}
        assert (
            verify_software_steps(store, step)["software"]["packages"]["waterlagen"][
                "version"
            ]
            == version
        )
        with rasterio.open(sheet.path) as raster:
            height = float(raster.read(1)[0, 0]) * raster.scales[0]
            snapshots.append((raster.dtypes[0], height, step.parameters))

    centimetres, metres = snapshots
    assert (centimetres[0], metres[0]) == ("int16", "float32")
    assert centimetres[1] == pytest.approx(1.23)
    assert metres[1] == pytest.approx(1.234)
    assert centimetres[2] != metres[2], snapshots


def test_pub02_r7_dem_blocks_ahn_receipt_without_the_download_conversion_setting(
    dem_with_ahn_normalization,
):
    store, metadata, _ = dem_with_ahn_normalization
    proof = metadata["software_provenance"]
    role = "ahn4_M_01AA2_tif"
    receipt_name = f"ahn_selection/{role}/ontvangst-1"
    assert proof["parameters"]["ahn_m_to_cm"] is True
    recorded = proof["dependencies"][receipt_name]
    acquisition = metadata["source_files"]["ahn_selection"][role]["parents"][
        "acquisition"
    ]
    assert acquisition["software"]["parameters"] == recorded["parameters"]

    without_settings = {"conversion": recorded["parameters"]["conversion"]}
    recorded["parameters"] = without_settings
    acquisition["software"]["parameters"] = without_settings.copy()

    with pytest.raises(ValueError, match=receipt_name):
        verify_production_evidence(store, metadata)


def test_public_ahn_receipt_keeps_original_mode_after_dem_normalization(
    dem_with_ahn_normalization,
):
    store, metadata, _ = dem_with_ahn_normalization
    evidence = verify_production_evidence(store, metadata)
    software = SoftwareStep.model_validate(evidence["software"])
    groups = {
        group: {role: SourceFile.model_validate(file) for role, file in files.items()}
        for group, files in evidence["source_files"].items()
    }
    key = "ahn_selection/ahn4_M_01AA1_tif/ontvangst-1"
    step = software.dependencies[key]
    assert software.parameters["ahn_m_to_cm"] is True
    assert step.parameters["m_to_cm"] is False
    validate_production_links(software, groups, scope="nederland")

    step.parameters["m_to_cm"] = 0
    with pytest.raises(ValueError, match=f"{key}.*m_to_cm"):
        validate_production_links(software, groups, scope="nederland")


@pytest.mark.parametrize(
    ("name", "value"),
    [("generation", 5), ("crs", "EPSG:3035"), ("encoding", "('int16', 0.01)")],
)
def test_pub02_ahn_normalization_requires_consistent_parameters(
    dem_with_ahn_normalization, name, value
):
    store, metadata, key = dem_with_ahn_normalization
    verify_production_evidence(store, metadata)
    step = metadata["software_provenance"]["dependencies"][key]
    step["parameters"][name] = value
    with pytest.raises(ValueError, match=key + ".*" + name):
        verify_production_evidence(store, metadata)


def test_pub02_managed_ahn_does_not_accept_direct_download(dem_with_ahn_normalization):
    store, metadata, _ = dem_with_ahn_normalization
    role = "ahn4_M_01AA2_tif"
    source = metadata["source_files"]["ahn_selection"][role]
    receipt = source["parents"]["acquisition"]
    original = receipt["parents"]["input_1"]
    source["details"]["acquisition_mode"] = "download"
    source["origin"] = original["origin"]
    step = metadata["software_provenance"]["dependencies"][
        f"ahn_selection/{role}/ontvangst-1"
    ]
    step.update(inputs={}, parameters={"conversion": None})
    receipt.update(
        operation="download",
        parents={},
        details={},
        origin=original["origin"],
        software=step,
    )
    with pytest.raises(ValueError, match=f"ahn_selection/{role}"):
        verify_production_evidence(store, metadata)


@pytest.fixture
def cbs_cache_run(release_fixtures):
    store, _ = release_fixtures
    origin = SourceOrigin(
        source="Testbron",
        supplier="Fixture",
        version="a",
        license="CC-BY-4.0",
        rights="Intern archiveren toegestaan",
        archive_allowed=True,
    )
    with production_run(
        store.processed_data_dir,
        "inwoners",
        "nederland",
        run_id="cbs",
        parameters={
            "area": TEST_AREA,
            "cbs_year": 2025,
            "crs": "EPSG:28992",
            "write_geoparquet": False,
        },
        producer="wswo-lagen",
        track_source_files=True,
        software_store=store,
    ) as run:
        source_paths = {}
        environment = capture_software(store, "waterlagen")
        for name in ("bag", "buurtkaart", "cbs"):
            path = run.path / (
                "buurtkaart.gpkg" if name == "buurtkaart" else f"{name}.bin"
            )
            if name == "bag":
                path.write_bytes(name.encode())
            else:
                _install_converted_fixture_source(
                    store, origin, environment, path, source_role=name
                )
            source_paths[name] = path
        upstream = run.record_source_files(
            store,
            "cbs_inputs",
            source_paths,
            local_sources={"bag"},
            download_conversions=("bag", "buurtkaart", "cbs"),
            origins={
                name: origin.model_copy(update={"original_filename": path.name})
                for name, path in source_paths.items()
            },
        )
        boundary = run.path / "boundary.gpkg"
        _install_converted_fixture_source(store, origin, environment, boundary)
        run.record_source_files(
            store,
            "area_selection",
            {"boundary": boundary},
            operation="selection",
            download_conversions=("boundary",),
        )
        bag_vbo = run.path / "bag_vbo.gpkg"
        cbs_buurt = run.path / "cbs_buurt.gpkg"

        def build_cache():
            bag_vbo.write_bytes(b"gearchiveerde BAG-uitvoer")
            cbs_buurt.write_bytes(b"gearchiveerde buurtuitvoer")

        prepare_cached(
            bag_vbo,
            source_paths,
            build_cache,
            companions=(cbs_buurt,),
            software=SoftwareStep(
                name="BAG-woonverblijfsobjecten aan CBS-buurten koppelen",
                software=run.software,
                parameters={"cbs_year": 2025, "crs": "EPSG:28992"},
            ),
        )
        run.record_source_files(
            store,
            "vbo_buurt",
            {"bag_vbo": bag_vbo, "cbs_buurt": cbs_buurt},
            operation="conversion",
            parents={"bag_vbo": upstream, "cbs_buurt": upstream},
        )
        run.record_software_dependency("vbo_buurt", cached_software(bag_vbo))

    metadata = json.loads((run.path / "run.json").read_bytes())
    verify_production_evidence(store, metadata)
    return store, metadata


def _install_converted_fixture_source(
    store, origin, environment, path, *, source_role=None
):
    received = path.with_suffix(".source")
    received.write_bytes(f"Oorspronkelijke versie van {path.name}".encode())
    url = f"https://example.invalid/{path.name}"
    conversion = GEOPACKAGE_CRS_CONVERSION
    parameters = {"expected_crs": "EPSG:28992"}
    if source_role == "buurtkaart":
        conversion = GEOPACKAGE_ZIP_CRS_CONVERSION
        parameters["member"] = path.name
    elif source_role == "cbs":
        conversion = CBS_STATLINE_CONVERSION
        parameters = {
            "table_identifier": CBS_KERNCIJFERS_2025_TABLE,
            "report_year": 2025,
            "measure_codes": list(CBS_MEASURES),
        }
    with collect_download(store, origin, environment):
        record_download_input(received, url=url)
        received.write_bytes(f"Omgezette versie van {path.name}".encode())
        install_download(
            received,
            path,
            url=url,
            filename=path.name,
            conversion=conversion,
            parameters=parameters,
        )


def test_archive_verified_member_preserves_missing_zip(cbs_cache_run):
    store, metadata = cbs_cache_run
    source = SourceFile.model_validate(
        metadata["source_files"]["cbs_inputs"]["buurtkaart"]
    )
    receipt = source.parents["acquisition"]
    original = receipt.parents["input_1"]
    root = archive_directory(store)
    digest = original.reference.sha256
    archive = root / digest[:2] / digest
    archive.unlink()
    used = receipt.reference.sha256
    target = root / used[:2] / used
    target.unlink()
    assert archive_extracted_geopackage(store, receipt) == target
    assert sha256_file(target) == used
    assert archive_extracted_geopackage(store, receipt) == target
    assert not archive.exists()

    # Een archiefexemplaar van de gebruikte inhoud bewijst geen volledige ZIP.
    evidence = verify_production_evidence(store, metadata)
    sources = evidence["source_files"]
    member = sources["cbs_inputs"]["buurtkaart"]["parents"]["acquisition"]
    raw = member["parents"]["input_1"]
    assert raw["reference"]["sha256"] == digest
    assert raw["details"][ARCHIVED_MEMBER] == used
    assert not archive.exists()

    from types import SimpleNamespace
    from wswo_lagen.production_evidence import _SOURCE_GROUPS
    from wswo_lagen.publication_verification import _check_sources
    from waterlagen.source_provenance import validate_public_source_fields

    validate_public_source_fields(_SOURCE_GROUPS.validate_python(sources))
    findings = []
    _check_sources(store, SimpleNamespace(source_files=sources), findings)
    assert any(
        item.severity == "waarschuwing" and used in item.message for item in findings
    )
    assert not any(item.severity == "blokkade" for item in findings)
    raw["details"][ARCHIVED_MEMBER] = "0" * 64
    with pytest.raises(ValueError, match="archiefexemplaar"):
        validate_public_source_fields(_SOURCE_GROUPS.validate_python(sources))

    archive.write_bytes(b"wrong zip")
    with pytest.raises(ValueError, match="afwijkende SHA-256"):
        verify_production_evidence(store, metadata)
    target.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="afwijkende SHA-256"):
        archive_extracted_geopackage(store, receipt)
    assert target.read_bytes() == b"corrupt"
    original.origin = original.origin.model_copy(update={"archive_allowed": False})
    with pytest.raises(ValueError, match="Toestemming"):
        archive_extracted_geopackage(store, receipt)
    receipt.software.inputs["input_1"] = "0" * 64
    with pytest.raises(ValueError, match="ZIP-extractie"):
        archive_extracted_geopackage(store, receipt)


def test_production_pins_cbs_cache_output_to_actual_source_hash(cbs_cache_run):
    store, metadata = cbs_cache_run
    software = metadata["software_provenance"]
    software["dependencies"]["vbo_buurt"]["outputs"]["bag_vbo.gpkg"] = "1" * 64
    software["dependency_inputs"]["vbo_buurt"]["bag_vbo.gpkg"] = "1" * 64
    with pytest.raises(ValueError):
        verify_production_evidence(store, metadata)


@pytest.mark.parametrize("missing", ["wswo-lagen", "bag_parent"])
def test_pub02_requires_original_cbs_cache_proof(cbs_cache_run, missing):
    store, metadata = cbs_cache_run
    step = metadata["software_provenance"]["dependencies"]["vbo_buurt"]
    if missing == "wswo-lagen":
        del step["software"]["packages"]["wswo-lagen"]
    else:
        del metadata["source_files"]["vbo_buurt"]["bag_vbo"]["parents"]["bag"]
    with pytest.raises(ValueError):
        verify_production_evidence(store, metadata)


@pytest.mark.parametrize("defect", ["cache_year", "missing_production_year"])
def test_pub02_cbs_production_and_cache_share_year(cbs_cache_run, defect):
    store, metadata = cbs_cache_run
    proof = metadata["software_provenance"]
    if defect == "cache_year":
        proof["dependencies"]["vbo_buurt"]["parameters"]["cbs_year"] = 2024
    else:
        del proof["parameters"]["cbs_year"]
    with pytest.raises(ValueError, match="CBS-verslagjaar"):
        verify_production_evidence(store, metadata)


def test_pub02_cbs_rejects_local_mode_for_managed_input(cbs_cache_run):
    store, metadata = cbs_cache_run
    source = metadata["source_files"]["cbs_inputs"]["buurtkaart"]
    source["details"]["acquisition_mode"] = "local"
    del source["parents"]["acquisition"]
    for product in metadata["source_files"]["vbo_buurt"].values():
        product["parents"]["buurtkaart"] = source
    with pytest.raises(ValueError, match="cbs_inputs/buurtkaart"):
        verify_production_evidence(store, metadata)


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("receipt_for_other_bytes", "ontvangst hoort niet bij het bronbestand"),
        ("conversion_without_original", "originele download ontbreekt"),
    ],
)
def test_pub02_receipt_proves_used_file_and_original(cbs_cache_run, defect, message):
    store, metadata = cbs_cache_run
    boundary = metadata["source_files"]["area_selection"]["boundary"]
    acquisition = boundary["parents"]["acquisition"]
    proof = metadata["software_provenance"]
    key = "area_selection/boundary/ontvangst-1"
    step = proof["dependencies"][key]
    if defect == "receipt_for_other_bytes":
        original = acquisition["parents"]["input_1"]["reference"]
        acquisition["reference"] = original
        step["outputs"]["file"] = original["sha256"]
        proof["dependency_inputs"][key] = step["outputs"]
    else:
        acquisition["parents"] = {}
        step["inputs"] = {}
    acquisition["software"] = step
    with pytest.raises(ValueError, match=message):
        verify_production_evidence(store, metadata)


def test_same_version_shadowed_entry_module_cannot_claim_release(
    release_fixtures, tmp_path, monkeypatch
):
    store, versions = release_fixtures
    official = capture_software(store, "wswo-lagen")
    assert official.packages["wswo-lagen"].problem is None
    module = ModuleType("wswo_lagen_entry")
    path = tmp_path / "wswo_lagen_entry.py"
    path.write_bytes(
        software_provenance._module_path("wswo_lagen_entry").read_bytes()
        + b"\n# lokale wijziging\n"
    )
    module.__file__ = str(path)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    (tmp_path / "RECORD").write_text(
        f"{path.name},sha256={sha256_file(path)},\n", encoding="utf-8"
    )
    observed = capture_software(store, "wswo-lagen")
    assert observed.packages["wswo-lagen"].version == versions["wswo-lagen"]
    assert (
        observed.packages["wswo-lagen"].release
        == official.packages["wswo-lagen"].release
    )
    with pytest.raises(ValueError, match="geladen bestanden wijken af"):
        verify_software_steps(store, SoftwareStep(name="productie", software=observed))


def test_old_cache_and_old_run_do_not_acquire_current_release(release_fixtures):
    store, _ = release_fixtures
    source = store.data_dir / "bron"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"bron")
    target = store.processed_data_dir / "vbo"
    prepare_cached(target, {"bag": source}, lambda: target.write_bytes(b"legacy"))
    environment = capture_software(store, "waterlagen", "wswo-lagen")
    prepare_cached(
        target,
        {"bag": source},
        lambda: pytest.fail("De cache moet hergebruikt worden."),
        software=SoftwareStep(name="woon-VBO's", software=environment),
    )
    assert cached_software(target) is None
    with pytest.raises(
        ValueError, match="inwoners/vbo_buurt: softwarebewijs ontbreekt"
    ):
        verify_software_steps(
            store,
            SoftwareStep(
                name="inwoners", software=environment, dependencies={"vbo_buurt": None}
            ),
        )
    with production_run(
        store.processed_data_dir, "dem", "alkmaar", run_id="oud", parameters={}
    ) as run:
        assert run.software is None
    with production_run(
        store.processed_data_dir,
        "dem",
        "alkmaar",
        run_id="oud",
        parameters={},
        resume=True,
        software_store=store,
    ) as run:
        assert "software_provenance" not in run.metadata
    with pytest.raises(
        ValueError, match="dem/functioneel_landgebruik: softwarebewijs ontbreekt"
    ):
        verify_software_steps(
            store,
            SoftwareStep(
                name="dem",
                software=environment,
                dependencies={"functioneel_landgebruik": None},
            ),
        )


def test_bundle_verifies_official_zip_lock_and_scripts(
    release_fixtures, tmp_path, monkeypatch
):
    store, versions = release_fixtures
    tag = "wswo-lagen-v2026.1.2"
    original = tmp_path / "officieel"
    original.mkdir()
    work = tmp_path / "uitgepakt"
    work.mkdir()
    (work / "pixi.lock").write_bytes(b"exacte pixi lock")
    (work / "run-maken.bat").write_bytes(b"officiele startopdracht")
    (work / ".datastore").write_bytes(b"eigen profiel")
    metadata = {
        "release_tag": tag,
        "revision": "2026.1.3",
        "commit": "f" * 40,
        "versions": versions,
        "lock_sha256": sha256_file(work / "pixi.lock"),
        "product": "wswo",
    }
    write_json(work / "productiepakket.json", metadata)
    directory = store.software_reference_dir / "bundles" / tag
    directory.mkdir(parents=True)
    archive_path = directory / "wswo-productie.zip"
    with ZipFile(archive_path, "w") as archive:
        for name in ("pixi.lock", "run-maken.bat", "productiepakket.json"):
            archive.write(work / name, name)
        archive.writestr(".datastore", "oorspronkelijk profiel")
    write_json(
        directory / "production-manifest.json",
        {
            **metadata,
            "assets": {
                archive_path.name: sha256_file(archive_path),
            },
        },
    )
    monkeypatch.chdir(work)
    software = capture_software(store, "waterlagen", "wswo-lagen")
    assert software.bundle.problem is None
    assert software.bundle.lock_sha256 == metadata["lock_sha256"]
    assert software.bundle.commit == "f" * 40
    monkeypatch.chdir(original)
    verify_software_steps(store, SoftwareStep(name="productie", software=software))
    _assert_release_checks_keep_reused_steps(store, software, monkeypatch)
    monkeypatch.chdir(work)
    (work / "run-maken.bat").write_bytes(b"gewijzigde startopdracht")
    assert (
        "run-maken.bat"
        in capture_software(store, "waterlagen", "wswo-lagen").bundle.problem
    )
    (work / "pixi.lock").write_bytes(b"andere lock")
    assert (
        "pixi.lock"
        in capture_software(store, "waterlagen", "wswo-lagen").bundle.problem
    )


def _assert_release_checks_keep_reused_steps(store, software, monkeypatch):
    package = software.packages["wswo-lagen"]
    wrong_package = package.model_copy(update={"content_sha256": "0" * 64})
    wrong_bundle = software.bundle.model_copy(update={"archive_sha256": "0" * 64})
    other_runtime = software.runtime.model_copy(update={"python": "3.11.99"})
    reused_environment = software.model_copy(update={"runtime": other_runtime})
    conflicting_environment = software.model_copy(
        update={
            "packages": software.packages | {"wswo-lagen": wrong_package},
            "bundle": wrong_bundle,
        }
    )
    output = {"bestand": "f" * 64}
    dependencies = {
        name: SoftwareStep(name=name, software=env, outputs=output)
        for name, env in (
            ("zelfde", software),
            ("andere-runtime", reused_environment),
            ("tegenstrijdig", conflicting_environment),
        )
    }
    step = SoftwareStep(
        name="dem",
        software=software,
        dependencies=dependencies,
        dependency_inputs={name: output for name in dependencies},
    )
    reads = Counter()
    original_wheel = software_provenance.wheel_reference
    original_bundle = software_provenance.bundle_reference
    original_content = software_provenance._wheel_inventory

    def read_wheel(store, name, version):
        reads["wheel", name] += 1
        return original_wheel(store, name, version)

    def read_bundle(store, tag):
        reads["bundle", tag] += 1
        return original_bundle(store, tag)

    def read_wheel_content(path, name):
        reads["inhoud", name] += 1
        return original_content(path, name)

    with monkeypatch.context() as checks:
        checks.setattr(software_provenance, "wheel_reference", read_wheel)
        checks.setattr(software_provenance, "bundle_reference", read_bundle)
        checks.setattr(software_provenance, "_wheel_inventory", read_wheel_content)
        results = list(check_release_references(store, step))
    assert len(reads) == 5
    assert set(reads.values()) == {1}
    for release in (f"wswo-lagen {package.version}", software.bundle.tag):
        relevant = [
            (label, error) for label, _, error in results if label.endswith(release)
        ]
        assert len(relevant) == 2
        assert relevant[0] == (f"dem, dem/zelfde, dem/andere-runtime, {release}", None)
        assert relevant[1][0] == f"dem/tegenstrijdig, {release}"
        assert isinstance(relevant[1][1], ValueError)
    with pytest.raises(ValueError) as blocked:
        verify_software_steps(store, step)
    assert f"dem/tegenstrijdig, wswo-lagen {package.version}" in str(blocked.value)
    assert f"dem/tegenstrijdig, {software.bundle.tag}" in str(blocked.value)


def test_official_wheel_cache_checks_published_digest(
    tmp_path, release_fixtures, monkeypatch
):
    source_store, versions = release_fixtures
    expected, wheel = official_releases.wheel_reference(
        source_store, "waterlagen", versions["waterlagen"]
    )
    store = DataStore(
        _env_file=(),
        data_dir=tmp_path / "empty",
        software_reference_dir=tmp_path / "independent",
    )
    url = f"https://files.pythonhosted.org/packages/fixture/{wheel.name}"
    release = {
        "urls": [
            {
                "packagetype": "bdist_wheel",
                "filename": wheel.name,
                "url": url,
                "digests": {"sha256": expected.sha256},
            }
        ]
    }

    def get(requested, *, timeout):
        if requested == url:
            return BytesIO(wheel.read_bytes())
        assert requested == f"https://pypi.org/pypi/waterlagen/{expected.version}/json"
        return BytesIO(json.dumps(release).encode())

    monkeypatch.setattr(official_releases, "urlopen", get)
    assert (
        official_releases.cache_official_wheel(store, "waterlagen", expected.version)
        == expected
    )
    assert (
        official_releases.wheel_reference(store, "waterlagen", expected.version)[0]
        == expected
    )
    release["urls"][0]["digests"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="SHA-256 van releasebestand wijkt af"):
        official_releases.cache_official_wheel(store, "waterlagen", expected.version)
    assert (
        official_releases.wheel_reference(store, "waterlagen", expected.version)[0]
        == expected
    )


@pytest.mark.parametrize("tag", ["2026.12.3", "wswo-lagen-v2026.12.3"])
def test_wheel_reference_uses_release_that_actually_published_the_package(
    tmp_path, monkeypatch, tag
):
    repository = "https://github.com/d2hydro/waterlagen/releases"
    api = "https://api.github.com/repos/d2hydro/waterlagen"
    version = "2026.12.3"
    filename = f"waterlagen-{version}-py3-none-any.whl"
    url = f"https://files.pythonhosted.org/packages/example/{filename}"
    body = b"official wheel"
    digest = sha256(body).hexdigest()
    commit = "d" * 40
    source = f"{repository}/tag/{tag}"
    record = {
        "plan": {
            "release_id": 12,
            "tag": tag,
            "commit": commit,
            "packages": {
                "waterlagen": {
                    "version": version,
                    "tag": tag,
                    "commit": commit,
                    "publish": True,
                }
            },
        },
        "sha256": {f"waterlagen/{filename}": digest},
    }
    replies = {
        url: body,
        f"https://pypi.org/pypi/waterlagen/{version}/json": {
            "info": {"project_urls": {"Release": source}},
            "urls": [
                {
                    "packagetype": "bdist_wheel",
                    "filename": filename,
                    "url": url,
                    "digests": {"sha256": digest},
                }
            ],
        },
        f"{api}/releases/tags/{tag}": {"id": 12, "draft": False, "tag_name": tag},
        f"{api}/commits/tags/{tag}": {"sha": commit},
        f"{repository}/download/{tag}/package-release.json": record,
    }

    def get(requested, *, timeout):
        data = replies[requested]
        return BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())

    store = DataStore(_env_file=(), data_dir=tmp_path)
    monkeypatch.setattr(official_releases, "urlopen", get)
    reference = official_releases.cache_official_wheel(store, "waterlagen", version)
    assert reference.release_url == source
    assert (
        official_releases.wheel_reference(store, "waterlagen", version)[0] == reference
    )
    record["plan"]["packages"]["waterlagen"]["publish"] = False
    with pytest.raises(ValueError, match="GitHub-release wijkt af"):
        official_releases.cache_official_wheel(store, "waterlagen", version)


def test_current_delivery_preserves_original_wswo_bundle_identity():
    original = {
        "release_tag": "2026.12.3",
        "revision": "2026.12.6",
        "commit": "a" * 40,
        "versions": {"waterlagen": "2026.12.3", "wswo-lagen": "2026.12.3"},
        "lock_sha256": "b" * 64,
    }
    manifest = {
        "schema": 2,
        "release_tag": "afwateringseenheden-v2026.12.4",
        "revision": "2026.12.7",
        "commit": "c" * 40,
        "products": {"wswo": original},
        "assets": {"wswo-productie.zip": "d" * 64},
    }
    bundle = official_releases._read_bundle_manifest(
        json.dumps(manifest).encode(), manifest["release_tag"]
    )
    assert bundle.model_dump() == original | {"assets": manifest["assets"]}
