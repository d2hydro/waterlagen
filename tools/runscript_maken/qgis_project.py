"""Maak een QGIS-project met de PyQGIS-installatie op de werkplek."""

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import zlib
from collections.abc import Callable
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile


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
    if os.name == "nt":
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
    """Schrijf de stationaire afvoerkaart en haar controlelagen als QGIS-project."""
    return _create_project(area, "_discharge_project_writer.py")


def _create_project(
    area: Path, writer: str, verify: Callable[[Path, Path], None] | None = None
) -> Path:
    project = area.with_suffix(".qgz")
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
    command = _qgis_command(env)
    script = Path(__file__).with_name(writer).read_bytes()
    # The temporary file must sit beside the result for QGIS relative paths.
    fd, filename = tempfile.mkstemp(
        suffix=".qgz", prefix=".waterlagen-", dir=area.parent
    )
    os.close(fd)
    temporary = Path(filename)
    try:
        temporary.unlink()
        env["WATERLAGEN_QGIS_AREA"] = str(area)
        env["WATERLAGEN_QGIS_PROJECT"] = str(temporary)
        _run_qgis(command, env, area.parent, script)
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
