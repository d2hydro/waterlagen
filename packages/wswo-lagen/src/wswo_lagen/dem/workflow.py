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
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from tqdm.auto import tqdm

from waterlagen import _geopandas as wgpd
from waterlagen._geopackage import write_geopackage_layer_atomically
from waterlagen._production import ProductionRun, production_run, validate_run_target
from waterlagen._sources import SourcePreparation, source_options
from waterlagen.ahn import dekking
from waterlagen.ahn.dekkingsrapport import CoverageReport, read_report, required_digest
from waterlagen.ahn.gti import gti_path, verify_snapshot
from waterlagen.ahn.productie import (
    AHNVersion,
    LATEST_AHN,
    local_ahn_mosaic,
    prepare_ahn,
)
from waterlagen.ahn.provenance import register_ahn_mosaic
from waterlagen.areas import (
    Area,
    ProductionArea,
    area_name,
    ensure_land_boundary,
    resolve_area,
    resolve_workers,
)
from waterlagen.datastore import DataStore
from wswo_lagen.dem import DemConfig, bouw_dem_tiles
from wswo_lagen.dem import herkomst
from wswo_lagen.dem.inputs import register_landuse_dependency, resolve_landuse
from wswo_lagen.dem.productie import WATER_CODES
from wswo_lagen.functioneel_landgebruik.gebouwen import building_paths
from wswo_lagen.functioneel_landgebruik.paths import source_path
from wswo_lagen.production_chain import CONVERTED_SOURCE_ROLES
from wswo_lagen.quality import save_quality_control
from wswo_lagen.raster_quality import measure_raster_quality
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
    ahn_coverage_report: Path | None = None,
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
        NAP. Otherwise use the newest published AHN tile for each location.
    ahn_version : {4, 5, 6}, optional
        Pin the run to one AHN version. Cannot be combined with ahn_vrt.
    ahn_coverage_report : pathlib.Path, optional
        Fixed-product coverage accepted with the script. Newly missing sheets
        stop source preparation until the updated coverage is accepted.
    workers, building_workers : int, optional
        Limit concurrent tiles and, within that limit, tiles calculating new
        floor levels.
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
    if ahn_coverage_report is not None and ahn_version is None:
        raise ValueError("Een AHN-dekkingsrapport vereist een vaste AHN-versie.")
    accepted = (
        read_report(ahn_coverage_report) if ahn_coverage_report is not None else None
    )
    versions = LATEST_AHN if ahn_version is None else (ahn_version,)
    store = data_store or DataStore()
    results = output_root or store.processed_data_dir
    config = config or DemConfig()
    scope = area_name(area)
    if run_id is not None and ahn_version is not None and not (resume or overwrite):
        _show_pending_failure(
            results,
            scope,
            run_id,
            area,
            store,
            config,
            ahn_version,
            landuse_run,
            accepted,
        )
    validate_run_target(
        results, "dem", scope, run_id, resume=resume, overwrite=overwrite
    )
    preparation = source_options(
        preparation,
        refresh_sources=refresh_sources,
        offline=offline,
        resume=resume,
        overwrite=overwrite,
        store=store,
    )
    area = resolve_area(area, store, preparation)
    if accepted is not None and (
        ahn_version is None
        or accepted.product != dekking.FIXED[ahn_version]
        or accepted.area != area.identity
    ):
        raise ValueError(
            "Het AHN-dekkingsrapport hoort bij een ander gebied of AHN-product."
        )
    workers = resolve_workers(workers, settings.dem_workers)
    building_workers = resolve_workers(building_workers, settings.dem_building_workers)
    parameters = dem_parameters(area, config, landuse_run, ahn_vrt, ahn_version)
    if ahn_version is not None and run_id is not None and (resume or overwrite):
        run_path = results / "dem" / area.value / run_id
        if has_source_mosaic(run_path):
            stored = json.loads((run_path / "run.json").read_text(encoding="utf-8"))
            if stored.get("parameters") == parameters:
                _verify_pinned_report(stored, accepted)
    with production_run(
        results,
        "dem",
        area.value,
        run_id=run_id,
        resume=resume,
        overwrite=overwrite,
        parameters=parameters,
        producer="wswo-lagen",
        track_source_files=True,
        source_labels={"ahn_selection": "AHN-bronbestand"},
        software_store=store,
        software_parameters={"ahn_m_to_cm": settings.m_to_cm},
    ) as run:
        logger = get_logger(__name__)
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
        run.metadata["building_workers"] = min(building_workers, workers)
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
        register_landuse_dependency(
            run, store, dependency, {**inputs, "grid": dependency.path / "grid.gpkg"}
        )
        local_ahn = ahn_vrt
        use_ahn = ahn_vrt is None
        if ahn_vrt is None:
            target_vrt = run.path / "input" / "ahn.vrt"
            recorded = run.metadata.get("source_provenance", {}).get("ahn")
            pinned = recorded is not None
            if ahn_version is not None and (pinned or has_source_mosaic(run.path)):
                _verify_pinned_report(run.metadata, accepted)
            search_area = area.geometry
            fixed_coverage = None
            if not (pinned or target_vrt.is_file() or gti_path(target_vrt).is_file()):
                search_area = _ahn_search_area(
                    selected, paths, config, dependency.resolution_m
                )
                if ahn_version is not None:
                    fixed_coverage = _check_fixed_coverage(
                        run,
                        store,
                        area,
                        search_area,
                        ahn_version,
                        preparation,
                        accepted,
                    )
            ahn_vrt = prepare_ahn(
                store,
                search_area,
                target_vrt,
                preparation,
                versions=versions,
                include_version_raster=True,
                fixed_coverage=fixed_coverage,
                run=run,
            )
        else:
            run.record_local_source("ahn", ahn_vrt)
            ahn_vrt = local_ahn_mosaic(store, ahn_vrt)
        register_ahn_mosaic(run, store, ahn_vrt, local=local_ahn)
        land_boundary = ensure_land_boundary(store, preparation)
        run.record_source_files(
            store,
            "dem_boundaries",
            {
                "area": area.boundary_path,
                "land": land_boundary,
                "accepted_coverage": ahn_coverage_report,
            },
            local_sources={"area"} if area.boundary_layer else (),
            download_conversions=CONVERTED_SOURCE_ROLES["dem_boundaries"],
            details={"area": {"layer": area.boundary_layer}}
            if area.boundary_layer
            else None,
            operation="selection",
        )
        result = bouw_dem_tiles(
            run.path,
            ahn_vrt_path=ahn_vrt,
            landuse_tiles=paths,
            config=config,
            overwrite=overwrite,
            workers=workers,
            building_workers=building_workers,
            landgebied_path=land_boundary,
        )
        counts = _verify_products(run.path, area.geometry)
        verify_snapshot(ahn_vrt)
        if run.software is not None:
            products = [
                run.path / name
                for name in (
                    "dem.tif",
                    "dem_float.tif",
                    "dem_bron.tif",
                    "gebouwhoogten.gpkg",
                )
            ]
            run.record_output_hashes([path for path in products if path.is_file()])
        if use_ahn:
            folders = {f"AHN{v}": str(store.ahn_tiles(v)) for v in versions}
            _write_ahn_summary(run, counts, ahn_version, folders)
        logger.info("DEM %s voltooid: identieke GTI/COG-pixels", area)
    float_dem = run.path / "dem_float.tif"
    save_quality_control(
        run,
        {result.name: result, float_dem.name: float_dem},
        {
            "landgebied": land_boundary,
            **{f"landgebruik_{i}": path for i, path in enumerate(paths)},
        },
        lambda control: measure_raster_quality(
            result,
            land_boundary,
            control,
            float_dem=float_dem,
            water_tiles=paths,
            water_codes=WATER_CODES,
            diagnostics=run.path / "nodata.gpkg",
        ),
    )
    return result


def dem_parameters(
    area: ProductionArea,
    config: DemConfig,
    landuse_run: Path | None,
    ahn_vrt: Path | None,
    ahn_version: AHNVersion | None,
) -> dict[str, object]:
    """Match the persisted DEM inputs when looking up a failed coverage check."""
    versions = LATEST_AHN if ahn_version is None else (ahn_version,)
    return {
        "workflow_version": 4 if ahn_vrt else 5,
        **(
            {"ahn_sheet_layout": "kilometer"}
            if ahn_vrt is None and ahn_version is None
            else {}
        ),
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
    }


def pending_coverage(path: Path, parameters: dict[str, object]) -> dict | None:
    """Find the matching failed coverage check with no published source VRT."""
    if has_source_mosaic(path):
        return None
    try:
        metadata = json.loads((path / "run.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if (
        metadata.get("status") == "failed"
        and metadata.get("dataset") == "dem"
        and metadata.get("scope") == path.parent.name
        and metadata.get("run_id") == path.name
        and metadata.get("parameters") == parameters
    ):
        return metadata.get("ahn_coverage_pending")
    return None


def _show_pending_failure(
    results: Path,
    scope: str,
    run_id: str,
    area: str | Area | ProductionArea,
    store: DataStore,
    config: DemConfig,
    version: AHNVersion,
    landuse_run: Path | None,
    accepted: CoverageReport | None,
) -> None:
    """Repeat the coverage error when the original script is started again."""
    from waterlagen._production import validate_run_options

    validate_run_options(run_id, resume=False, overwrite=False)
    path = results / "dem" / scope / run_id
    if not (path / "run.json").is_file():
        return
    try:
        resolved = resolve_area(area, store, SourcePreparation(offline=True))
        pending = pending_coverage(
            path, dem_parameters(resolved, config, landuse_run, None, version)
        )
    except (OSError, ValueError):
        return
    if pending and pending["accepted_digest"] == (
        accepted.digest if accepted is not None else None
    ):
        raise ValueError(pending["message"])


def has_source_mosaic(path: Path) -> bool:
    """Check whether the run already has a legacy or current source mosaic."""
    return any(
        (path / "input" / name).is_file()
        for name in ("ahn.gti.gpkg", "ahn.vrt", "ahn_versie.vrt")
    )


def _verify_pinned_report(metadata: dict, accepted: CoverageReport | None) -> None:
    recorded = metadata.get("ahn_coverage_report", {})
    if recorded.get("digest") != (accepted.digest if accepted is not None else None):
        raise ValueError(
            "Deze DEM-run heeft een vastgelegd AHN-moza?ek. Gebruik het oorspronkelijke dekkingsrapport."
        )


def _check_fixed_coverage(
    run: ProductionRun,
    store: DataStore,
    area: ProductionArea,
    search_area: BaseGeometry,
    version: AHNVersion,
    preparation: SourcePreparation,
    accepted: CoverageReport | None,
) -> dekking.SheetCoverage:
    product = dekking.FIXED[version]
    needed = dekking.sheets_for_area(search_area, settings.crs, product)
    observed = dekking.coverage(
        store.ahn_cache(),
        product,
        needed,
        offline=preparation.offline,
        force=preparation.refresh,
    )
    shown = accepted.missing if accepted is not None else {}
    new_missing = observed.missing.keys() - shown.keys()
    observed_report = CoverageReport.from_coverage(
        observed, area.identity, complete_area=True
    )
    message = ""
    if new_missing:
        ids = ", ".join(observed.missing[location] for location in sorted(new_missing))
        message = f"AHN{version} mist nieuw benodigde kaartbladen: {ids}."
    elif (
        accepted is not None
        and accepted.required_sha256 is not None
        and accepted.required_sha256 != required_digest(needed)
    ):
        message = f"De benodigde AHN{version}-kaartbladen zijn veranderd."
    if message:
        message += (
            " Controleer dekking opnieuw in de Runmaker en sla het script opnieuw op."
        )
        run.metadata["ahn_coverage_pending"] = {
            "required": needed,
            "observed": observed_report.model_dump(mode="json"),
            "accepted_digest": accepted.digest if accepted is not None else None,
            "message": message,
        }
        run._save()
        raise ValueError(message)

    if observed.missing:
        get_logger(__name__).warning(
            "AHN%s: bekende ontbrekende bladen blijven leeg: %s",
            version,
            ", ".join(observed.missing.values()),
        )
    run.metadata.pop("ahn_coverage_pending", None)
    run.metadata["ahn_coverage_report"] = {
        "digest": accepted.digest if accepted is not None else None,
        "accepted": accepted.model_dump(mode="json") if accepted is not None else None,
        "observed": observed_report.model_dump(mode="json"),
    }
    run._save()
    return observed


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


def _verify_products(run_path: Path, area_geometry: BaseGeometry) -> np.ndarray:
    """Verify final height and provenance together and count origins in the area."""
    counts = np.zeros(256, dtype=np.int64)
    boundary = prep(area_geometry)
    valid_codes = [code for code in herkomst.LABELS if code != herkomst.BATHYMETRY]
    with (
        rasterio.open(run_path / "dem.gti.gpkg") as height_mosaic,
        rasterio.open(run_path / "dem.tif") as height_cog,
        rasterio.open(run_path / "dem_bron.gti.gpkg") as source_mosaic,
        rasterio.open(run_path / "dem_bron.tif") as source_cog,
    ):
        for mosaic, cog in ((height_mosaic, height_cog), (source_mosaic, source_cog)):
            if (
                mosaic.shape,
                mosaic.transform,
                mosaic.crs,
                mosaic.scales,
                mosaic.offsets,
                mosaic.units,
            ) != (
                cog.shape,
                cog.transform,
                cog.crs,
                cog.scales,
                cog.offsets,
                cog.units,
            ):
                raise ValueError(f"GTI/COG metadata wijkt af: {cog.name}")
        if (height_cog.shape, height_cog.transform) != (
            source_cog.shape,
            source_cog.transform,
        ):
            raise ValueError("Rastergrid wijkt af tussen DEM en herkomst")
        if (
            source_cog.dtypes != ("uint8",)
            or source_cog.nodata != 0
            or source_cog.compression != rasterio.enums.Compression.zstd
        ):
            raise ValueError(f"Ongeldige herkomstmetadata: {source_cog.name}")
        block_height, block_width = height_cog.block_shapes[0]
        block_count = ceil(height_cog.height / block_height) * ceil(
            height_cog.width / block_width
        )
        for _, window in tqdm(
            height_cog.block_windows(1),
            total=block_count,
            desc="Controle DEM en herkomst (GTI/COG)",
            unit="blok",
        ):
            heights = height_cog.read(1, window=window, masked=True)
            sources = source_cog.read(1, window=window, masked=True)
            if not np.array_equal(
                height_mosaic.read(1, window=window), heights.data, equal_nan=True
            ):
                raise ValueError("GTI/COG pixels wijken af: dem")
            values = sources.data
            if not np.array_equal(source_mosaic.read(1, window=window), values):
                raise ValueError("GTI/COG pixels wijken af: dem_bron")
            if not np.isin(values, valid_codes).all():
                raise ValueError(f"Ongeldige herkomstcodes: {source_cog.name}")
            missing = np.ma.getmaskarray(heights) | ~np.isfinite(heights.data)
            if not (
                np.array_equal(missing, values == 0)
                and np.array_equal(missing, np.ma.getmaskarray(sources))
            ):
                raise ValueError("NoData-maskers wijken af tussen DEM en herkomst")
            extent = box(*window_bounds(window, height_cog.transform))
            if boundary.intersects(extent):
                inside = values.ravel()
                if not boundary.covers(extent):
                    mask = geometry_mask(
                        [area_geometry],
                        values.shape,
                        height_cog.window_transform(window),
                        invert=True,
                    )
                    inside = values[mask]
                counts += np.bincount(inside, minlength=len(counts))
    return counts


def _write_ahn_summary(
    run: ProductionRun,
    counts: np.ndarray,
    version: AHNVersion | None,
    tile_folders: dict[str, str],
) -> None:
    """Save cell counts by final provenance and the configured AHN tile folders.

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
        for v in (6, 5, 4, herkomst.INTERPOLATED, herkomst.BUILDING, 0)
    }
    run.metadata["ahn_herkomst"] = {
        "datastore": profile,
        "tegelmappen": tile_folders,
        "keuze": choice,
        "raster": "dem_bron.tif",
        "cellen_binnen_gebied": total,
        "verdeling": shares,
    }
    run._save()
    headline = f"{Path(profile).name if profile else 'Standaardopslag'} · {choice}"
    summary = " · ".join(
        f"{herkomst.LABELS[int(v)]} {stats['percentage']:g}%"
        for v, stats in shares.items()
    )
    get_logger(__name__).info("%s | %s", headline, summary)
    (run.path / "ahn_overzicht.html").write_text(
        '<!doctype html><meta charset="utf-8"><title>AHN-herkomst</title><style>body{font:18px system-ui;margin:3rem;color:#153446}</style>'
        + f'<p title="{html.escape(profile or "", quote=True)}"><b>{html.escape(headline)}</b></p><p>{html.escape(summary)} · <a href="dem_bron.tif">Open herkomstkaart</a></p>',
        encoding="utf-8",
    )
