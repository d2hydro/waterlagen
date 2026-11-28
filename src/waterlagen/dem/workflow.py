"""Produceer een DEM voor Nederland (standaard) of Alkmaar."""

import json
import html
import os
from dataclasses import asdict
from math import ceil
from pathlib import Path

import numpy as np
import rasterio
from rasterio.features import geometry_mask
from rasterio.windows import bounds as window_bounds
from shapely.prepared import prep
from shapely.geometry import box
from shapely.ops import unary_union
from tqdm.auto import tqdm

from waterlagen import _geopandas as wgpd
from waterlagen._geopackage import write_geopackage_layer_atomically
from waterlagen._production import ProductionRun, production_run, validate_run_target
from waterlagen._sources import SourcePreparation, source_options
from waterlagen.administratieve_gebieden import (
    DEFAULT_BESTUURLIJKE_GEBIEDEN_YEAR,
    bestuurlijke_gebieden_path,
)
from waterlagen.ahn import dekking
from waterlagen.ahn.productie import (
    AHNVersion,
    LATEST_AHN,
    export_ahn_versions,
    prepare_ahn,
)
from waterlagen.areas import (
    Area,
    ProductionArea,
    area_name,
    ensure_land_boundary,
    resolve_area,
    resolve_workers,
)
from waterlagen.datastore import DataStore
from waterlagen.dem import DemConfig, bouw_dem_tiles
from waterlagen.dem.exports import validate_float_dem
from waterlagen.dem.inputs import resolve_landuse
from waterlagen.functioneel_landgebruik.gebouwen import building_paths
from waterlagen.functioneel_landgebruik.paths import source_path
from waterlagen.logger import get_logger
from waterlagen.settings import settings


def main(
    *,
    area: str | Area | ProductionArea = Area.nederland,
    landuse_run: Path | None = None,
    data_store: DataStore | None = None,
    output_root: Path | None = None,
    ahn_vrt: Path | None = None,
    ahn_version: AHNVersion | None = None,
    workers: int | None = None,
    building_workers: int | None = None,
    config: DemConfig | None = None,
    run_id: str | None = None,
    resume: bool = False,
    overwrite: bool = False,
    refresh_sources: bool = False,
    offline: bool = False,
    preparation: SourcePreparation | None = None,
) -> Path:
    """Resolve suitable land use, prepare sources and produce an area DEM.

    Parameters
    ----------
    area : str or Area or ProductionArea
        Shared input selection; complete tile outputs are retained.
    landuse_run : pathlib.Path, optional
        Explicit completed land-use production. Otherwise discover or produce it.
    data_store : DataStore, optional
        Source caches and default production locations.
    output_root : pathlib.Path, optional
        Override the DEM output location for Python callers. The CLI instead
        configures the datastore for both DEM and dependent productions.
    ahn_vrt : pathlib.Path, optional
        Optional terrain-model VRT with ground elevations in metres relative to
        NAP. Otherwise AHN tiles are chosen by coverage: AHN6 where published,
        then AHN5 and AHN4 for the remaining area.
    ahn_version : {4, 5, 6}, optional
        Pin the run to one AHN version. Cannot be combined with ahn_vrt.
    workers, building_workers : int, optional
        Override configured counts for tile and building processes.
    config : DemConfig, optional
        Interpolation and building elevation settings.
    run_id : str, optional
        Unique run name, default a UTC timestamp.
    resume, overwrite : bool
        Reuse or rebuild a compatible existing run.
    refresh_sources, offline : bool
        Refresh sources for a new run, or require locally available sources.
        Explicit source overrides are not refreshed.
    preparation : SourcePreparation, optional
        Shared source policy for nested productions.

    Returns
    -------
    pathlib.Path
        Validated DEM GeoTIFF. A Float32 companion is also produced.
    """
    if ahn_version is not None and ahn_version not in LATEST_AHN:
        raise ValueError("De AHN-versie moet 4, 5 of 6 zijn")
    if ahn_version is not None and ahn_vrt is not None:
        raise ValueError("Kies een AHN-versie of een eigen VRT")
    versions = LATEST_AHN if ahn_version is None else (ahn_version,)
    store = data_store or DataStore()
    validate_run_target(
        output_root or store.processed_data_dir,
        "dem",
        area_name(area),
        run_id,
        resume=resume,
        overwrite=overwrite,
    )
    preparation = source_options(
        preparation,
        refresh_sources=refresh_sources,
        offline=offline,
        resume=resume,
        overwrite=overwrite,
    )
    area = resolve_area(area, store, preparation)
    config = config or DemConfig()
    workers = resolve_workers(workers, settings.dem_workers)
    building_workers = resolve_workers(building_workers, settings.dem_building_workers)
    with production_run(
        output_root or store.processed_data_dir,
        "dem",
        area.value,
        run_id=run_id,
        resume=resume,
        overwrite=overwrite,
        parameters={
            "workflow_version": 4 if ahn_vrt else 5,
            **(
                {"datastore": os.environ["WATERLAGEN_DATASTORE"]}
                if os.getenv("WATERLAGEN_DATASTORE")
                else {}
            ),
            **({} if ahn_vrt else {"ahn_versions": list(versions)}),
            "area": area.identity,
            "config": json.loads(json.dumps(asdict(config))),
            "landuse_override": str(landuse_run.resolve()) if landuse_run else None,
            "ahn_override": str(ahn_vrt.resolve()) if ahn_vrt else None,
        },
    ) as run:
        logger = get_logger(__name__)
        if ahn_version is not None and not (
            resume and (run.path / "input/ahn_versie.vrt").exists()
        ):
            dekking.check_version(
                area.geometry,
                area.crs,
                ahn_version,
                store.ahn_cache(),
                offline=preparation.offline,
            )
        dependency = resolve_landuse(
            store,
            run,
            area,
            config.building_max_search_distance_m,
            landuse_run,
            preparation=preparation,
        )
        paths = dependency.paths
        selected = dependency.tiles
        workers = min(workers, len(paths))
        run.metadata["workers"] = workers
        run.metadata["building_workers"] = min(building_workers, len(paths))
        run.metadata["tile_ids"] = selected.tile_id.tolist()
        run._save()
        logger.info(
            "DEM %s: %s tiles, %s workers; land use %s",
            area,
            len(paths),
            workers,
            dependency.path,
        )
        if not (run.path / "tiles.gpkg").exists():
            write_geopackage_layer_atomically(
                selected, run.path / "tiles.gpkg", layer_name="tiles"
            )
        inputs = {
            "tile_index": dependency.path / "tiles.gpkg",
            "mapping": dependency.path / "landgebruik_met_code.csv",
        }
        for number, path in enumerate(paths):
            inputs[f"landuse_{number}"] = path
            inputs[f"sources_{number}"] = source_path(path)
            inputs[f"ids_{number}"], inputs[f"buildings_{number}"] = building_paths(
                path
            )
        run.record_inputs(inputs)
        version_vrt = None
        if ahn_vrt is None:
            # Keep a pinned VRT on resume; download_ahn validates/reuses its cache.
            ahn_vrt = run.path / "input" / "ahn.vrt"
            version_vrt = ahn_vrt.with_name("ahn_versie.vrt")
            if not ahn_vrt.exists() or not version_vrt.exists():
                prepare_ahn(
                    store,
                    _ahn_search_area(selected, paths, config, dependency.resolution_m),
                    ahn_vrt,
                    preparation,
                    versions=versions,
                    include_version_raster=True,
                )
        ensure_land_boundary(store, preparation)
        result = bouw_dem_tiles(
            run.path,
            ahn_vrt_path=ahn_vrt,
            landuse_tiles=paths,
            config=config,
            overwrite=overwrite,
            workers=workers,
            building_workers=building_workers,
            landgebied_path=bestuurlijke_gebieden_path(
                DEFAULT_BESTUURLIJKE_GEBIEDEN_YEAR,
                download_dir=store.administratieve_gebieden_dir,
            ),
        )
        validate_float_dem(result, run.path / "dem_float.tif")
        names = ["dem", "dem_bron", "ahn_bron"]
        if version_vrt is not None:
            export_ahn_versions(version_vrt, paths, run.path)
            names.append("ahn_versie")
        counts = _verify_products(run.path, names, area.geometry)
        if version_vrt is not None:
            folders = {f"AHN{v}": str(store.ahn_tiles(v)) for v in versions}
            _write_ahn_summary(run, counts, ahn_version, folders)
        logger.info("DEM %s voltooid: identieke VRT/COG-pixels", area)
        return result


def _ahn_search_area(
    selected, paths: list[Path], config: DemConfig, resolution_m: float
):
    """Return the area needing AHN: tile cores plus interpolation and building search."""
    margins = [
        geometry.buffer(config.interpolation_max_distance_m + resolution_m)
        for geometry in selected.geometry
    ]
    for path in paths:
        buildings = wgpd.read_file(building_paths(path)[1], layer="gebouwen")
        if not buildings.empty:
            margins.append(
                box(*buildings.total_bounds).buffer(
                    config.building_max_search_distance_m + resolution_m
                )
            )
    return unary_union(margins)


def _verify_products(run_path: Path, names: list[str], area_geometry) -> np.ndarray:
    """Require identical VRT and COG products; count AHN generations in the area.

    Returns cell counts indexed by generation code (0 = no source height).
    """
    counts = np.zeros(7, dtype=np.int64)
    boundary = prep(area_geometry)
    for name in names:
        with (
            rasterio.open(run_path / f"{name}.vrt") as vrt,
            rasterio.open(run_path / f"{name}.tif") as cog,
        ):
            if (
                vrt.shape,
                vrt.transform,
                vrt.crs,
                vrt.scales,
                vrt.offsets,
                vrt.units,
            ) != (
                cog.shape,
                cog.transform,
                cog.crs,
                cog.scales,
                cog.offsets,
                cog.units,
            ):
                raise ValueError(f"VRT/COG metadata wijkt af: {name}")
            block_height, block_width = cog.block_shapes[0]
            block_count = ceil(cog.height / block_height) * ceil(
                cog.width / block_width
            )
            for _, window in tqdm(
                cog.block_windows(1),
                total=block_count,
                desc=f"Controle {name}.vrt / {name}.tif",
                unit="blok",
            ):
                values = cog.read(1, window=window)
                if name == "ahn_versie":
                    extent = box(*window_bounds(window, cog.transform))
                    if boundary.intersects(extent):
                        inside = values.ravel()
                        if not boundary.covers(extent):
                            mask = geometry_mask(
                                [area_geometry],
                                values.shape,
                                cog.window_transform(window),
                                invert=True,
                            )
                            inside = values[mask]
                        counts += np.bincount(inside.astype("uint8"), minlength=7)
                if not np.array_equal(
                    vrt.read(1, window=window), values, equal_nan=True
                ):
                    raise ValueError(f"VRT/COG pixels wijken af: {name}")
    return counts


def _write_ahn_summary(
    run: ProductionRun,
    counts: np.ndarray,
    version: AHNVersion | None,
    tile_folders: dict[str, str],
) -> None:
    """Save cell counts per AHN generation and the tile folders that were used.

    The datastore file is recorded only when one was selected explicitly.
    """
    total = int(counts.sum())
    profile = os.getenv("WATERLAGEN_DATASTORE")
    choice = f"AHN{version}" if version else "Nieuwste beschikbare AHN"
    shares = {
        str(v): {
            "cellen": int(counts[v]),
            "percentage": round(100 * int(counts[v]) / total, 3) if total else 0,
        }
        for v in (6, 5, 4, 0)
    }
    run.metadata["ahn_herkomst"] = {
        "datastore": profile,
        "tegelmappen": tile_folders,
        "keuze": choice,
        "cellen_binnen_gebied": total,
        "verdeling": shares,
    }
    run._save()
    headline = f"{Path(profile).name if profile else 'Standaardopslag'} · {choice}"
    summary = " · ".join(
        f"{'Geen bronhoogte' if v == '0' else 'AHN' + v} {stats['percentage']:g}%"
        for v, stats in shares.items()
    )
    get_logger(__name__).info("%s | %s", headline, summary)
    (run.path / "ahn_overzicht.html").write_text(
        '<!doctype html><meta charset="utf-8"><title>AHN-herkomst</title><style>body{font:18px system-ui;margin:3rem;color:#153446}</style>'
        + f'<p title="{html.escape(profile or "", quote=True)}"><b>{html.escape(headline)}</b></p><p>{html.escape(summary)} · <a href="ahn_versie.tif">Open versiekaart</a></p>',
        encoding="utf-8",
    )
