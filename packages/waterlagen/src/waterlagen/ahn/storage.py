"""Lees gedeelde AHN-tegels en bewaar ontbrekende downloads in een schrijfbare map."""

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from waterlagen.datastore import DataStore
from waterlagen_paths import ahn_tile_directory


@dataclass(frozen=True)
class TileStorage:
    """Resolve one AHN product across configured, local and legacy folders."""

    store: DataStore
    version: int
    product: str
    layout: Literal["top", "km"]

    @property
    def primary(self) -> Path:
        return self.store.ahn_generation(self.version) / self.product / self.layout

    @property
    def local(self) -> Path:
        root = self.store.ahn_download_directory
        if (
            self.primary == self._product_path(root)
            and self.store.ahn_download_dir is None
        ):
            root = self.store.source_data_dir / "ahn_downloads"
        return self._product_path(root)

    def _product_path(self, root: Path) -> Path:
        return root / f"ahn{self.version}" / self.product / self.layout

    def directories(self) -> tuple[Path, ...]:
        """List product folders followed by old locations for that product."""
        store, version = self.store, self.version
        canonical = self._product_path(store.ahn_cache())
        # A local update can replace a read-only copy of the same official sheet.
        candidates = [self.local, self.primary, canonical]
        if store.ahn_data_dir is not None:
            candidates.append(self._product_path(store.ahn_data_dir))
            candidates.append(
                store.ahn_data_dir / f"AHN{version}" / self.product / self.layout
            )
        legacy_downloads = store.source_data_dir / "ahn_downloads"
        if self.product == "dtm_05":
            candidates.extend(
                (
                    store.ahn_tiles(version),
                    ahn_tile_directory(
                        store.source_data_dir, version, store.ahn_data_dir
                    ),
                    ahn_tile_directory(store.source_data_dir, version),
                    store.ahn_download_directory / f"AHN{version}",
                    legacy_downloads / f"AHN{version}",
                )
            )
        else:
            model, size = self.product.split("_")
            for root in dict.fromkeys((store.source_folder("ahn"), store.ahn_cache())):
                folder = (
                    self.product
                    if version == 4
                    else f"AHN{version}_{model.upper()}_{size}m"
                )
                candidates.append(root / folder)
        return tuple(dict.fromkeys(candidates))

    def download_target(
        self, missing: int, *, local_only: bool = False, require_source: bool = True
    ) -> Path:
        """Create the destination for a batch or for product metadata."""
        store, version = self.store, self.version
        if not local_only:
            source = self.primary
            generation_override = getattr(store, f"ahn{version}_data_dir", None)
            anchor = generation_override or store.ahn_data_dir
            if anchor is None or anchor.is_dir():
                if _prepare_download_directory(source):
                    return source
            elif require_source:
                generation = reachable_source(store.ahn_generation(version), version)
                source = generation / self.product / self.layout
                if _prepare_download_directory(source):
                    return source

        # A local-only output can use the canonical cache when it has no override.
        target = (
            self._product_path(store.ahn_download_directory)
            if local_only
            else self.local
        )
        if _prepare_download_directory(target):
            return target
        if target != self.local and _prepare_download_directory(self.local):
            return self.local

        if (
            store.ahn_download_dir is None
            and os.getenv("WATERLAGEN_INTERACTIVE_DOWNLOAD") == "1"
        ):
            from tkinter import filedialog

            choice = filedialog.askdirectory(title="Schrijfbare AHN-downloadmap kiezen")
            if not choice:
                raise OSError("Download geannuleerd.")
            chosen = Path(choice)
            target = self._product_path(chosen)
            if _prepare_download_directory(target):
                store.ahn_download_dir = chosen
                return target

        raise PermissionError(
            f"Downloadmap voor {missing} AHN{version}-tegels is niet schrijfbaar: {target}. "
            "Kies een schrijfbare AHN-downloadmap in de datastore."
        )


def reachable_source(path: Path, version: int) -> Path:
    """Controleer de bronmap voordat tegels worden opgezocht."""
    while not path.is_dir():
        if os.getenv("WATERLAGEN_INTERACTIVE_DOWNLOAD") != "1":
            raise FileNotFoundError(
                f"AHN{version}-bronmap ontbreekt of is onbereikbaar: {path}. Controleer de datastore."
            )
        from tkinter import filedialog, messagebox

        answer = messagebox.askyesnocancel(
            "AHN-bronmap onbereikbaar",
            f"AHN{version}: {path}\n\nJa: opnieuw proberen. Nee: andere bronmap kiezen.",
        )
        if answer is None:
            raise OSError("Run geannuleerd.")
        if not answer:
            choice = filedialog.askdirectory(title=f"AHN{version}-tegelmap kiezen")
            if not choice:
                raise OSError("Run geannuleerd.")
            path = Path(choice)
    return path


def writable(path: Path) -> bool:
    """Controleer of een tijdelijk bestand kan worden aangemaakt."""
    try:
        with tempfile.TemporaryFile(dir=path):
            return True
    except OSError:
        return False


def _prepare_download_directory(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    return writable(path)
