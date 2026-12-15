"""Bestandspaden en exclusieve promotie van een gecontroleerde pakketmap."""

import ctypes
import os
import re
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

from wswo_lagen.publication_inventory import (
    LAYER_DIRECTORIES,
    PUBLICATION_VERSION_PATTERN,
)

_PACKAGE_MARKERS = ("PROVENANCE.json", "METADATA.jsonld", "SHA256SUMS.txt")
_VERSION_DIRECTORY = re.compile(PUBLICATION_VERSION_PATTERN)


class _RegularFileAncestor(NotADirectoryError):
    def __init__(self, path: Path) -> None:
        super().__init__(f"Geen map in het gekozen pad: {path}")
        self.path = path


def _plain_absolute_path(path: Path) -> Path:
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


def _windows_protection_spelling(path: Path) -> Path:
    if os.name != "nt":
        return path
    components = [
        part if part == ".." else part.rstrip(" .") for part in path.parts[1:]
    ]
    if not all(components):
        raise ValueError(f"Windows-pad bevat een ambigue mapnaam: {path}")
    return Path(path.anchor, *components)


def _require_unambiguous_spelling(path: Path) -> None:
    if _windows_protection_spelling(path) != path:
        raise ValueError(
            f"Windows-pad bevat een naam met afsluitende punt of spatie: {path}"
        )


def plain_path(path: Path) -> Path:
    """Geef het absolute I/O-pad zonder verwijzingen of ambigue Windows-namen."""
    path = _plain_absolute_path(path)
    _require_unambiguous_spelling(path)
    return path


def same_or_below(candidate: Path, protected: Path) -> bool:
    """Vergelijk met plain_path gecontroleerde paden via fysieke voorouders."""
    if candidate.is_relative_to(protected):
        return True

    # Een nog ontbrekende bestemming heeft wel een bestaande voorouder.
    # Vergelijk vanaf die map om ook verschillende Windows-padspellingen te herkennen.
    for anchor in (protected, *protected.parents):
        try:
            anchor_stat = anchor.stat()
        except FileNotFoundError:
            continue
        suffix = protected.relative_to(anchor)
        break
    else:
        return False

    for parent in (candidate, *candidate.parents):
        try:
            parent_stat = parent.stat()
        except FileNotFoundError:
            continue
        if os.path.samestat(parent_stat, anchor_stat) and candidate.relative_to(
            parent
        ).is_relative_to(suffix):
            return True
    return False


def require_separate(*paths: Path) -> None:
    """Weiger gelijkheid en geneste mappen tussen run, uitvoer en rapporten."""
    for index, first in enumerate(paths):
        for second in paths[index + 1 :]:
            if same_or_below(first, second) or same_or_below(second, first):
                raise ValueError(
                    f"Run, uitvoer en rapporten moeten apart staan: {first}, {second}"
                )


def _require_outside_package(path: Path) -> None:
    for folder in (path, *path.parents):
        version_folder = (
            folder.parent.name.casefold() in LAYER_DIRECTORIES.values()
            and _VERSION_DIRECTORY.fullmatch(folder.name) is not None
        )
        if version_folder or any(
            os.path.lexists(folder / marker) for marker in _PACKAGE_MARKERS
        ):
            raise ValueError(f"Schrijflocatie ligt in een publicatiepakket: {folder}")


def _write_location(path: Path) -> tuple[Path, tuple[Path, ...]]:
    literal = _plain_absolute_path(path)
    boundaries = []
    for spelling, physical in _protection_locations(literal):
        if isinstance(physical, _RegularFileAncestor):
            raise physical
        _require_outside_package(spelling)
        if physical != spelling:
            _require_outside_package(physical)
        boundaries.append(physical)
    return literal, tuple(boundaries)


def publication_write_path(path: Path) -> Path:
    """Geef de veilige originele schrijflocatie buiten versie- en pakketmappen."""
    literal, _ = _write_location(path)
    _require_unambiguous_spelling(literal)
    return literal


def _resolve_path(path: Path, *, require_directory: bool = True) -> Path | None:
    try:
        resolved = path.resolve(strict=True)
    except FileNotFoundError:
        # Een bestaande link zonder doel maakt de fysieke grens onbewijsbaar.
        try:
            path.lstat()
        except FileNotFoundError:
            return None
        raise
    if require_directory:
        mode = resolved.stat().st_mode
        if stat.S_ISREG(mode):
            _plain_absolute_path(path)
            raise _RegularFileAncestor(resolved)
        if not stat.S_ISDIR(mode):
            raise NotADirectoryError(f"Geen map in het gekozen pad: {resolved}")
    return resolved


def _physical_protection_boundary(path: Path) -> Path:
    """Bepaal de fysieke schrijfgrens, ook als het gekozen pad nog niet bestaat."""
    path = path.absolute()
    parts = path.parts
    windows_parent_reference = os.name == "nt" and ".." in parts
    prefix = Path(path.anchor)
    parent = prefix.resolve(strict=True)
    missing: list[Path] = []
    for position, part in enumerate(parts[1:], start=2):
        previous = prefix
        prefix /= part
        # Windows werkt `..` lexicaal uit. Onderzoek wel ieder oorspronkelijk
        # prefix, ook als een latere `..` een link uit het pad verwijdert.
        native = None
        if os.name == "nt":
            native = (
                Path(os.path.abspath(prefix)) if windows_parent_reference else prefix
            )
        if part == "..":
            if native is not None:
                resolved = _resolve_path(native)
                if resolved is not None:
                    parent = resolved
                    missing.clear()
                    continue
                if len(missing) < 2 or native != missing[-2]:
                    raise FileNotFoundError(
                        f"Fysieke bovenliggende map ontbreekt: {native}"
                    )
            if missing:
                missing.pop()
            else:
                parent = parent.parent
            continue
        candidate = (
            native
            if native is not None
            else (missing[-1] if missing else parent) / part
        )
        if missing:
            if candidate.parent != missing[-1]:
                raise ValueError(
                    f"Fysieke bovenliggende map is niet aantoonbaar: {candidate}"
                )
            missing.append(candidate)
            continue

        resolved = _resolve_path(candidate, require_directory=position < len(parts))
        if resolved is None:
            if windows_parent_reference and candidate.parent != Path(
                os.path.abspath(previous)
            ):
                raise ValueError(
                    f"Fysieke bovenliggende map is niet aantoonbaar: {candidate}"
                )
            missing.append(candidate)
        else:
            parent = resolved
    return _plain_absolute_path(parent.joinpath(*(entry.name for entry in missing)))


def _protection_locations(
    path: Path,
) -> Iterator[tuple[Path, Path | _RegularFileAncestor]]:
    """Lever mogelijke spellingen en hun fysieke grenzen uitsluitend voor bescherming."""
    path = path.absolute()
    alias = _windows_protection_spelling(path)
    spellings = (path,) if alias == path else (alias, path)
    for spelling in spellings:
        try:
            boundary: Path | _RegularFileAncestor = _physical_protection_boundary(
                spelling
            )
        except _RegularFileAncestor as error:
            if ".." in spelling.parts:
                raise
            boundary = error
        yield spelling, boundary


def preflight_report_location(
    reports_root: Path, protected_directory: Path
) -> tuple[Path, Path | OSError | ValueError]:
    """Bepaal waar gerapporteerd mag worden, ook als het gekozen invoerpad ongeldig is."""
    reports, report_boundaries = _write_location(reports_root)
    try:
        selection: Path | OSError | ValueError = plain_path(protected_directory)
    except (OSError, ValueError) as selection_error:
        selection = selection_error
    # De opgeloste paden dienen alleen om de fysieke schrijfgrens te bepalen.
    try:
        protected_boundaries = []
        for _, physical in _protection_locations(protected_directory):
            if isinstance(physical, _RegularFileAncestor):
                if isinstance(selection, Path):
                    selection = physical
                elif not isinstance(selection, NotADirectoryError):
                    raise physical
                protected_boundaries.append(physical.path)
            else:
                protected_boundaries.append(physical)
    except (OSError, ValueError, RuntimeError) as resolution_error:
        if isinstance(selection, (OSError, ValueError)):
            raise selection from resolution_error
        raise
    for report in report_boundaries:
        for protected in protected_boundaries:
            require_separate(report, protected)
    _require_unambiguous_spelling(reports)
    return reports, selection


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
