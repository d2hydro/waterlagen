"""Lees gedeelde AHN-tegels en bewaar ontbrekende downloads in een schrijfbare map."""

import os
import tempfile
from pathlib import Path

from waterlagen.datastore import DataStore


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


def download_target(store: DataStore, source: Path, version: int, missing: int) -> Path:
    """Kies een schrijfbare map voor de ontbrekende AHN-tegels."""
    if writable(source):
        return source

    generation = f"AHN{version}"
    target = store.ahn_download_directory / generation
    if _prepare_download_directory(target):
        return target

    if (
        store.ahn_download_dir is None
        and os.getenv("WATERLAGEN_INTERACTIVE_DOWNLOAD") == "1"
    ):
        from tkinter import filedialog

        choice = filedialog.askdirectory(title="Schrijfbare AHN-downloadmap kiezen")
        if not choice:
            raise OSError("Download geannuleerd.")
        chosen = Path(choice)
        target = chosen / generation
        if _prepare_download_directory(target):
            store.ahn_download_dir = chosen
            return target

    raise PermissionError(
        f"Downloadmap voor {missing} {generation}-tegels is niet schrijfbaar: {target}. "
        "Kies een schrijfbare AHN-downloadmap in de datastore."
    )
