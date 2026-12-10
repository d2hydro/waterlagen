"""Maak een overzicht en een verplaatsbare ZIP van bestaande afvoerkaarten."""

import argparse
import os
import re
import shutil
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from .qgis_project import create_discharge_overview


def _copy_layers(source: Path, target: Path, tables: set[str]) -> None:
    """Kopieer de gebruikte kaartlagen met hun oorspronkelijke objectnummers."""
    from osgeo import gdal

    if source.suffix.lower() == ".tif":
        shutil.copyfile(source, target)
        for suffix in (".msk", ".ovr", ".aux.xml"):
            sidecar = Path(str(source) + suffix)
            if sidecar.exists():
                shutil.copyfile(sidecar, str(target) + suffix)
        return
    if {"scenario", "inlaten_doorlaten", "verdeelgroepen"} <= tables:
        # Bewaar ook beheermetadata, constraints en de opgeslagen QGIS-stijlen.
        with closing(
            sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
        ) as original:
            with closing(sqlite3.connect(target)) as copy:
                original.backup(copy)
        return
    with gdal.ExceptionMgr():
        src = gdal.OpenEx(str(source), gdal.OF_VECTOR)
        dst = gdal.VectorTranslate(
            str(target),
            src,
            format="GPKG",
            layers=sorted(tables),
            options=["-preserve_fid", "-nomd"],
        )
        for name in tables:
            if (
                dst.GetLayerByName(name).GetFeatureCount()
                != src.GetLayerByName(name).GetFeatureCount()
            ):
                raise ValueError(f"Objecten ontbreken in {source.name}/{name}.")
        dst = src = None


def package_project(project: Path, destination: Path) -> Path:
    """Verpak een Waterlagen-overzicht met de lokale bronnen die het gebruikt."""
    from osgeo import gdal

    project = project.resolve(strict=True)
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError(destination)
    if project.suffix.lower() != ".qgz" or destination.suffix.lower() != ".zip":
        raise ValueError("Kies een QGZ-project en een ZIP-bestand.")
    with (
        TemporaryDirectory(dir=destination.parent) as directory,
        ZipFile(project) as original,
    ):
        work = Path(directory)
        pack = work / "pakket"
        pack.mkdir()
        (definition,) = [name for name in original.namelist() if name.endswith(".qgs")]
        xml = original.read(definition).decode("utf-8")
        sources = defaultdict(set)
        paths: dict[Path, str] = {}
        replacements = {}
        for layer in ElementTree.fromstring(xml).findall("./projectlayers/maplayer"):
            uri = layer.findtext("datasource") or ""
            provider = layer.findtext("provider")
            if provider == "wms" and uri.startswith("type=xyz"):
                continue
            filename, *options = uri.split("|")
            source = (project.parent / filename).resolve(strict=True)
            rel = paths.setdefault(
                source, f"./kaartdata/{len(paths) + 1:02}/{source.name}"
            )
            if provider == "ogr" and source.suffix.lower() == ".gpkg":
                table_option = next(
                    (
                        opt
                        for opt in options
                        if opt.startswith(("layername=", "layerid="))
                    ),
                    "layerid=0",
                )
                key, value = table_option.split("=", 1)
                if key == "layerid":
                    with gdal.ExceptionMgr():
                        db = gdal.OpenEx(str(source), gdal.OF_VECTOR)
                        value = db.GetLayer(int(value)).GetName()
                        db = None
                sources[source].add(value)
                options = [opt for opt in options if opt != table_option]
                options.insert(0, f"layername={value}")
            elif provider != "gdal" or source.suffix.lower() != ".tif":
                raise ValueError(f"Kaartbron niet ondersteund: {uri}")
            new_uri = "|".join([rel, *options])
            replacements[escape(uri)] = escape(new_uri)
        for source, rel in paths.items():
            target = pack / rel
            target.parent.mkdir(parents=True)
            _copy_layers(source, target, sources[source])
        if replacements:
            # Werk zowel datasource als de source-attributen in de lagenboom bij.
            pattern = "|".join(
                map(re.escape, sorted(replacements, key=len, reverse=True))
            )
            xml = re.sub(
                r'(?<=[">])(?:' + pattern + r')(?=["<])',
                lambda m: replacements[m[0]],
                xml,
            )
        with ZipFile(pack / project.name, "w", ZIP_DEFLATED) as portable:
            for entry in original.infolist():
                portable.writestr(
                    entry,
                    xml.encode()
                    if entry.filename == definition
                    else original.read(entry),
                )
        candidate = work / "kaart.zip"
        with ZipFile(candidate, "w", ZIP_DEFLATED, compresslevel=5) as zipfile:
            for item in sorted(pack.rglob("*")):
                if item.is_file():
                    zipfile.write(item, item.relative_to(pack))
        if os.name == "nt":
            candidate.rename(destination)
        else:
            os.link(candidate, destination)
    return destination


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "project", type=Path, help="Uitvoerproject, of bestaand project om te verpakken"
    )
    parser.add_argument(
        "afvoerkaarten", type=Path, nargs="*", help="afvoerkaart.gpkg per scenario"
    )
    parser.add_argument(
        "--kaartbasis",
        type=Path,
        help="Gedeelde kaartgeometrie bij verschillende basisruns",
    )
    parser.add_argument("--invoer", type=Path, help="Bewerkbaar waterverdeling.gpkg")
    parser.add_argument(
        "--inlaten-open", type=Path, help="Referentiegebieden met inlaten open"
    )
    parser.add_argument(
        "--inlaten-dicht", type=Path, help="Referentiegebieden met inlaten dicht"
    )
    parser.add_argument("--zip", type=Path, help="Nieuw ZIP-bestand voor de ontvanger")
    args = parser.parse_args()
    if args.zip and args.zip.exists():
        parser.error(f"Het pakket bestaat al: {args.zip}")
    if args.afvoerkaarten:
        create_discharge_overview(
            args.afvoerkaarten,
            args.project,
            map_base=args.kaartbasis,
            distribution=args.invoer,
            open_areas=args.inlaten_open,
            closed_areas=args.inlaten_dicht,
        )
    elif not args.zip or any(
        (args.kaartbasis, args.invoer, args.inlaten_open, args.inlaten_dicht)
    ):
        parser.error(
            "Geef afvoerkaarten op, of verpak een bestaand project met alleen --zip."
        )
    if args.zip:
        package_project(args.project, args.zip)


if __name__ == "__main__":
    main()
