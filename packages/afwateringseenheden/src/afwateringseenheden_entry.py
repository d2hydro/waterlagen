"""Selecteer het datastoreprofiel en start de productie."""

from waterlagen_paths import select_datastore


def main() -> None:
    """Start de productie met het gekozen datastoreprofiel."""
    select_datastore()

    from afwateringseenheden.cli import cli

    cli()
