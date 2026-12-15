"""Kleine landelijke producties via offline bronantwoorden en testreleases."""

import json
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import date
from functools import cache, partial
from io import BytesIO
from multiprocessing import get_context
from pathlib import Path
from shutil import copytree, ignore_patterns
from zipfile import ZipFile

import geopandas as gpd
import numpy as np
import pytest
import rasterio
import requests
from osgeo import gdal
from productiereferenties import unpack_reference
from rasterio.transform import from_origin
from rasterio.windows import Window
from shapely import box
from test_software_provenance import make_release_fixtures
from waterlagen import datastore as default_datastore
from waterlagen._overpass import OVERPASS_ENDPOINT
from waterlagen.administratieve_gebieden.download import (
    CBS_WIJK_BUURTKAART_2025_MEMBER,
    CBS_WIJK_BUURTKAART_2025_URL,
    bestuurlijke_gebieden_url,
)
from waterlagen.areas import Area, area_from_bounds
from waterlagen.cbs.buurtgegevens import (
    CBS_MEASURES,
    CBS_STATLINE_CODES_URL,
    CBS_STATLINE_OBSERVATIONS_URL,
)
from waterlagen.datastore import DataStore
from waterlagen.hydamo.download import HYDAMO_URL
from waterlagen.liwo import SERVICE_URL as LIWO_URL
from waterlagen.osm_drinkwater import download as osm
from waterlagen.source_provenance import SourceOrigin, sha256_file
from waterlagen.waterketen_damo.download import WATERKETEN_DAMO_URL
from wswo_lagen import _source_origins as origins
from wswo_lagen.autos.productie import main as produce_autos
from wswo_lagen.dem.workflow import main as produce_dem
from wswo_lagen.functioneel_landgebruik import parallel as landuse_parallel
from wswo_lagen.functioneel_landgebruik import productie as landuse
from wswo_lagen.inwoners.productie import main as produce_inwoners
from wswo_lagen.publication_config import (
    Dataset,
    PublicationConfig,
    load_publication_config,
)
from wswo_lagen.publication_package import (
    assemble_publication,
    check_publication_package,
)
from wswo_lagen.publication_provenance import PublicationProvenance
from wswo_lagen.publication_report import PublicationResult
from wswo_lagen.publication_trial_profile import PublicationTrial

_BOUNDS = (111420, 515250, 111560, 515360)
_REVIEW = "2026-09-29"
_OSM_TIME = _REVIEW + "T12:00:00Z"
_RIGHTS = "Archivering en uitgifte van deze testfixture zijn toegestaan."
_RASTERS: tuple[Dataset, ...] = ("functioneel_landgebruik", "dem")
_CBS: tuple[Dataset, ...] = ("inwoners", "autos")
_ALL = (*_RASTERS, *_CBS)
_LICENSE_URLS = {
    "CC-BY-4.0": "https://creativecommons.org/licenses/by/4.0/",
    "CC-BY-SA-4.0": "https://creativecommons.org/licenses/by-sa/4.0/",
    "ODbL-1.0": "https://opendatacommons.org/licenses/odbl/1-0/",
}


@dataclass(frozen=True)
class PublicationProductions:
    store: DataStore
    config: PublicationConfig
    runs: dict[Dataset, Path]
    terrain: Path
    root: Path


def copy_publication_inputs(
    production: PublicationProductions,
    directory: Path,
) -> PublicationProductions:
    """Kopieer de runs en het lokale bewijs voor een eigen publicatiepoging."""
    root = production.root
    copytree(root, directory, ignore=ignore_patterns("brondata", "referentie"))

    store = production.store.model_copy(
        update={
            field: directory / path.relative_to(root)
            for field in DataStore.model_fields
            if isinstance(path := getattr(production.store, field), Path)
            and path.is_relative_to(root)
        }
    )
    runs = {
        dataset: directory / run.relative_to(root)
        for dataset, run in production.runs.items()
    }
    # De verificatieproef legt alle gebruikte bron- en runpaden van deze kopie weg.
    previous_path = json.dumps(str(root), ensure_ascii=False)[1:-1]
    copied_path = json.dumps(str(directory), ensure_ascii=False)[1:-1]
    for run in runs.values():
        metadata = run / "run.json"
        metadata.write_text(
            metadata.read_text(encoding="utf-8").replace(previous_path, copied_path),
            encoding="utf-8",
        )
    return replace(
        production,
        store=store,
        runs=runs,
        terrain=directory / production.terrain.relative_to(root),
        root=directory,
    )


@pytest.fixture(name="resumable_raster_productions")
def build_resumable_raster_productions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> PublicationProductions:
    # Hervatten vergelijkt absolute bron- en tegelpaden in de index en controles.
    return _produce_reference(tmp_path, monkeypatch, include_cbs=False)


def assemble_test_publication(
    production: PublicationProductions,
    dataset: Dataset,
    tmp_path: Path,
    version: str = "2026.12.0",
    *,
    output: Path | None = None,
    reports: Path | None = None,
    run: Path | None = None,
) -> PublicationResult:
    return assemble_publication(
        production.runs[dataset] if run is None else run,
        production.store,
        production.config,
        tmp_path / "uitgifte" if output is None else output,
        version=version,
        issued=date(2026, 12, 15),
        version_notes="Geslaagde proef voor de vier landelijke producties.",
        reports_root=tmp_path / "pogingen" if reports is None else reports,
    )


def publication_contents(directory: Path) -> dict[Path, tuple[str, int]]:
    return {
        item.relative_to(directory): (sha256_file(item), item.stat().st_mtime_ns)
        for item in directory.rglob("*")
        if item.is_file()
    }


@dataclass(frozen=True)
class ReferencePublication:
    result: PublicationResult
    package: Path
    proof: PublicationProvenance


def build_reference_publication(
    publication_productions: PublicationProductions,
    directory: Path,
) -> Callable[[Dataset], ReferencePublication]:
    @cache
    def publish(dataset: Dataset) -> ReferencePublication:
        run = publication_productions.runs[dataset]
        original = publication_contents(run)
        options = ("GDAL_PAM_ENABLED", "GDAL_DISABLE_READDIR_ON_OPEN")
        original_options = [gdal.GetConfigOption(option) for option in options]
        result = assemble_test_publication(publication_productions, dataset, directory)
        assert result.package is not None, result.report
        before_verification = publication_contents(result.package)
        proof = check_publication_package(result.package)
        assert original_options == [gdal.GetConfigOption(option) for option in options]
        assert publication_contents(result.package) == before_verification
        assert publication_contents(run) == original
        return ReferencePublication(result, result.package, proof)

    return publish


def _zip_file(path: Path, member: str) -> bytes:
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.write(path, member)
    return data.getvalue()


def _liwo_coverage(path: Path) -> bytes:
    # Keep the native extent required by the downloader, with just two valid cells.
    transform = from_origin(11825, 619825, 25, 25)
    column = (111425 - transform.c) / transform.a
    row = (515350 - transform.f) / transform.e
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=10921,
        height=12523,
        count=1,
        dtype="uint8",
        crs="EPSG:28992",
        transform=transform,
        nodata=0,
        tiled=True,
        blockxsize=256,
        blockysize=256,
        SPARSE_OK=True,
    ) as raster:
        raster.write(
            np.asarray([[1, 6]], dtype=np.uint8),
            1,
            window=Window(int(column), int(row), 2, 1),
        )
    return path.read_bytes()


def _json_bytes(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _http_sources(
    directory: Path,
    sources: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    include_cbs: bool,
) -> set[tuple[str, str]]:
    border = directory / "landgebied.gpkg"
    gpd.GeoDataFrame(geometry=[box(*_BOUNDS)], crs="EPSG:28992").to_file(
        border,
        layer="landgebied",
    )
    review = directory / "beoordelingen.json"
    review.write_bytes(
        _json_bytes(
            [
                {
                    "locatie_id": "way/1001",
                    "naam": "Testlocatie",
                    "exploitant": "Fixture",
                    "vlak_type": "terrein",
                    "osm_ids": "way/1001",
                    "oordeel": "drinkwaterzuivering",
                    "controle_datum": _REVIEW,
                }
            ]
        )
    )
    geometry = [
        {"lon": x, "lat": y}
        for x, y in [
            (5.0, 52.0),
            (5.001, 52.0),
            (5.001, 52.001),
            (5.0, 52.001),
            (5.0, 52.0),
        ]
    ]
    deliveries = {
        ("GET", bestuurlijke_gebieden_url(2026)): border.read_bytes(),
        ("GET", HYDAMO_URL): _zip_file(sources / "hydamo/hydamo.gpkg", "hydamo.gpkg"),
        ("GET", WATERKETEN_DAMO_URL): (
            sources / "waterketen_damo/waterketen_damo.gpkg"
        ).read_bytes(),
        ("GET", LIWO_URL): _liwo_coverage(directory / "liwo.tif"),
        ("POST", OVERPASS_ENDPOINT): _json_bytes(
            {
                "elements": [{"type": "way", "id": 1001, "geometry": geometry}],
                "osm3s": {"timestamp_osm_base": _OSM_TIME},
            }
        ),
    }
    if include_cbs:
        buurtkaart = sources / "administratieve_gebieden/wijkenbuurten_2025_v1.gpkg"
        stats = json.loads((sources / "cbs/buurtgegevens_2025.json").read_bytes())[
            "rows"
        ]
        codes = [{"Identifier": row["buurtcode"]} for row in stats]
        observations = [
            {
                "WijkenEnBuurten": row["buurtcode"],
                "Measure": measure,
                "Value": row[column],
            }
            for row in stats
            for measure, column in CBS_MEASURES.items()
        ]
        deliveries.update(
            {
                ("GET", CBS_WIJK_BUURTKAART_2025_URL): _zip_file(
                    buurtkaart, CBS_WIJK_BUURTKAART_2025_MEMBER
                ),
                ("GET", CBS_STATLINE_CODES_URL): _json_bytes({"value": codes}),
                ("GET", CBS_STATLINE_OBSERVATIONS_URL): _json_bytes(
                    {"value": observations}
                ),
            }
        )
    remaining = set(deliveries)

    def request(session, method, url, **kwargs):
        key = (method.upper(), url.split("?", 1)[0])
        assert key in remaining, f"Onverwacht of herhaald HTTP-verzoek: {method} {url}"
        remaining.remove(key)
        if key == ("POST", OVERPASS_ENDPOINT):
            assert "1001" in kwargs["data"]["data"]
        response = requests.Response()
        response.status_code = 200
        response.url = (
            requests.Request(method, url, params=kwargs.get("params")).prepare().url
        )
        response._content = deliveries[key]
        response._content_consumed = True
        response.headers["Content-Length"] = str(len(response.content))
        return response

    monkeypatch.setattr(requests.sessions.Session, "request", request)
    return remaining


def _publication_config(
    store: DataStore, local: dict[Path, tuple[str, tuple[Dataset, ...]]]
) -> PublicationConfig:
    # These explicit approvals cover test deliveries only.
    profile = Path(__file__).parents[1] / "docs/reference/voorbeelden/publicatie.toml"
    config = load_publication_config(profile).model_dump()
    decision = {
        "status": "confirmed",
        "reference": "Uitsluitend offline publicatieproef",
    }
    root = "https://publicatieproef.waterlagen.nl"
    config["publisher"].update(
        uri=root + "/organisatie", contact_point=root + "/contact", decision=decision
    )
    config["base_url"] = root
    for layer in config["datasets"].values():
        layer.update(
            decision=decision,
            rights_statement=_RIGHTS,
            regulation={
                "decision": {
                    **decision,
                    "rationale": "Besluit voor synthetische proeflevering.",
                },
                "legislation_applies": False,
                "hvd_applies": False,
            },
        )
    register = {}
    policies = []

    def approve(
        origin: SourceOrigin,
        key: str,
        layers: tuple[Dataset, ...],
        selector: dict[str, str],
    ) -> None:
        data = origin.model_dump(exclude_none=True)
        data.update(
            license=origin.license or "CC-BY-4.0",
            rights=origin.rights or _RIGHTS,
            archive_allowed=True,
        )
        register[key] = data
        policies.append(
            {
                "source": data["source"],
                "supplier": data["supplier"],
                "license": {
                    "identifier": data["license"],
                    "uri": _LICENSE_URLS[data["license"]],
                },
                "recorded_rights": data["rights"],
                **selector,
                "uses": {
                    name: {
                        "decision": decision,
                        "product_license": config["datasets"][name]["license"],
                        "attribution": [f"Vermeld {data['source']} uit de proef."],
                    }
                    for name in layers
                },
            }
        )

    for origin, layers in (
        (
            SourceOrigin(
                source="Bestuurlijke Gebieden", supplier="PDOK", version="2026"
            ),
            _ALL,
        ),
        (origins.WIJK_BUURTKAART, _CBS),
        (origins.KERNCIJFERS, _CBS),
        (origins.LIWO, _RASTERS),
        (origins.HYDAMO, _RASTERS),
        (origins.DAMO, _RASTERS),
        (origins.OSM, _RASTERS),
    ):
        origin = origin.model_copy(
            update={"version": origin.version or "Proeflevering"}
        )
        assert origin.version is not None
        approve(origin, f"source:{origin.source}", layers, {"version": origin.version})
    for path, (name, layers) in local.items():
        digest = sha256_file(path)
        approve(
            SourceOrigin(
                source=name,
                supplier="Proefleverancier",
                version="Proeflevering",
                original_filename=path.name,
            ),
            digest,
            layers,
            {"sha256": digest},
        )
    assert store.source_metadata_file is not None
    store.source_metadata_file.write_bytes(_json_bytes(register))
    config["sources"] = policies
    return PublicationConfig.model_validate(config)


def build_publication_productions(directory: Path) -> PublicationProductions:
    with pytest.MonkeyPatch.context() as monkeypatch:
        # Sessiefixtures gaan vooraf aan de omgevingsisolatie per test.
        monkeypatch.delenv("WATERLAGEN_DATASTORE", raising=False)
        monkeypatch.delenv("WATERLAGEN_INTERACTIVE_DOWNLOAD", raising=False)
        for field in DataStore.model_fields:
            monkeypatch.delenv(field.upper(), raising=False)
        return _produce_reference(directory, monkeypatch, include_cbs=True)


def _produce_reference(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    include_cbs: bool,
    trial: PublicationTrial | None = None,
) -> PublicationProductions:
    store, _ = make_release_fixtures(
        tmp_path, monkeypatch, versions=dict(trial.versions) if trial else None
    )
    sources, _ = unpack_reference(tmp_path)
    store.processed_data_dir = tmp_path / "r"
    store.source_data_dir = tmp_path / "d"
    store.source_archive_dir = tmp_path / "a"
    store.source_metadata_file = tmp_path / "bronnen.json"
    store.bag_file = sources / "bag/bag-light.gpkg"
    cbs_bag = sources / "bag/bag-oud-rochdale.gpkg"
    store.bgt_file = sources / "bgt/bgt.gpkg"
    store.brp_file = sources / "brp/brpgewaspercelen_definitief_2025.gpkg"
    store.top10nl_file = sources / "top10nl/top10nl_Compleet.gpkg"
    terrain = sources / "ahn/dtm_05/M_19BZ1.tif"
    mapping = landuse.LANDGEBRUIK_CSV
    requests_left = _http_sources(
        tmp_path, sources, monkeypatch, include_cbs=include_cbs
    )
    config = _publication_config(
        store,
        {
            store.bag_file: ("BAG-uitsnede landgebruik", _RASTERS),
            cbs_bag: ("BAG-uitsnede woonverblijfsobjecten", _CBS),
            store.bgt_file: ("BGT-uitsnede", _RASTERS),
            store.brp_file: ("BRP-uitsnede", _RASTERS),
            store.top10nl_file: ("TOP10NL-uitsnede", _RASTERS),
            terrain: ("AHN-uitsnede", ("dem",)),
            mapping: ("Landgebruikcodetabel", _RASTERS),
            tmp_path / "beoordelingen.json": ("OSM-beoordelingen", _RASTERS),
        },
    )
    profile = tmp_path / "lege-datastore"
    profile.write_text("DATA_DIR=lege-bronnen", encoding="utf-8")
    monkeypatch.setenv("WATERLAGEN_DATASTORE", str(profile))
    monkeypatch.setattr(osm, "REVIEWS_PATH", tmp_path / "beoordelingen.json")
    empty_store = DataStore(_env_file=profile)
    for field in DataStore.model_fields:
        monkeypatch.setattr(default_datastore, field, getattr(empty_store, field))
    monkeypatch.setattr(
        landuse_parallel,
        "ProcessPoolExecutor",
        partial(ProcessPoolExecutor, mp_context=get_context("spawn")),
    )
    monkeypatch.setattr(landuse, "TEGELGROOTTE_M", 200)
    area = area_from_bounds(_BOUNDS) if trial else Area.nederland
    run_id = trial.run_id if trial else "proef"
    landuse_run = landuse.main(store, area=area, workers=1, run_id=run_id).parent
    dem_run = produce_dem(
        data_store=store,
        area=area,
        landuse_run=landuse_run,
        ahn_vrt=terrain,
        workers=1,
        building_workers=1,
        offline=True,
        run_id=run_id,
    ).parent
    runs: dict[Dataset, Path] = {"functioneel_landgebruik": landuse_run, "dem": dem_run}
    if include_cbs:
        cbs_store = store.model_copy(update={"bag_file": cbs_bag})
        runs["inwoners"] = produce_inwoners(
            cbs_store, area=area, write_geoparquet=True, run_id=run_id
        ).parent
        runs["autos"] = produce_autos(
            cbs_store, area=area, write_geoparquet=True, offline=True, run_id=run_id
        ).parent
    assert not requests_left, requests_left
    return PublicationProductions(
        store,
        config,
        runs,
        terrain,
        tmp_path,
    )
