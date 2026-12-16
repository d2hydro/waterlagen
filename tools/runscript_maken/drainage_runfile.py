"""Lees en schrijf de bewerkbare Runmaker-instellingen als TOML."""

import errno
import json
import math
import os
import re
import sys
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

_RUN_STAGING_PREFIX = ".r-"


def _quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _key(value: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return value
    return _quoted(value)


def _value(value: object) -> str:
    if isinstance(value, str):
        return _quoted(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int) or (isinstance(value, float) and math.isfinite(value)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return (
            "{ "
            + ", ".join(f"{_key(key)} = {_value(item)}" for key, item in value.items())
            + " }"
        )
    raise ValueError(f"Ongeldige waarde in de runinstellingen: {value!r}.")


def _without_nulls(value, path: list, unset: list[list]):
    if value is None:
        unset.append(path)
        return None
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            converted = _without_nulls(item, [*path, key], unset)
            if converted is not None:
                result[key] = converted
        return result
    if isinstance(value, (list, tuple)):
        result = []
        for idx, item in enumerate(value):
            converted = _without_nulls(item, [*path, idx], unset)
            result.append("" if converted is None else converted)
        return result
    return value


def _table(data: dict, path: tuple[str, ...], lines: list[str]) -> None:
    tables = []
    for key, value in data.items():
        if isinstance(value, dict) or (
            isinstance(value, list)
            and value
            and all(isinstance(item, dict) for item in value)
        ):
            tables.append((key, value))
        else:
            lines.append(f"{_key(key)} = {_value(value)}")
    for key, value in tables:
        nested = (*path, key)
        name = ".".join(_key(part) for part in nested)
        if isinstance(value, dict):
            lines.extend(["", f"[{name}]"])
            _table(value, nested, lines)
        else:
            for item in value:
                lines.extend(["", f"[[{name}]]"])
                _table(item, nested, lines)


def encode_form(
    values: dict, *, metadata: dict | None = None, snapshot: bool = False
) -> bytes:
    """Codeer een formulier, inclusief uitgeschakelde en onvolledige scenario's."""
    unset: list[list] = []
    form = _without_nulls(
        {
            "version": 1,
            "kind": "snapshot" if snapshot else "run",
            "when": values.get("when", ""),
            "datastore": values.get("datastore"),
            "run": values["run"],
            "production": values.get("production", {}),
            **({"metadata": metadata} if metadata else {}),
        },
        [],
        unset,
    )
    if unset:
        # TOML has no null value. Keep explicit empty form values round-trippable.
        form["unset"] = unset
    lines = []
    _table(form, (), lines)
    return ("\n".join(lines) + "\n").encode("utf-8")


def read_form_bytes(content: bytes, *, snapshot_directory: Path | None = None) -> dict:
    """Lees TOML-instellingen uit een bewerkbare run of een exportsnapshot."""
    try:
        form = tomllib.loads(content.decode("utf-8-sig"))
        if (
            form.get("version") != 1
            or form.get("kind") not in ("run", "snapshot")
            or not isinstance(form.get("run"), dict)
            or not isinstance(form["run"].get("name"), str)
            or not isinstance(form.get("production"), dict)
            or not isinstance(form.get("when"), str)
            or not isinstance(form.get("metadata", {}), dict)
        ):
            raise ValueError("Onbekend formaat")
        for parts in form.pop("unset", []):
            parent = form
            try:
                for key in parts[:-1]:
                    parent = parent[key]
                # Editing a TOML value takes precedence over an earlier empty value.
                if isinstance(parent, list):
                    if parent[parts[-1]] == "":
                        parent[parts[-1]] = None
                elif isinstance(parent, dict):
                    parent.setdefault(parts[-1], None)
            except (KeyError, IndexError, TypeError):
                # A table or array item can have been deleted in a text editor.
                continue
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        raise ValueError(
            "Dit bestand bevat geen geldige Runmaker-instellingen."
        ) from error
    binding = form.get("metadata", {}).get("waterverdeling")
    if binding and form["kind"] == "snapshot" and snapshot_directory is not None:
        filename = binding.get("bestand") if isinstance(binding, dict) else None
        if (
            not isinstance(filename, str)
            or not filename.endswith("-waterverdeling.gpkg")
            or Path(filename).name != filename
            or form["run"].get("source") != filename
        ):
            raise ValueError(
                "De momentopname bevat geen geldige verwijzing naar Waterverdeling."
            )
        form["run"]["source"] = str(snapshot_directory / filename)
    return form


def _relative_path(path: str, folder: Path) -> str:
    """Maak de verwijzing relatief aan de uiteindelijke runmap, ook bij tijdelijke opslag."""
    try:
        return os.path.relpath(path, folder)
    except ValueError:
        # Windows kan geen relatief pad maken tussen twee stations.
        return path


def encode_run(folder: Path, values: dict, metadata: dict) -> bytes:
    """Bewaar alleen in run.toml relatieve verwijzingen. Startopdrachten blijven zelfstandig."""
    run = dict(values["run"])
    metadata = dict(metadata)
    production = dict(values["production"])
    if isinstance(metadata.get("basis_production"), dict):
        metadata["basis_production"] = dict(metadata["basis_production"])
    for record, key in _run_paths(run, metadata, production):
        if record.get(key) and Path(record[key]).is_absolute():
            record[key] = _relative_path(record[key], folder)
    return encode_form(
        {"run": run, "production": production, "when": values.get("when", "")},
        metadata=metadata,
    )


def _run_paths(
    run: dict, metadata: dict, production: dict
) -> Iterator[tuple[dict, str]]:
    """Laat de bronbestanden voor herberekening en de lokale waterverdeling ongemoeid."""
    yield run, "basis"
    yield run, "outputRoot"
    yield metadata, "basis_result"
    yield production, "output_root"
    if isinstance(metadata.get("basis_production"), dict):
        yield metadata["basis_production"], "output_root"


def read_form(path: Path) -> dict:
    """Lees een TOML-runbestand vanaf schijf."""
    if path.suffix.casefold() != ".toml":
        raise ValueError("Kies een runbestand met de extensie .toml.")
    folder = path.resolve().parent
    form = read_form_bytes(path.read_bytes(), snapshot_directory=folder)
    if form["kind"] == "run":
        # Ook oude runbestanden mogen de actieve datastore niet vervangen.
        form.pop("datastore", None)
        for record, key in _run_paths(
            form["run"], form.get("metadata", {}), form["production"]
        ):
            value = record.get(key)
            if value and isinstance(value, str) and not Path(value).is_absolute():
                record[key] = os.path.normpath(folder / value)
    return form


def write_form(path: Path, content: bytes, *, overwrite: bool) -> None:
    """Publiceer het TOML-bestand atomair in de runmap."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as temp:
        staged = Path(temp) / path.name
        staged.write_bytes(content)
        if overwrite:
            staged.replace(path)
        else:
            try:
                if os.name == "nt":
                    staged.rename(path)
                else:
                    path.hardlink_to(staged)
            except FileExistsError:
                raise ValueError(
                    "Deze runnaam bestaat al. Kies een andere naam."
                ) from None


@contextmanager
def initialize_run(folder: Path) -> Iterator[Path]:
    """Publiceer een volledig voorbereid concept onder een vrije runnaam."""
    if folder.exists() or folder.is_symlink():
        raise ValueError(
            "Deze runnaam bestaat al in dit gebied. Kies een vrije runnaam."
        )
    folder.parent.mkdir(parents=True, exist_ok=True)
    if folder.parent.resolve() != folder.parent:
        raise ValueError(f"Deze runmap verwijst naar een andere locatie: {folder}")
    with TemporaryDirectory(prefix=_RUN_STAGING_PREFIX, dir=folder.parent) as temp:
        # Buiten het zoekpatroon voor bestaande runs en ongeacht de runnaamlengte.
        staged = Path(temp) / "r"
        staged.mkdir()
        yield staged
        if folder.parent.resolve() != folder.parent:
            raise ValueError(f"Deze runmap verwijst naar een andere locatie: {folder}")
        rename_run_directory(staged, folder)


def rename_run_directory(source: Path, destination: Path) -> None:
    """Hernoem een concept zonder ooit een andere map te vervangen."""
    try:
        _rename_new_directory(source, destination)
    except FileExistsError as error:
        raise ValueError(
            "Deze runnaam bestaat al in dit gebied. Kies een vrije runnaam."
        ) from error


def _rename_new_directory(source: Path, destination: Path) -> None:
    if os.name == "nt":
        source.rename(destination)
        return
    if sys.platform == "linux":
        import ctypes

        # Een gewone POSIX-rename kan een intussen aangemaakte lege map vervangen.
        rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
        if rename is not None:
            rename.argtypes = (
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_uint,
            )
            rename.restype = ctypes.c_int
            at_fdcwd, rename_noreplace = -100, 1
            if (
                rename(
                    at_fdcwd,
                    os.fsencode(source),
                    at_fdcwd,
                    os.fsencode(destination),
                    rename_noreplace,
                )
                == 0
            ):
                return
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), destination)
    raise OSError(
        errno.ENOTSUP,
        "Dit systeem kan geen nieuwe runmap exclusief publiceren.",
        destination,
    )


def iter_runs(root: Path, pattern: str = "*/run.toml") -> Iterator[tuple[Path, dict]]:
    """Geef leesbare, bewerkbare runbestanden uit de opslagmap terug."""
    for path in root.glob(pattern):
        try:
            if path.resolve() != path:
                continue
            form = read_form(path)
            if form["kind"] == "run":
                yield path, form
        except (OSError, ValueError):
            continue
