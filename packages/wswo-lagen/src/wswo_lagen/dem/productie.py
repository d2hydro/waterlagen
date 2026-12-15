"""Core-only DEM tiles, reusable building heights and ordered GTI/COG assembly."""

import json
import sqlite3
from collections.abc import Iterator
from concurrent.futures import (
    FIRST_COMPLETED,
    Future,
    ProcessPoolExecutor,
    wait,
)
from contextlib import closing, nullcontext
from dataclasses import asdict, dataclass
from hashlib import sha256
from math import ceil
from multiprocessing import get_context
from pathlib import Path
from shutil import rmtree
from tempfile import TemporaryDirectory, mkdtemp
from time import monotonic
from uuid import uuid4

import geopandas as gpd
import numpy as np
import pandas as pd
import rasterio
from osgeo import gdal
from rasterio.enums import Resampling
from rasterio.features import geometry_mask, shapes
from rasterio.windows import Window
from shapely.geometry import box, shape
from tqdm.auto import tqdm

from waterlagen import _geopandas as wgpd
from waterlagen._crs import same_crs
from waterlagen._filesystem import replace_file
from waterlagen._geopackage import write_geopackage_layer_atomically
from waterlagen._production import _file_identity
from waterlagen._run_logging import console_progress, executor_logging
from waterlagen.administratieve_gebieden import read_landsgrens
from waterlagen.ahn import interpolate
from waterlagen.ahn.gti import verify_snapshot
from waterlagen.ahn.productie import prepare_explicit_ahn
from waterlagen.areas import resolve_workers
from wswo_lagen.functioneel_landgebruik.gebouwen import (
    building_paths,
    validate_buildings,
)
from wswo_lagen.functioneel_landgebruik.paths import source_path
from waterlagen.logger import get_logger, tile_logging
from waterlagen.raster.hoogtestijl import (
    build_elevation_rat,
    configured_elevation_style,
    write_elevation_qml,
)
from waterlagen.raster.legenda import write_rat_sidecar
from waterlagen.raster.overviews import build_raster_overviews
from waterlagen.raster.gti import same_nodata
from waterlagen.raster.tiles import _tile_id
from waterlagen.raster.vrt import create_cog_file
from waterlagen.settings import settings

from . import exports, herkomst
from .config import DemConfig
from .exports import (
    _create_dem_gti,
    _validate_dem_metadata,
    create_float_dem,
    nap_label_path,
)
from .gebouwen import _AhnWindow, aligned_window, calculate_building_elevations

logger = get_logger(__name__)
VERSION = "2"
WATER_CODES = (100, 228)
DIAGNOSTICS_VERSION = 1
METADATA_VERSION = 1
ELEVATION_STYLE_VERSION = 1
AHN_CHECK_GROUP_SIZE = 32


@dataclass
class _CoverageCounts:
    """Disjoint categories of missing DEM cells after the building overlay."""

    outside_landgebied: int = 0
    open_water: int = 0
    inside_landgebied_nonwater: int = 0


def _check_coverage(
    paths: list["DemTilePaths"], landuse_tiles: list[Path], landgebied_path: Path | None
) -> _CoverageCounts:
    """Report remaining gaps in the final DEM without blocking publication.

    Boundary membership follows pixel centres. Without a boundary, all tile
    cores are counted as landgebied. Unknown land-use cells count as non-water.
    """
    land = None
    if landgebied_path is not None:
        boundary = read_landsgrens(path=landgebied_path)
        if boundary.crs is None or boundary.empty:
            raise ValueError("landgebied requires a CRS and nonempty geometry")
        if not same_crs(boundary.crs, settings.crs):
            boundary = boundary.to_crs(settings.crs)
        land = boundary.geometry.make_valid().union_all()
        if land.is_empty or land.area <= 0:
            raise ValueError("landgebied has no polygon area")
    counts = _CoverageCounts()
    cell_area_m2 = 0.0
    for tile_paths, landuse_path in tqdm(
        zip(paths, landuse_tiles, strict=True),
        total=len(paths),
        desc="DEM NoData-controle",
        unit="tegel",
    ):
        with (
            rasterio.open(tile_paths.terrain) as terrain,
            rasterio.open(tile_paths.buildings) as buildings,
            rasterio.open(landuse_path) as landuse,
        ):
            cell_area_m2 = abs(terrain.transform.a * terrain.transform.e)
            if (landuse.shape, landuse.transform, landuse.crs) != (
                terrain.shape,
                terrain.transform,
                terrain.crs,
            ):
                raise ValueError("Land-use and DEM coverage grids differ")
            inside = None
            if land is not None:
                clipped = land.intersection(box(*terrain.bounds))
                inside = (
                    geometry_mask(
                        [clipped],
                        out_shape=terrain.shape,
                        transform=terrain.transform,
                        invert=True,
                        all_touched=False,
                    )
                    if clipped.area > 0
                    else np.zeros(terrain.shape, dtype=bool)
                )
            for _, window in terrain.block_windows(1):
                base = terrain.read(1, window=window, masked=True)
                overlay = buildings.read(1, window=window, masked=True)
                valid_base = ~np.ma.getmaskarray(base) & np.isfinite(base.data)
                valid_overlay = ~np.ma.getmaskarray(overlay) & np.isfinite(overlay.data)
                missing = ~(valid_base | valid_overlay)
                if not missing.any():
                    continue
                if inside is not None:
                    local_land = inside[window.toslices()]
                    counts.outside_landgebied += int(
                        np.count_nonzero(missing & ~local_land)
                    )
                    missing &= local_land
                water = np.isin(landuse.read(1, window=window), WATER_CODES)
                counts.open_water += int(np.count_nonzero(missing & water))
                counts.inside_landgebied_nonwater += int(
                    np.count_nonzero(missing & ~water)
                )
    logger.info(
        "DEM NoData: %s buiten landgebied; %s in open water; "
        "%s binnen landgebied anders dan water; publicatie gaat door",
        counts.outside_landgebied,
        counts.open_water,
        counts.inside_landgebied_nonwater,
    )
    logger.info(
        "DEM NoData-oppervlak: %.3f km2 buiten landgebied; %.3f km2 in water; "
        "%.3f km2 in overig landgebruik binnen landgebied",
        counts.outside_landgebied * cell_area_m2 / 1e6,
        counts.open_water * cell_area_m2 / 1e6,
        counts.inside_landgebied_nonwater * cell_area_m2 / 1e6,
    )
    return counts


def _save_json(path: Path, content: dict) -> None:
    temporary = path.with_suffix(".tmp.json")
    temporary.write_text(
        json.dumps(content, sort_keys=True, indent=2), encoding="utf-8"
    )
    replace_file(temporary, path)


def _validate_grid(
    ahn: rasterio.io.DatasetReader, reference: rasterio.io.DatasetReader
) -> None:
    if not same_crs(ahn.crs, settings.crs) or not same_crs(ahn.crs, reference.crs):
        raise ValueError("AHN, land-use and project CRS must agree")
    if ahn.count != 1 or ahn.transform.b or ahn.transform.d or ahn.res[0] != ahn.res[1]:
        raise ValueError("DEM requires a north-up single-band square AHN grid")
    if (
        reference.count != 1
        or reference.transform.b
        or reference.transform.d
        or reference.transform.a <= 0
        or reference.transform.e >= 0
    ):
        raise ValueError("Land-use tiles must have a north-up single-band grid")
    if not np.allclose(ahn.res, reference.res, rtol=0, atol=1e-9):
        raise ValueError(
            "AHN and land-use resolution differ; resampling is not implicit"
        )
    col, row = (~ahn.transform) * (reference.transform.c, reference.transform.f)
    if not np.allclose([col, row], np.rint([col, row]), rtol=0, atol=1e-7):
        raise ValueError("AHN and land-use pixel origins differ")
    if (
        not np.isfinite(ahn.scales[0])
        or ahn.scales[0] <= 0
        or not np.isfinite(ahn.offsets[0])
    ):
        raise ValueError("AHN scale must be positive and offset finite")
    if ahn.units[0] not in (None, "m"):
        raise ValueError("AHN unit must be 'm' for decoded heights")


def _selected_buildings(tile: Path, context_m: float) -> set[int]:
    validate_buildings(tile, context_m)
    selected: set[int] = set()
    with rasterio.open(building_paths(tile)[0]) as ids:
        for _, window in ids.block_windows(1):
            selected.update(
                int(value) for value in np.unique(ids.read(1, window=window)) if value
            )
    return selected


def _building_footprints(tile: Path) -> gpd.GeoDataFrame:
    buildings = wgpd.read_file(building_paths(tile)[1], layer="gebouwen")
    buildings = buildings[["gebouw_id", "identificatie", "geometry"]].copy()
    buildings["geometry_key"] = buildings.geometry.to_wkb()
    conflicts = buildings.groupby("gebouw_id")[
        ["identificatie", "geometry_key"]
    ].nunique()
    if (conflicts > 1).any().any():
        raise ValueError("Building identity/complete geometry differs between tiles")
    buildings = buildings.drop_duplicates("gebouw_id").drop(columns="geometry_key")
    return buildings.sort_values("gebouw_id").reset_index(drop=True)


def _nodata(source: rasterio.io.DatasetReader) -> float:
    if source.nodata is not None:
        return source.nodata
    if np.issubdtype(np.dtype(source.dtypes[0]), np.floating):
        return float("nan")
    raise ValueError("Integer AHN must declare a NoData value")


def _write_tile(
    path: Path,
    values: np.ndarray,
    source: rasterio.io.DatasetReader,
    transform,
    config: DemConfig,
    pair: str,
    *,
    provenance: bool = False,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp.tif")
    profile = {
        "driver": "GTiff",
        "count": 1,
        "dtype": str(values.dtype),
        "nodata": 0 if provenance else _nodata(source),
        "width": values.shape[1],
        "height": values.shape[0],
        "transform": transform,
        "crs": source.crs,
        "tiled": True,
        "blockxsize": config.output.block_size,
        "blockysize": config.output.block_size,
        "compress": "ZSTD",
        "bigtiff": "IF_SAFER",
    }
    try:
        with rasterio.open(temporary, "w", **profile) as dst:
            dst.write(values, 1)
            if not provenance:
                dst.scales, dst.offsets = source.scales, source.offsets
            else:
                dst.write_colormap(1, herkomst.COLORMAP)
                dst.update_tags(provenance_version=herkomst.VERSION)
            dst.update_tags(dem_version=VERSION, output_pair=pair)
            build_raster_overviews(
                dst,
                factors=config.output.overview_factors,
                resampling=Resampling.nearest if provenance else Resampling.average,
            )
        with rasterio.open(temporary) as check:
            for _, window in check.block_windows(1):
                if not np.array_equal(
                    check.read(1, window=window),
                    values[window.toslices()],
                    equal_nan=True,
                ):
                    raise ValueError(f"DEM tile validation failed: {path}")
        replace_file(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _stored_height(height: float, source: rasterio.io.DatasetReader):
    value = (height - source.offsets[0]) / source.scales[0]
    dtype = np.dtype(source.dtypes[0])
    if np.issubdtype(dtype, np.integer):
        value = np.rint(value)
        limits = np.iinfo(dtype)
        if not limits.min <= value <= limits.max:
            raise ValueError("Building elevation exceeds AHN storage range")
    stored = np.asarray(value, dtype=dtype).item()
    if not np.isfinite(stored) or stored == source.nodata:
        raise ValueError("Building elevation conflicts with AHN NoData")
    return stored


@dataclass(frozen=True, slots=True)
class DemTilePaths:
    """The products of one core, stored together in a coordinate tile folder."""

    terrain: Path
    buildings: Path
    provenance: Path
    diagnostics: Path

    @classmethod
    def in_folder(cls, folder: Path) -> "DemTilePaths":
        """Return the four product paths in a tile folder."""
        return cls(
            folder / "ahn_aangevuld.tif",
            folder / "gebouwhoogten.tif",
            folder / "dem_herkomst.tif",
            folder / "nodata.gpkg",
        )

    @property
    def files(self) -> tuple[Path, ...]:
        return (*self.rasters, self.diagnostics)

    @property
    def rasters(self) -> tuple[Path, ...]:
        return self.terrain, self.buildings, self.provenance


def _tile_paths(output: Path, tile: Path) -> DemTilePaths:
    with rasterio.open(tile) as reference:
        bounds = tuple(reference.bounds)
    if not all(value == round(value) for value in bounds):
        raise ValueError("DEM tile bounds must be whole-metre coordinates")
    tile_id = _tile_id(*(int(value) for value in bounds))
    return DemTilePaths.in_folder(output / "tiles" / tile_id)


@dataclass(frozen=True, slots=True)
class _TileBuild:
    paths: DemTilePaths
    staged: DemTilePaths | None = None

    def publications(self) -> Iterator[tuple[Path, Path]]:
        """List staged files in publication order, with status last."""
        if self.staged is None:
            return
        for source, target in zip(self.staged.files, self.paths.files, strict=True):
            if source.is_file():
                yield source, target
        for name in ("diagnostics.json", "status.json"):
            source = self.staged.terrain.with_name(name)
            if source.is_file():
                yield source, self.paths.terrain.with_name(name)


def _reuse_tile(
    rasters: tuple[Path, ...],
    provenance: Path,
    metadata: dict,
    reference: rasterio.io.DatasetReader,
    *,
    provenance_version: str | None,
) -> bool:
    pair = metadata.get("output_pair")
    if (
        metadata.get("version") != VERSION
        or not isinstance(pair, str)
        or not all(p.is_file() for p in rasters)
    ):
        return False
    for path in rasters:
        try:
            with rasterio.open(path) as src:
                tags = src.tags()
                if tags.get("output_pair") != pair or (
                    src.shape,
                    src.transform,
                    src.crs,
                ) != (reference.shape, reference.transform, reference.crs):
                    return False
                if path == provenance and (
                    tags.get("provenance_version") != provenance_version
                    or src.dtypes != ("uint8",)
                    or src.nodata != 0
                ):
                    return False
                for _, window in src.block_windows(1):
                    src.read(1, window=window)
        except rasterio.errors.RasterioError:
            return False
    return True


def _upgrade_tile_provenance(
    paths: DemTilePaths,
    metadata: dict,
    ahn: rasterio.io.DatasetReader,
    reference: rasterio.io.DatasetReader,
    config: DemConfig,
    target: Path,
) -> bool:
    """Recode a valid legacy tile pair without redoing the height calculation."""
    legacy = paths.provenance.with_name("dem_bron.tif")
    if not _reuse_tile(
        (paths.terrain, paths.buildings, legacy),
        legacy,
        metadata,
        reference,
        provenance_version=None,
    ):
        return False
    with rasterio.open(legacy) as dataset:
        old = dataset.read(1)
    if (old > 3).any():
        return False
    provenance = herkomst.original_codes(ahn, reference, old == 1)
    provenance[old == 2] = herkomst.BUILDING
    interpolated = old == 3
    if interpolated.any():
        with rasterio.open(paths.terrain) as terrain:
            interpolated &= terrain.read_masks(1) != 0
    provenance[interpolated] = herkomst.INTERPOLATED
    _write_tile(
        target,
        provenance,
        ahn,
        reference.transform,
        config,
        metadata["output_pair"],
        provenance=True,
    )
    logger.info("Broncodes van bestaande DEM-tegel voorbereid: %s", legacy.parent.name)
    return True


def _diagnostics(records: list[dict], crs) -> gpd.GeoDataFrame:
    columns = [
        "bron",
        "categorie",
        "reden",
        "identificatie",
        "gebouw_id",
        "zoekafstand_m",
        "donor_aantal",
        "geometry",
    ]
    result = gpd.GeoDataFrame(records, columns=columns, geometry="geometry", crs=crs)
    result["zoekafstand_m"] = pd.to_numeric(result.zoekafstand_m).astype("float64")
    for name in ("gebouw_id", "donor_aantal"):
        result[name] = pd.to_numeric(result[name]).astype("Int64")
    return result


def _refresh_tile_diagnostics(
    tile: Path,
    paths: DemTilePaths,
    heights: pd.DataFrame,
    config: DemConfig,
    staged: DemTilePaths | None = None,
) -> None:
    """Rebuild versioned diagnostics from stored terrain, without recomputation.

    AHN gaps are measured after interpolation and before the building overlay.
    Polygonization splits water and other land use exactly along cell edges.
    """
    _, footprints = building_paths(tile)
    terrain_path, buildings_path = paths.terrain, paths.buildings
    output = paths.diagnostics
    if staged is not None:
        if staged.terrain.is_file():
            terrain_path, buildings_path = staged.terrain, staged.buildings
        output = staged.diagnostics
    marker = paths.diagnostics.with_name("diagnostics.json")
    identity = {
        "version": DIAGNOSTICS_VERSION,
        "inputs": [
            {**_file_identity(terrain_path), "path": str(paths.terrain.resolve())},
            {**_file_identity(buildings_path), "path": str(paths.buildings.resolve())},
            _file_identity(tile),
            _file_identity(footprints),
        ],
        "search_distance_m": config.interpolation_max_distance_m,
    }
    if marker.exists() and paths.diagnostics.exists():
        previous = json.loads(marker.read_text(encoding="utf-8"))
        if previous == {**identity, "output": _file_identity(paths.diagnostics)}:
            return
    logger.info("NoData-categorieen samenstellen: %s", paths.terrain.parent.name)
    records = []
    with rasterio.open(terrain_path) as terrain, rasterio.open(tile) as landuse:
        if (terrain.shape, terrain.transform, terrain.crs) != (
            landuse.shape,
            landuse.transform,
            landuse.crs,
        ):
            raise ValueError("Land-use and terrain diagnostic grids differ")
        classes = np.zeros(terrain.shape, dtype="uint8")
        for _, window in terrain.block_windows(1):
            values = terrain.read(1, window=window, masked=True)
            missing = np.ma.getmaskarray(values) | ~np.isfinite(values.data)
            if missing.any():
                water = np.isin(landuse.read(1, window=window), WATER_CODES)
                classes[window.toslices()] = np.where(missing, np.where(water, 1, 2), 0)
        for geometry, category in shapes(
            classes, mask=classes > 0, transform=terrain.transform
        ):
            records.append(
                {
                    "bron": "AHN",
                    "categorie": "AHN_water" if category == 1 else "AHN_overig",
                    "reden": "Geen geldige AHN-hoogte binnen interpolatieafstand",
                    "identificatie": None,
                    "gebouw_id": None,
                    "zoekafstand_m": config.interpolation_max_distance_m,
                    "donor_aantal": 0,
                    "geometry": shape(geometry),
                }
            )
        failed = heights[heights.hoogte_m.isna()].set_index("gebouw_id")
        if not failed.empty:
            geometries = _height_rows(footprints, set(failed.index))
            for row in geometries.itertuples():
                estimate = failed.loc[row.gebouw_id]
                records.append(
                    {
                        "bron": "Gebouw",
                        "categorie": "Gebouw",
                        "reden": "Geen oorspronkelijke AHN-donor binnen maximale gebouwzoekafstand",
                        "identificatie": row.identificatie,
                        "gebouw_id": row.gebouw_id,
                        "zoekafstand_m": estimate.zoekafstand_m,
                        "donor_aantal": estimate.donor_aantal,
                        "geometry": row.geometry,
                    }
                )
        write_geopackage_layer_atomically(
            _diagnostics(records, terrain.crs), output, layer_name="nodata"
        )
    output_identity = {
        **_file_identity(output),
        "path": str(paths.diagnostics.resolve()),
    }
    _save_json(output.with_name(marker.name), {**identity, "output": output_identity})


def _build_tile(
    job: "_TileJob",
    ahn: rasterio.io.DatasetReader,
) -> _TileBuild:
    tile, config = job.tile, job.config
    paths = _tile_paths(job.output, tile)
    staged = DemTilePaths.in_folder(job.stage)
    marker = paths.terrain.parent / "status.json"
    with rasterio.open(tile) as reference:
        _validate_grid(ahn, reference)
        core = aligned_window(tuple(reference.bounds), ahn.transform)
        margin = ceil(config.interpolation_max_distance_m / ahn.res[0]) + 1
        work = Window(
            core.col_off - margin,
            core.row_off - margin,
            core.width + 2 * margin,
            core.height + 2 * margin,
        )
        buffered = _AhnWindow.read(ahn, work) if job.owned_ids else None
        # Save owner heights before terrain work so a failure in one core does
        # not block the overlays that use its already calculated floor levels.
        heights = _tile_building_heights(job, ahn, buffered)
        if not job.overwrite and marker.is_file():
            metadata = json.loads(marker.read_text(encoding="utf-8"))
            if _reuse_tile(
                paths.rasters,
                paths.provenance,
                metadata,
                reference,
                provenance_version=herkomst.VERSION,
            ):
                logger.info("Reusing DEM tile %s", paths.terrain.parent.name)
                _refresh_tile_diagnostics(tile, paths, heights, config, staged)
                return _TileBuild(paths, staged)
            if _upgrade_tile_provenance(
                paths, metadata, ahn, reference, config, staged.provenance
            ):
                _refresh_tile_diagnostics(tile, paths, heights, config, staged)
                return _TileBuild(paths, staged)
        if buffered is None:
            buffered = _AhnWindow.read(ahn, work)
        raw = buffered.values
        valid = ~np.ma.getmaskarray(raw) & np.isfinite(raw.data)
        result = interpolate.interpolate_masked(
            raw.data,
            target_mask=~valid,
            donor_mask=valid,
            max_distance_m=config.interpolation_max_distance_m,
            pixel_width=ahn.res[0],
            pixel_height=ahn.res[1],
        )
        crop = np.s_[
            margin : margin + reference.height, margin : margin + reference.width
        ]
        filled = result.filled_mask[crop]
        terrain = result.values[crop].copy()
        original = valid[crop]
        terrain[~original & ~filled] = _nodata(ahn)
        del raw, buffered, result, valid
        provenance = herkomst.original_codes(ahn, reference, original)
        # A rounded interpolation may equal the stored NoData sentinel.
        provenance[filled & (terrain != _nodata(ahn))] = herkomst.INTERPOLATED
        ids_path, _ = building_paths(tile)
        with rasterio.open(ids_path) as ids_src:
            ids = ids_src.read(1)
        building = ids > 0
        building_values = np.full(terrain.shape, _nodata(ahn), dtype=terrain.dtype)
        lookup = heights.set_index("gebouw_id")
        # Map only the building pixels, avoiding one full-tile comparison per pand.
        unique, inverse = np.unique(ids[building], return_inverse=True)
        stored = np.full(len(unique), _nodata(ahn), dtype=terrain.dtype)
        resolved = np.zeros(len(unique), dtype=bool)
        for index, building_id in enumerate(unique):
            elevation = lookup.at[int(building_id), "hoogte_m"]
            if pd.notna(elevation):
                stored[index] = _stored_height(float(elevation), ahn)
                resolved[index] = True
        building_values[building] = stored[inverse]
        # Failed building estimates leave the underlying terrain intact.
        provenance[building] = np.where(
            resolved[inverse], herkomst.BUILDING, provenance[building]
        )
        missing_ahn = provenance == 0
        pair = uuid4().hex
        _write_tile(staged.terrain, terrain, ahn, reference.transform, config, pair)
        _write_tile(
            staged.buildings, building_values, ahn, reference.transform, config, pair
        )
        _write_tile(
            staged.provenance,
            provenance,
            ahn,
            reference.transform,
            config,
            pair,
            provenance=True,
        )
        _refresh_tile_diagnostics(tile, paths, heights, config, staged)
        _save_json(
            staged.terrain.with_name(marker.name),
            {
                "output_pair": pair,
                "version": VERSION,
                "missing_cells": int(missing_ahn.sum()),
            },
        )
        logger.info(
            "DEM tile %s: %s original, %s interpolated, %s building, %s unresolved",
            paths.terrain.parent.name,
            int(original.sum()) - int((original[building] & resolved[inverse]).sum()),
            int((provenance == herkomst.INTERPOLATED).sum()),
            int((provenance == herkomst.BUILDING).sum()),
            int((provenance == 0).sum()),
        )
    return _TileBuild(paths, staged)


def _height_rows(path: Path, ids: set[int], *, geometry: bool = True) -> pd.DataFrame:
    """Read only a tile's IDs, avoiding national tables in worker memory."""
    chunks = []
    ordered = sorted(ids)
    for start in range(0, len(ordered), 900):
        clause = ",".join(str(value) for value in ordered[start : start + 900])
        chunks.append(
            wgpd.read_file(
                path,
                layer="gebouwen",
                where=f"gebouw_id IN ({clause})",
                read_geometry=geometry,
            )
        )
    if not chunks:
        return wgpd.read_file(
            path, layer="gebouwen", where="1=0", read_geometry=geometry
        )
    return pd.concat(chunks, ignore_index=True)


def _check_height_identity(buildings: gpd.GeoDataFrame, cached: pd.DataFrame) -> None:
    """Require identical identities and complete footprints across tile borders."""
    expected = buildings.set_index("gebouw_id").loc[cached.gebouw_id]
    if (
        expected.identificatie.astype(str).tolist()
        != cached.identificatie.astype(str).tolist()
        or expected.geometry.to_wkb().tolist() != cached.geometry.to_wkb().tolist()
    ):
        raise ValueError("Building identity/complete geometry differs between tiles")


def _append_heights(target: Path, heights: gpd.GeoDataFrame) -> int:
    """Merge a completed batch in the coordinator, including interrupted retries."""
    if heights.gebouw_id.duplicated().any():
        raise ValueError("Duplicate building IDs in height batch")
    if target.exists():
        cached = _height_rows(target, set(heights.gebouw_id))
        _check_height_identity(heights, cached)
        columns = ["hoogte_m", "zoekafstand_m", "donor_aantal"]
        expected = heights.set_index("gebouw_id").loc[cached.gebouw_id, columns]
        if not np.array_equal(
            expected.to_numpy(dtype=float),
            cached[columns].to_numpy(dtype=float),
            equal_nan=True,
        ):
            raise ValueError("Conflicting cached building elevations")
        heights = heights[~heights.gebouw_id.isin(cached.gebouw_id)]
        if heights.empty:
            return 0
    heights.to_file(
        target,
        layer="gebouwen",
        driver="GPKG",
        index=False,
        mode="a" if target.exists() else "w",
    )
    with closing(sqlite3.connect(target)) as connection:
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS gebouw_id_lookup ON gebouwen (gebouw_id)"
        )
        connection.commit()
    return len(heights)


@dataclass(frozen=True, slots=True)
class _TileJob:
    tile: Path
    ahn_path: Path
    output: Path
    stage: Path
    config: DemConfig
    overwrite: bool
    owned_ids: set[int]
    height_inputs: dict[Path, set[int]]
    height_batch: Path | None


def _tile_building_heights(
    job: _TileJob, ahn: rasterio.io.DatasetReader, buffered: _AhnWindow | None
) -> pd.DataFrame:
    footprints = _building_footprints(job.tile)
    rows = []
    for path, ids in job.height_inputs.items():
        cached = _height_rows(path, ids)
        if set(cached.gebouw_id) != ids:
            raise ValueError(f"Building elevations missing from {path}")
        _check_height_identity(footprints, cached)
        rows.append(cached)
    if job.height_batch is not None:
        owned = calculate_building_elevations(
            footprints, job.owned_ids, ahn, job.config, buffered=buffered
        )
        write_geopackage_layer_atomically(
            owned, job.height_batch, layer_name="gebouwen"
        )
        rows.append(owned)
    if rows:
        return pd.concat(rows, ignore_index=True)
    return footprints.iloc[:0].assign(
        hoogte_m=pd.Series(dtype="float64"),
        zoekafstand_m=pd.Series(dtype="float64"),
        donor_aantal=pd.Series(dtype="int64"),
    )


def _build_tile_worker(job: _TileJob) -> _TileBuild:
    with (
        tile_logging(
            _tile_paths(job.output, job.tile).terrain.parent / "workflow.log",
            namespaces=("wswo_lagen",),
        ),
        rasterio.open(job.ahn_path) as ahn,
    ):
        return _build_tile(job, ahn)


def _prepare_heights(path: Path, batch_dir: Path, overwrite: bool) -> Path:
    """Open the complete or partial height store, replaying approved batches."""
    if overwrite or path.is_file():
        return path
    temporary = path.with_suffix(".tmp.gpkg")
    recovery = path.with_suffix(".resume.gpkg")
    if not temporary.exists() and recovery.is_file():
        temporary = recovery
    for batch in sorted(batch_dir.glob("*.gpkg")):
        if not batch.name.startswith("."):
            _append_heights(temporary, wgpd.read_file(batch, layer="gebouwen"))
    return temporary


def _plan_tile_group(
    tiles: list[Path],
    ahn_path: Path,
    height_store: Path,
    output: Path,
    stage: Path,
    config: DemConfig,
    overwrite: bool,
    complete_heights: bool,
    failed_owners: dict[int, Path],
) -> list[_TileJob]:
    owners = failed_owners.copy()
    jobs = []
    needs_empty_table = not height_store.is_file()
    for number, tile in enumerate(tiles):
        selected = _selected_buildings(tile, config.building_max_search_distance_m)
        cached = (
            set(_height_rows(height_store, selected, geometry=False).gebouw_id)
            if selected and height_store.is_file()
            else set()
        )
        if complete_heights and cached != selected:
            raise ValueError("Stored building elevations do not match selected IDs")
        dependencies = {height_store: cached} if cached else {}
        owned = set()
        for building_id in selected - cached:
            if building_id in owners:
                dependencies.setdefault(owners[building_id], set()).add(building_id)
            else:
                owned.add(building_id)
        # Keep a valid empty height table even in a run without buildings.
        batch = None
        if owned or needs_empty_table:
            batch = stage / f"{number}.gpkg"
            owners.update(dict.fromkeys(owned, batch))
            needs_empty_table = False
        jobs.append(
            _TileJob(
                tile,
                ahn_path,
                output,
                stage / str(number),
                config,
                overwrite,
                owned,
                dependencies,
                batch,
            )
        )
    return jobs


def _run_tile_group(
    jobs: list[_TileJob],
    height_store: Path,
    executor: ProcessPoolExecutor | None,
    workers: int,
    building_workers: int,
) -> tuple[dict[Path, _TileBuild], list[str]]:
    """Schedule only cores whose external floor levels are available."""
    waiting = jobs.copy()
    available = {height_store}
    active: dict[Future[_TileBuild], _TileJob] = {}
    completed = {}
    failures = []
    while waiting or active:
        owners_active = sum(bool(job.owned_ids) for job in active.values())
        for job in waiting.copy():
            if len(active) >= workers:
                break
            if (job.owned_ids and owners_active >= building_workers) or (
                job.height_inputs.keys() - available
            ):
                continue
            waiting.remove(job)
            if executor is not None:
                future = executor.submit(_build_tile_worker, job)
            else:
                future = Future()
                try:
                    future.set_result(_build_tile_worker(job))
                except Exception as error:
                    future.set_exception(error)
            active[future] = job
            owners_active += bool(job.owned_ids)
        if not active:
            for job in waiting:
                missing = sorted(
                    building_id
                    for batch, ids in job.height_inputs.items()
                    if batch not in available
                    for building_id in ids
                )
                failures.append(
                    f"{job.tile.parent.name}/{job.tile.name}: ontbrekende eigenaarhoogten "
                    f"voor {len(missing)} panden ({missing[:5]})"
                )
            break
        ready, _ = wait(active, return_when=FIRST_COMPLETED)
        for future in ready:
            job = active.pop(future)
            try:
                completed[job.tile] = future.result()
            except Exception as error:
                failures.append(f"{job.tile.parent.name}/{job.tile.name}: {error}")
                logger.exception("DEM-tegel %s mislukt", job.tile)
            # Atomic GeoPackage creation also leaves a valid batch if later
            # interpolation, writing or diagnostics of its owner core failed.
            if job.height_batch is not None and job.height_batch.is_file():
                available.add(job.height_batch)
    return completed, failures


def _file_stamp(path: Path) -> list[int] | None:
    if not path.is_file():
        return None
    stat = path.stat()
    return [stat.st_size, stat.st_mtime_ns]


def _remove_stage(stage: Path, output: Path) -> None:
    if stage.resolve().parent != output.resolve():
        raise ValueError(f"Invalid HydroDEM stage folder: {stage}")
    rmtree(stage)


def _publish_stage(stage: Path, output: Path, run_identity: str) -> None:
    """Resume verified replacements, including files moved before an interruption."""
    marker = json.loads((stage / "verified.json").read_text(encoding="utf-8"))
    if marker["version"] != 1 or marker["run"] != run_identity:
        raise ValueError(f"Invalid HydroDEM stage identity: {stage}")
    remaining = []
    for entry in marker["files"]:
        source = stage / entry["source"]
        target = output / entry["target"]
        if not (
            source.resolve().is_relative_to(stage.resolve())
            and target.resolve().is_relative_to(output.resolve())
        ):
            raise ValueError(f"Invalid HydroDEM stage path: {stage}")
        if _file_stamp(source) == entry["stamp"]:
            remaining.append((source, target))
            recorded = source
        elif _file_stamp(target) != entry["stamp"]:
            raise ValueError(f"Verified HydroDEM product missing or changed: {target}")
        else:
            recorded = target
        if "output_pair" in entry and (
            json.loads(recorded.read_text(encoding="utf-8"))["output_pair"]
            != entry["output_pair"]
        ):
            raise ValueError(f"Verified HydroDEM tile pair changed: {recorded}")
    for source, target in remaining:
        target.parent.mkdir(parents=True, exist_ok=True)
        replace_file(source, target)


def _approve_stage(
    stage: Path,
    output: Path,
    run_identity: str,
    publications: list[tuple[Path, Path]],
) -> None:
    # Preserve the exact publication order, including per-tile status files last.
    files = []
    for source, target in publications:
        stamp = _file_stamp(source)
        if stamp is None:
            raise FileNotFoundError(source)
        record: dict[str, object] = {
            "source": str(source.relative_to(stage)),
            "target": str(target.relative_to(output)),
            "stamp": stamp,
        }
        if source.name == "status.json":
            record["output_pair"] = json.loads(source.read_text(encoding="utf-8"))[
                "output_pair"
            ]
        files.append(record)
    _save_json(
        stage / "verified.json", {"version": 1, "run": run_identity, "files": files}
    )


def _building_status(
    height_store: Path,
    output: Path,
    done: int,
    total: int,
    workers: int,
    started: float,
    stage: str,
) -> None:
    count = 0
    if height_store.is_file():
        with closing(sqlite3.connect(height_store)) as connection:
            count = connection.execute("SELECT COUNT(*) FROM gebouwen").fetchone()[0]
    _save_json(
        output / "gebouwhoogten_status.json",
        {
            "stage": stage,
            "completed_tiles": done,
            "total_tiles": total,
            "completed_buildings": count,
            "active_batches": 0,
            "workers": workers,
            "elapsed_seconds": round(monotonic() - started, 1),
        },
    )
    logger.info(
        "Gebouwhoogten: %s gebouwen opgeslagen, %s/%s tegels", count, done, total
    )


def _build_tiles(
    tiles: list[Path],
    ahn_path: Path,
    height_path: Path,
    target_dir: Path,
    config: DemConfig,
    overwrite: bool,
    workers: int,
    building_workers: int,
) -> list[DemTilePaths]:
    """Build and verify bounded groups, keeping approved work on interruption."""
    worker_count = min(workers, len(tiles))
    owner_count = min(building_workers, worker_count)
    group_size = max(worker_count, AHN_CHECK_GROUP_SIZE)
    logger.info(
        "Processing %s DEM tiles with %s workers, including up to %s for new floor levels",
        len(tiles),
        worker_count,
        owner_count,
    )
    pool = (
        ProcessPoolExecutor(
            max_workers=worker_count,
            mp_context=get_context("spawn"),
            **executor_logging(),
        )
        if worker_count > 1
        else nullcontext()
    )
    run_identity = sha256(
        str(target_dir.resolve()).encode()
        + (target_dir / "dem_inputs.json").read_bytes()
        + (target_dir / "dem_coverage_inputs.json").read_bytes()
    ).hexdigest()
    for previous_stage in sorted(target_dir.glob(".t-*")):
        if (previous_stage / "verified.json").is_file():
            _publish_stage(previous_stage, target_dir, run_identity)
            _remove_stage(previous_stage, target_dir)

    batch_dir = target_dir / "gebouwhoogten_batches"
    batch_dir.mkdir(exist_ok=True)
    complete_heights = height_path.exists() and not overwrite
    paths: list[DemTilePaths] = []
    failures: list[str] = []
    failed_owners: dict[int, Path] = {}
    started = monotonic()
    with (
        TemporaryDirectory(dir=target_dir, prefix=".h-")
        if overwrite
        else nullcontext() as work,
        pool as executor,
        console_progress("DEM", len(tiles), "tegels") as progress,
    ):
        height_store = _prepare_heights(
            Path(work) / "h.gpkg" if work is not None else height_path,
            batch_dir,
            overwrite,
        )
        _building_status(
            height_store, target_dir, 0, len(tiles), owner_count, started, "running"
        )
        for start in range(0, len(tiles), group_size):
            group = tiles[start : start + group_size]
            stage = Path(mkdtemp(dir=target_dir, prefix=".t-"))
            published = False
            try:
                jobs = _plan_tile_group(
                    group,
                    ahn_path,
                    height_store,
                    target_dir,
                    stage,
                    config,
                    overwrite,
                    complete_heights,
                    failed_owners,
                )
                completed, errors = _run_tile_group(
                    jobs, height_store, executor, worker_count, owner_count
                )
                failures.extend(errors)

                batches = []
                for job in jobs:
                    if job.height_batch is None:
                        continue
                    if job.height_batch.is_file():
                        tile_id = _tile_paths(target_dir, job.tile).terrain.parent.name
                        batches.append(
                            (job.height_batch, batch_dir / f"{tile_id}.gpkg")
                        )
                    else:
                        failed_owners.update(
                            dict.fromkeys(job.owned_ids, job.height_batch)
                        )
                products = batches + [
                    pair
                    for tile in group
                    if tile in completed
                    for pair in completed[tile].publications()
                ]
                if products or errors:
                    verify_snapshot(ahn_path)
                if products:
                    _approve_stage(stage, target_dir, run_identity, products)
                    _publish_stage(stage, target_dir, run_identity)
                published = True
                # All batches and completed cores are durable before SQLite merging.
                for _, batch in batches:
                    _append_heights(
                        height_store, wgpd.read_file(batch, layer="gebouwen")
                    )
                for tile in group:
                    if tile in completed:
                        paths.append(completed[tile].paths)
                        progress.update()
                _building_status(
                    height_store,
                    target_dir,
                    len(paths),
                    len(tiles),
                    owner_count,
                    started,
                    "running",
                )
            finally:
                if published or not (stage / "verified.json").is_file():
                    _remove_stage(stage, target_dir)
        verify_snapshot(ahn_path)
        if failures:
            _building_status(
                height_store,
                target_dir,
                len(paths),
                len(tiles),
                owner_count,
                started,
                "failed",
            )
            raise RuntimeError("DEM-tegels mislukt: " + "; ".join(failures))
        if not complete_heights:
            wgpd.read_file(height_store, layer="gebouwen", where="1=0")
            replace_file(height_store, height_path)
        if overwrite:
            height_path.with_suffix(".tmp.gpkg").unlink(missing_ok=True)
        height_path.with_suffix(".resume.gpkg").unlink(missing_ok=True)
        _building_status(
            height_path,
            target_dir,
            len(paths),
            len(tiles),
            owner_count,
            started,
            "complete",
        )
    return paths


def _publish_elevation_style(
    target_dir: Path, previous: dict[str, object]
) -> dict[str, object]:
    """Publish the height COG and repair its presentation files independently."""
    style = configured_elevation_style()
    bounds = [style.minimum_m, style.maximum_m]
    mosaic = target_dir / "dem.gti.gpkg"
    cog = target_dir / "dem.tif"
    sidecar = target_dir / "dem.tif.aux.xml"
    if (
        previous.get("version") != ELEVATION_STYLE_VERSION
        or previous.get("bounds_m") != bounds
        or not cog.is_file()
        or previous.get("cog") != _file_identity(cog)
    ):
        rat = build_elevation_rat(style, exports.elevation_bounds_m(mosaic))
        create_cog_file(
            mosaic,
            cog,
            overwrite=True,
            overview_resampling="average",
            raster_attribute_table=rat,
        )
        write_rat_sidecar(cog, rat, preserve_metadata=False)
    elif not sidecar.is_file() or previous.get("sidecar") != _file_identity(sidecar):
        with (
            gdal.config_option("GDAL_PAM_ENABLED", "NO"),
            gdal.Open(str(cog)) as dataset,
        ):
            rat = dataset.GetRasterBand(1).GetDefaultRAT().Clone()
        write_rat_sidecar(cog, rat, preserve_metadata=False)
    write_elevation_qml(cog, style)
    return {
        "version": ELEVATION_STYLE_VERSION,
        "bounds_m": bounds,
        "cog": _file_identity(cog),
        "sidecar": _file_identity(sidecar),
    }


def _read_checkpoint(target_dir: Path) -> tuple[Path, dict] | None:
    """Read the full or base completion checkpoint of a DEM run, if any."""
    completion = target_dir / "dem_complete.json"
    checkpoint = (
        completion
        if completion.exists()
        else completion.with_name("dem_base_complete.json")
    )
    if not checkpoint.exists():
        return None
    previous = json.loads(checkpoint.read_text(encoding="utf-8"))
    if "height_style" not in previous:
        # Older checkpoints also listed the height COG with the base products.
        previous["products"] = [
            product
            for product in previous.get("products", [])
            if Path(product["path"]).name != "dem.tif"
        ]
    return checkpoint, previous


def _published_products(target_dir: Path, paths: list[DemTilePaths]) -> list[Path]:
    """List the published files whose identity the completion checkpoint records."""
    return [
        target_dir / "dem.gti.gpkg",
        target_dir / "dem_bron.gti.gpkg",
        target_dir / "dem_bron.tif",
        target_dir / "dem_bron.tif.aux.xml",
        target_dir / "nodata.gpkg",
        *(
            nap_label_path(tile)
            for group in paths
            for tile in (group.terrain, group.buildings)
        ),
    ]


def _same_mosaic(first: Path, second: Path) -> bool:
    """Compare grid, band metadata and all cells of two mosaics block by block."""
    with rasterio.open(first) as left, rasterio.open(second) as right:
        if (
            left.shape,
            left.transform,
            left.crs,
            left.dtypes,
            left.scales,
            left.offsets,
            left.units,
        ) != (
            right.shape,
            right.transform,
            right.crs,
            right.dtypes,
            right.scales,
            right.offsets,
            right.units,
        ) or not same_nodata(left.nodata, right.nodata):
            return False
        for _, window in left.block_windows(1):
            if not np.array_equal(
                left.read(1, window=window),
                right.read(1, window=window),
                equal_nan=True,
            ):
                return False
    return True


def _adopt_legacy_mosaics(
    target_dir: Path, paths: list[DemTilePaths], expected: dict[str, object]
) -> None:
    """Add GTI mosaics to a complete run from before #174 without recalculation.

    Applies only when the checkpoint still lists ``dem.vrt`` and
    ``dem_bron.vrt`` and ``expected`` (coverage, versions and tile identities)
    matches. Each new mosaic must equal its VRT cell by cell before it is
    published. The VRTs, tiles and COGs are left as they are, so the COGs are
    reused afterwards.
    """
    found = _read_checkpoint(target_dir)
    if found is None:
        return
    checkpoint, previous = found
    legacy = [
        target_dir / name
        for name in (
            "dem.vrt",
            "dem_bron.vrt",
            "dem_bron.tif",
            "dem_bron.tif.aux.xml",
            "nodata.gpkg",
        )
    ]
    if previous.get("products") != [_file_identity(path) for path in legacy] or any(
        previous.get(key) != value for key, value in expected.items()
    ):
        return
    logger.info("DEM: GTI-mozaïeken toevoegen aan bestaande VRT-run %s", target_dir)
    staged = {
        "dem": target_dir / "dem.publish.gti.gpkg",
        "dem_bron": target_dir / "dem_bron.publish.gti.gpkg",
    }
    try:
        _create_dem_gti(
            staged["dem"],
            terrain=[group.terrain for group in paths],
            buildings=[group.buildings for group in paths],
        )
        herkomst.publish_provenance_index(
            staged["dem_bron"], [group.provenance for group in paths]
        )
        for name, index in staged.items():
            if not _same_mosaic(index, target_dir / f"{name}.vrt"):
                raise ValueError(
                    f"{name}.gti.gpkg wijkt af van de bestaande {name}.vrt in "
                    f"{target_dir}; de VRT-publicatie blijft staan"
                )
        for name, index in staged.items():
            replace_file(index, target_dir / f"{name}.gti.gpkg")
    finally:
        for index in staged.values():
            index.unlink(missing_ok=True)
    previous["products"] = [
        _file_identity(path) for path in _published_products(target_dir, paths)
    ]
    _save_json(checkpoint, previous)


def _reuse_complete_products(
    target_dir: Path, scale: float, expected: dict[str, object]
) -> bool:
    """Reuse matching products and refresh missing or outdated height styles.

    ``expected`` holds the coverage, version, core and product identities that
    the completion checkpoint must match.
    """
    completion = target_dir / "dem_complete.json"
    base_completion = target_dir / "dem_base_complete.json"
    float_path = target_dir / "dem_float.tif"
    found = _read_checkpoint(target_dir)
    if found is None:
        return False
    _, previous = found
    if any(previous.get(key) != value for key, value in expected.items()):
        return False
    _validate_dem_metadata(target_dir / "dem.gti.gpkg", expected_scale=scale)
    style = _publish_elevation_style(target_dir, previous.get("height_style", {}))
    style_changed = previous.get("height_style") != style
    previous["height_style"] = style
    _validate_dem_metadata(target_dir / "dem.tif", expected_scale=scale)
    # Export-only upgrades leave existing tiles and integer products intact.
    if (
        previous.get("float_export") != _file_identity(float_path)
        or not float_path.is_file()
    ):
        _save_json(base_completion, previous)
        completion.unlink(missing_ok=True)
        create_float_dem(target_dir / "dem.tif", float_path)
        previous["float_export"] = _file_identity(float_path)
    else:
        exports.validate_float_dem(target_dir / "dem.tif", float_path)
    _validate_dem_metadata(float_path, expected_scale=1.0)
    write_elevation_qml(float_path)
    if style_changed or not completion.exists():
        _save_json(completion, previous)
    logger.info("Reusing complete DEM mosaics and COGs in %s", target_dir)
    return True


def _merge_diagnostics(
    paths: list[DemTilePaths], height_path: Path, crs, target: Path
) -> None:
    """Combine tile gaps with each unresolved building exactly once."""
    diagnostics = [
        wgpd.read_file(paths_for_tile.diagnostics, layer="nodata")
        for paths_for_tile in paths
    ]
    unresolved = wgpd.read_file(height_path, layer="gebouwen", where="hoogte_m IS NULL")
    unresolved["bron"] = "Gebouw"
    unresolved["categorie"] = "Gebouw"
    unresolved["reden"] = (
        "Geen oorspronkelijke AHN-donor binnen maximale gebouwzoekafstand"
    )
    diagnostics = [frame[frame.bron != "Gebouw"] for frame in diagnostics]
    diagnostics.append(unresolved.drop(columns="hoogte_m"))
    merged = gpd.GeoDataFrame(pd.concat(diagnostics, ignore_index=True), crs=crs)
    merged["zoekafstand_m"] = pd.to_numeric(merged.zoekafstand_m).astype("float64")
    for column in ("gebouw_id", "donor_aantal"):
        merged[column] = pd.to_numeric(merged[column]).astype("Int64")
    write_geopackage_layer_atomically(merged, target, layer_name="nodata")


def bouw_dem_tiles(
    target_dir: Path,
    *,
    ahn_vrt_path: Path,
    landuse_tiles: list[Path],
    config: DemConfig | None = None,
    overwrite: bool = False,
    workers: int | None = None,
    building_workers: int | None = None,
    landgebied_path: Path | None = None,
) -> Path:
    """Produce a DEM on exactly the supplied functional-land-use tile grid.

    Parameters
    ----------
    target_dir : pathlib.Path
        Dedicated output folder for a single writer. Matching completed tiles
        and floor levels are reused.
    ahn_vrt_path : pathlib.Path
        Terrain-model mosaic covering tile cores and the surrounding search area.
    landuse_tiles : list of pathlib.Path
        Land-use cores with matching bronnen, gebouw_ids and gebouwen companions.
        Complete prepared geometries are used for building sampling; only source
        code 10 determines building output cells. No BAG is read here.
    config : DemConfig, optional
        Buffer/percentile/interpolation settings; no landgebied restriction.
    overwrite : bool, optional
        Rebuild products within the same input/configuration identity. Changed
        inputs or settings require a new output directory.

    workers : int, optional
        Maximum concurrent core tiles; defaults to settings.dem_workers.
        Worker count may change on resume.
    building_workers : int, optional
        Maximum concurrent tiles that calculate new floor levels, also subject
        to the tile worker limit. Defaults to settings.dem_building_workers.
    landgebied_path : pathlib.Path, optional
        GeoPackage with the landgebied boundary for the final coverage check.
        NoData is reported separately outside it, in water cells (100, 228),
        and in other land use. NoData never blocks publication.
        This affects validation only; computed tiles and heights remain reusable.

    Returns
    -------
    pathlib.Path
        ``dem.tif`` COG with a continuous RAT, PAM and QGIS style, accompanied by
        the relocatable mosaics dem.gti.gpkg and dem_bron.gti.gpkg, dem_bron.tif
        with RAT sidecar, nodata.gpkg, persistent gebouwhoogten.gpkg and
        core-only rasters. Each height tile has a ``.nap.vrt`` label that
        assigns RD + NAP without changing the tile.
        ``dem_float.tif`` contains decoded Float32 heights in metres.
        Published DEMs declare unit ``m`` and NAP as the vertical CRS
        (EPSG:7415 for the default RD grid). Stored dtype, scale, offset and
        NoData are retained: standard Int16 input uses scale 0.01, offset 0.
        Older mosaics are republished with this metadata, reusing valid tiles.
        A complete run with VRT mosaics gets GTI mosaics on resume; its VRTs,
        tiles and COGs stay unchanged.
        Failed building estimates retain the underlying terrain.

    Raises
    ------
    ValueError
        If inputs/configuration changed or grids disagree. Remaining NoData
        is recorded in diagnostics and does not prevent publication.
    """
    config = config or DemConfig()
    workers = resolve_workers(workers, settings.dem_workers)
    building_workers = resolve_workers(building_workers, settings.dem_building_workers)
    target_dir = Path(target_dir)
    if not landuse_tiles or len(
        {_tile_paths(target_dir, path).terrain for path in landuse_tiles}
    ) != len(landuse_tiles):
        raise ValueError("Provide a nonempty list of spatially distinct land-use tiles")
    target_dir.mkdir(parents=True, exist_ok=True)
    ahn_vrt_path = prepare_explicit_ahn(
        ahn_vrt_path, target_dir / "input" / "gemigreerd"
    )
    inputs = [verify_snapshot(ahn_vrt_path)]
    for tile in landuse_tiles:
        inputs.extend([tile, source_path(tile), *building_paths(tile)])
    identity = {
        "version": VERSION,
        "config": asdict(config),
        "inputs": [_file_identity(path) for path in inputs],
    }
    # JSON normalizes tuple-valued configuration before comparing on resume.
    identity = json.loads(json.dumps(identity))
    manifest = target_dir / "dem_inputs.json"
    if (
        manifest.exists()
        and json.loads(manifest.read_text(encoding="utf-8")) != identity
    ):
        raise ValueError(
            "DEM inputs/configuration changed; choose a new production folder"
        )
    _save_json(manifest, identity)
    if landgebied_path is not None and not Path(landgebied_path).is_file():
        raise FileNotFoundError(landgebied_path)
    coverage_identity = {
        "version": 1,
        "landgebied": _file_identity(Path(landgebied_path))
        if landgebied_path is not None
        else None,
        "water_codes": list(WATER_CODES),
    }
    coverage_manifest = target_dir / "dem_coverage_inputs.json"
    if (
        coverage_manifest.exists()
        and json.loads(coverage_manifest.read_text(encoding="utf-8"))
        != coverage_identity
    ):
        raise ValueError("DEM coverage inputs changed; choose a new production folder")
    _save_json(coverage_manifest, coverage_identity)
    with rasterio.open(ahn_vrt_path) as ahn:
        for tile in landuse_tiles:
            with rasterio.open(tile) as reference:
                _validate_grid(ahn, reference)
        height_path = target_dir / "gebouwhoogten.gpkg"
        paths = _build_tiles(
            landuse_tiles,
            ahn_vrt_path,
            height_path,
            target_dir,
            config,
            overwrite,
            workers,
            building_workers,
        )
        completion = target_dir / "dem_complete.json"
        core_identity = [
            _file_identity(path) for group in paths for path in group.files
        ]
        products = _published_products(target_dir, paths)
        float_path = target_dir / "dem_float.tif"
        base_completion = target_dir / "dem_base_complete.json"
        expected: dict[str, object] = {
            "coverage": coverage_identity,
            "metadata_version": METADATA_VERSION,
            "diagnostics_version": DIAGNOSTICS_VERSION,
            "cores": core_identity,
        }
        if not overwrite:
            _adopt_legacy_mosaics(target_dir, paths, expected)
        expected["products"] = [_file_identity(path) for path in products]
        if not overwrite and _reuse_complete_products(
            target_dir, ahn.scales[0], expected
        ):
            verify_snapshot(ahn_vrt_path)
            herkomst.archive_legacy_products(target_dir)
            return target_dir / "dem.tif"
        completion.unlink(missing_ok=True)
        base_completion.unlink(missing_ok=True)
        logger.info("DEM: diagnostiek uit %s tegels samenvoegen", len(paths))
        _merge_diagnostics(paths, height_path, ahn.crs, target_dir / "nodata.gpkg")
    counts = _check_coverage(paths, landuse_tiles, landgebied_path)
    _save_json(target_dir / "dem_coverage.json", asdict(counts))
    logger.info("DEM: GTI-mozaïeken en COG-eindbestanden samenstellen")
    _create_dem_gti(
        target_dir / "dem.gti.gpkg",
        terrain=[p.terrain for p in paths],
        buildings=[p.buildings for p in paths],
    )
    herkomst.publish_provenance(target_dir, [p.provenance for p in paths])
    dem_cog = target_dir / "dem.tif"
    height_style = _publish_elevation_style(target_dir, {})
    _validate_dem_metadata(dem_cog)
    base_identity = {
        "coverage": coverage_identity,
        "metadata_version": METADATA_VERSION,
        "diagnostics_version": DIAGNOSTICS_VERSION,
        "cores": core_identity,
        "products": [_file_identity(path) for path in products],
        "height_style": height_style,
    }
    _save_json(base_completion, base_identity)
    create_float_dem(dem_cog, float_path)
    write_elevation_qml(float_path)
    verify_snapshot(ahn_vrt_path)
    _save_json(completion, base_identity | {"float_export": _file_identity(float_path)})
    herkomst.archive_legacy_products(target_dir)
    logger.info("DEM production complete: %s", dem_cog)
    return dem_cog
