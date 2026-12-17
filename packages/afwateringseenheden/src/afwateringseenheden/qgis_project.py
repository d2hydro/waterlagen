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
from contextlib import suppress
from datetime import datetime
from io import BytesIO
from math import isfinite
from pathlib import Path
from typing import BinaryIO
from xml.etree import ElementTree
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

_QGIS_TIMEOUT_SECONDS = 300
_PAM_STATISTICS = {
    "STATISTICS_MINIMUM",
    "STATISTICS_MAXIMUM",
    "STATISTICS_MEAN",
    "STATISTICS_STDDEV",
    "STATISTICS_VALID_PERCENT",
}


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


def _effective_rasters(
    scenarios: list[dict], directory: Path, *, materialize: bool = False
) -> list[Path]:
    """Make the scaled rasters used by the map without changing the saved scenario."""
    rasters: dict[tuple[str, float], Path] = {}
    created = []
    for index, entry in enumerate(scenarios):
        percentage = entry["raster_percentage"]
        if not entry["raster"] or percentage is None:
            continue
        if not isfinite(percentage) or percentage < 0:
            raise ValueError(f"Ongeldig rasterpercentage voor {entry['name']}.")
        source = Path(entry["raster"])
        key = entry["raster_identity"] or str(source), percentage
        if key not in rasters:
            raster = source
            if materialize or percentage != 100:
                raster = directory / f"specifieke-afvoer-{index + 1}.tif"
                _write_effective_raster(source, raster, percentage)
                created.append(raster)
            rasters[key] = raster
        entry["effective_raster"] = str(rasters[key])
    return created


def _write_effective_raster(source_path: Path, target: Path, percentage: float) -> None:
    """Scale valid pixels, keeping georeferencing and missing pixels in the GeoTIFF."""
    import numpy as np
    import rasterio

    with rasterio.open(source_path, driver="GTiff") as source:
        with rasterio.open(
            target,
            "w",
            driver="GTiff",
            width=source.width,
            height=source.height,
            count=1,
            dtype="float64",
            nodata=np.nan,
            crs=source.crs,
            transform=source.transform,
            tiled=True,
            compress="deflate",
        ) as raster:
            for _, window in raster.block_windows(1):
                values = source.read(1, window=window, masked=True).astype("float64")
                raster.write(
                    (values * (percentage / 100)).filled(np.nan), 1, window=window
                )


def _statistics_only_pam(path: Path) -> bool:
    """Recognize GDAL display statistics for a single-band normalized raster."""
    if path.is_symlink() or not path.is_file():
        return False
    try:
        dataset = ElementTree.parse(path).getroot()
    except (OSError, ElementTree.ParseError):
        return False
    if dataset.tag != "PAMDataset" or dataset.attrib or len(dataset) != 1:
        return False
    (band,) = dataset
    if band.tag != "PAMRasterBand" or band.attrib != {"band": "1"} or len(band) != 1:
        return False
    (metadata,) = band
    if metadata.tag != "Metadata" or metadata.attrib or not len(metadata):
        return False
    if any((node.text or "").strip() for node in (dataset, band, metadata)) or any(
        (node.tail or "").strip() for node in dataset.iter()
    ):
        return False
    keys: set[str] = set()
    for item in metadata:
        key = item.get("key")
        if (
            item.tag != "MDI"
            or len(item)
            or key is None
            or item.attrib != {"key": key}
            or key in keys
        ):
            return False
        keys.add(key)
        value = (item.text or "").strip()
        if key == "STATISTICS_APPROXIMATE" and value == "YES":
            continue
        if key not in _PAM_STATISTICS:
            return False
        try:
            if not isfinite(float(value)):
                return False
        except ValueError:
            return False
    return True


def _share_effective_rasters(
    sources: Sequence[Path], directory: Path
) -> dict[str, str]:
    """Publish each self-contained display raster once per set of output bytes."""
    from .distribution_archive import checksum, raster_file_pairs

    if not sources:
        return {}
    directory.mkdir(exist_ok=True)
    if directory.resolve(strict=True) != directory:
        raise ValueError(f"De kaartlagenmap is een verwijzing: {directory.name}.")
    shared = {}
    for source in sources:
        if len(raster_file_pairs(source, source, include_overviews=True)) != 1:
            raise ValueError(
                f"Het kaartraster heeft onverwachte zijbestanden: {source.name}."
            )
        digest = checksum(source)
        target = directory / f"{digest}.tif"
        try:
            if os.name == "nt":
                source.rename(target)
            else:
                target.hardlink_to(source)
        except FileExistsError:
            if (
                target.is_symlink()
                or not target.is_file()
                or checksum(target) != digest
            ):
                raise ValueError(
                    f"Ongeldig bestaand kaartraster: {target.name}."
                ) from None
        # A digest has its own file stem, so any other file with that stem
        # is a sidecar, including formats outside the input snapshot allowlist.
        sidecars = set(directory.glob(f"{target.stem}.*")) - {target}
        pam = target.with_suffix(".tif.aux.xml")
        if sidecars and (sidecars != {pam} or not _statistics_only_pam(pam)):
            raise ValueError(
                f"Het kaartraster heeft onverwachte zijbestanden: {target.name}."
            )
        shared[str(source)] = str(target)
    return shared


def _compact_waterways(area: Path, destination: Path, table: str) -> bool:
    """Bewaar voor grote sets één geometrie per segment met de nummers van de doelen."""
    import sqlite3
    from contextlib import closing

    import pyogrio

    with closing(sqlite3.connect(area.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM gpkg_contents WHERE table_name = 'waterlopen'"
        ).fetchone():
            return False
        # Bij kleine sets is rechtstreeks tekenen sneller en blijft de brontabel zichtbaar.
        if not db.execute("SELECT 1 FROM waterlopen LIMIT 1 OFFSET 25000").fetchone():
            return False
        columns = {row[1] for row in db.execute("PRAGMA table_info(waterlopen)")}
        if not {"fid", "segment_id", "bron_id", "doel_id"} <= columns:
            return False
        # area_sets schrijft steeds de volledige segmentlijn. Gebruik korte numerieke
        # sleutels, zodat ook eigen doelcodes met komma's of quotes ondubbelzinnig zijn.
        rows = db.execute(
            """
            SELECT w.segment_id, min(w.fid), group_concat(d.fid), count(*), count(d.fid)
            FROM waterlopen w LEFT JOIN doelen d ON w.doel_id = d.doel_id
            GROUP BY w.segment_id
            """
        )
        fids = []
        memberships = {}
        for segment, fid, ids, count, matched in rows:
            if matched != count or segment is None:
                return False
            fids.append(fid)
            memberships[segment] = f",{ids},"
    lines = pyogrio.read_dataframe(
        area, layer="waterlopen", fids=fids, columns=["segment_id", "bron_id"]
    )
    lines["doel_fids"] = lines.segment_id.map(memberships)
    if set(lines.segment_id) != memberships.keys():
        raise ValueError(f"Niet alle waterlopen zijn gelezen uit {area.name}.")
    pyogrio.write_dataframe(lines, destination, layer=table)
    return True


def _new_map_directory(project: Path) -> Path:
    """Reserveer per QGIS-versie eigen lagen, ook bij gelijktijdig schrijven."""
    root = project.parent / "QGIS_hulplagen"
    root.mkdir(exist_ok=True)
    if root.resolve(strict=True) != root:
        raise ValueError(f"De kaartlagenmap is een verwijzing: {root.name}.")
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    number = 1
    while True:
        directory = root / (stamp if number == 1 else f"{stamp}-{number}")
        try:
            directory.mkdir(parents=True)
        except FileExistsError:
            number += 1
            continue
        return directory


def create_run_project(
    project: Path,
    model: Path,
    *,
    owner: str,
    title: str,
    areas: Sequence[Path],
    subareas: Path | None = None,
    discharge: Sequence[Path],
    distribution: Path | None,
) -> Path:
    """Schrijf de Runmaker-kaart voor het model en de bewezen actueel gekozen uitvoer."""
    from .discharge_project_data import (
        stationary_project_scenarios,
        stationary_raster_identity,
    )
    from .management_input import FUNCTIONS, RUN_SCENARIOS
    from .upstream_area_index import index_area_results

    project = project.parent.resolve(strict=True) / project.name
    model = model.resolve(strict=True)
    if distribution is not None:
        distribution = distribution.resolve(strict=True)
    scenarios = stationary_project_scenarios(discharge, distribution)
    # Een analyse kan een model uit een andere run gebruiken. De signaalkaart
    # hoort bij die afwateringseenheden. Een losse signaalkaart kan in QGIS_hulplagen staan.
    signal_file = next(
        (
            folder / "signaalkaart.gpkg"
            for folder in (
                model.parent,
                project.parent,
                project.parent / "QGIS_hulplagen",
            )
            if (folder / "signaalkaart.gpkg").is_file()
            and (folder / "signaalkaart.gpkg").resolve() == folder / "signaalkaart.gpkg"
        ),
        project.parent / "signaalkaart.gpkg",
    )
    data = {
        "name": project.name,
        "owner": owner,
        "title": title,
        "folder": str(project.parent),
        "signal_folder": str(signal_file.parent),
        "model": str(model),
        "areas": list(map(str, areas)),
        "area_labels": {code: row[0] for code, row in RUN_SCENARIOS.items()},
        "subareas": str(subareas) if subareas else None,
        "scenarios": scenarios,
        "functions": sorted(FUNCTIONS),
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
                if layer.get("type") == "group" and not uri:
                    continue
                if layer.findtext("provider") == "wms" and uri.startswith("type=xyz&"):
                    continue
                file, separator, options = uri.partition("|")
                source = (project.parent / file).resolve(strict=True)
                if source.is_relative_to(project.parent):
                    if Path(file).is_absolute():
                        raise ValueError(f"Lokale kaartbron is niet relatief: {file}")
                elif source not in {model, signal_file}:
                    raise ValueError(f"Onverwachte externe kaartbron: {source}")
                else:
                    replacements[uri] = source.as_posix() + separator + options
            if not replacements:
                return
            with BytesIO() as output:
                write_project_sources(archive, definition, xml, replacements, output)
                contents = output.getvalue()
        candidate.write_bytes(contents)

    source_dir = _new_map_directory(project)
    layer_source = source_dir / "kaartlagen.gpkg"
    try:
        for area in areas:
            index_area_results(area, existing=True)
        with (
            tempfile.TemporaryDirectory(
                prefix="raster-", dir=source_dir.parent
            ) as raster_temp,
            tempfile.TemporaryDirectory(prefix="waterlagen-qgis-") as directory,
        ):
            data["waterway_layers"] = {
                str(path): table
                for index, path in enumerate(areas)
                if _compact_waterways(
                    path, layer_source, table := f"waterlopen_{index}"
                )
            }
            generated = _effective_rasters(
                scenarios, Path(raster_temp), materialize=True
            )
            for scenario in scenarios:
                if scenario["raster"]:
                    raster = Path(scenario["raster"])
                    if (
                        stationary_raster_identity(raster)
                        != scenario["raster_identity"]
                    ):
                        raise ValueError(
                            f"Het berekende afvoerraster is gewijzigd: {raster.name}."
                        )
            shared = _share_effective_rasters(generated, source_dir.parent / "rasters")
            for scenario in scenarios:
                if effective := scenario.get("effective_raster"):
                    scenario["effective_raster"] = shared[effective]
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
                    "WATERLAGEN_QGIS_LAYERS": str(layer_source),
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
            )
    finally:
        _discard_unused_sources(project, source_dir, (layer_source,))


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
    source_dir = _new_map_directory(project)
    layer_source = source_dir / "kaartlagen.gpkg"

    generated_sources = [layer_source]

    def verify_layer_source(candidate: Path, _area: Path) -> None:
        for source in generated_sources:
            if source.is_file() and not _uses_layer_source(candidate, source):
                raise ValueError(
                    f"De verwijzing naar kaartlaagbestand {source.name} ontbreekt."
                )

    try:
        generated_sources.extend(_effective_rasters(data["scenarios"], source_dir))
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
        _discard_unused_sources(project, source_dir, generated_sources)


def _discard_unused_sources(
    project: Path, directory: Path, sources: Sequence[Path]
) -> None:
    # Another generation reserves a different source directory.
    if not any(_uses_layer_source(project, source) for source in sources):
        for generated in directory.iterdir():
            generated.unlink(missing_ok=True)
        directory.rmdir()
        # Alleen een lege verzamelmap kan weg. Andere edities en rasters blijven staan.
        with suppress(OSError):
            directory.parent.rmdir()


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
