from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .landgebruik_berekenen import (
        FunctioneelLandgebruikLayers,
        FunctioneelLandgebruikSources,
        bouw_functioneel_landgebruik,
    )
    from .parallel import (
        FunctioneelLandgebruikTileJob,
        TileBuildError,
        bouw_functioneel_landgebruik_tiles,
    )

__all__ = [
    "FunctioneelLandgebruikLayers",
    "FunctioneelLandgebruikSources",
    "FunctioneelLandgebruikTileJob",
    "TileBuildError",
    "bouw_functioneel_landgebruik",
    "bouw_functioneel_landgebruik_tiles",
]


def __getattr__(name: str) -> object:
    if name in {
        "FunctioneelLandgebruikLayers",
        "FunctioneelLandgebruikSources",
        "bouw_functioneel_landgebruik",
    }:
        return getattr(import_module(".landgebruik_berekenen", __name__), name)
    if name in {
        "FunctioneelLandgebruikTileJob",
        "TileBuildError",
        "bouw_functioneel_landgebruik_tiles",
    }:
        return getattr(import_module(".parallel", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
