"""Selecteer het datastoreprofiel en start de WSWO-productie."""

from waterlagen_paths import select_datastore


def functioneel_landgebruik() -> None:
    """Start de landgebruikproductie met het gekozen datastoreprofiel."""
    select_datastore()

    from wswo_lagen.functioneel_landgebruik.cli import cli

    cli()


def dem() -> None:
    """Start HydroDEM met het gekozen datastoreprofiel."""
    select_datastore()

    from wswo_lagen.dem.cli import cli

    cli()


def inwoners() -> None:
    """Start de inwonersproductie met het gekozen datastoreprofiel."""
    select_datastore()

    from wswo_lagen.inwoners.cli import cli

    cli()


def autos() -> None:
    """Start de personenautoproductie met het gekozen datastoreprofiel."""
    select_datastore()

    from wswo_lagen.autos.cli import cli

    cli()
