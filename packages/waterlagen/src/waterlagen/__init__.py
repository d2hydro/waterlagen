from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING

from waterlagen.datastore import DataStore, get_default_datastore
from waterlagen.settings import settings

__all__ = ["settings", "datastore", "__version__"]

# Importing the submodule installs it on this package under the legacy export's
# name. The public attribute must continue to be the DataStore instance.
globals().pop("datastore", None)
if TYPE_CHECKING:
    datastore: DataStore


def __getattr__(name: str) -> DataStore:
    if name == "datastore":
        return get_default_datastore()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


try:
    __version__ = version("waterlagen")
except PackageNotFoundError:
    __version__ = "0+unknown"
