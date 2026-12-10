"""Start de product-CLI vanuit de gezamenlijke Pixi-omgeving."""

from pathlib import Path

from afwateringseenheden.upstream_cli import cli

if __name__ == "__main__":
    cli(
        project=Path(__file__).resolve().parents[2],
        command=("pixi", "run", "--locked", "bovenstrooms"),
    )
