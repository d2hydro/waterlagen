"""Explicit public burn sources, with provenance and coverage-aware reuse."""

import json
import tempfile
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path

import pyogrio
from pyproj import Transformer
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry

from waterlagen._crs import format_crs, same_crs
from waterlagen._downloads import _temporary_path, validate_geopackage
from waterlagen._filesystem import replace_file
from waterlagen._production import _file_identity
from waterlagen._sources import SourcePreparation
from waterlagen.areas import ProductionArea, area_name
from waterlagen.bgt.download import (
    DEFAULT_PREDEFINED_ARCHIVE,
    _convert_bgt_zip_to_geopackage,
    _download_validated_zip_archive,
    poll_downloadstatus,
    request_download,
)
from waterlagen.bgt.duikers import prepare_bgt_culverts
from waterlagen.bgt.prepare import prepare_surface_layer
from waterlagen.datastore import DataStore
from waterlagen.logger import get_logger
from waterlagen.osm_waterlopen import (
    WATERWAY_LAYERS,
    download_osm_culverts,
    download_osm_waterlopen,
)
from waterlagen.settings import settings
from waterlagen.top10nl import download_top10nl
from waterlagen.top10nl.download import TOP10NL_FILENAME

from ._public_brand_sources import PUBLIC_BRAND_SOURCES
from .config import Brandlaag, BrandlagenConfig

logger = get_logger(__name__)
POLICY = "public_brand_sources_v1"


@dataclass(frozen=True)
class PreparedBrandSources:
    """Resolved source paths and provenance files for the existing run metadata."""

    config: BrandlagenConfig
    inputs: dict[str, Path]


def _manifest(path: Path) -> Path:
    if path.suffix == ".zip":
        manifest = path.with_name(path.name + ".brandbron.json")
        legacy = path.with_suffix(".brandbron.json")
        if not manifest.exists() and _read_json(legacy).get("dataset", "").endswith(
            "_archive"
        ):
            return legacy
        return manifest
    return path.with_suffix(".brandbron.json")


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _identity(path: Path) -> dict:
    return {
        "file": _file_identity(path),
        "wal": _file_identity(Path(str(path) + "-wal")),
    }


def _layer_exists(path: Path, layer: str) -> bool:
    try:
        info = pyogrio.read_info(path, layer=layer)
        return info["crs"] is not None
    except (OSError, ValueError, RuntimeError):
        return False


def _owned(path: Path, dataset: str) -> bool:
    meta = _read_json(_manifest(path))
    return bool(
        path.is_file()
        and meta.get("dataset") == dataset
        and meta.get("output") == _identity(path)
    )


def _matching_coverage(path: Path, dataset: str, bounds: tuple | None) -> bool:
    if not _owned(path, dataset):
        return False
    meta = _read_json(_manifest(path))
    if meta.get("policy") != POLICY:
        return False
    upstream_sources = meta.get("sources", {})
    if not isinstance(upstream_sources, dict):
        return False
    for name, identity in upstream_sources.items():
        upstream = Path(name)
        if upstream.exists() and _identity(upstream) != identity:
            return False
    if meta.get("coverage") == "national":
        return True
    if bounds is None:
        return False
    try:
        return same_crs(meta["crs"], settings.crs) and box(*meta["coverage"]).covers(
            box(*bounds)
        )
    except (KeyError, TypeError, ValueError):
        return False


def _reusable(path: Path, dataset: str, layer: str, bounds: tuple | None) -> bool:
    return _matching_coverage(path, dataset, bounds) and _layer_exists(path, layer)


def _save_manifest(
    path: Path, dataset: str, bounds: tuple | None, sources: tuple[Path, ...] = ()
) -> None:
    metadata = {
        "policy": POLICY,
        "dataset": dataset,
        "output": _identity(path),
        "coverage": list(bounds) if bounds is not None else "national",
        "crs": format_crs(settings.crs),
        "sources": {str(p.resolve()): _identity(p) for p in sources},
    }
    manifest = _manifest(path)
    temporary = _temporary_path(manifest, suffix=".json")
    try:
        temporary.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        replace_file(temporary, manifest)
    finally:
        temporary.unlink(missing_ok=True)


def _destination(requested: Path, fallback: Path, dataset: str) -> Path:
    if not requested.exists() or _owned(requested, dataset):
        return requested
    logger.info(
        "Herkomst niet aantoonbaar; behoud eigen bestand %s en gebruik broncache %s",
        requested,
        fallback,
    )
    if fallback.exists() and not _owned(fallback, dataset):
        raise ValueError(
            f"Broncache {fallback} is gewijzigd of heeft geen herkomstmetadata; kies een ander pad"
        )
    return fallback


def _require_preparation(
    path: Path, preparation: SourcePreparation, reuse_only: bool, *, download: bool
) -> None:
    if reuse_only:
        raise ValueError(
            f"Openbare brandbron ontbreekt of is gewijzigd: {path}. Kies een nieuwe --run-id."
        )
    if download and preparation.offline:
        raise FileNotFoundError(
            f"Openbare brandbron ontbreekt of heeft onvoldoende dekking: {path}; offline actief"
        )


def _archive(
    store: DataStore,
    preparation: SourcePreparation,
    feature_type: str,
    bounds: tuple,
    scope: str | None = None,
) -> Path:
    legacy = store.bgt_dir / "brandlagen" / "gebied" / f"bgt_{feature_type}.zip"
    path = legacy if scope is None else store.bgt_dir / scope / legacy.name
    dataset = f"bgt_{feature_type}_archive"
    refreshed = preparation.refresh and path not in preparation.prepared
    if not refreshed and _matching_coverage(path, dataset, bounds):
        logger.info("Gebiedsgerichte BGT-bron hergebruiken: %s", path)
        return path
    # Keep proven national archives usable, but acquire missing data by area.
    for national in (
        store.bgt_dir / DEFAULT_PREDEFINED_ARCHIVE,
        store.bgt_dir / "brandlagen" / DEFAULT_PREDEFINED_ARCHIVE,
    ):
        if not preparation.refresh and _matching_coverage(
            national, "bgt_archive", None
        ):
            logger.info("Bestaande landelijke BGT-bron hergebruiken: %s", national)
            return national
    if not preparation.refresh and _matching_coverage(legacy, dataset, bounds):
        logger.info("Bestaande gebiedsgerichte BGT-bron hergebruiken: %s", legacy)
        return legacy
    if path.exists() and not _owned(path, dataset):
        raise ValueError(
            f"Onbekend of gewijzigd bestand in beheerde BGT-broncache: {path}"
        )
    _require_preparation(path, preparation, False, download=True)
    # The existing custom API expects RD coordinates, regardless of project CRS.
    selection = box(*bounds)
    if not same_crs(settings.crs, "EPSG:28992"):
        transformer = Transformer.from_crs(settings.crs, "EPSG:28992", always_xy=True)
        xmin, ymin, xmax, ymax = bounds
        selection = box(
            *transformer.transform_bounds(xmin, ymin, xmax, ymax, densify_pts=101)
        )
    logger.info(
        "BGT-%s ophalen voor rekengebied inclusief buffers %s", feature_type, bounds
    )
    request_id = request_download((feature_type,), selection)
    download_url = poll_downloadstatus(request_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    _download_validated_zip_archive(
        url=download_url,
        archive_path=path,
        description=f"BGT-{feature_type} voor rekengebied",
        chunk_size=1024 * 1024,
        timeout=300,
        progress=False,
    )
    _save_manifest(path, dataset, bounds)
    preparation.prepared.add(path)
    return path


def _explicit_bgt_file(
    path: Path, layer: str, bounds: tuple, *, allow_empty_selection: bool = False
) -> Path:
    """Use a chosen BGT GeoPackage as is; it needs no cache manifest.

    Warn when the feature extent does not cover the selection. Sparse layers
    such as culverts can legitimately have no features in the selection.
    """
    if not path.is_file():
        raise FileNotFoundError(f"BGT-bestand ontbreekt: {path}")
    if not _layer_exists(path, layer):
        raise ValueError(f"Laag {layer} ontbreekt in {path}")
    info = pyogrio.read_info(path, layer=layer, force_total_bounds=True)
    if not same_crs(info["crs"], settings.crs):
        raise ValueError(f"Laag {layer} in {path} gebruikt niet het project-CRS")
    extent = box(*info["total_bounds"]) if info["total_bounds"] else None
    selection = box(*bounds)
    if not allow_empty_selection and (
        extent is None or not extent.intersects(selection) or extent.touches(selection)
    ):
        raise ValueError(f"Laag {layer} in {path} dekt het rekengebied niet")
    if extent is None or not extent.covers(selection):
        logger.warning(
            "Controleer de dekking van laag %s in %s voor %s. "
            "De objecten beslaan niet het hele rekengebied; er kunnen objecten ontbreken.",
            layer,
            path,
            bounds,
        )
    logger.info("Gekozen BGT-bestand gebruiken: %s", path)
    return path


def _prepared_source(
    layer: Brandlaag,
    store: DataStore,
    preparation: SourcePreparation,
    reuse_only: bool,
    bounds: tuple,
    scope: str | None = None,
) -> Path:
    dataset = "top10nl" if layer.openbare_bron == "top10nl" else layer.layer_name
    if dataset == "top10nl" and store.top10nl_file:
        if not store.top10nl_file.is_file():
            raise FileNotFoundError(f"TOP10NL-bestand ontbreekt: {store.top10nl_file}")
        if not _layer_exists(store.top10nl_file, layer.layer_name):
            raise ValueError(
                f"Laag {layer.layer_name} ontbreekt in {store.top10nl_file}"
            )
        return store.top10nl_file
    if dataset != "top10nl" and store.bgt_file:
        return _explicit_bgt_file(store.bgt_file, layer.layer_name, bounds)
    fallback = (
        store.source_folder("brandlagen")
        / dataset
        / (TOP10NL_FILENAME if dataset == "top10nl" else f"{dataset}.gpkg")
    )
    standard = (
        store.top10nl_dir / TOP10NL_FILENAME
        if dataset == "top10nl"
        else store.source_file("bgt", "bgt.gpkg")
    )
    coverage = None if dataset == "top10nl" else bounds
    target = layer.required_path
    if scope is not None:
        if dataset == "top10nl":
            target = standard
        else:
            target = store.bgt_dir / scope / layer.public_source.filename
    candidates = [target, layer.required_path, standard, fallback]
    candidates.append(store.source_folder("brandlagen") / "bgt" / f"{dataset}.gpkg")
    if scope is not None:
        candidates.append(store.bgt_dir / scope / f"{dataset}.gpkg")
    if reuse_only:
        candidates.insert(0, layer.required_path)
    if dataset == "top10nl":
        candidates.append(store.top10nl_dir / "openbaar" / TOP10NL_FILENAME)
    for candidate in dict.fromkeys(candidates):
        refreshed = preparation.refresh and candidate not in preparation.prepared
        if not refreshed and _reusable(candidate, dataset, layer.layer_name, coverage):
            logger.info("Openbare brandbron hergebruiken: %s", candidate)
            return candidate
    if scope is not None:
        fallback = target
        if dataset == "top10nl":
            fallback = store.top10nl_dir / "openbaar" / TOP10NL_FILENAME
    target = _destination(target, fallback, dataset)
    _require_preparation(target, preparation, reuse_only, download=dataset == "top10nl")
    target.parent.mkdir(parents=True, exist_ok=True)
    if dataset == "top10nl":
        logger.info("Landelijke TOP10NL-download nodig: %s", target)
        with tempfile.TemporaryDirectory(
            prefix=".top10nl_", dir=target.parent
        ) as folder:
            temporary = download_top10nl(download_dir=Path(folder), overwrite=True)
            if not _layer_exists(temporary, layer.layer_name):
                raise ValueError(
                    f"TOP10NL bevat geen bruikbare laag {layer.layer_name}"
                )
            replace_file(temporary, target)
        upstream: tuple[Path, ...] = ()
    else:
        feature_type = layer.layer_name.removeprefix("bgt_")
        archive = _archive(store, preparation, feature_type, bounds, scope)
        if _read_json(_manifest(archive)).get("coverage") == "national":
            coverage = None
        logger.info("BGT-laag %s voorbereiden uit %s", layer.layer_name, archive)
        with tempfile.TemporaryDirectory(
            prefix=f".{layer.layer_name}_", dir=target.parent
        ) as folder:
            surface = prepare_surface_layer(archive, Path(folder), feature_type)
            if surface is None:
                raise ValueError(
                    f"BGT bevat geen actuele vlakken voor {layer.layer_name}"
                )
            replace_file(surface, target)
        upstream = (archive,)
    _save_manifest(target, dataset, coverage, upstream)
    preparation.prepared.add(target)
    return target


def _explicit_bgt_culverts(
    store: DataStore,
    source: Path,
    bounds: tuple,
    preparation: SourcePreparation,
    reuse_only: bool,
) -> Path:
    """Prepare culverts from the selected BGT file and retain its provenance."""
    source = _explicit_bgt_file(
        source, "bgt_kunstwerkdeel", bounds, allow_empty_selection=True
    )
    identity = json.dumps([_identity(source), bounds], sort_keys=True)
    cache_key = sha256(identity.encode()).hexdigest()
    target = (
        store.processed_data_dir
        / "brandlagen"
        / "eigen"
        / cache_key
        / "bgt_duikers.gpkg"
    )
    if not _reusable(target, "bgt_duiker", "bgt_duiker", bounds):
        _require_preparation(target, preparation, reuse_only, download=False)
        prepare_bgt_culverts(source, target, box(*bounds))
        _save_manifest(target, "bgt_duiker", bounds, (source,))
    return target


def _bgt_culverts(
    layer: Brandlaag,
    store: DataStore,
    selection: BaseGeometry,
    preparation: SourcePreparation,
    reuse_only: bool,
    scope: str | None = None,
) -> Path:
    dataset = "bgt_duiker"
    fallback = store.processed_data_dir / "brandlagen" / "openbaar" / "bgt_duikers.gpkg"
    bounds = selection.bounds
    if store.bgt_file is not None:
        return _explicit_bgt_culverts(
            store, store.bgt_file, bounds, preparation, reuse_only
        )
    target = layer.required_path
    if scope is not None:
        target = store.bgt_dir / scope / "bgt_duikers.gpkg"
    candidates = [target, layer.required_path, fallback]
    candidates.append(store.source_folder("brandlagen") / "bgt" / "bgt_duikers.gpkg")
    if scope is not None:
        candidates.append(store.processed_data_dir / "bgt" / scope / "bgt_duikers.gpkg")
    if reuse_only:
        candidates.insert(0, layer.required_path)
    for candidate in dict.fromkeys(candidates):
        refreshed = preparation.refresh and candidate not in preparation.prepared
        if not refreshed and _reusable(candidate, dataset, layer.layer_name, bounds):
            logger.info("BGT-duikerselectie hergebruiken: %s", candidate)
            return candidate
    if scope is not None:
        fallback = target
    target = _destination(target, fallback, dataset)
    _require_preparation(target, preparation, reuse_only, download=False)
    legacy_raw = store.bgt_dir / "brandlagen" / "bgt_kunstwerkdeel.gpkg"
    raw = legacy_raw if scope is None else store.bgt_dir / scope / legacy_raw.name
    if (
        not preparation.refresh
        and not _reusable(raw, "bgt_kunstwerkdeel", "bgt_kunstwerkdeel", bounds)
        and _reusable(legacy_raw, "bgt_kunstwerkdeel", "bgt_kunstwerkdeel", bounds)
    ):
        raw = legacy_raw
    if raw.exists() and not _owned(raw, "bgt_kunstwerkdeel"):
        raise ValueError(
            f"Onbekend of gewijzigd bestand in beheerde BGT-broncache: {raw}"
        )
    refresh_raw = preparation.refresh and raw not in preparation.prepared
    if refresh_raw or not _reusable(
        raw, "bgt_kunstwerkdeel", "bgt_kunstwerkdeel", bounds
    ):
        archive = _archive(store, preparation, "kunstwerkdeel", bounds, scope)
        if refresh_raw or not _reusable(
            raw, "bgt_kunstwerkdeel", "bgt_kunstwerkdeel", bounds
        ):
            raw.parent.mkdir(parents=True, exist_ok=True)
            logger.info(
                "BGT-kunstwerkdelen voorbereiden met behoud van lijnen en vlakken"
            )
            _convert_bgt_zip_to_geopackage(
                archive, raw, ["kunstwerkdeel"], expected_crs="EPSG:28992"
            )
            coverage = (
                None
                if _read_json(_manifest(archive)).get("coverage") == "national"
                else bounds
            )
            _save_manifest(raw, "bgt_kunstwerkdeel", coverage, (archive,))
        preparation.prepared.add(raw)
    else:
        archive = Path(next(iter(_read_json(_manifest(raw))["sources"])))
    prepare_bgt_culverts(raw, target, box(*bounds))
    _save_manifest(target, dataset, bounds, (raw, archive))
    preparation.prepared.add(target)
    return target


def prepare_bgt_signal_source(
    store: DataStore,
    selection: BaseGeometry,
    preparation: SourcePreparation,
    *,
    reuse_only: bool = False,
    area: ProductionArea | None = None,
    existing_path: Path | None = None,
) -> Path:
    """Prepare all BGT culverts for inspection without adding a burn layer.

    Parameters
    ----------
    store : DataStore
        Shared source and preparation caches.
    selection : BaseGeometry
        Required coverage in the configured project CRS.
    preparation : SourcePreparation
        Offline and refresh policy, shared with optional BGT burn sources.
    reuse_only : bool, optional
        Require a compatible existing source for resume or overwrite.
    area : ProductionArea, optional
        Store new sources by production area. Existing compatible sources are
        reused in place. Without this argument, retain the legacy cache paths.
    existing_path : Path, optional
        Source recorded by an existing run. Reuse this exact file or fail.

    Returns
    -------
    Path
        Prepared ``bgt_duiker`` layer retaining original lines and polygons.
    """
    if existing_path is not None:
        if not _reusable(existing_path, "bgt_duiker", "bgt_duiker", selection.bounds):
            raise ValueError(
                "BGT-duikerbron van bestaande run ontbreekt of is gewijzigd"
            )
        return existing_path
    scope = area_name(area) if area is not None else None
    layer = Brandlaag(
        store.bgt_dir / (scope or "brandlagen") / "bgt_duikers.gpkg",
        bron="bgt_duikers",
    )
    return _bgt_culverts(layer, store, selection, preparation, reuse_only, scope)


def _osm_reusable(path: Path, layer: str, bounds: tuple) -> bool:
    metadata = _read_json(path.with_suffix(".json"))
    selection = metadata.get("selection", {})
    if not isinstance(selection, dict):
        return False
    policy = (
        "culverts_v1"
        if layer == "osm_culvert"
        else f"open_{layer.removeprefix('osm_')}_v1"
    )
    try:
        return bool(
            path.is_file()
            and metadata.get("output") == _file_identity(path)
            and not Path(str(path) + "-wal").exists()
            and selection.get("policy") == policy
            and same_crs(selection["crs"], settings.crs)
            and box(*selection["bounds"]).covers(box(*bounds))
            and _layer_exists(path, layer)
        )
    except (KeyError, TypeError, ValueError):
        return False


def _osm(
    layer: Brandlaag,
    store: DataStore,
    bounds: tuple,
    preparation: SourcePreparation,
    reuse_only: bool,
    scope: str | None = None,
) -> Path:
    standard = store.source_folder("osm") / (
        "osm_culverts.gpkg"
        if layer.layer_name == "osm_culvert"
        else f"{layer.layer_name}.gpkg"
    )
    fallback = standard.parent / "brandlagen" / standard.name
    target = layer.required_path
    if scope is not None:
        target = standard.parent / scope / standard.name
    candidates = [target, layer.required_path, standard, fallback]
    if reuse_only:
        candidates.insert(0, layer.required_path)
    for candidate in dict.fromkeys(candidates):
        refreshed = preparation.refresh and candidate not in preparation.prepared
        if not refreshed and _osm_reusable(candidate, layer.layer_name, bounds):
            logger.info(
                "OSM-brandbron hergebruiken, dekking inclusief buffers: %s", candidate
            )
            return candidate
    # Only replace an output whose native download metadata still matches.
    if scope is not None:
        fallback = target
    if target.exists():
        meta = _read_json(target.with_suffix(".json"))
        own_bounds = meta.get("selection", {}).get("bounds")
        if not own_bounds or not _osm_reusable(
            target, layer.layer_name, tuple(own_bounds)
        ):
            target = fallback
    if target.exists():
        own_bounds = (
            _read_json(target.with_suffix(".json")).get("selection", {}).get("bounds")
        )
        if not own_bounds or not _osm_reusable(
            target, layer.layer_name, tuple(own_bounds)
        ):
            raise ValueError(
                f"Bestaand OSM-bestand heeft geen geldige herkomstmetadata: {target}"
            )
    _require_preparation(target, preparation, reuse_only, download=True)
    logger.info(
        "OSM-brandbron ophalen voor rekengebied inclusief buffers %s: %s",
        bounds,
        layer.layer_name,
    )
    if layer.layer_name == "osm_culvert":
        download_osm_culverts(
            bounds, target_path=target, data_store=store, overwrite=True
        )
    else:
        waterway = next(
            key for key, name in WATERWAY_LAYERS.items() if name == layer.layer_name
        )
        download_osm_waterlopen(
            bounds,
            waterway=waterway,
            target_path=target,
            data_store=store,
            overwrite=True,
        )
    if not _osm_reusable(target, layer.layer_name, bounds):
        raise ValueError(
            f"OSM-download mist geldige laag of dekkingsmetadata: {target}"
        )
    preparation.prepared.add(target)
    return target


def prepare_brand_sources(
    config: BrandlagenConfig,
    store: DataStore,
    selection: BaseGeometry,
    preparation: SourcePreparation,
    *,
    reuse_only: bool = False,
    area: ProductionArea | None = None,
) -> PreparedBrandSources:
    """Resolve only explicitly requested public layers before calculating a run.

    Local entries are never downloaded or replaced. Unverified existing public
    paths are left intact; a managed cache is used instead. Resume/overwrite
    only resolve existing compatible sources and never regenerate them.

    Parameters
    ----------
    config : BrandlagenConfig
        Requested layers, retaining local paths, defaults and object overrides.
    store : DataStore
        Shared source and preparation caches.
    selection : BaseGeometry
        Union of calculation tiles including buffers, in ``settings.crs``.
    preparation : SourcePreparation
        Offline and refresh policy. Refresh must not be combined with offline
        or reuse-only operation.
    reuse_only : bool, optional
        Require existing compatible sources for resume or overwrite.
    area : ProductionArea, optional
        Store new BGT and OSM sources by production area and TOP10NL in its
        source directory. Existing compatible files are reused in place.
        Without this argument, retain explicit paths and legacy cache locations.

    Returns
    -------
    PreparedBrandSources
        Resolved configuration and provenance files to record with the run.
    """
    if preparation.refresh and (preparation.offline or reuse_only):
        raise ValueError(
            "Bronnen vernieuwen vereist een nieuwe run zonder offline of hervatten"
        )
    scope = area_name(area) if area is not None else None
    resolved_layers = []
    for layer in config.lagen:
        if layer.bron is not None and layer.path is None:
            specification = PUBLIC_BRAND_SOURCES[layer.bron]
            directory = store.source_folder(specification.provider)
            if specification.provider != "top10nl":
                directory = directory / (scope or "brandlagen")
            layer = replace(layer, path=directory / specification.filename)
        resolved_layers.append(layer)
    config = replace(config, lagen=tuple(resolved_layers))
    for layer in config.lagen:
        if layer.openbare_bron is None and not layer.required_path.is_file():
            raise FileNotFoundError(
                f"Eigen lokale brandlaag ontbreekt: {layer.path} ({layer.layer}); geen download ingesteld"
            )
    layers = []
    inputs = {}
    resolved: dict[tuple[str, Path, str], Path] = {}
    for index, layer in enumerate(config.lagen):
        if layer.openbare_bron is None:
            layers.append(layer)
            continue
        key = (layer.openbare_bron, layer.required_path, layer.layer_name)
        if key in resolved:
            target = resolved[key]
        elif layer.openbare_bron == "osm":
            target = _osm(
                layer, store, selection.bounds, preparation, reuse_only, scope
            )
        elif layer.layer == "bgt_duiker":
            target = _bgt_culverts(
                layer, store, selection, preparation, reuse_only, scope
            )
        else:
            target = _prepared_source(
                layer, store, preparation, reuse_only, selection.bounds, scope
            )
        resolved[key] = target
        validate_geopackage(target)
        layers.append(replace(layer, path=target))
        manifest = (
            target.with_suffix(".json")
            if layer.openbare_bron == "osm"
            else _manifest(target)
        )
        inputs[f"brandbron_{index}_metadata"] = manifest
    return PreparedBrandSources(replace(config, lagen=tuple(layers)), inputs)
