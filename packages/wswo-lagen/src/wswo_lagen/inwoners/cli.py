"""Produceer inwoners met volledige CBS-buurtcontext."""

from waterlagen._cli import production_parser, run_cli
from wswo_lagen.inwoners import productie


def cli() -> None:
    """Start de productie met het gedeelde opdrachtregelcontract."""
    parser = production_parser(__doc__)
    parser.add_argument(
        "--no-geoparquet",
        dest="write_geoparquet",
        action="store_false",
        help="Alleen GeoPackage schrijven",
    )
    run_cli(parser, productie.main, log_namespaces=("wswo_lagen",))
