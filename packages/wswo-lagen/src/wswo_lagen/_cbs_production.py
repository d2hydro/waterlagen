"""Shared source preparation and area context for inwoners and personenauto's."""

from pathlib import Path
from typing import Any, Literal

from waterlagen._geopackage import write_geopackage_layer_atomically
from waterlagen._geopandas import read_file
from waterlagen._production import production_run, validate_run_target
from waterlagen._run_logging import console_progress
from waterlagen._sources import (
    SourcePreparation,
    cached_software,
    prepare_cached,
    source_options,
    verify_cached_derivation,
)
from waterlagen.administratieve_gebieden import download_wijk_buurtkaart_2025
from waterlagen.administratieve_gebieden.download import wijk_buurtkaart_2025_path
from waterlagen.areas import Area, ProductionArea, area_name, resolve_area
from waterlagen.bag import download_bag_light
from waterlagen.cbs import buurtgegevens_2025_path, download_buurtgegevens_2025
from waterlagen.datastore import DataStore
from waterlagen.settings import settings
from waterlagen.software_provenance import SoftwareStep
from wswo_lagen import _source_origins as origins
from wswo_lagen.cbs_quality import (
    CBS_YEAR,
    measure_cbs_quality,
    select_whole_neighbourhoods,
)
from wswo_lagen.production_chain import (
    CBS_CACHE_ROLE,
    CBS_CACHE_STEP,
    CONVERTED_SOURCE_ROLES,
)
from wswo_lagen.quality import save_quality_control
from wswo_lagen.vbo_buurt import bouw_vbo_buurt
from wswo_lagen.vbo_buurt.build import BAG_VBO_LAYER, CBS_BUURT_OUTPUT_LAYER


def select_buurt_context(
    bag_path: Path, buurt_path: Path, area: ProductionArea, target_dir: Path
) -> tuple[Path, Path]:
    """Retain complete intersecting CBS buurten, including all their woon-VBOs."""
    buurten = read_file(buurt_path, layer=CBS_BUURT_OUTPUT_LAYER)
    selected = select_whole_neighbourhoods(buurten, area)
    target_dir.mkdir(parents=True, exist_ok=True)
    bag_target, buurt_target = (
        target_dir / "bag_vbo.gpkg",
        target_dir / "cbs_buurt.gpkg",
    )
    if not bag_target.exists():
        bag = read_file(
            bag_path, layer=BAG_VBO_LAYER, bbox=tuple(selected.total_bounds)
        )
        bag = bag.loc[bag.buurtcode.isin(selected.buurtcode)]
        write_geopackage_layer_atomically(bag, bag_target, layer_name=BAG_VBO_LAYER)
    if not buurt_target.exists():
        write_geopackage_layer_atomically(
            selected, buurt_target, layer_name=CBS_BUURT_OUTPUT_LAYER
        )
    return bag_target, buurt_target


def produce(
    dataset: Literal["autos", "inwoners"],
    data_store: DataStore | None = None,
    *,
    area: str | Area | ProductionArea = Area.nederland,
    write_geoparquet: bool = True,
    run_id: str | None = None,
    resume: bool = False,
    overwrite: bool = False,
    refresh_sources: bool = False,
    offline: bool = False,
    preparation: SourcePreparation | None = None,
) -> Path:
    """Produce a CBS distribution using complete buurt context and explicit caching."""
    from wswo_lagen.autos import bouw_autos
    from wswo_lagen.inwoners import bouw_inwoners

    store = data_store or DataStore()
    validate_run_target(
        store.processed_data_dir,
        dataset,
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
        store=store,
    )
    selected_area = resolve_area(area, store, preparation)
    with (
        production_run(
            store.processed_data_dir,
            dataset,
            selected_area.value,
            run_id=run_id,
            resume=resume,
            overwrite=overwrite,
            producer="wswo-lagen",
            track_source_files=True,
            software_store=store,
            parameters={
                "area": selected_area.identity,
                "cbs_year": CBS_YEAR,
                "crs": settings.crs,
                "write_geoparquet": write_geoparquet,
            },
        ) as run,
        console_progress(
            "Bronnen voorbereiden", 3, "stappen", estimate=False
        ) as progress,
    ):
        bag = store.source_file("bag", "bag-light.gpkg")
        buurt = wijk_buurtkaart_2025_path(
            download_dir=store.administratieve_gebieden_dir
        )
        cbs = buurtgegevens_2025_path(store.cbs_dir)
        if not store.bag_file:
            preparation.ensure(
                bag,
                lambda: download_bag_light(
                    download_dir=store.bag_dir, overwrite=preparation.refresh
                ),
                origin=origins.BAG,
            )
        preparation.ensure(
            buurt,
            lambda: download_wijk_buurtkaart_2025(
                download_dir=store.administratieve_gebieden_dir,
                overwrite=preparation.refresh,
                progress=False,
            ),
            origin=origins.WIJK_BUURTKAART,
        )
        preparation.ensure(
            cbs,
            lambda: download_buurtgegevens_2025(
                download_dir=store.cbs_dir, overwrite=preparation.refresh
            ),
            origin=origins.KERNCIJFERS,
        )
        inputs = {"bag": bag, "buurtkaart": buurt, "cbs": cbs}
        run.record_inputs(inputs, local_sources=("bag",) if store.bag_file else ())
        upstream = run.record_source_files(
            store,
            "cbs_inputs",
            inputs,
            local_sources=("bag",) if store.bag_file else (),
            download_conversions=CONVERTED_SOURCE_ROLES["cbs_inputs"],
        )
        area_inputs = run.record_source_files(
            store,
            "area_selection",
            {"boundary": selected_area.boundary_path},
            local_sources={"boundary"} if selected_area.boundary_layer else (),
            download_conversions=CONVERTED_SOURCE_ROLES["area_selection"],
            details={"boundary": {"layer": selected_area.boundary_layer}}
            if selected_area.boundary_layer
            else None,
            operation="selection",
        )
        progress.update()
        progress.set_description_str("Buurtgegevens voorbereiden")
        environment = run.software
        prepare_cached(
            store.bag_vbo_path,
            inputs,
            lambda: bouw_vbo_buurt(
                bag_path=bag,
                buurtkaart_path=buurt,
                cbs_buurtgegevens_path=cbs,
                bag_vbo_path=store.bag_vbo_path,
                cbs_buurt_path=store.cbs_buurt_path,
                overwrite=True,
            ),
            companions=(store.cbs_buurt_path,),
            refresh=preparation.refresh,
            software=SoftwareStep(
                name=CBS_CACHE_STEP,
                software=environment,
                parameters={"crs": settings.crs, "cbs_year": CBS_YEAR},
            )
            if environment
            else None,
        )
        run.record_software_dependency(
            CBS_CACHE_ROLE, cached_software(store.bag_vbo_path)
        )
        bag_vbo, cbs_buurt = store.bag_vbo_path, store.cbs_buurt_path
        derived_paths = {"bag_vbo": bag_vbo, "cbs_buurt": cbs_buurt}
        proven = upstream and verify_cached_derivation(
            bag_vbo, upstream, companions=(cbs_buurt,)
        )
        products = run.record_source_files(
            store,
            CBS_CACHE_ROLE,
            derived_paths,
            operation="conversion",
            parents={name: upstream for name in derived_paths} if proven else None,
            unknown_conversions=() if proven else derived_paths.keys(),
            details={
                name: {"conversion": "Woon-VBO's aan CBS-buurten koppelen"}
                for name in derived_paths
            },
        )
        if selected_area.value != "nederland":
            bag_vbo, cbs_buurt = select_buurt_context(
                bag_vbo, cbs_buurt, selected_area, run.path / "input"
            )
            run.record_source_files(
                store,
                "selected_vbo_buurt",
                {"bag_vbo": bag_vbo, "cbs_buurt": cbs_buurt},
                operation="selection",
                parents={name: {**products, **area_inputs} for name in derived_paths},
            )
        progress.update()
        progress.set_description_str("Uitvoer schrijven")
        kwargs: dict[str, Any] = {
            "bag_vbo_path": bag_vbo,
            "cbs_buurt_path": cbs_buurt,
            "target_path": run.path / f"{dataset}.gpkg",
            "overwrite": overwrite,
            "geoparquet_path": run.path / f"{dataset}.parquet",
            "write_geoparquet": write_geoparquet,
        }
        if dataset == "autos":
            target = bouw_autos(**kwargs, cbs_buurtgegevens_path=cbs).target_path
        else:
            target = bouw_inwoners(**kwargs).target_path
        if run.software is not None:
            output_files = [target]
            if write_geoparquet:
                output_files.append(run.path / f"{dataset}.parquet")
            run.record_output_hashes(output_files)
        progress.update()
    parquet = run.path / f"{dataset}.parquet" if write_geoparquet else None
    output = {target.name: target}
    if parquet is not None:
        output[parquet.name] = parquet
    save_quality_control(
        run,
        output,
        {"statline": cbs, "buurtkaart": buurt, "woonvbos": bag_vbo},
        lambda control: measure_cbs_quality(
            dataset,
            target,
            cbs,
            buurt,
            bag_vbo,
            selected_area,
            control,
            parquet=parquet,
        ),
    )
    return target
