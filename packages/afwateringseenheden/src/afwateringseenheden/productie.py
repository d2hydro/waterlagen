"""Complete afwateringseenheden production for a shared input area."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Literal, cast

from shapely.ops import unary_union
from waterlagen._geopackage import write_geopackage_layer_atomically
from waterlagen._geopandas import read_file
from waterlagen._production import (
    _file_identity,
    production_run,
    validate_run_target,
)
from waterlagen._sources import SourcePreparation, source_options
from waterlagen.administratieve_gebieden import DEFAULT_BESTUURLIJKE_GEBIEDEN_YEAR
from waterlagen.ahn.dekking import AHNVersion
from waterlagen.ahn.gti import verify_snapshot
from waterlagen.ahn.productie import LATEST_AHN, prepare_ahn
from waterlagen.areas import (
    Area,
    ProductionArea,
    area_authority_codes,
    area_name,
    ensure_land_boundary,
    resolve_area,
    resolve_workers,
)
from waterlagen.datastore import DataStore
from waterlagen.hydamo import HYDAMO_URL, download_hydamo
from waterlagen.logger import get_logger
from waterlagen.rijkswateren.download import RIJKSWATEREN_URL, download_rijkswateren
from waterlagen.settings import settings

from afwateringseenheden import (
    calculate_afwateringseenheden_tiles,
    prepare_watersysteem,
    write_watersysteem,
)
from afwateringseenheden.brand_sources import (
    _manifest,
    bgt_kunstwerkdeel_source,
    prepare_bgt_signal_source,
    prepare_brand_sources,
)
from afwateringseenheden.brandlagen import (
    _brand_identity,
    _prepare_brandlagen,
)
from afwateringseenheden.config import DEFAULT_TILE_SIZE_M, BrandlagenConfig
from afwateringseenheden.pcraster import require_pcraster
from afwateringseenheden.raster import _grid_for_square
from afwateringseenheden.sources import (
    CONNECTION_POLICY,
    SOURCE_POLICY,
    read_watersysteem_sources,
    validate_authority_options,
)
from afwateringseenheden.tiles import (
    _calculation_geometry,
    _tiles_for_gebied,
)

from ._coverage import _land_area
from ._resampling import _validate_dem_resampling
from .brandlagen import _empty_brandlagen
from .brandlagen_overzicht import _write_brandlagen_overzicht
from .complexen import COMPLEX_POLICY, validate_complex_length
from .duikers import CULVERT_POLICY, _culvert_code_map, _validate_culvert_options
from .endpoint_gaps import PRIMARY_ENDPOINT_GAP_M, validate_snapafstand
from .extra_goals import EXTRA_GOALS, read_extra_goals
from .model import MODEL_FILENAME
from .runmaker_draft import is_runmaker_draft, validate_runmaker_revision
from .signalen import BGT_SOURCE, write_duiker_signaalkaart
from .waternet import WATERNET_POLICY, prepare_waternet
from .workflow import (
    CALCULATION_NETWORK,
    _publish_watersysteem,
    _write_unlinked_structures,
)

logger = get_logger(__name__)
_DEFAULT_TILE_BUFFER_M = 2000
_CLASSIFICATION_DEPRECATION = (
    "Inlaten, doorlaten en uitlaten veranderen de afwateringseenheden niet en "
    "worden niet meer bij de basisrun opgegeven. Geef ze op bij de analyse "
    "(--inlaten of --waterverdeling)."
)


def _compatible_run_parameters(
    metadata_path: Path, parameters: dict[str, object], *, reuse: bool
) -> dict[str, object]:
    """Match legacy parameter keys before the run lock checks the full identity."""
    if not reuse:
        return parameters
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return parameters
    previous = metadata.get("parameters") if isinstance(metadata, dict) else None
    if not isinstance(previous, dict):
        return parameters
    compatible = parameters.copy()
    if parameters["dem_resampling"] == "bilinear" and "dem_resampling" not in previous:
        compatible.pop("dem_resampling")
    if parameters["ahn_version"] == 4 and "ahn_version" not in previous:
        compatible.pop("ahn_version")
    # Gebruik de oude waarde alleen om de bestaande run onder het productieslot
    # te openen. De niet meer gebruikte sleutel verdwijnt daarna uit parameters.
    if "kunstwerkclassificaties" in previous:
        compatible["kunstwerkclassificaties"] = previous["kunstwerkclassificaties"]
    return compatible


def _recorded_public_paths(
    brandlagen: BrandlagenConfig, previous_run: dict
) -> BrandlagenConfig:
    """Pin public burn sources to the paths recorded by the run being resumed."""
    previous_layers = (
        previous_run.get("parameters", {}).get("brandlagen", {}).get("lagen", [])
    )
    layers = list(brandlagen.lagen)
    for index, layer in enumerate(layers):
        if layer.openbare_bron is not None and index < len(previous_layers):
            recorded_path = previous_layers[index].get("source", {}).get("path")
            if recorded_path is not None:
                layers[index] = replace(layer, path=Path(recorded_path))
    return replace(brandlagen, lagen=tuple(layers))


def _run_parameters(
    selected: ProductionArea,
    *,
    tile_size: int,
    tile_buffer: int,
    code: str | None,
    overige_waterschappen: bool,
    met_rijkswateren: bool = False,
    eigen_hydamo: Path | None,
    rijkswateren_url: str,
    duiker_tolerance: float,
    max_aansluitlengte: float | None,
    max_complex_routelengte: float,
    dem_resampling: str,
    ahn_version: AHNVersion | Literal["latest"],
    brandlagen: BrandlagenConfig,
) -> dict[str, object]:
    """Return the run identity; any change requires a new run ID."""
    return {
        "output_schema": "calculation_directory_v7",
        "area": selected.identity,
        "crs": settings.crs,
        "tile_size_m": tile_size,
        "tile_buffer_m": tile_buffer,
        "burn_depth_m": 100,
        "max_fill_depth_m": 50,
        "random_seed": 12345,
        "waterbeheercode": code,
        "overige_waterschappen": overige_waterschappen,
        # Preserve the identity of runs created before RWS targets were optional.
        **({"met_rijkswateren": True} if met_rijkswateren else {}),
        "eigen_hydamo": str(Path(eigen_hydamo).resolve())
        if eigen_hydamo is not None
        else None,
        "rijkswateren_url": rijkswateren_url,
        "source_policy": SOURCE_POLICY,
        "source_layers": {
            "gkw": ["hydroobject", "gemaal", "stuw", "duikersifonhevel"],
            "gkw_optional": ["sluis"],
            "own_optional": ["sluis"] if eigen_hydamo is not None else [],
            "rws": ["hydroobject"],
            "rws_optional": ["duikersifonhevel"],
            "own": ["hydroobject", "gemaal", "stuw", "duikersifonhevel"]
            if eigen_hydamo is not None
            else [],
        },
        "duiker_policy": CULVERT_POLICY,
        "duiker_gkw_excluded_codes": ["80"],
        "duiker_tolerance": duiker_tolerance,
        "max_aansluitlengte": max_aansluitlengte,
        "max_complex_routelengte": max_complex_routelengte,
        "complex_policy": COMPLEX_POLICY,
        "secondary_connection_policy": CONNECTION_POLICY,
        "secondary_connection_tolerance_m": 2.0,
        "max_segment_length_m": 500.0,
        "resolution_m": 2.0,
        "dem_resampling": dem_resampling,
        "ahn_version": ahn_version,
        "burn_categories": ["optional", "secundair", "primair"],
        "clip_to_area": False,
        "waternet_policy": WATERNET_POLICY,
        "brandlagen": _brand_identity(brandlagen),
    }


def _prepare_water_sources(
    store: DataStore, preparation: SourcePreparation, rijkswateren_url: str
) -> tuple[Path, Path]:
    """Reuse or download the HyDAMO and Rijkswateren GeoPackages."""
    hydamo = store.source_folder("hydamo") / "hydamo.gpkg"
    preparation.ensure(
        hydamo,
        lambda: download_hydamo(
            download_dir=hydamo.parent,
            overwrite=preparation.refresh,
            progress=False,
        ),
    )
    rijkswateren = store.hydamo_dir / "rws_hydamo.gpkg"
    preparation.ensure(
        rijkswateren,
        lambda: download_rijkswateren(
            store.hydamo_dir,
            source_url=rijkswateren_url,
            overwrite=preparation.refresh,
            progress=False,
        ),
    )
    return hydamo, rijkswateren


def main(
    data_store: DataStore | None = None,
    *,
    area: str | Area | ProductionArea = Area.nederland,
    workers: int | None = None,
    run_id: str | None = None,
    resume: bool = False,
    overwrite: bool = False,
    refresh_sources: bool = False,
    offline: bool = False,
    preparation: SourcePreparation | None = None,
    brandlagen: BrandlagenConfig | None = None,
    overige_waterschappen: bool = False,
    met_rijkswateren: bool = False,
    eigen_hydamo: Path | None = None,
    extra_afwateringsdoelen: Path | None = None,
    extra_afwateringsdoelen_laag: str | None = None,
    rijkswateren_url: str = RIJKSWATEREN_URL,
    duiker_tolerance: float = 0.5,
    waterloop_snapafstand: float | None = None,
    max_aansluitlengte: float | None = None,
    max_complex_routelengte: float = 100.0,
    dem_resampling: str = "min",
    ahn_version: AHNVersion | Literal["latest"] | None = None,
    inlaten_doorlaten: Path | None = None,
    classificatielaag: str | None = None,
    classificatieveld: str | None = None,
    _runmaker: bool = False,
    _runmaker_revision: str | None = None,
) -> Path:
    """Produce full tiles with separate drainage targets and surrounding burn context.

    Joint water/culvert raster connectivity is always prepared, including
    without additional burn sources.

    Parameters
    ----------
    data_store : DataStore, optional
        Source and output locations.
    area : str or Area or ProductionArea
        Input selection; results are not clipped to this boundary. A water
        authority code also selects that authority's primary drainage targets.
    workers : int, optional
        Override the configured number of processes.
    run_id : str, optional
        Unique output run, default a UTC timestamp.
    resume, overwrite : bool
        Reuse or rebuild a compatible existing run.
    refresh_sources, offline : bool
        Refresh sources for a new run, or require local sources.
    preparation : SourcePreparation, optional
        Shared source policy for nested productions.
    brandlagen : BrandlagenConfig, optional
        Optional burn layers. Explicit public sources are prepared for the full
        calculation context; local user files are never downloaded or replaced.
        Checked before AHN preparation.
        Recorded source identities and defaults must match when resuming a run.
    overige_waterschappen : bool, optional
        Include surrounding water authorities as targets, default False. Requires
        an authority area.
    met_rijkswateren : bool, optional
        Include primary RWS waterways as drainage targets for the selected authority area.
    eigen_hydamo : pathlib.Path, optional
        Complete hydroobject/gemaal/stuw/duikersifonhevel replacement for the selected authority.
        Validated before AHN preparation. Requires an authority area.
    extra_afwateringsdoelen : pathlib.Path, optional
        GeoPackage with points that split the nearest primary waterway within 2 m.
    extra_afwateringsdoelen_laag : str, optional
        Point layer. Required when the GeoPackage contains several layers.
    rijkswateren_url : str, optional
        Published RWS source location. Local sources are reused unless refresh
        is requested. Without an authority code, RWS also supplies targets.
    duiker_tolerance : float, optional
        Inclusive maximum endpoint distance to primary lines, default 0.5 m.
    waterloop_snapafstand : float, optional
        Maximale afstand in meters tussen vrije primaire waterloopeinden.
        Een nieuwe run gebruikt 2 m. Bij hervatten geldt de opgeslagen keuze.
    max_complex_routelengte : float, optional
        Maximum full parallel route length in metres, default 100; zero disables
        complex target exclusion. Burning remains unchanged.
    max_aansluitlengte : float, optional
        Maximum direct adjoining length excluded from targets, default None.
        Does not change primary burning. Finite, non-negative; zero is valid.
    dem_resampling : str, optional
        DEM warp method, default bilinear. Supported: nearest, bilinear, cubic,
        cubic_spline, lanczos, average, min, max, med, q1, q3. A different
        method requires a new run ID. Missing legacy metadata means bilinear;
        all other run compatibility checks still apply.
    ahn_version : {4, 5, 6, "latest"}, optional
        Select a fixed generation or the newest published generation per
        kilometer sheet. When omitted, use the saved selection mode for an
        existing run (AHN4 for legacy runs) or ``latest`` for a new run.
        Require coverage of the full buffered calculation tiles within the
        Dutch land boundary.
    inlaten_doorlaten, classificatielaag, classificatieveld : optional
        Verouderde opties. Geef classificaties op bij de analyse.

    Returns
    -------
    pathlib.Path
        Combined afwateringseenheden GeoPackage.
    """
    _validate_dem_resampling(dem_resampling)
    if waterloop_snapafstand is not None:
        validate_snapafstand(waterloop_snapafstand)
    if ahn_version not in (None, "latest", *LATEST_AHN):
        raise ValueError("Kies voor AHN latest, 4, 5 of 6.")
    code = ",".join(area_authority_codes(area)) or None
    validate_authority_options(
        code, overige_waterschappen, eigen_hydamo, met_rijkswateren
    )
    validate_complex_length(max_complex_routelengte)
    _validate_culvert_options(duiker_tolerance, max_aansluitlengte)
    if extra_afwateringsdoelen is None and extra_afwateringsdoelen_laag is not None:
        raise ValueError(
            "--extra-afwateringsdoelen-laag vereist --extra-afwateringsdoelen."
        )
    if any(
        value is not None
        for value in (inlaten_doorlaten, classificatielaag, classificatieveld)
    ):
        logger.warning(_CLASSIFICATION_DEPRECATION)
    require_pcraster()
    store = data_store or DataStore()
    prepared = is_runmaker_draft if _runmaker else None
    validate_run_target(
        store.processed_data_dir,
        "afwateringseenheden",
        area_name(area),
        run_id,
        resume=resume,
        overwrite=overwrite,
        prepared=prepared,
    )
    preparation = source_options(
        preparation,
        refresh_sources=refresh_sources,
        offline=offline,
        resume=resume,
        overwrite=overwrite,
    )
    selected = resolve_area(area, store, preparation)
    extra_goals = (
        read_extra_goals(
            Path(extra_afwateringsdoelen),
            extra_afwateringsdoelen_laag,
            area=selected.geometry,
        )
        if extra_afwateringsdoelen is not None
        else None
    )
    workers = resolve_workers(workers, settings.afwateringseenheden_workers)
    tile_size, tile_buffer = DEFAULT_TILE_SIZE_M, _DEFAULT_TILE_BUFFER_M
    tiles = _tiles_for_gebied(
        selected.geometry, tile_size_m=tile_size, origin_x=0, origin_y=0
    )
    context = unary_union(
        [_calculation_geometry(tile, tile_buffer_m=tile_buffer) for tile in tiles]
    )
    grids = [
        _grid_for_square(
            _calculation_geometry(tile, tile_buffer_m=tile_buffer), resolution_m=2
        )
        for tile in tiles
    ]
    brandlagen = brandlagen or BrandlagenConfig()
    requested_public_sources = [
        {
            "bron": layer.bron,
        }
        for layer in brandlagen.lagen
        if layer.openbare_bron is not None
    ]
    metadata_path = (
        store.processed_data_dir
        / "afwateringseenheden"
        / selected.value
        / str(run_id)
        / "run.json"
    )
    previous_run = {}
    if (resume or overwrite) and metadata_path.is_file():
        previous_run = json.loads(metadata_path.read_text(encoding="utf-8"))
        brandlagen = _recorded_public_paths(brandlagen, previous_run)
    if waterloop_snapafstand is None:
        waterloop_snapafstand = (
            previous_run.get("parameters", {}).get("waterloop_snapafstand")
            if previous_run
            else PRIMARY_ENDPOINT_GAP_M
        )
    if waterloop_snapafstand is not None:
        validate_snapafstand(waterloop_snapafstand)
    if ahn_version is None:
        saved_version = (
            previous_run.get("parameters", {}).get("ahn_version", 4)
            if previous_run
            else "latest"
        )
        if saved_version not in ("latest", *LATEST_AHN):
            raise ValueError(
                "Ongeldige AHN-versie in run.json. Kies een nieuwe --run-id."
            )
        ahn_version = cast(AHNVersion | Literal["latest"], saved_version)
    ahn_versions = (
        LATEST_AHN if ahn_version == "latest" else (cast(AHNVersion, ahn_version),)
    )
    logger.info(
        "Bronnen voor extra waterlopen en duikers voorbereiden",
        extra={"terminal_step": True},
    )
    public_sources = prepare_brand_sources(
        brandlagen,
        store,
        context,
        preparation,
        reuse_only=resume or overwrite,
        area=selected,
    )
    brandlagen = public_sources.config
    parameters = _run_parameters(
        selected,
        tile_size=tile_size,
        tile_buffer=tile_buffer,
        code=code,
        overige_waterschappen=overige_waterschappen,
        met_rijkswateren=met_rijkswateren,
        eigen_hydamo=eigen_hydamo,
        rijkswateren_url=rijkswateren_url,
        duiker_tolerance=duiker_tolerance,
        max_aansluitlengte=max_aansluitlengte,
        max_complex_routelengte=max_complex_routelengte,
        dem_resampling=dem_resampling,
        ahn_version=ahn_version,
        brandlagen=brandlagen,
    )
    if waterloop_snapafstand is not None:
        parameters["waterloop_snapafstand"] = waterloop_snapafstand
    if extra_goals is not None:
        parameters[EXTRA_GOALS] = extra_goals.identity()
    if requested_public_sources:
        parameters["openbare_brandbronnen"] = requested_public_sources
        parameters["openbare_brandbron_metadata"] = {
            name: _file_identity(path) for name, path in public_sources.inputs.items()
        }
    run_parameters = _compatible_run_parameters(
        metadata_path,
        parameters,
        reuse=resume or overwrite,
    )

    def validate_owned_input(path: Path) -> None:
        if _runmaker_revision is not None:
            validate_runmaker_revision(path, _runmaker_revision)

    with production_run(
        store.processed_data_dir,
        "afwateringseenheden",
        selected.value,
        run_id=run_id,
        resume=resume,
        overwrite=overwrite,
        parameters=run_parameters,
        producer="afwateringseenheden",
        prepared=prepared,
        validate_owned_input=validate_owned_input if _runmaker_revision else None,
    ) as run:
        saved_parameters = run.metadata["parameters"]
        save_parameters = "kunstwerkclassificaties" in saved_parameters
        saved_parameters.pop("kunstwerkclassificaties", None)
        if "dem_resampling" not in saved_parameters:
            logger.info("Interpreting legacy DEM-resampling metadata as bilinear")
            saved_parameters["dem_resampling"] = dem_resampling
            save_parameters = True
        if "ahn_version" not in saved_parameters:
            saved_parameters["ahn_version"] = ahn_version
            save_parameters = True
        if save_parameters:
            run._save()
        prepared_brandlagen = _prepare_brandlagen(
            brandlagen,
            grids,
            run.path / "berekening" / "tegels" / "brandlagen_voorbereid.gpkg",
        )
        bgt_duikers = prepare_bgt_signal_source(
            store,
            context,
            preparation,
            reuse_only=resume or overwrite,
            area=selected,
            existing_path=Path(previous_run["inputs"]["bgt_duikers"]["path"])
            if previous_run.get("inputs", {}).get("bgt_duikers", {}).get("path")
            else None,
        )
        boundary = ensure_land_boundary(store, preparation)
        if eigen_hydamo is not None:
            logger.info(
                "GKW-HyDAMO levert waterlopen en kunstwerken van omliggende "
                "waterschappen in de rekenbuffer. Voor %s wordt eigen HyDAMO gebruikt.",
                code,
            )
        logger.info(
            "HyDAMO en rijkswateren voorbereiden", extra={"terminal_step": True}
        )
        hydamo, rijkswateren = _prepare_water_sources(
            store, preparation, rijkswateren_url
        )
        source_paths = {
            "hydamo": hydamo,
            "rijkswateren": rijkswateren,
            "bgt_duikers": bgt_duikers,
        }
        if eigen_hydamo is not None:
            source_paths["eigen_hydamo"] = Path(eigen_hydamo)
        for label, path in list(source_paths.items()):
            source_paths[f"{label}_wal"] = Path(str(path) + "-wal")
        source_identity = {
            name: _file_identity(path) for name, path in source_paths.items()
        }
        previous_inputs = run.metadata.get("inputs")
        if previous_inputs is not None and any(
            previous_inputs.get(name) != identity
            for name, identity in source_identity.items()
        ):
            raise ValueError(
                "Runfolder heeft andere bronbestanden. Kies een nieuwe --run-id."
            )
        sources = read_watersysteem_sources(
            hydamo,
            rijkswateren,
            spatial_selection=context,
            waterbeheercode=code,
            overige_waterschappen=overige_waterschappen,
            met_rijkswateren=met_rijkswateren,
            eigen_hydamo=eigen_hydamo,
        )
        run.metadata["rws_duikersifonhevel_present"] = sources.rws_culverts_present
        # Zoek gepubliceerde AHN-bladen voor de gebufferde rekentegels op land.
        ahn_search_area = context.intersection(_land_area(boundary, settings.crs))
        if ahn_search_area.area == 0:
            raise ValueError(
                "De rekentegels met buffer raken geen Nederlands landgebied."
            )
        logger.info("AHN-hoogtegegevens voorbereiden", extra={"terminal_step": True})
        ahn = prepare_ahn(
            store,
            ahn_search_area,
            run.path / "berekening" / "ahn" / "ahn.vrt",
            preparation,
            versions=ahn_versions,
            run=(
                run
                if previous_inputs is None
                or "ahn" in run.metadata.get("source_provenance", {})
                else None
            ),
            publication_coverage=True,
        )
        inputs = {
            **source_paths,
            **public_sources.inputs,
            "ahn": verify_snapshot(ahn),
            "landsgrens": boundary,
        }
        if source_identity != {
            name: _file_identity(path) for name, path in source_paths.items()
        }:
            raise ValueError(
                "Watersysteem sources changed during preparation; retry with stable sources"
            )
        inputs.update(
            {
                f"brandlaag_{i}": source.required_path
                for i, source in enumerate(brandlagen.lagen)
            }
        )
        local_sources = {
            f"brandlaag_{i}"
            for i, source in enumerate(brandlagen.lagen)
            if source.openbare_bron is None
        }
        if eigen_hydamo is not None:
            local_sources.add("eigen_hydamo")
        run.record_inputs(inputs, local_sources=local_sources)
        logger.info(
            "Waterlopen, duikers en kunstwerken koppelen", extra={"terminal_step": True}
        )
        bgt_structures = bgt_kunstwerkdeel_source(bgt_duikers, context.bounds)
        bgt_evidence = (
            {
                **_file_identity(bgt_structures),
                "wal": _file_identity(Path(str(bgt_structures) + "-wal")),
            }
            if bgt_structures is not None
            else {"path": None}
        )
        run.record_source("bgt_kunstwerkdeel", bgt_evidence)
        if extra_goals is not None:
            run.record_local_source(EXTRA_GOALS, extra_goals.path)
        if inlaten_doorlaten is not None:
            run.record_local_source("inlaten_doorlaten", Path(inlaten_doorlaten))
        bgt_selection = read_file(bgt_duikers, layer="bgt_duiker", bbox=context.bounds)
        bgt_selection = bgt_selection.loc[bgt_selection.intersects(context)]
        write_geopackage_layer_atomically(
            bgt_selection,
            run.path / BGT_SOURCE,
            layer_name="bgt_duiker",
        )
        network = prepare_watersysteem(
            sources.targets,
            sources.points,
            hydroobject_primair=sources.primary,
            duikersifonhevel=sources.culverts,
            duiker_tolerance=duiker_tolerance,
            max_aansluitlengte=max_aansluitlengte,
            max_complex_routelengte=max_complex_routelengte,
            puntobjecten_context=sources.points_context,
            waterloop_snapafstand=waterloop_snapafstand,
            extra_afwateringsdoelen=extra_goals.points
            if extra_goals is not None and not extra_goals.points.empty
            else None,
        )
        network_path = write_watersysteem(
            hydroobject_primair=sources.primary,
            hydroobject_secundair=sources.secondary,
            hydroobject_zonder_categorie=sources.missing_category,
            watersysteem=network,
            output_path=run.path / CALCULATION_NETWORK,
            overwrite=overwrite,
        )
        _publish_watersysteem(network_path, run.path / "watersysteem.gpkg")
        # A delivery may have no publisher version. Keep its file identity in
        # inputs and record the absence of a published version explicitly.
        versions: dict[str, object] = {
            name: None
            for name, path in inputs.items()
            if path is not None and not name.endswith("_wal")
        }
        versions.update(run.metadata.get("source_provenance", {}))
        versions["landsgrens"] = {"jaar": DEFAULT_BESTUURLIJKE_GEBIEDEN_YEAR}
        bgt_manifest = _manifest(bgt_duikers)
        if bgt_manifest.is_file():
            versions["bgt_duikers"] = json.loads(
                bgt_manifest.read_text(encoding="utf-8")
            )
        for name, path in public_sources.inputs.items():
            versions[name] = json.loads(path.read_text(encoding="utf-8"))
        model_metadata = {
            **run.metadata,
            "area_name": selected.value,
            "source_versions": versions,
            "inputs": {
                **run.metadata["inputs"],
                **(
                    {EXTRA_GOALS: parameters[EXTRA_GOALS]}
                    if extra_goals is not None
                    else {}
                ),
                "hydamo": {**run.metadata["inputs"]["hydamo"], "url": HYDAMO_URL},
                "bgt_kunstwerkdeel": bgt_evidence,
                "rijkswateren": {
                    **run.metadata["inputs"]["rijkswateren"],
                    "url": rijkswateren_url,
                },
            },
        }
        optional = (
            read_file(prepared_brandlagen.path, layer="brandlagen")
            if prepared_brandlagen is not None
            else _empty_brandlagen()
        )
        _write_brandlagen_overzicht(sources, optional, run.path / "brandlagen.gpkg")
        prepare_waternet(
            sources,
            optional,
            grids,
            network_path,
            brandlagen,
            primary_culvert_pieces=network.hydroobject_primair_delen,
        )
        result = calculate_afwateringseenheden_tiles(
            selected.geometry,
            dem_resampling=dem_resampling,
            burn_depth_m=100,
            max_fill_depth_m=50,
            random_seed=12345,
            ahn_vrt_path=ahn,
            landsgrens_path=boundary,
            watersysteem_path=network_path,
            output_dir=run.path / "berekening" / "tegels",
            merged_output_path=run.path / MODEL_FILENAME,
            model_metadata=model_metadata,
            culvert_codes=_culvert_code_map(sources.culverts, "bron_id"),
            tile_size_m=tile_size,
            tile_buffer_m=tile_buffer,
            workers=workers,
            overwrite=overwrite,
            clip_to_area=False,
            brandlagen=brandlagen,
        )
        if result.merged_path is None:
            raise ValueError("Geen afwateringseenheden geproduceerd voor dit gebied")
        logger.info(
            "Controle- en signaalkaart schrijven", extra={"terminal_step": True}
        )
        _write_unlinked_structures(sources.points, network, run.path / "controle.gpkg")
        write_duiker_signaalkaart(run.path)
        run.metadata["tegels_zonder_doelcellen"] = list(result.skipped_tile_ids)
        verify_snapshot(ahn)
        logger.info("Afwateringseenheden voltooid: %s", result.merged_path)
        return result.merged_path
