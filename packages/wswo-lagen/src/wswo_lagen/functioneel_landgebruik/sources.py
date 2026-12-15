"""Prepare every source required by a complete land-use production."""

from pathlib import Path

from waterlagen._production import ProductionRun
from waterlagen._sources import (
    SourcePreparation,
    cached_software,
    prepare_cached,
    verify_cached_derivation,
)
from waterlagen.areas import ensure_land_boundary
from waterlagen.bag import download_bag_light
from waterlagen.bgt.download import (
    BGT_PREDEFINED_URL,
    DEFAULT_PREDEFINED_ARCHIVE,
    _download_validated_zip_archive,
)
from waterlagen.bgt.productie import main as prepare_bgt
from waterlagen.bgt.prepare import SURFACE_LAYERS
from waterlagen.brp import download_brp
from waterlagen.datastore import DataStore
from waterlagen.settings import settings
from waterlagen.source_provenance import SourceFile, SourceOrigin
from wswo_lagen import _source_origins as origins
from wswo_lagen.functioneel_landgebruik.landgebruik_berekenen import (
    FunctioneelLandgebruikSources,
)
from wswo_lagen.production_chain import (
    BGT_CACHE_STEP,
    CONVERTED_SOURCE_ROLES,
    DIRECT_DOWNLOAD_ROLES,
    LIWO_CACHE_STEP,
)
from waterlagen.hydamo import download_hydamo
from waterlagen.liwo import (
    FILENAME,
    SELECTED_CLASSES,
    download_raster,
    polygonize_selected,
)
from waterlagen.osm_drinkwater import download_osm_drinkwater
from waterlagen.top10nl import download_top10nl
from waterlagen.waterketen_damo import download_waterketen_damo


def prepare_sources(
    store: DataStore,
    preparation: SourcePreparation,
    *,
    bgt_path: Path | None = None,
    workers: int = 1,
) -> FunctioneelLandgebruikSources:
    """Prepare the standard sources; never silently omit optional cached datasets."""
    ensure_land_boundary(store, preparation)
    paths = FunctioneelLandgebruikSources.from_datastore(store)
    if not store.bag_file:
        preparation.ensure(
            paths.bag_gpkg,
            lambda: download_bag_light(
                download_dir=store.bag_dir, overwrite=preparation.refresh
            ),
            origin=origins.BAG,
        )
    if not store.brp_file:
        preparation.ensure(
            paths.brp_gpkg,
            lambda: download_brp(
                download_dir=store.brp_dir,
                filename=paths.brp_gpkg.name,
                overwrite=preparation.refresh,
            ),
            origin=origins.BRP,
        )
    if store.top10nl_file:
        if not store.top10nl_file.is_file():
            raise FileNotFoundError(
                f"TOP10NL-bestand ontbreekt: {store.top10nl_file}. Kies een ander bestand in de datastore."
            )
    else:
        preparation.ensure(
            paths.top10nl_gpkg,
            lambda: download_top10nl(
                download_dir=store.top10nl_dir, overwrite=preparation.refresh
            ),
            origin=origins.TOP10NL,
        )
    if bgt_path is None and store.bgt_file:
        bgt_path = store.source_file("bgt", "bgt.gpkg")
    if bgt_path is None:
        archive = store.bgt_dir / DEFAULT_PREDEFINED_ARCHIVE
        # An existing prepared BGT is sufficient until a source refresh is requested.
        if preparation.refresh or archive.exists() or not paths.bgt_gpkg.exists():
            preparation.ensure(
                archive,
                lambda: _download_validated_zip_archive(
                    url=BGT_PREDEFINED_URL,
                    archive_path=archive,
                    description=archive.name,
                    chunk_size=1024 * 1024,
                    timeout=300,
                    progress=False,
                ),
                origin=origins.BGT,
            )
            prepare_cached(
                paths.bgt_gpkg,
                {"archive": archive},
                lambda: prepare_bgt(store, overwrite=True, workers=workers),
                refresh=preparation.refresh,
                software=preparation.software_step(
                    BGT_CACHE_STEP,
                    layers=list(SURFACE_LAYERS),
                    crs=settings.crs,
                ),
            )
    elif not Path(bgt_path).is_file():
        raise FileNotFoundError(f"Opgegeven BGT-bestand ontbreekt: {bgt_path}")
    raster = store.source_folder("liwo") / FILENAME
    if preparation.refresh or raster.exists() or not paths.buitendijks_gpkg.exists():
        preparation.ensure(
            raster,
            lambda: download_raster(
                raster, overwrite=preparation.refresh, progress=False
            ),
            origin=origins.LIWO,
        )
        prepare_cached(
            paths.buitendijks_gpkg,
            {"raster": raster},
            lambda: polygonize_selected(raster, paths.buitendijks_gpkg),
            refresh=preparation.refresh,
            software=preparation.software_step(
                LIWO_CACHE_STEP, classes=sorted(SELECTED_CLASSES), crs=settings.crs
            ),
        )
    hydamo = store.source_folder("hydamo") / "hydamo.gpkg"
    preparation.ensure(
        hydamo,
        lambda: download_hydamo(
            download_dir=hydamo.parent, overwrite=preparation.refresh, progress=False
        ),
        origin=origins.HYDAMO,
    )
    rwzi = store.source_folder("waterketen_damo") / "waterketen_damo.gpkg"
    preparation.ensure(
        rwzi,
        lambda: download_waterketen_damo(
            target_path=rwzi, overwrite=preparation.refresh, progress=False
        ),
        origin=origins.DAMO,
    )
    drinking = store.source_folder("osm") / "drinkwaterlocaties.gpkg"
    preparation.ensure(
        drinking,
        lambda: download_osm_drinkwater(
            target_path=drinking, data_store=store, overwrite=preparation.refresh
        ),
        origin=origins.OSM,
    )
    from dataclasses import replace

    return replace(
        FunctioneelLandgebruikSources.from_datastore(store),
        bgt_gpkg=Path(bgt_path) if bgt_path else paths.bgt_gpkg,
    )


def register_landuse_inputs(
    run: ProductionRun,
    store: DataStore,
    sources: FunctioneelLandgebruikSources,
    *,
    local_sources: set[str],
    area_path: Path | None,
    area_layer: str | None,
    boundary: Path,
    csv_path: Path,
    mapping_csv: Path,
) -> dict[str, SourceFile]:
    """Leg de codetabel, grenzen, gebruikte invoer en bewezen omzettingen vast."""
    run.record_source_files(
        store,
        "landuse_selection",
        {
            "area_boundary": area_path,
            "land_boundary": boundary,
            "classification": csv_path,
        },
        local_sources={"area_boundary"} if area_layer else (),
        download_conversions=CONVERTED_SOURCE_ROLES["landuse_selection"],
        details={"area_boundary": {"layer": area_layer}} if area_layer else None,
        origins={"classification": SourceOrigin(original_filename=mapping_csv.name)},
    )
    paths = {
        "bgt_gpkg": sources.bgt_gpkg,
        "bag_gpkg": sources.bag_gpkg,
        "brp_gpkg": sources.brp_gpkg,
        "top10nl_gpkg": sources.top10nl_gpkg,
        "buitendijks_gpkg": sources.buitendijks_gpkg,
        "rwzi_gpkg": sources.rwzi_gpkg,
        "drinking_water_gpkg": sources.drinking_water_gpkg,
        "gemalen_gpkg": sources.gemalen_gpkg,
    }
    parents: dict[str, dict[str, SourceFile]] = {}
    unknown = set()
    conversions = {
        "bgt_gpkg": (
            sources.bgt_gpkg,
            "archive",
            store.bgt_dir / DEFAULT_PREDEFINED_ARCHIVE,
            "BGT-archief naar GeoPackage",
        ),
        "buitendijks_gpkg": (
            sources.buitendijks_gpkg,
            "raster",
            store.source_folder("liwo") / FILENAME,
            "LIWO-klassen 1 en 6 polygoniseren",
        ),
    }
    for role, (target, key, original, conversion) in conversions.items():
        if role in local_sources:
            continue
        run.record_software_dependency(role, cached_software(target))
        if original.is_file():
            group = f"{role}_original"
            upstream = run.record_source_files(
                store,
                group,
                {key: original},
                direct_downloads=DIRECT_DOWNLOAD_ROLES[group],
            )
            if upstream and verify_cached_derivation(target, upstream):
                parents[role] = {
                    "conversion": SourceFile(
                        operation="conversion",
                        parents=upstream,
                        details={"conversion": conversion},
                    )
                }
                continue
        unknown.add(role)
    return run.record_source_files(
        store,
        "landuse_inputs",
        paths,
        local_sources=local_sources,
        parents=parents,
        unknown_conversions=unknown,
        download_conversions=CONVERTED_SOURCE_ROLES["landuse_inputs"],
        direct_downloads=DIRECT_DOWNLOAD_ROLES["landuse_inputs"],
    )
