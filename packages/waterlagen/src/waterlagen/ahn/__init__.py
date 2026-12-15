from importlib import import_module
from typing import TYPE_CHECKING

from .api_config import AHNService

if TYPE_CHECKING:
    from .download import (
        create_download_dir,
        download_ahn,
        get_ahn_rasters,
        get_tiles_features,
    )
    from .interpolate import interpolate_ahn_tiles

__all__ = [
    "AHNService",
    "create_download_dir",
    "download_ahn",
    "get_ahn_rasters",
    "get_tiles_features",
    "interpolate_ahn_tiles",
]


def __getattr__(name: str) -> object:
    if name in {
        "create_download_dir",
        "download_ahn",
        "get_ahn_rasters",
        "get_tiles_features",
    }:
        return getattr(import_module(".download", __name__), name)
    if name == "interpolate_ahn_tiles":
        return getattr(import_module(".interpolate", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
