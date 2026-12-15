"""Maak een QGIS-project met de PyQGIS-installatie op de werkplek."""

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import zlib
from collections.abc import Callable, Mapping, Sequence
from io import BytesIO
from pathlib import Path
from typing import BinaryIO
from xml.etree import ElementTree
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

_QGIS_TIMEOUT_SECONDS = 300


def _windows_launcher() -> Path | None:
    names = ("python-qgis-ltr.bat", "python-qgis.bat")
    for name in names:
        if found := shutil.which(name):
            return Path(found)

    roots = []
    if osgeo_root := os.environ.get("OSGEO4W_ROOT"):
        roots.append(Path(osgeo_root))
    for variable in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        if program_files := os.environ.get(variable):
            installs = sorted(
                Path(program_files).glob("QGIS*"),
                key=lambda path: tuple(int(n) for n in re.findall(r"\d+", path.name)),
                reverse=True,
            )
            roots.extend(installs)
    if drive := os.environ.get("SystemDrive"):
        roots.append(Path(f"{drive}/OSGeo4W"))

    for root in dict.fromkeys(roots):
        for name in names:
            launcher = root / "bin" / name
            if launcher.is_file():
                return launcher
    return None


def _qgis_command(env: dict[str, str]) -> str | list[str]:
    if os.name == "nt":
        launcher = _windows_launcher()
        if launcher is None:
            raise RuntimeError("Geen QGIS-installatie met PyQGIS gevonden.")
        env["WATERLAGEN_QGIS_LAUNCHER"] = str(launcher)
        cmd = os.environ.get("ComSpec") or str(
            Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cmd.exe"
        )
        return f'"{cmd}" /d /v:off /s /c ""%WATERLAGEN_QGIS_LAUNCHER%" -"'

    if qgis := shutil.which("qgis"):
        python = Path(qgis).resolve().with_name("python3")
        if python.is_file():
            return [str(python), "-"]
    system_python = Path("/usr/bin/python3")
    return [str(system_python if system_python.is_file() else sys.executable), "-"]


def _stop_qgis(process: subprocess.Popen[bytes]) -> None:
    if sys.platform == "win32":
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        taskkill = system_root / "System32" / "taskkill.exe"
        try:
            subprocess.run(
                [str(taskkill), "/pid", str(process.pid), "/t", "/f"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=2,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _run_qgis(
    command: str | list[str], env: dict[str, str], directory: Path, script: bytes
) -> None:
    # Real files keep inherited stdio handles from blocking timeout cleanup.
    with (
        tempfile.TemporaryFile() as stdin,
        tempfile.TemporaryFile() as stdout,
        tempfile.TemporaryFile() as stderr,
    ):
        stdin.write(script)
        stdin.seek(0)
        with subprocess.Popen(
            command,
            env=env,
            cwd=directory,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            start_new_session=os.name != "nt",
        ) as process:
            try:
                returncode = process.wait(timeout=_QGIS_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                _stop_qgis(process)
                raise
        if returncode:
            stdout.seek(0)
            stderr.seek(0)
            detail = (stderr.read() or stdout.read()).decode("utf-8", errors="replace")
            lines = [line.strip() for line in detail.splitlines() if line.strip()]
            error = lines[-1] if lines else f"foutcode {returncode}"
            raise RuntimeError(f"PyQGIS kon het project niet schrijven ({error}).")
        stderr.seek(0)
        for line in stderr:
            if line.startswith(b"Waarschuwing: "):
                logging.getLogger(__name__).warning(
                    line.decode("utf-8", errors="replace").strip()
                )


def _verify_inlet_review_source(project: Path, area: Path) -> None:
    with ZipFile(project) as archive:
        definitions = [name for name in archive.namelist() if name.endswith(".qgs")]
        if len(definitions) != 1:
            raise ValueError(
                f"Het project bevat {len(definitions)} .qgs-bestanden; verwacht één."
            )
        root = ElementTree.fromstring(archive.read(definitions[0]))
    layer = root.find("./projectlayers/maplayer[layername='Inlaten ter controle']")
    if layer is None:
        return
    uri = layer.findtext("datasource") or ""
    local = Path(uri.partition("|")[0])
    expected = area.with_name("inlaten-en-doorlaten.gpkg").resolve()
    if (project.parent / local).resolve() != expected:
        raise RuntimeError(
            "De inlatencontrole verwijst naar een ander GeoPackage dan dat van het scenario."
        )


def create_qgis_project(area: Path) -> Path:
    """Schrijf naast het afvoergebied een zelfstandig te openen kaartproject."""
    return _create_project(area, "_qgis_project_writer.py", _verify_inlet_review_source)


def create_discharge_project(area: Path) -> Path:
    """Schrijf naast de berekening het project voor één afvoerscenario."""
    metadata = area.with_name("scenario.json")
    origin = None
    if metadata.is_file():
        source = json.loads(metadata.read_text(encoding="utf-8-sig")).get(
            "waterverdeling_bron"
        )
        if source and Path(source).is_file():
            origin = Path(source)
    return create_discharge_overview(
        [area], area.with_suffix(".qgz"), distribution=origin
    )


def create_run_project(
    project: Path,
    model: Path,
    *,
    owner: str,
    title: str,
    areas: Sequence[Path],
    discharge: Sequence[Path],
    distribution: Path | None,
) -> Path:
    """Schrijf de Runmaker-kaart voor het model en de bewezen actueel gekozen uitvoer."""
    data = {
        "name": project.name,
        "owner": owner,
        "title": title,
        "folder": str(project.parent),
        "model": str(model),
        "areas": list(map(str, areas)),
        "discharge": list(map(str, discharge)),
        "distribution": str(distribution) if distribution else None,
    }

    def verify_sources(candidate: Path, _area: Path) -> None:
        # QGIS maakt ook bronnen buiten de runmap relatief. Houd de
        # gevalideerde verwijzing naar het externe model op zijn eigen locatie.
        with ZipFile(candidate) as archive:
            (definition,) = [
                name for name in archive.namelist() if name.endswith(".qgs")
            ]
            xml = archive.read(definition).decode("utf-8")
            replacements = {}
            for layer in ElementTree.fromstring(xml).findall(
                "./projectlayers/maplayer"
            ):
                uri = layer.findtext("datasource") or ""
                file, separator, options = uri.partition("|")
                source = (project.parent / file).resolve(strict=True)
                if source.is_relative_to(project.parent):
                    if Path(file).is_absolute():
                        raise ValueError(f"Lokale kaartbron is niet relatief: {file}")
                elif source != model:
                    raise ValueError(f"Onverwachte externe kaartbron: {source}")
                else:
                    replacements[uri] = source.as_posix() + separator + options
            if not replacements:
                return
            with BytesIO() as output:
                write_project_sources(archive, definition, xml, replacements, output)
                contents = output.getvalue()
        candidate.write_bytes(contents)

    with tempfile.TemporaryDirectory(prefix="waterlagen-qgis-") as directory:
        config = Path(directory) / "run.json"
        config.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return _create_project(
            model,
            "_runmaker_project_writer.py",
            verify_sources,
            project=project,
            extra_env={
                "WATERLAGEN_QGIS_RUN": str(config),
                "WATERLAGEN_QGIS_WRITER_DIR": str(Path(__file__).resolve().parent),
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )


def write_project_sources(
    original: ZipFile,
    definition: str,
    xml: str,
    replacements: Mapping[str, str],
    output: Path | BinaryIO,
) -> None:
    """Schrijf een QGZ met gewijzigde bronverwijzingen in lagen en lagenboom."""
    if replacements:
        escaped = {}
        for uri, value in replacements.items():
            escaped[escape(uri)] = escape(value)
            escaped[escape(uri, {'"': "&quot;"})] = escape(value, {'"': "&quot;"})
        pattern = "|".join(map(re.escape, sorted(escaped, key=len, reverse=True)))
        xml = re.sub(
            r'(?<=[">])(?:' + pattern + r')(?=["<])',
            lambda match: escaped[match[0]],
            xml,
        )
    with ZipFile(output, "w", ZIP_DEFLATED) as portable:
        for entry in original.infolist():
            portable.writestr(
                entry,
                xml.encode() if entry.filename == definition else original.read(entry),
            )


def create_discharge_overview(
    scenario_areas: Sequence[Path],
    project: Path,
    *,
    distribution: Path | None = None,
    closed_areas: Path | None = None,
    open_areas: Path | None = None,
    attribution: str | None = None,
    map_base: Path | None = None,
    point_areas: Mapping[str, Path] | None = None,
) -> Path:
    """Schrijf een QGIS-project met één of meer opgeslagen afvoerscenario’s."""
    from .discharge_project_data import (
        comparison_data,
        native_selection,
        overview_data,
    )
    from .management_input import FUNCTIONS

    project = project.resolve()
    data = (
        overview_data(scenario_areas)
        if map_base is None
        else comparison_data(scenario_areas, map_base)
    )
    data["title"] = project.stem
    data["native_selection"] = native_selection(data, closed_areas)
    data.pop("goals", None)
    for scenario in data["scenarios"]:
        scenario.pop("parents", None)
        scenario.pop("hectares", None)
    data["functions"] = sorted(FUNCTIONS)
    for scenario in data["scenarios"]:
        scenario["attribution"] = attribution
    for name, path in (
        ("distribution", distribution),
        ("closed", closed_areas),
        ("opened", open_areas),
    ):
        data[name] = str(path.resolve(strict=True)) if path is not None else None
    data["point_areas"] = {
        state: str(path.resolve(strict=True))
        for state, path in (point_areas or {}).items()
    }
    # Reserve one source directory per project edition. Its name is independent
    # of the QGZ name, so Save As or a rename keeps the same relative source.
    source_dir = Path(tempfile.mkdtemp(prefix="kaartlagen-", dir=project.parent))
    layer_source = source_dir / "kaartlagen.gpkg"

    def verify_layer_source(candidate: Path, _area: Path) -> None:
        if layer_source.is_file() and not _uses_layer_source(candidate, layer_source):
            raise ValueError(
                "De verwijzing naar het GeoPackage met kaartlagen ontbreekt."
            )

    try:
        with tempfile.TemporaryDirectory(prefix="waterlagen-qgis-") as directory:
            config = Path(directory) / "overzicht.json"
            config.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            env = {
                "WATERLAGEN_QGIS_OVERVIEW": str(config),
                "WATERLAGEN_QGIS_WRITER_DIR": str(Path(__file__).resolve().parent),
                "WATERLAGEN_QGIS_LAYERS": str(layer_source),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            return _create_project(
                scenario_areas[0].resolve(),
                "_discharge_project_writer.py",
                verify_layer_source,
                project=project,
                extra_env=env,
            )
    finally:
        # If publication was interrupted, only keep a source actually used by
        # the published project. Another generation reserves a different path.
        if not layer_source.is_file() or not _uses_layer_source(project, layer_source):
            for suffix in ("", "-wal", "-shm", "-journal"):
                layer_source.with_name(layer_source.name + suffix).unlink(
                    missing_ok=True
                )
            source_dir.rmdir()


def _uses_layer_source(project: Path, layer_source: Path) -> bool:
    if not project.is_file():
        return False
    try:
        with ZipFile(project) as archive:
            definition = next(
                name for name in archive.namelist() if name.endswith(".qgs")
            )
            root = ElementTree.fromstring(archive.read(definition))
    except (OSError, BadZipFile, StopIteration, ElementTree.ParseError):
        return False
    expected = layer_source.relative_to(project.parent).as_posix()
    return any(
        (source.text or "").partition("|")[0].removeprefix("./") == expected
        for source in root.findall("./projectlayers/maplayer/datasource")
    )


def _create_project(
    area: Path,
    writer: str,
    verify: Callable[[Path, Path], None] | None = None,
    *,
    project: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> Path:
    project = project or area.with_suffix(".qgz")
    if project.exists() or project.is_symlink():
        raise FileExistsError(f"Het QGIS-project bestaat al: {project.name}")

    env = os.environ.copy()
    for variable in (
        "PYTHONHOME",
        "PYTHONPATH",
        "QGIS_PREFIX_PATH",
        "QT_PLUGIN_PATH",
        "GDAL_DATA",
        "GDAL_DRIVER_PATH",
        "PROJ_DATA",
        "PROJ_LIB",
    ):
        env.pop(variable, None)
    env.update(QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1")
    if extra_env:
        env.update(extra_env)
    command = _qgis_command(env)
    script = Path(__file__).with_name(writer).read_bytes()
    # The temporary file must sit beside the result for QGIS relative paths.
    fd, filename = tempfile.mkstemp(
        suffix=".qgz", prefix=".waterlagen-", dir=project.parent
    )
    os.close(fd)
    temporary = Path(filename)
    try:
        temporary.unlink()
        env["WATERLAGEN_QGIS_AREA"] = str(area)
        env["WATERLAGEN_QGIS_PROJECT"] = str(temporary)
        _run_qgis(command, env, project.parent, script)
        if not temporary.is_file():
            raise RuntimeError("PyQGIS leverde geen projectbestand op.")
        try:
            if verify is not None:
                verify(temporary, area)
        except (BadZipFile, ElementTree.ParseError, ValueError, zlib.error) as error:
            raise RuntimeError(
                f"Het geschreven QGIS-project is onleesbaar ({error})."
            ) from error
        if os.name == "nt":
            temporary.rename(project)
        else:
            os.link(temporary, project)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            f"Het maken van het QGIS-project duurde langer dan {_QGIS_TIMEOUT_SECONDS} seconden."
        ) from error
    finally:
        temporary.unlink(missing_ok=True)
    return project
