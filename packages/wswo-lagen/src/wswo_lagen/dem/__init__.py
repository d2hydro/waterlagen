"""Produce a tiled DEM from AHN-DTM and functional land-use building cells."""

from typing import TYPE_CHECKING

from .config import DemConfig

if TYPE_CHECKING:
    from .productie import bouw_dem_tiles

__all__ = ["DemConfig", "bouw_dem_tiles"]


def __getattr__(name: str) -> object:
    if name == "bouw_dem_tiles":
        from .productie import bouw_dem_tiles

        return bouw_dem_tiles
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
