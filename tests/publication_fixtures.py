"""Kleine landelijke producties via offline bronantwoorden en testreleases."""

import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from functools import partial
from io import BytesIO
from multiprocessing import get_context
from pathlib import Path
from zipfile import ZipFile

import geopandas as gpd
import numpy as np
import pytest
import rasterio
import requests
from productiereferenties import unpack_reference
from rasterio.transform import from_origin
from rasterio.windows import Window
from shapely import box

from waterlagen import datastore as default_datastore
from waterlagen._overpass import OVERPASS_ENDPOINT
from waterlagen.administratieve_gebieden.download import (
    CBS_WIJK_BUURTKAART_2025_MEMBER,
    CBS_WIJK_BUURTKAART_2025_URL,
    bestuurlijke_gebieden_url,
)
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
    directory: Path, sources: Path, monkeypatch: pytest.MonkeyPatch
) -> set[tuple[str, str]]:
    border = directory / "landgebied.gpkg"
    gpd.GeoDataFrame(geometry=[box(*_BOUNDS)], crs="EPSG:28992").to_file(
        border,
        layer="landgebied",
    )
    buurtkaart = sources / "administratieve_gebieden/wijkenbuurten_2025_v1.gpkg"
    stats = json.loads((sources / "cbs/buurtgegevens_2025.json").read_bytes())["rows"]
    codes = [{"Identifier": row["buurtcode"]} for row in stats]
    observations = [
        {"WijkenEnBuurten": row["buurtcode"], "Measure": measure, "Value": row[column]}
        for row in stats
        for measure, column in CBS_MEASURES.items()
    ]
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
    monkeypatch.setattr(osm, "REVIEWS_PATH", review)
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
        ("GET", CBS_WIJK_BUURTKAART_2025_URL): _zip_file(
            buurtkaart, CBS_WIJK_BUURTKAART_2025_MEMBER
        ),
        ("GET", CBS_STATLINE_CODES_URL): _json_bytes({"value": codes}),
        ("GET", CBS_STATLINE_OBSERVATIONS_URL): _json_bytes({"value": observations}),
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


@pytest.fixture(name="publication_productions")
def build_publication_productions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    release_fixtures: tuple[DataStore, dict[str, str]],
) -> PublicationProductions:
    store, _ = release_fixtures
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
    requests_left = _http_sources(tmp_path, sources, monkeypatch)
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
    empty_store = DataStore(_env_file=profile)
    for field in DataStore.model_fields:
        monkeypatch.setattr(default_datastore, field, getattr(empty_store, field))
    monkeypatch.setattr(
        landuse_parallel,
        "ProcessPoolExecutor",
        partial(ProcessPoolExecutor, mp_context=get_context("spawn")),
    )
    monkeypatch.setattr(landuse, "TEGELGROOTTE_M", 200)
    landuse_run = landuse.main(store, workers=1, run_id="proef").parent
    dem_run = produce_dem(
        data_store=store,
        landuse_run=landuse_run,
        ahn_vrt=terrain,
        workers=1,
        building_workers=1,
        offline=True,
        run_id="proef",
    ).parent
    cbs_store = store.model_copy(update={"bag_file": cbs_bag})
    inwoners_run = produce_inwoners(
        cbs_store, write_geoparquet=True, run_id="proef"
    ).parent
    autos_run = produce_autos(
        cbs_store, write_geoparquet=True, offline=True, run_id="proef"
    ).parent
    assert not requests_left, requests_left
    return PublicationProductions(
        store,
        config,
        {
            "functioneel_landgebruik": landuse_run,
            "dem": dem_run,
            "inwoners": inwoners_run,
            "autos": autos_run,
        },
        terrain,
    )
