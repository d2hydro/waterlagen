"""Common command-line contract for the five production entry points."""

import argparse
from collections.abc import Callable, Sequence
from datetime import timedelta
from multiprocessing import freeze_support
from pathlib import Path
from time import monotonic

from waterlagen._production import add_run_arguments, validate_run_options
from waterlagen._run_logging import production_logging
from waterlagen.areas import NAMED_AREAS, area_from_bounds, area_from_file, area_name
from waterlagen.datastore import DataStore
from waterlagen.logger import get_logger
from waterlagen.settings import settings


def positive_int(value: str) -> int:
    """Parse a strictly positive command-line integer."""
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("Moet minstens 1 zijn")
    return number


def production_parser(
    description: str, *, workers: bool = False, clip_outputs: bool = False
) -> argparse.ArgumentParser:
    """Build shared help, area, storage, source and run options."""
    parser = argparse.ArgumentParser(
        description=description,
        allow_abbrev=False,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    clip_help = (
        "uitvoer wordt afgeknipt" if clip_outputs else "uitvoer wordt niet afgeknipt"
    )
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "--area",
        default="nederland",
        help=(
            f"Invoergebied: nederland, {', '.join(NAMED_AREAS)} of waterschap_CODE; "
            f"{clip_help}"
        ),
    )
    selection.add_argument(
        "--bounds",
        nargs=4,
        type=float,
        metavar=("XMIN", "YMIN", "XMAX", "YMAX"),
        help=f"Rechthoekige invoerselectie in project-CRS {settings.crs}; {clip_help}",
    )
    selection.add_argument(
        "--area-file",
        type=Path,
        help=f"Polygoonbestand (GeoPackage of GeoJSON) als invoergebied; {clip_help}",
    )
    parser.add_argument(
        "--area-layer",
        help="Laag in --area-file; vereist bij meerdere polygoonlagen",
    )
    selection.add_argument(
        "--waterbeheercode",
        help="Eén of meer waterschapscodes met komma's, bijvoorbeeld 12,13; samen één gebied en bij afwateringseenheden ook selectie van doelen",
    )
    parser.add_argument(
        "--data-dir", type=Path, help="Gegevensmap; standaard uit DataStore/.datastore"
    )
    parser.add_argument(
        "--output-root", type=Path, help="Productiemap; standaard processed_data_dir"
    )
    parser.add_argument(
        "--datastore", type=Path, help="Bestand met de bron- en resultaatpaden"
    )
    parser.add_argument(
        "--ahn-download-dir",
        type=Path,
        help="Sta lokale downloads uit een alleen-lezen AHN-bron toe in deze map",
    )
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument(
        "--refresh-sources",
        action="store_true",
        help="Bronnen vernieuwen; vereist een nieuwe run",
    )
    sources.add_argument(
        "--offline",
        action="store_true",
        help="Alleen lokale bronnen gebruiken; ontbrekende bronnen geven een fout",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Diagnostische details in het productielog opnemen",
    )
    if workers:
        parser.add_argument(
            "--workers",
            type=positive_int,
            help="Aantal werkprocessen; standaard de productinstelling",
        )
    add_run_arguments(parser)
    return parser


def run_cli(
    parser: argparse.ArgumentParser,
    workflow: Callable[..., Path],
    argv: Sequence[str] | None = None,
    *,
    transform: Callable[[dict], dict] | None = None,
    log_namespaces: tuple[str, ...] = (),
    terminal_steps: bool = False,
) -> None:
    """Validate before I/O, configure logging explicitly, then invoke the Python API."""
    freeze_support()
    arguments = vars(parser.parse_args(argv))
    profile = arguments.pop("datastore", None)
    debug = arguments.pop("debug")
    data_dir = arguments.pop("data_dir")
    output_root = arguments.pop("output_root")
    try:
        bounds = arguments.pop("bounds")
        area_file = arguments.pop("area_file")
        area_layer = arguments.pop("area_layer")
        authority = arguments.pop("waterbeheercode")
        if area_layer is not None and area_file is None:
            raise ValueError("--area-layer vereist --area-file")
        if area_file is not None:
            arguments["area"] = area_from_file(area_file, layer=area_layer)
        elif bounds is not None:
            arguments["area"] = area_from_bounds(bounds)
        else:
            arguments["area"] = area_name(authority or arguments["area"])
        validate_run_options(
            arguments["run_id"],
            resume=arguments["resume"],
            overwrite=arguments["overwrite"],
        )
        if arguments["refresh_sources"] and (
            arguments["resume"] or arguments["overwrite"]
        ):
            raise ValueError("--refresh-sources vereist een nieuwe run")
        if transform is not None:
            arguments = transform(arguments)
    except ValueError as error:
        parser.error(str(error))
    options = {}
    download_dir = arguments.pop("ahn_download_dir", None)
    if download_dir:
        options["ahn_download_dir"] = download_dir.resolve()
    if profile is not None:
        if not profile.is_file():
            parser.error(f"Datastorebestand ontbreekt: {profile}")
        options["_env_file"] = (profile.resolve(),)
    if data_dir is not None:
        options.update(
            data_dir=data_dir,
            source_data_dir=data_dir / "source_data",
            processed_data_dir=data_dir / "processed_data",
        )
    if output_root is not None:
        options["processed_data_dir"] = output_root
    with production_logging(
        debug=debug, namespaces=log_namespaces, terminal_steps=terminal_steps
    ):
        started = monotonic()
        try:
            result = workflow(data_store=DataStore(**options), **arguments)
        except Exception as error:  # noqa: BLE001 - application boundary reports errors with a nonzero exit
            get_logger(__name__).error("Productie gestopt: %s", error, exc_info=debug)
            raise SystemExit(1) from None
        elapsed = timedelta(seconds=int(monotonic() - started))
        get_logger(__name__).info(
            "Productie voltooid: %s. Verstreken tijd %s.",
            result,
            elapsed,
            extra={"terminal_step": True},
        )
