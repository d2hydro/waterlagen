from datetime import date
from pathlib import Path
from unittest.mock import create_autospec

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from waterlagen._sources import SourcePreparation
from waterlagen.ahn import productie as ahn
from waterlagen.datastore import DataStore
from waterlagen.source_provenance import (
    SourceFile,
    SourceOrigin,
    capture_source_file,
    prepare_public_source_files,
)
from wswo_lagen.functioneel_landgebruik import sources
from wswo_lagen.publication_config import PublicationConfig, load_publication_config
from wswo_lagen.publication_rights import (
    PublicationRightsError,
    ResolvedPublicationRights,
    resolve_publication_rights,
    write_rights_file,
)


@pytest.mark.parametrize("crs", ["EPSG:28992", "EPSG:4326"])
def test_alkmaar_centrum_resolves_offline_in_project_crs(tmp_path, monkeypatch, crs):
    from waterlagen.areas import Area, NAMED_AREAS, resolve_area
    from waterlagen.settings import settings

    monkeypatch.setattr(settings, "crs", crs)
    store = DataStore(data_dir=tmp_path, _env_file=None)
    polygon = NAMED_AREAS["alkmaar_centrum"]
    assert polygon.area == 1_000_000
    assert NAMED_AREAS["alkmaar"].contains(polygon)
    expected = gpd.GeoSeries([polygon], crs=28992).to_crs(crs).iloc[0]
    preparation = SourcePreparation(offline=True)
    for value in ("alkmaar_centrum", Area.alkmaar_centrum):
        area = resolve_area(value, store, preparation)
        assert area.value == "alkmaar_centrum"
        assert area.crs == crs
        assert area.geometry.equals(expected)


def test_authority_and_named_area_use_shared_geometry_and_crs(tmp_path):
    from waterlagen.administratieve_gebieden.download import WATERSCHAPSGRENZEN_FILENAME
    from waterlagen.areas import NAMED_AREAS, resolve_area

    store = DataStore(data_dir=tmp_path, _env_file=None)
    data = gpd.GeoDataFrame(
        {
            "naam": ["Aa en Maas", "Andere beheerder"],
            "code": ["38", "99"],
            "waterbeheerdercode": ["38", "99"],
            "nen3610id": ["one", "two"],
        },
        geometry=[box(100, 100, 200, 200), box(200, 200, 300, 300)],
        crs=28992,
    )
    data.to_file(
        store.administratieve_gebieden_dir / WATERSCHAPSGRENZEN_FILENAME,
        layer="waterschap",
    )
    area = resolve_area("38", store, SourcePreparation(offline=True))
    assert area.value == "waterschap_38"
    assert area.geometry.equals(data.geometry.iloc[0])
    assert area.crs == "EPSG:28992"
    named = resolve_area("alkmaar", store, SourcePreparation(offline=True))
    assert named.geometry.equals(NAMED_AREAS["alkmaar"])
    with pytest.raises(ValueError, match="Geen gebied"):
        resolve_area("999", store, SourcePreparation(offline=True))


def test_landuse_prepares_all_standard_sources_and_reuses_them(tmp_path, monkeypatch):
    store = DataStore(data_dir=tmp_path, _env_file=None)
    paths = sources.FunctioneelLandgebruikSources.from_datastore(store)
    calls = []

    def write(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(len(calls)))
        return path

    targets = {
        "download_bag_light": paths.bag_gpkg,
        "download_brp": paths.brp_gpkg,
        "download_top10nl": paths.top10nl_gpkg,
        "_download_validated_zip_archive": store.bgt_dir
        / sources.DEFAULT_PREDEFINED_ARCHIVE,
        "prepare_bgt": paths.bgt_gpkg,
        "download_raster": store.source_data_dir / "liwo" / sources.FILENAME,
        "polygonize_selected": paths.buitendijks_gpkg,
        "download_hydamo": store.hydamo_dir / "hydamo.gpkg",
        "download_waterketen_damo": store.waterketen_damo_dir / "waterketen_damo.gpkg",
        "download_osm_drinkwater": store.source_data_dir
        / "osm"
        / "drinkwaterlocaties.gpkg",
    }
    for name, target in targets.items():

        def download(*args, _name=name, _target=target, **kwargs):
            calls.append(_name)
            return write(_target)

        monkeypatch.setattr(
            sources, name, create_autospec(getattr(sources, name), side_effect=download)
        )
    monkeypatch.setattr(sources, "ensure_land_boundary", lambda *args: None)
    prepared = sources.prepare_sources(store, SourcePreparation())
    assert set(calls) == set(targets)
    assert prepared.gemalen_gpkg == targets["download_hydamo"]
    assert prepared.rwzi_gpkg == targets["download_waterketen_damo"]
    assert prepared.drinking_water_gpkg == targets["download_osm_drinkwater"]
    calls.clear()
    sources.prepare_sources(store, SourcePreparation(offline=True))
    assert calls == []
    sources.prepare_sources(store, SourcePreparation(refresh=True))
    assert set(calls) == set(targets)


def test_ahn_uses_cached_index_tiles_and_stable_gti_offline(tmp_path, monkeypatch):
    store = DataStore(data_dir=tmp_path, _env_file=None)
    index = gpd.GeoDataFrame(
        {"tile_id": ["one", "two"]},
        geometry=[box(0, 0, 2, 2), box(2, 0, 4, 2)],
        crs=28992,
    )
    index.to_file(store.ahn_dir / "ahn_dtm_05_index.gpkg", layer="tiles")
    tile = store.ahn_dir / "dtm_05" / "one.tif"
    tile.parent.mkdir()
    with rasterio.open(
        tile,
        "w",
        driver="GTiff",
        width=2,
        height=2,
        count=1,
        dtype="float32",
        transform=from_origin(0, 2, 1, 1),
        crs=28992,
    ) as output:
        output.write(np.ones((2, 2), dtype="float32"), 1)

    def no_download(*args, **kwargs):
        pytest.fail("Offline production must not download")

    from waterlagen.ahn import download as ahn_download

    monkeypatch.setattr(ahn_download, "http_get", no_download)
    monkeypatch.setattr(ahn, "get_tiles_features", no_download)
    vrt = tmp_path / "run" / "ahn.vrt"
    area = box(0.5, 0.5, 1.5, 1.5)
    index = ahn.prepare_ahn(store, area, vrt, SourcePreparation(offline=True))
    modified = index.stat().st_mtime_ns
    assert index == ahn.prepare_ahn(store, area, vrt, SourcePreparation(offline=True))
    assert index.stat().st_mtime_ns == modified
    with rasterio.open(index) as raster:
        assert raster.driver == "GTI"
        assert raster.bounds == (0, 0, 2, 2)
    with pytest.raises(FileNotFoundError, match="two.tif"):
        ahn.prepare_ahn(store, box(1, 0, 3, 2), vrt, SourcePreparation(offline=True))


_EXAMPLE_PROFILE = (
    Path(__file__).resolve().parents[1] / "docs/reference/voorbeelden/publicatie.toml"
)
_ISSUED = date(2026, 12, 15)
_VERSION = "2026.12.0"
_PRODUCT_LICENSE = {
    "identifier": "CC-BY-4.0",
    "uri": "https://creativecommons.org/licenses/by/4.0/",
}


def _confirmed(reference):
    return {"status": "confirmed", "reference": f"testdossier – {reference}"}


@pytest.fixture
def publication_data():
    data = load_publication_config(_EXAMPLE_PROFILE).model_dump()
    data["publisher"].update(
        uri="https://www.rijkswaterstaat.nl/",
        contact_point="https://www.rijkswaterstaat.nl/contact",
        decision=_confirmed("overdracht"),
    )
    data["base_url"] = "https://www.rijkswaterstaat.nl/wswo"
    data["sources"] = []
    for label, layer in data["datasets"].items():
        layer["decision"] = _confirmed(label)
        layer["rights_statement"] = (
            "Hergebruik met de hieronder opgenomen vermeldingen."
        )
        layer["attribution"] = ["Vermeld LVO en de datasetversie."]
        layer["regulation"] = {
            "decision": {
                **_confirmed("wetgeving"),
                "rationale": "Beoordeeld voor de testuitgifte.",
            },
            "legislation_applies": False,
            "hvd_applies": False,
        }
    return data


@pytest.fixture
def rights_store(tmp_path):
    return DataStore(_env_file=(), data_dir=tmp_path)


def _recorded_source(
    store,
    name,
    *,
    source="Waterketen DAMO",
    supplier="PDOK",
    contents=b"vastgelegde bytes",
    rights="Voorwaarden voor de levering",
    license="CC BY-SA 4.0",
):
    path = store.source_data_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(contents)
    return capture_source_file(
        store,
        path,
        origin=SourceOrigin(
            source=source,
            supplier=supplier,
            version="levering-A",
            license=license,
            original_filename=name,
            rights=rights,
            archive_allowed=True,
        ),
    )


def _source_policy(source, *datasets, **selector):
    return {
        "source": source.origin.source,
        "supplier": source.origin.supplier,
        "version": source.origin.version,
        "license": {
            "identifier": "CC-BY-SA-4.0",
            "uri": "https://creativecommons.org/licenses/by-sa/4.0/",
        },
        "recorded_rights": source.origin.rights,
        "uses": {
            dataset: {
                "decision": _confirmed(f"brongebruik {dataset}"),
                "product_license": _PRODUCT_LICENSE,
                "attribution": [f"Vermeld {source.origin.source}."],
                "conditions": [
                    "Neem de vastgestelde bronvermelding ook op bij verspreiding."
                ],
            }
            for dataset in datasets
        },
        **selector,
    }


def _resolve(data, dataset, store, groups):
    source_evidence = prepare_public_source_files(store, groups)
    return resolve_publication_rights(
        PublicationConfig.model_validate(data),
        dataset,
        _VERSION,
        _ISSUED,
        source_evidence,
    )


@pytest.mark.parametrize(
    "dataset", ["functioneel_landgebruik", "dem", "inwoners", "autos"]
)
def test_confirmed_publication_rights_are_shared_and_written_offline(
    dataset, rights_store, publication_data, tmp_path
):
    source = _recorded_source(rights_store, "bron.gpkg")
    publication_data["sources"].append(_source_policy(source, dataset))
    rights = _resolve(
        publication_data, dataset, rights_store, {"gebruikt": {"bron": source}}
    )
    assert rights.publisher.name == "Landelijke Voorziening Overstromingsinformatie"
    assert rights.publisher.abbreviation == "LVO"
    assert {credit.name for credit in rights.credits} == {"D2Hydro", "Hoes Wateradvies"}
    assert "2026" in rights.citation and rights.citation.endswith(rights.version_uri)
    assert rights.version_uri.endswith(f"/{_VERSION}/")
    assert (
        ResolvedPublicationRights.model_validate_json(rights.model_dump_json())
        == rights
    )
    target = write_rights_file(tmp_path, rights)
    assert target.name == "RIGHTS.txt"
    text = target.read_text(encoding="utf-8")
    assert "CC-BY-4.0" in text and "CC-BY-SA-4.0" in text
    assert "Vermeld Waterketen DAMO." in text
    assert "Vermeld LVO en de datasetversie." in text
    assert "Neem de vastgestelde bronvermelding ook op bij verspreiding." in text
    assert "testdossier" not in rights.model_dump_json()
    assert "D2Hydro" not in text and "Hoes Wateradvies" not in text
    assert target.read_bytes() == write_rights_file(tmp_path, rights).read_bytes()


def test_hydrodem_requires_its_own_indirect_rights_and_merges_registered_ancestors(
    rights_store, publication_data
):
    original = _recorded_source(rights_store, "waterketen.bin")
    derived = _recorded_source(rights_store, "landgebruik.tif", contents=b"afgeleid")
    permission = _source_policy(original, "functioneel_landgebruik")
    publication_data["sources"].append(permission)
    # An open rule for an unused source must not affect release.
    publication_data["sources"].append(
        {
            "source": "Ongebruikte bron",
            "supplier": "PDOK",
            "uses": {"dem": {"decision": {"status": "conflict"}}},
        }
    )
    dependency = SourceFile(
        operation="selection",
        reference=derived.reference,
        details={
            "upstream_group": "landuse_upstream",
            "conversion": "Landgebruik toepassen in HydroDEM",
        },
    )
    groups = {
        "landuse_upstream": {
            "origineel": original,
            "omzetting": SourceFile(
                operation="conversion",
                details={"conversion": "RWZI-objecten selecteren"},
                parents={"archief": original},
            ),
            "niet_gebruikt": SourceFile(operation="use"),
        },
        "landuse_dependency": {"landgebruik": dependency},
    }
    with pytest.raises(
        PublicationRightsError, match="Waterketen DAMO.*voor dem ontbreekt"
    ):
        _resolve(publication_data, "dem", rights_store, groups)
    permission["uses"]["dem"] = _source_policy(original, "dem")["uses"]["dem"]
    rights = _resolve(publication_data, "dem", rights_store, groups)
    assert len(rights.sources) == 1
    assert rights.sources[0].via_landuse
    assert rights.sources[0].operations == (
        "Landgebruik toepassen in HydroDEM",
        "RWZI-objecten selecteren",
    )


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("pending", "bevestiging met besluitreferentie ontbreekt"),
        ("conflict", "conflicterend uitgiftebesluit"),
        ("terms", "Onderzoek gelijk delen is nog open"),
        ("different_release", "uitgiftebesluit voor dem ontbreekt"),
        ("generic_approval", "hoort bij een versie, peildatum of SHA-256"),
        ("recorded_license", "bronlicentie of rechten wijken af"),
        (
            "source_uri_mismatch",
            "licentie-identificatie en licentie-URI spreken elkaar tegen",
        ),
        (
            "product_uri_mismatch",
            "licentie-identificatie en licentie-URI spreken elkaar tegen",
        ),
        ("required_license", "vereiste productlicentie is strijdig"),
        ("placeholder_publisher", "definitieve basis-URL ontbreekt"),
        ("placeholder_terms", "definitieve licentie-URI ontbreekt"),
        ("regulation", "wetgeving en HVD"),
    ],
)
def test_incomplete_or_conflicting_rights_block_release(
    defect, message, rights_store, publication_data
):
    source = _recorded_source(rights_store, "bron.gpkg")
    policy = _source_policy(source, "dem")
    publication_data["sources"].append(policy)
    use = policy["uses"]["dem"]
    if defect == "pending":
        use["decision"] = {"status": "unconfirmed"}
    elif defect == "conflict":
        use["decision"] = {"status": "conflict"}
    elif defect == "terms":
        use["decision"]["open_issues"] = ["Onderzoek gelijk delen is nog open"]
    elif defect == "different_release":
        policy["version"] = "levering-B"
    elif defect == "generic_approval":
        del policy["version"]
    elif defect == "recorded_license":
        policy["license"] = _PRODUCT_LICENSE
    elif defect == "source_uri_mismatch":
        policy["license"]["uri"] = _PRODUCT_LICENSE["uri"]
    elif defect == "product_uri_mismatch":
        publication_data["datasets"]["dem"]["license"]["uri"] = policy["license"]["uri"]
    elif defect == "required_license":
        use["required_product_license"] = policy["license"]
    elif defect == "placeholder_publisher":
        publication_data["base_url"] = "https://data.example.nl/wswo"
    elif defect == "placeholder_terms":
        policy["license"]["uri"] = "https://example.org/licentie"
    elif defect == "regulation":
        publication_data["datasets"]["dem"]["regulation"]["hvd_applies"] = None
    with pytest.raises(PublicationRightsError, match=message):
        _resolve(publication_data, "dem", rights_store, {"invoer": {"bron": source}})


def test_same_sha_can_have_separate_source_rights_and_conflicting_scopes(
    rights_store, publication_data
):
    original = _recorded_source(rights_store, "a.bin")
    duplicate = _recorded_source(rights_store, "b.bin", source="Een andere bron")
    assert original.reference.sha256 == duplicate.reference.sha256
    groups = {"invoer": {"a": original, "b": duplicate}}
    publication_data["sources"].append(_source_policy(original, "dem"))
    with pytest.raises(PublicationRightsError, match="Een andere bron"):
        _resolve(publication_data, "dem", rights_store, groups)
    publication_data["sources"].append(_source_policy(duplicate, "dem"))
    rights = _resolve(publication_data, "dem", rights_store, groups)
    assert {claim.source for claim in rights.sources} == {
        "Waterketen DAMO",
        "Een andere bron",
    }
    conflicting = _source_policy(original, "dem", sha256=original.reference.sha256)
    conflicting["uses"]["dem"]["decision"] = {"status": "conflict"}
    publication_data["sources"].append(conflicting)
    with pytest.raises(PublicationRightsError, match="overlappende uitgiftebesluiten"):
        _resolve(publication_data, "dem", rights_store, groups)


def test_conflicting_registered_claims_for_one_source_block_release(
    rights_store, publication_data
):
    original = _recorded_source(rights_store, "a.bin")
    other = _recorded_source(
        rights_store, "b.bin", rights="Tegenstrijdige leveringsvoorwaarden"
    )
    publication_data["sources"].append(_source_policy(original, "dem"))
    with pytest.raises(
        PublicationRightsError, match="tegenstrijdige bronlicenties of rechten"
    ):
        _resolve(
            publication_data,
            "dem",
            rights_store,
            {"invoer": {"a": original, "b": other}},
        )


def test_example_profile_limits_transfer_to_matched_sources(rights_store):
    config = load_publication_config(_EXAMPLE_PROFILE)
    assert set(config.datasets) == {
        "functioneel_landgebruik",
        "dem",
        "inwoners",
        "autos",
    }
    source = _recorded_source(
        rights_store, "bron.gpkg", rights="Bronvermelding en gelijk delen"
    )
    sources = prepare_public_source_files(rights_store, {"invoer": {"bron": source}})
    for name, layer in config.datasets.items():
        assert layer.decision.status == "confirmed"
        assert layer.license.identifier == "CC-BY-4.0"
        assert layer.rights_statement
        assert layer.regulation.decision.status == "unconfirmed"
        if name in {"functioneel_landgebruik", "dem"}:
            rights = resolve_publication_rights(
                config, name, _VERSION, _ISSUED, sources
            )
            assert rights.base_url == "https://wswo-lagen.d2hydro.nl"
            assert rights.publisher.abbreviation == "LVO"
            assert not rights.pending_reviews
            assert rights.regulatory_review_pending
            assert not rights.transfer_pending
        else:
            with pytest.raises(PublicationRightsError, match="uitgiftebesluit"):
                resolve_publication_rights(config, name, _VERSION, _ISSUED, sources)


def test_wswo_profile_keeps_unresolved_sources_open():
    config = load_publication_config(_EXAMPLE_PROFILE)
    sources = {policy.source: policy for policy in config.sources}
    assert (
        sources["OpenStreetMap"]
        .uses["functioneel_landgebruik"]
        .decision.pending_transfer
    )
    assert sources["OpenStreetMap"].uses["dem"].decision.status == "confirmed"
    for name in (
        "GKW HYDAMO",
        "LIWO overstromingsgevoelige gebieden",
    ):
        for dataset in ("functioneel_landgebruik", "dem"):
            decision = sources[name].uses[dataset].decision
            assert decision.status == "unconfirmed"
            assert decision.open_issues
    for policy in config.sources:
        for dataset, use in policy.uses.items():
            if use.decision.status == "confirmed":
                assert use.decision.reference
                assert policy.license and use.attribution
                assert use.product_license == config.datasets[dataset].license


@pytest.mark.parametrize("version", ["2026.12.0", "2027.01.0"])
def test_decisions_follow_matching_deliveries_only(rights_store, version):
    config = load_publication_config(_EXAMPLE_PROFILE)
    policies = {p.source: p for p in config.sources}
    assert config.publisher.decision.status == "confirmed"
    assert (
        config.publisher.contact_point
        == "https://www.overstromingsinformatie.nl/contact"
    )
    for name in ("landgebruik_met_code.csv", "drinkwater_beoordelingen.json"):
        policy = policies[name]
        assert policy.license.identifier == "MIT"
        assert "Permission is hereby granted" in policy.uses["dem"].conditions[0]
    assert policies["Wijk- en Buurtkaart"].version == "2025 v1"
    assert "paragraaf 7" in policies["Wijk- en Buurtkaart"].license.identifier
    policy = policies["BAG Light"]

    def resolve(license, rights):
        source = _recorded_source(
            rights_store, "bag.gpkg", source="BAG Light", rights=rights, license=license
        )
        sources = prepare_public_source_files(
            rights_store, {"invoer": {"bron": source}}
        )
        return resolve_publication_rights(config, "inwoners", version, _ISSUED, sources)

    result = resolve("CC0-1.0", policy.recorded_rights)
    assert not result.pending_reviews and result.regulatory_review_pending
    assert result.version == version
    with pytest.raises(PublicationRightsError):
        resolve("PDM-1.0", policy.recorded_rights)
    with pytest.raises(PublicationRightsError):
        resolve("CC0-1.0", "Andere voorwaarden")


def test_run_evidence_supplies_delivery_and_rights(rights_store, publication_data):
    source = _recorded_source(rights_store, "bron.gpkg")
    policy = _source_policy(source, "dem", use_run_evidence=True)
    del policy["version"], policy["recorded_rights"]
    publication_data["sources"].append(policy)
    groups = {"invoer": {"bron": source}}
    rights = _resolve(publication_data, "dem", rights_store, groups)
    assert rights.sources[0].version == "levering-A"
    assert rights.sources[0].sha256 == source.reference.sha256


def test_missing_rights_block_public_source_evidence(rights_store):
    source = _recorded_source(rights_store, "bron.gpkg", rights=None)
    with pytest.raises(ValueError, match=r"invoer/bron: bronherkomst .* \(rights\)"):
        prepare_public_source_files(rights_store, {"invoer": {"bron": source}})


@pytest.mark.parametrize(
    "change",
    ["different_license", "different_rights", "version", "pending"],
)
def test_run_evidence_respects_constraints(change, rights_store, publication_data):
    source = _recorded_source(rights_store, "bron.gpkg", rights="A")
    policy = _source_policy(source, "dem", use_run_evidence=True)
    del policy["version"], policy["recorded_rights"]
    if change == "different_license":
        policy["license"] = _PRODUCT_LICENSE
    elif change == "different_rights":
        policy["recorded_rights"] = "B"
    elif change == "version":
        policy["version"] = "levering-B"
    elif change == "pending":
        policy["uses"]["dem"]["decision"] = {"status": "unconfirmed"}
    publication_data["sources"].append(policy)
    with pytest.raises(PublicationRightsError):
        _resolve(publication_data, "dem", rights_store, {"invoer": {"bron": source}})


@pytest.mark.parametrize("defect", ["publisher", "source", "license", "product"])
def test_transfer_keeps_conflicts_blocking(defect, rights_store, publication_data):
    source = _recorded_source(rights_store, "bron.gpkg")
    policy = _source_policy(source, "dem")
    publication_data["sources"].append(policy)
    use = policy["uses"]["dem"]
    use["decision"] = {"status": "unconfirmed", "allow_transfer": True}
    if defect == "publisher":
        publication_data["publisher"]["decision"] = {
            "status": "conflict",
            "allow_transfer": True,
        }
    elif defect == "source":
        use["decision"]["status"] = "conflict"
    elif defect == "license":
        policy["license"] = _PRODUCT_LICENSE
    else:
        use["required_product_license"] = policy["license"]
    with pytest.raises(PublicationRightsError):
        _resolve(publication_data, "dem", rights_store, {"invoer": {"bron": source}})
