"""Bestandspaden en exclusieve promotie van een gecontroleerde pakketmap."""

import ctypes
import os
import re
import stat
import sys
from pathlib import Path

from wswo_lagen.publication_inventory import (
    LAYER_DIRECTORIES,
    PUBLICATION_VERSION_PATTERN,
)

_PACKAGE_MARKERS = ("PROVENANCE.json", "METADATA.jsonld", "SHA256SUMS.txt")
_VERSION_DIRECTORY = re.compile(PUBLICATION_VERSION_PATTERN)


def plain_path(path: Path) -> Path:
    """Geef een absoluut pad zonder symlinks, junctions of ouderverwijzingen."""
    if ".." in path.parts:
        raise ValueError(f"Ouderverwijzing in pad: {path}")
    path = path.absolute()
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError(f"Pad bevat een symlink of junction: {component}")
    return path


def require_separate(*paths: Path) -> None:
    """Weiger gelijkheid en geneste mappen tussen run, uitvoer en rapporten."""
    for index, first in enumerate(paths):
        for second in paths[index + 1 :]:
            if first.is_relative_to(second) or second.is_relative_to(first):
                raise ValueError(
                    f"Run, uitvoer en rapporten moeten apart staan: {first}, {second}"
                )


def publication_write_path(path: Path) -> Path:
    """Weiger schrijflocaties in versie- en pakketmappen, ook bij onvolledige pakketten."""
    path = plain_path(path)
    for folder in (path, *path.parents):
        version_folder = (
            folder.parent.name.casefold() in LAYER_DIRECTORIES.values()
            and _VERSION_DIRECTORY.fullmatch(folder.name) is not None
        )
        if version_folder or any(
            os.path.lexists(folder / marker) for marker in _PACKAGE_MARKERS
        ):
            raise ValueError(f"Schrijflocatie ligt in een publicatiepakket: {folder}")
    return path


def directory_was_promoted(stage: Path, target: Path, original: os.stat_result) -> bool:
    """Herken dezelfde map na een onderbroken exclusieve verplaatsing."""
    if os.path.lexists(stage):
        return False
    try:
        return os.path.samestat(original, target.lstat())
    except FileNotFoundError:
        return False


def promote_new_directory(stage: Path, target: Path) -> None:
    """Verplaats de map atomair en weiger ook een bestaand leeg doel."""
    plain_path(stage)
    plain_path(target)
    if os.name == "nt":
        stage.rename(target)
        return
    if sys.platform != "linux":
        raise OSError(
            "Dit platform ondersteunt geen exclusieve promotie van publicatiemappen."
        )
    try:
        rename = ctypes.CDLL(None, use_errno=True).renameat2
    except AttributeError as error:
        raise OSError(
            "Linux renameat2 is niet beschikbaar voor exclusieve promotie."
        ) from error
    rename.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    rename.restype = ctypes.c_int
    at_fdcwd, rename_noreplace = -100, 1
    if rename(
        at_fdcwd, os.fsencode(stage), at_fdcwd, os.fsencode(target), rename_noreplace
    ):
        error_number = ctypes.get_errno()
        raise OSError(error_number, os.strerror(error_number), str(target))
