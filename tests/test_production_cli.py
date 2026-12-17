import importlib.util
import logging
from concurrent.futures import ProcessPoolExecutor
from io import StringIO
from multiprocessing import get_context
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import geopandas as gpd
import pytest
from shapely.geometry import Polygon, box
from waterlagen._cli import production_parser, run_cli
from waterlagen._run_logging import (
    console_progress,
    executor_logging,
    production_logging,
    refresh_console_progress,
    run_log,
)
from waterlagen._sources import SourcePreparation, prepare_cached, source_options
from waterlagen.areas import (
    NAMED_AREAS,
    Area,
    ProductionArea,
    area_name,
    select_area_tiles,
)
from waterlagen.logger import get_logger, tile_logging


class _Terminal(StringIO):
    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize("estimate", [False, True])
def test_voortgangsbalk_toont_tijd_en_afgeronde_stappen(monkeypatch, estimate):
    terminal = _Terminal()
    monkeypatch.setattr("sys.stderr", terminal)
    with console_progress("Productie", 2, "stappen", estimate=estimate) as progress:
        progress.update()
        progress.refresh()

    display = terminal.getvalue()
    assert "50%" in display
    assert "1/2 stappen" in display
    assert "━" in display and "─" in display
    assert "verstreken" in display
    assert ("nog ca." in display) is estimate


def test_timer_loopt_voor_eerste_afgeronde_tegel(monkeypatch):
    terminal = _Terminal()
    monkeypatch.setattr("sys.stderr", terminal)
    with console_progress("Tegels berekenen", 2, "tegels") as progress:
        refreshed = Event()
        refresh = progress.refresh

        def observe_refresh():
            refresh()
            line = terminal.getvalue().rpartition("\r")[2]
            if "verstreken" in line and "00:00 verstreken" not in line:
                refreshed.set()

        monkeypatch.setattr(progress, "refresh", observe_refresh)
        with refresh_console_progress(progress):
            assert refreshed.wait(4)
        assert progress.n == 0
    assert "0/2 tegels" in terminal.getvalue()


def test_korte_terminal_bewaart_technische_informatie_in_log(tmp_path, capsys):
    log = get_logger("waterlagen.test")
    with production_logging(terminal_steps=True), run_log(tmp_path):
        log.info("Technische bestandsdetails")
        log.info("AHN-hoogtegegevens voorbereiden", extra={"terminal_step": True})
        log.warning("Waarschuwing blijft zichtbaar")
    terminal = capsys.readouterr().err
    assert "AHN-hoogtegegevens voorbereiden" in terminal
    assert "Waarschuwing blijft zichtbaar" in terminal
    assert "Technische bestandsdetails" not in terminal
    assert "Technische bestandsdetails" in (tmp_path / "productie.log").read_text()


PRODUCTS = [
    "autos",
    "inwoners",
    "afwateringseenheden",
    "functioneel_landgebruik",
    "dem",
]


@pytest.mark.parametrize(
    "options,valid",
    [
        (
            [
                "--waterbeheercode",
                "30",
                "--overige-waterschappen",
                "--met-rijkswateren",
                "--eigen-hydamo",
                "own.gpkg",
                "--duiker-tolerance",
                "0.3",
                "--max-aansluitlengte",
                "25",
            ],
            True,
        ),
        (["--area", "alkmaar", "--overige-waterschappen"], False),
        (["--area", "alkmaar", "--met-rijkswateren"], False),
        (["--eigen-hydamo", "own.gpkg"], False),
    ],
)
def test_authority_cli_options(tmp_path, monkeypatch, options, valid):
    from afwateringseenheden import cli as module

    path = "afwateringseenheden"
    main = Mock(return_value=tmp_path / "result")
    monkeypatch.setattr(module.productie, "main", main)
    monkeypatch.setattr("sys.argv", [str(path), "--data-dir", str(tmp_path), *options])
    if valid:
        module.cli()
        assert main.call_args.kwargs["area"] == "waterschap_30"
        assert main.call_args.kwargs["overige_waterschappen"] is True
        assert main.call_args.kwargs["met_rijkswateren"] is True
        assert main.call_args.kwargs["eigen_hydamo"] == Path("own.gpkg")
        assert main.call_args.kwargs["duiker_tolerance"] == 0.3
        assert main.call_args.kwargs["max_aansluitlengte"] == 25.0
    else:
        with pytest.raises(SystemExit) as result:
            module.cli()
        assert result.value.code == 2
        main.assert_not_called()


def _load_cli(product):
    if product == "afwateringseenheden":
        from afwateringseenheden import cli

        return product, cli, cli.productie
    if product in ("dem", "functioneel_landgebruik", "inwoners", "autos"):
        from importlib import import_module

        cli = import_module(f"wswo_lagen.{product}.cli")
        return product, cli, cli.workflow if product == "dem" else cli.productie
    path = Path(__file__).parents[1] / "scripts" / f"{product}.py"
    spec = importlib.util.spec_from_file_location(product, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return path, module, module


@pytest.mark.parametrize("product", PRODUCTS)
def test_help_is_shared_and_does_not_start_production(product, monkeypatch, capsys):
    path, module, workflow_module = _load_cli(product)
    main = Mock()
    monkeypatch.setattr(workflow_module, "main", main)
    monkeypatch.setattr("sys.argv", [str(path), "--help"])
    with pytest.raises(SystemExit) as result:
        module.cli()
    assert result.value.code == 0
    help_text = capsys.readouterr().out
    assert "alkmaar_centrum" in help_text
    assert all(
        option in help_text
        for option in (
            "--area",
            "--bounds",
            "--area-file",
            "--area-layer",
            "--waterbeheercode",
            "--data-dir",
            "--output-root",
            "--refresh-sources",
            "--offline",
            "--resume",
            "--overwrite",
            "--run-id",
            "--debug",
        )
    )
    main.assert_not_called()


@pytest.mark.parametrize("product", PRODUCTS)
def test_cli_passes_bounds_in_project_crs(product, tmp_path, monkeypatch):
    from waterlagen.settings import settings

    monkeypatch.setattr(settings, "crs", "EPSG:4326")
    path, module, workflow_module = _load_cli(product)
    main = Mock(return_value=tmp_path / "result")
    monkeypatch.setattr(workflow_module, "main", main)
    monkeypatch.setattr(
        "sys.argv",
        [str(path), "--bounds", "-1.5", "0", "2", "3", "--data-dir", str(tmp_path)],
    )
    module.cli()
    area = main.call_args.kwargs["area"]
    assert isinstance(area, ProductionArea)
    assert area.geometry.equals(box(-1.5, 0, 2, 3))
    assert area.crs == "EPSG:4326"
    assert area.value == "-1.5_0_2_3"
    assert "bounds" not in main.call_args.kwargs


@pytest.mark.parametrize("product", PRODUCTS)
def test_cli_passes_polygon_file_without_replacing_it_with_bounds(
    product, tmp_path, monkeypatch
):
    path, module, workflow_module = _load_cli(product)
    polygon_path = tmp_path / "gebied.gpkg"
    triangle = Polygon([(110000, 515000), (111000, 515000), (110000, 516000)])
    gpd.GeoDataFrame(geometry=[triangle], crs=28992).to_file(
        polygon_path, layer="gebied"
    )
    main = Mock(return_value=tmp_path / "result")
    monkeypatch.setattr(workflow_module, "main", main)
    monkeypatch.setattr(
        "sys.argv",
        [
            str(path),
            "--area-file",
            str(polygon_path),
            "--area-layer",
            "gebied",
            "--data-dir",
            str(tmp_path),
        ],
    )
    module.cli()
    area = main.call_args.kwargs["area"]
    assert area.geometry.equals(triangle)
    assert area_name(area).startswith("polygoon_")
    assert "area_file" not in main.call_args.kwargs
    assert "area_layer" not in main.call_args.kwargs


@pytest.mark.parametrize(
    "arguments",
    [
        ["--area-layer", "gebied"],
        ["--area-file", "missing.gpkg"],
        ["--area-file", "missing.gpkg", "--area", "nederland"],
        ["--area-file", "missing.gpkg", "--bounds", "0", "0", "1", "1"],
        ["--area-file", "missing.gpkg", "--waterbeheercode", "12"],
    ],
)
def test_invalid_file_selection_does_not_start_production(tmp_path, arguments):
    main = Mock()
    with pytest.raises(SystemExit) as result:
        run_cli(
            production_parser("test"),
            main,
            ["--data-dir", str(tmp_path / "new"), *arguments],
        )
    assert result.value.code == 2
    main.assert_not_called()
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("product", PRODUCTS)
def test_runmaker_passes_selected_paths_to_each_workflow(
    tmp_path, monkeypatch, product
):
    import runpy

    if product == "afwateringseenheden":
        from afwateringseenheden import productie

    project = Path(__file__).parents[1]
    monkeypatch.syspath_prepend(str(project))
    monkeypatch.syspath_prepend(str(project / "scripts"))
    from tools.runscript_maken.script import read_commands
    from tools.runscript_maken.waterlagen import RunSettings, _commands

    profile = tmp_path / "Team Water.datastore"
    profile.write_text(
        "DATA_DIR=./data\nBAG_FILE=./bronnen/bag.gpkg\nTOP10NL_FILE=./kaarten/top10.gpkg\n",
        encoding="utf-8",
    )
    output = tmp_path / "andere resultaten"
    options = RunSettings(
        (product,),
        ("--area", "nederland"),
        "proef",
        output_root=output,
        datastore_file=profile,
    )
    [command] = read_commands(_commands(options)[0])
    executable = ["pixi", "run", "--locked"]
    if product == "afwateringseenheden":
        executable.extend(["--environment", "afwateringseenheden"])
    executable.append(product)
    assert command[: len(executable)] == executable
    path = project / "scripts" / f"{product}.py"
    module = "workflow" if product == "dem" else "productie"
    workflow = Mock(return_value=output)
    if product == "afwateringseenheden":
        monkeypatch.setattr(productie, "main", workflow)
    else:
        package = (
            "wswo_lagen"
            if product in ("dem", "functioneel_landgebruik", "inwoners", "autos")
            else "waterlagen"
        )
        monkeypatch.setattr(f"{package}.{product}.{module}.main", workflow)
    monkeypatch.setenv("WATERLAGEN_DATASTORE", "onjuist.datastore")
    monkeypatch.setattr("sys.argv", [str(path), *command[len(executable) :]])
    runpy.run_path(str(path), run_name="__main__")

    workflow.assert_called_once()
    store = workflow.call_args.kwargs["data_store"]
    assert store.processed_data_dir == output
    assert store.source_data_dir == tmp_path / "data/source_data"
    assert store.bag_file == tmp_path / "bronnen/bag.gpkg"
    assert store.top10nl_path == tmp_path / "kaarten/top10.gpkg"


def test_cli_default_remains_nederland(tmp_path):
    main = Mock(return_value=tmp_path / "result")
    run_cli(production_parser("test"), main, ["--data-dir", str(tmp_path)])
    assert main.call_args.kwargs["area"] == "nederland"


@pytest.mark.parametrize("debug", [False, True])
def test_cli_shows_reason_and_only_debug_shows_traceback(tmp_path, capsys, debug):
    reason = "Landgebruik is vergrendeld. Kies een afgeronde run met --landuse-run."
    workflow = Mock(side_effect=RuntimeError(reason))
    arguments = ["--data-dir", str(tmp_path)]
    if debug:
        arguments.append("--debug")

    with pytest.raises(SystemExit) as error:
        run_cli(production_parser("test"), workflow, arguments)

    assert error.value.code == 1
    output = capsys.readouterr().err
    assert f"Productie gestopt: {reason}" in output
    assert ("Traceback" in output) == debug


@pytest.mark.parametrize(
    "values",
    [
        [],
        ["0", "1", "2"],
        ["0", "0", "1", "1", "2"],
        ["a", "0", "1", "1"],
        ["nan", "0", "1", "1"],
        ["0", "0", "inf", "1"],
        ["1", "0", "0", "1"],
        ["0", "1", "1", "0"],
        ["0", "0", "0", "1"],
        ["0", "0", "1", "0"],
        ["0", "0", "1", "1", "--area", "alkmaar"],
        ["0", "0", "1", "1", "--waterbeheercode", "38"],
    ],
)
def test_invalid_bounds_fail_before_io(tmp_path, monkeypatch, values):
    store = Mock(side_effect=AssertionError("DataStore must not start"))
    monkeypatch.setattr("waterlagen._cli.DataStore", store)
    workflow = Mock()
    with pytest.raises(SystemExit) as result:
        run_cli(
            production_parser("test"),
            workflow,
            ["--data-dir", str(tmp_path / "new"), "--bounds", *values],
        )
    assert result.value.code == 2
    store.assert_not_called()
    workflow.assert_not_called()
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("product", PRODUCTS)
def test_cli_accepts_alkmaar_centrum(product, tmp_path, monkeypatch):
    path, module, workflow_module = _load_cli(product)
    main = Mock(return_value=tmp_path / "result")
    monkeypatch.setattr(workflow_module, "main", main)
    monkeypatch.setattr(
        "sys.argv",
        [str(path), "--area", "alkmaar_centrum", "--data-dir", str(tmp_path)],
    )
    module.cli()
    main.assert_called_once()
    assert main.call_args.kwargs["area"] == "alkmaar_centrum"


@pytest.mark.parametrize(
    "arguments",
    [
        ["--workers", "0"],
        ["--workers", "-1"],
        ["--workers", "1.5"],
        ["--area", "../x"],
        ["--resume"],
        ["--refresh-sources", "--run-id", "x", "--overwrite"],
        ["--refresh-sources", "--offline"],
    ],
)
def test_invalid_arguments_do_not_start_production(arguments):
    workflow = Mock()
    with pytest.raises(SystemExit) as result:
        run_cli(production_parser("test", workers=True), workflow, arguments)
    assert result.value.code == 2
    workflow.assert_not_called()


@pytest.mark.parametrize("offset", [None, "0", "0.15"])
def test_dem_cli_passes_building_offset(tmp_path, monkeypatch, offset):
    from wswo_lagen.dem import cli as module

    path = "dem"
    main = Mock(return_value=tmp_path / "result")
    monkeypatch.setattr(module.workflow, "main", main)
    arguments = [str(path), "--data-dir", str(tmp_path)]
    if offset is not None:
        arguments.extend(["--building-offset-m", offset])
    monkeypatch.setattr("sys.argv", arguments)
    module.cli()
    main.assert_called_once()
    expected = 0.05 if offset is None else float(offset)
    assert main.call_args.kwargs["config"].building_offset_m == expected


def test_cli_directories_override_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "environment"))
    monkeypatch.setenv("SOURCE_DATA_DIR", str(tmp_path / "environment_sources"))
    main = Mock(return_value=tmp_path / "result")
    run_cli(
        production_parser("test"),
        main,
        [
            "--data-dir",
            str(tmp_path / "cli"),
            "--output-root",
            str(tmp_path / "output"),
            "--area",
            "38",
        ],
    )
    arguments = main.call_args.kwargs
    assert arguments["area"] == "waterschap_38"
    assert arguments["data_store"].source_data_dir == tmp_path / "cli" / "source_data"
    assert arguments["data_store"].processed_data_dir == tmp_path / "output"


def test_offline_missing_and_refresh_once(tmp_path):
    path = tmp_path / "source"
    download = Mock(side_effect=lambda: path.write_text("new"))
    with pytest.raises(FileNotFoundError, match="offline"):
        SourcePreparation(offline=True).ensure(path, download)
    download.assert_not_called()
    path.write_text("old")
    SourcePreparation().ensure(path, download)
    download.assert_not_called()
    preparation = SourcePreparation(refresh=True)
    preparation.ensure(path, download)
    preparation.ensure(path, download)
    download.assert_called_once()
    for arguments in ({"resume": True}, {"overwrite": True}, {"offline": True}):
        options = {
            "refresh_sources": True,
            "offline": False,
            "resume": False,
            "overwrite": False,
        }
        options.update(arguments)
        with pytest.raises(ValueError):
            source_options(None, **options)


def test_failed_cache_preparation_is_retried(tmp_path):
    source, output = tmp_path / "source", tmp_path / "output"
    source.write_text("old")
    build = Mock(side_effect=lambda: output.write_text("prepared"))
    prepare_cached(output, {"input": source}, build)
    prepare_cached(output, {"input": source}, build)
    assert build.call_count == 1
    source.write_text("changed source")
    with pytest.raises(RuntimeError):
        prepare_cached(
            output, {"input": source}, Mock(side_effect=RuntimeError("failed"))
        )
    prepare_cached(output, {"input": source}, build)
    assert build.call_count == 2


@pytest.mark.parametrize(
    "name,size,count",
    [
        ("alkmaar", 5000, 4),
        ("alkmaar", 10000, 2),
        ("alkmaar_centrum", 5000, 1),
        ("alkmaar_centrum", 10000, 1),
    ],
)
def test_named_polygon_is_independent_of_tile_size(name, size, count):
    rows = []
    for y in range(510000, 530000, size):
        for x in range(100000, 120000, size):
            rows.append(
                {
                    "tile_id": f"{x}_{y}",
                    "xmin": x,
                    "ymin": y,
                    "geometry": box(x, y, x + size, y + size),
                }
            )
    grid = gpd.GeoDataFrame(rows, crs=28992)
    area = ProductionArea(name, NAMED_AREAS[name], "EPSG:28992")
    selected = select_area_tiles(grid, area)
    assert len(selected) == count
    assert (
        select_area_tiles(grid, Area(name)).tile_id.tolist()
        == selected.tile_id.tolist()
    )
    assert selected.geometry.union_all().covers(area.geometry)
    assert all(geometry.area == size**2 for geometry in selected.geometry)
    assert area_name("38") == "waterschap_38"


def _start_logging_with_cached_worker_levels(initialize, *args):
    namespaces = ("waterlagen", "test_provider")
    for namespace in namespaces:
        get_logger(namespace).setLevel(logging.WARNING)
    for namespace in namespaces:
        assert not get_logger(f"{namespace}.worker").isEnabledFor(logging.INFO)
    initialize(*args)


def _worker_log(path):
    with tile_logging(path):
        get_logger("waterlagen.worker").info("worker-message")
        get_logger("test_provider.worker").info("producer-worker-record")


def test_logging_collects_spawned_and_nested_records_and_restores_caller(
    tmp_path, caplog
):
    for namespace in ("waterlagen", "test_provider"):
        caplog.set_level(logging.WARNING, logger=namespace)
    monitored = (get_logger("waterlagen.test"), get_logger("test_provider.test"))
    assert not any(logger.isEnabledFor(logging.INFO) for logger in monitored)
    root = logging.getLogger()
    package = logging.getLogger("waterlagen")
    root_state = root.handlers[:], root.level
    package_state = package.handlers[:], package.level, package.propagate
    producer = logging.getLogger("test_provider")
    producer_state = producer.handlers[:], producer.level, producer.propagate
    with production_logging(namespaces=("test_provider",)):
        assert all(logger.isEnabledFor(logging.INFO) for logger in monitored)
        monitored[0].info("preparation-message")
        with run_log(tmp_path / "parent"):
            get_logger("waterlagen.test").info("parent-message")
            with production_logging(), run_log(tmp_path / "nested"):
                get_logger("waterlagen.test").info("nested-message")
                worker_logging = executor_logging()
                with ProcessPoolExecutor(
                    max_workers=1,
                    mp_context=get_context("spawn"),
                    initializer=_start_logging_with_cached_worker_levels,
                    initargs=(
                        worker_logging["initializer"],
                        *worker_logging["initargs"],
                    ),
                ) as pool:
                    pool.submit(_worker_log, tmp_path / "tile.log").result(timeout=30)
    assert not any(logger.isEnabledFor(logging.INFO) for logger in monitored)
    content = (tmp_path / "parent" / "productie.log").read_text()
    for message in (
        "preparation-message",
        "parent-message",
        "nested-message",
        "worker-message",
        "producer-worker-record",
    ):
        assert content.count(message) == 1
    assert not (tmp_path / "nested" / "productie.log").exists()
    assert not (tmp_path / "tile.log").exists()
    assert (root.handlers, root.level) == root_state
    assert (package.handlers, package.level, package.propagate) == package_state
    assert (producer.handlers, producer.level, producer.propagate) == producer_state


@pytest.mark.parametrize(
    "method",
    [
        None,
        "nearest",
        "bilinear",
        "cubic",
        "cubic_spline",
        "lanczos",
        "average",
        "min",
        "max",
        "med",
        "q1",
        "q3",
        "gauss",
        "AVERAGE",
    ],
)
def test_afwateringseenheden_dem_resampling_cli(tmp_path, monkeypatch, capsys, method):
    from afwateringseenheden import cli as module

    path = "afwateringseenheden"
    main = Mock(return_value=tmp_path / "result")
    monkeypatch.setattr(module.productie, "main", main)
    arguments = [str(path), "--data-dir", str(tmp_path)]
    if method is not None:
        arguments.extend(["--dem-resampling", method])
    monkeypatch.setattr("sys.argv", arguments)
    if method in {"gauss", "AVERAGE"}:
        with pytest.raises(SystemExit) as error:
            module.cli()
        assert error.value.code == 2
        main.assert_not_called()
    else:
        module.cli()
        assert main.call_args.kwargs["dem_resampling"] == (method or "min")
    main.reset_mock()
    monkeypatch.setattr("sys.argv", [str(path), "--help"])
    with pytest.raises(SystemExit) as error:
        module.cli()
    assert error.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "--dem-resampling" in help_text
    assert (
        "nearest,bilinear,cubic,cubic_spline,lanczos,average,min,max,med,q1,q3"
        in help_text
    )
    assert "standaard: min" in help_text
    main.assert_not_called()


@pytest.mark.parametrize("product", PRODUCTS)
def test_cli_passes_multiple_authorities_as_one_area(product, tmp_path, monkeypatch):
    path, module, workflow_module = _load_cli(product)
    main = Mock(return_value=tmp_path / "result")
    monkeypatch.setattr(workflow_module, "main", main)
    monkeypatch.setattr(
        "sys.argv",
        [str(path), "--waterbeheercode", "13,12,12", "--data-dir", str(tmp_path)],
    )
    module.cli()
    assert main.call_args.kwargs["area"] == "waterschappen_12_13"
