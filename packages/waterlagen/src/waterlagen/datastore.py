"""Configured locations for downloaded sources and produced datasets."""

import os
from collections.abc import Sequence
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

from dotenv import dotenv_values
from pydantic import Field, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from waterlagen_paths import (
    ahn_generation_directory,
    ahn_tile_directory,
    profile_path,
    resolve_profile_values,
)

from waterlagen.logger import get_logger

logger = get_logger(__name__)

_checkout = Path(__file__).resolve().parents[4]
# A source checkout keeps data beside the code. An installed package uses the
# folder it is started from, never a folder inside the Python environment.
repo_root = (
    _checkout
    if (_checkout / "pixi.toml").is_file()
    and (_checkout / "packages/waterlagen/pyproject.toml").is_file()
    else Path.cwd()
)
default_data_path = repo_root / "data"


def _datastore_env_files() -> tuple[Path, ...]:
    """Return datastore config files from lowest to highest precedence."""
    selected = os.getenv("WATERLAGEN_DATASTORE")
    if selected:
        path = Path(selected).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Datastorebestand ontbreekt: {path}")
        return (path,)
    return repo_root / ".datastore", Path.cwd() / ".datastore"


class DataStore(BaseSettings):
    """DataStore to structurally store downloaded and processed data.

    Configure data directories in ``.datastore``:

    ```
    DATA_DIR=path/to/data/dir
    SOURCE_DATA_DIR=path/to/source/data
    PROCESSED_DATA_DIR=path/to/processed/data
    ```

    Attributes
    ----------
    data_dir : Path
        The root for `source_data_dir` and `processed_data_dir`. Defaults to ./data.
    source_data_dir : Path
        A path for for source data, defaults to `data/source_data`
    processed_data_dir : Path
        A path for for processed data, defaults to `data/processed_data_dir`
    """

    data_dir: Path = default_data_path
    # Always a path after validation; None means 'derive from data_dir'.
    source_data_dir: Path = Field(default=None, validate_default=True)
    processed_data_dir: Path = Field(default=None, validate_default=True)
    functioneel_landgebruik_data_dir: Path | None = None
    bag_data_dir: Path | None = None
    bgt_data_dir: Path | None = None
    brp_data_dir: Path | None = None
    top10nl_data_dir: Path | None = None
    cbs_data_dir: Path | None = None
    hydamo_data_dir: Path | None = None
    administratieve_gebieden_data_dir: Path | None = None
    dijkringen_data_dir: Path | None = None
    waterketen_damo_data_dir: Path | None = None
    osm_data_dir: Path | None = None
    liwo_data_dir: Path | None = None
    brandlagen_data_dir: Path | None = None
    waterverdeling_data_dir: Path | None = None
    ahn_data_dir: Path | None = None
    ahn4_data_dir: Path | None = None
    ahn5_data_dir: Path | None = None
    ahn6_data_dir: Path | None = None
    bag_file: Path | None = None
    bgt_file: Path | None = None
    brp_file: Path | None = None
    top10nl_file: Path | None = None
    ahn_download_dir: Path | None = None
    source_archive_dir: Path | None = None
    source_archive_extra_dir: Path | None = None
    local_sources_dir: Path | None = None
    source_metadata_file: Path | None = None
    software_reference_dir: Path | None = None
    model_config = SettingsConfigDict(
        env_file=None, env_file_encoding="utf-8-sig", extra="ignore"
    )

    def __init__(self, **values: Any) -> None:
        selected: str | Path | Sequence[str | Path] | None = values.pop(
            "_env_file", None
        )
        explicit = selected is not None or bool(os.getenv("WATERLAGEN_DATASTORE"))
        if selected is None:
            selected = _datastore_env_files()
        files = (selected,) if isinstance(selected, (str, Path)) else tuple(selected)
        paths: dict[str, Path | None] = {}
        for entry in files:
            config = Path(entry)
            raw_values = dotenv_values(config, encoding="utf-8-sig", interpolate=False)
            defaults = {} if explicit else dict(os.environ)
            defaults.setdefault("DATA_DIR", "./data")
            for name, raw in resolve_profile_values(raw_values, defaults).items():
                key = name.lower()
                if key in type(self).model_fields and raw:
                    paths[key] = profile_path(config, raw)
        # Explicitly selected profiles supply their own paths, also in child processes.
        if not explicit:
            for key in type(self).model_fields:
                if os.getenv(key.upper()):
                    paths[key] = Path(os.environ[key.upper()])
        if explicit:
            if files:
                paths.setdefault("data_dir", Path(files[-1]).resolve().parent / "data")
            else:
                paths.setdefault("data_dir", default_data_path)
            for key in type(self).model_fields:
                paths.setdefault(key, None)
        values = {**paths, **values, "_env_file": None}
        super().__init__(**values)

    def source_folder(self, source: str) -> Path:
        """Resolve a source directory without creating it."""
        return (
            getattr(self, source + "_data_dir", None) or self.source_data_dir / source
        )

    def ahn_tiles(self, version: int) -> Path:
        """Return the configured or legacy directory for one AHN generation."""
        override = getattr(self, f"ahn{version}_data_dir", None)
        if override is not None:
            return override
        return ahn_tile_directory(self.source_data_dir, version, self.ahn_data_dir)

    def ahn_generation(self, version: int) -> Path:
        """Return the AHN generation root for new products without creating it."""
        return getattr(
            self, f"ahn{version}_data_dir", None
        ) or ahn_generation_directory(self.source_data_dir, version, self.ahn_data_dir)

    def ahn_vrt(self, version: int = 4) -> Path:
        """Return the default VRT path for a generation's standard DTM product."""
        kind = "km" if version == 6 else "top"
        folder = self.ahn_generation(version) / "dtm_05" / kind
        relative = Path(f"ahn{version}") / "dtm_05" / kind / "dtm_05.vrt"
        legacy = self.ahn_tiles(version)
        candidates = (
            folder / "dtm_05.vrt",
            self.ahn_download_directory / relative,
            self.source_data_dir / "ahn_downloads" / relative,
            self.ahn_cache() / relative,
            legacy / f"{legacy.name}.vrt",
        )
        return next((path for path in candidates if path.is_file()), candidates[0])

    @property
    def ahn_download_directory(self) -> Path:
        """Geef de map voor lokale kopieën van ontbrekende AHN-tegels."""
        return self.ahn_download_dir or self.ahn_cache()

    def ahn_cache(self) -> Path:
        """Return the local folder for AHN tiles, indexes and publication lists.

        It stays in ``source_data_dir``, also with shared tile folders, so a
        different results folder does not need a new cache.
        """
        return self.source_data_dir / "ahn"

    def source_file(self, source: str, filename: str) -> Path:
        """Resolve an explicit file and report a missing shared input."""
        chosen = getattr(self, source + "_file", None)
        if chosen is not None:
            if not chosen.is_file():
                raise FileNotFoundError(
                    f"{source.upper()}-bestand ontbreekt: {chosen}. Kies een ander bestand in de datastore."
                )
            return chosen
        return getattr(self, source + "_dir") / filename

    @property
    def top10nl_path(self) -> Path:
        """Return the configured TOP10NL file or the standard GeoPackage."""
        return self.top10nl_file or self.top10nl_dir / "top10nl_Compleet.gpkg"

    @field_validator("source_data_dir", "processed_data_dir", mode="before")
    @classmethod
    def default_directory(cls, v: object, info: ValidationInfo) -> object:
        """Derive missing folders from ``data_dir``; folders are created on use."""
        if v is not None:
            return v
        data_dir = info.data.get("data_dir") or default_data_path
        if info.field_name == "source_data_dir":
            return Path(data_dir) / "source_data"
        return Path(data_dir) / "processed_data"

    @property
    def ahn_dir(self) -> Path:
        if self.ahn_data_dir:
            return self.ahn_data_dir
        ahn_dir = self.source_folder("ahn")
        ahn_dir.mkdir(exist_ok=True, parents=True)
        return ahn_dir

    @property
    def bgt_dir(self) -> Path:
        if self.bgt_data_dir:
            return self.bgt_data_dir
        bgt_dir = self.source_folder("bgt")
        bgt_dir.mkdir(exist_ok=True, parents=True)
        return bgt_dir

    @property
    def bag_dir(self) -> Path:
        if self.bag_data_dir:
            return self.bag_data_dir
        bag_dir = self.source_folder("bag")
        bag_dir.mkdir(exist_ok=True, parents=True)
        return bag_dir

    @property
    def top10nl_dir(self) -> Path:
        if self.top10nl_data_dir:
            return self.top10nl_data_dir
        top10nl_dir = self.source_folder("top10nl")
        top10nl_dir.mkdir(exist_ok=True, parents=True)
        return top10nl_dir

    @property
    def brp_dir(self) -> Path:
        if self.brp_data_dir:
            return self.brp_data_dir
        brp_dir = self.source_folder("brp")
        brp_dir.mkdir(exist_ok=True, parents=True)
        return brp_dir

    @property
    def dijkringen_dir(self) -> Path:
        if self.dijkringen_data_dir:
            return self.dijkringen_data_dir
        dijkringen_dir = self.source_folder("dijkringen")
        dijkringen_dir.mkdir(exist_ok=True, parents=True)
        return dijkringen_dir

    @property
    def hydamo_dir(self) -> Path:
        if self.hydamo_data_dir:
            return self.hydamo_data_dir
        hydamo_dir = self.source_folder("hydamo")
        hydamo_dir.mkdir(exist_ok=True, parents=True)
        return hydamo_dir

    @property
    def waterketen_damo_dir(self) -> Path:
        """Return the directory for the PDOK Waterketen DAMO source."""
        if self.waterketen_damo_data_dir:
            return self.waterketen_damo_data_dir
        waterketen_damo_dir = self.source_folder("waterketen_damo")
        waterketen_damo_dir.mkdir(exist_ok=True, parents=True)
        return waterketen_damo_dir

    @property
    def afwateringseenheden_path(self) -> Path:
        afwateringseenheden_path = self.processed_data_dir / "afwateringseenheden"
        afwateringseenheden_path.mkdir(exist_ok=True, parents=True)
        return afwateringseenheden_path

    @property
    def administratieve_gebieden_dir(self) -> Path:
        if self.administratieve_gebieden_data_dir:
            return self.administratieve_gebieden_data_dir
        administratieve_gebieden_dir = self.source_folder("administratieve_gebieden")
        administratieve_gebieden_dir.mkdir(exist_ok=True, parents=True)
        return administratieve_gebieden_dir

    @property
    def cbs_dir(self) -> Path:
        """Return the directory for source data published by CBS."""
        if self.cbs_data_dir:
            return self.cbs_data_dir
        cbs_dir = self.source_folder("cbs")
        cbs_dir.mkdir(exist_ok=True, parents=True)
        return cbs_dir

    @property
    def vbo_buurt_path(self) -> Path:
        """Return the processed BAG VBO GeoPackage path for compatibility."""
        return self.bag_vbo_path

    @property
    def vbo_buurt_dir(self) -> Path:
        """Return the directory for shared BAG VBO and CBS-buurt outputs."""
        vbo_buurt_dir = self.processed_data_dir / "vbo_buurt"
        vbo_buurt_dir.mkdir(exist_ok=True, parents=True)
        return vbo_buurt_dir

    @property
    def bag_vbo_path(self) -> Path:
        """Return the selected BAG VBO GeoPackage path."""
        return self.vbo_buurt_dir / "bag_vbo.gpkg"

    @property
    def cbs_buurt_path(self) -> Path:
        """Return the CBS buurt polygon GeoPackage path."""
        return self.vbo_buurt_dir / "cbs_buurt.gpkg"

    @property
    def inwoners_dir(self) -> Path:
        """Return the directory for processed inwoners per woon-VBO data."""
        inwoners_dir = self.processed_data_dir / "inwoners"
        inwoners_dir.mkdir(exist_ok=True, parents=True)
        return inwoners_dir

    @property
    def inwoners_path(self) -> Path:
        """Return the processed inwoners per woon-VBO GeoPackage path."""
        return self.inwoners_dir / "inwoners.gpkg"

    @property
    def inwoners_parquet_path(self) -> Path:
        """Return the optional GeoParquet inwoners per woon-VBO output path."""
        return self.inwoners_dir / "inwoners.parquet"

    @property
    def autos_dir(self) -> Path:
        """Return the directory for processed personenauto's per woon-VBO data."""
        autos_dir = self.processed_data_dir / "autos"
        autos_dir.mkdir(exist_ok=True, parents=True)
        return autos_dir

    @property
    def autos_path(self) -> Path:
        """Return the processed personenauto's per woon-VBO GeoPackage path."""
        return self.autos_dir / "autos.gpkg"

    @property
    def autos_parquet_path(self) -> Path:
        """Return the optional GeoParquet personenauto output path."""
        return self.autos_dir / "autos.parquet"


if TYPE_CHECKING:
    datastore: DataStore

_default_datastore: DataStore | None = None
_default_lock = Lock()


def get_default_datastore() -> DataStore:
    """Initialiseer de gedeelde productiedatastore bij het eerste gebruik."""
    global _default_datastore
    with _default_lock:
        if _default_datastore is None:
            _default_datastore = DataStore()
            logger.debug(
                "Initialized datastore with source_data_dir=%s and processed_data_dir=%s",
                _default_datastore.source_data_dir,
                _default_datastore.processed_data_dir,
            )
        return _default_datastore


def __getattr__(name: str) -> DataStore:
    if name == "datastore":
        return get_default_datastore()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
