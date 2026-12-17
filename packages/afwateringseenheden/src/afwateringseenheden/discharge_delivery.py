"""Maak een overzicht en een verplaatsbare ZIP van bestaande afvoerkaarten."""

import argparse
import json
import os
import shutil
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZipFile

from .discharge_project_data import saved_raster
from .distribution_archive import (
    copy_with_checksum,
    raster_file_pairs,
    verify_raster_georeference,
)
from .qgis_project import create_discharge_overview, write_project_sources

_GEOTIFF_EXTENSIONS = {".tif", ".tiff"}


def _copy_layers(source: Path, target: Path, tables: dict[str, set[str]]) -> None:
    """Kopieer de gebruikte kaartlagen met hun oorspronkelijke objectnummers."""
    from osgeo import gdal

    if source.suffix.lower() in _GEOTIFF_EXTENSIONS:
        for source_file, target_file in raster_file_pairs(
            source, target, include_overviews=True
        ).values():
            shutil.copyfile(source_file, target_file)
        manifest = source.with_name("scenario.json")
        if manifest.is_file():
            metadata = json.loads(manifest.read_text(encoding="utf-8-sig"))
            record = (metadata.get("bestanden") or {}).get("raster") or {}
            if (
                record
                and source.parent / record.get("naam", "afvoerraster.tif") == source
            ):
                saved_raster(target.parent, metadata)
        verify_raster_georeference(source, target)
        return
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
        editable = {"scenario", "inlaten_doorlaten", "verdeelgroepen"} <= tables.keys()
        # GDAL expands SQL views. Preserve the normalized lookup and its keys.
        selection_view = (
            "stuwselectie_segmenten" in tables
            and original.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='stuwselectie_segmenten' AND type='view'"
            ).fetchone()
        )
        contents = {
            r[0] for r in original.execute("SELECT table_name FROM gpkg_contents")
        }
        if editable or (selection_view and contents == tables.keys()):
            with closing(sqlite3.connect(target)) as copy:
                original.backup(copy)
            return
    with gdal.ExceptionMgr():
        src = gdal.OpenEx(str(source), gdal.OF_VECTOR)
        for name, filters in sorted(tables.items()):
            # A layer with no restriction requires the entire table for that map.
            where = (
                " OR ".join(f"({f})" for f in sorted(filters)) if all(filters) else None
            )
            dst = gdal.VectorTranslate(
                str(target),
                src,
                format="GPKG",
                layers=[name],
                where=where,
                accessMode="update" if target.exists() else None,
                options=["-preserve_fid", "-nomd"],
            )
            layer = src.GetLayerByName(name)
            if where:
                layer.SetAttributeFilter(where)
            if dst.GetLayerByName(name).GetFeatureCount() != layer.GetFeatureCount():
                raise ValueError(f"Objecten ontbreken in {source.name}/{name}.")
            if where:
                layer.SetAttributeFilter(None)
            dst = None
        src = None


def package_project(
    project: Path,
    destination: Path,
    *,
    source_checksums: Mapping[Path, str] | None = None,
    copy_bound_source: Callable[[Path, Path, str], None] | None = None,
) -> Path:
    """Verpak een kaart met de gebruikte bronnen en kopieer gebonden bronnen exact."""
    from osgeo import gdal

    project = project.resolve(strict=True)
    destination = destination.resolve()
    if destination.exists():
        raise FileExistsError(destination)
    if project.suffix.lower() != ".qgz" or destination.suffix.lower() != ".zip":
        raise ValueError("Kies een QGZ-project en een ZIP-bestand.")
    with (
        TemporaryDirectory(prefix="waterlagen-zip-") as directory,
        ZipFile(project) as original,
    ):
        work = Path(directory)
        pack = work / "pakket"
        pack.mkdir()
        (definition,) = [name for name in original.namelist() if name.endswith(".qgs")]
        xml = original.read(definition).decode("utf-8")
        sources: dict[Path, dict[str, set[str]]] = defaultdict(dict)
        paths: dict[Path, str] = {}
        replacements = {}
        for layer in ElementTree.fromstring(xml).findall("./projectlayers/maplayer"):
            uri = layer.findtext("datasource") or ""
            if layer.get("type") == "group" and not uri:
                continue
            provider = layer.findtext("provider")
            if provider == "wms" and "type=xyz" in uri.split("&"):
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
                restriction = ""
                if value in {
                    "hydroobject_secundair",
                    "hydroobject_secundair_niet_verbonden",
                }:
                    restriction = next(
                        (
                            opt.removeprefix("subset=")
                            for opt in options
                            if opt.startswith("subset=")
                        ),
                        "",
                    )
                sources[source].setdefault(value, set()).add(restriction)
                options = [opt for opt in options if opt != table_option]
                options.insert(0, f"layername={value}")
            elif provider != "gdal" or source.suffix.lower() not in _GEOTIFF_EXTENSIONS:
                raise ValueError(f"Kaartbron niet ondersteund: {uri}")
            new_uri = "|".join([rel, *options])
            replacements[uri] = new_uri
        for source, rel in paths.items():
            target = pack / rel
            target.parent.mkdir(parents=True)
            expected = (source_checksums or {}).get(source)
            if expected is None:
                _copy_layers(source, target, sources[source])
            elif copy_bound_source is not None:
                copy_bound_source(source, target, expected)
            elif copy_with_checksum(source, target) != expected:
                raise ValueError(f"De kaartbron is gewijzigd: {source}")
        write_project_sources(
            original, definition, xml, replacements, pack / project.name
        )
        # GDAL bouwt de kaartdata op een kort werkpad. Publiceer de ZIP daarna
        # exclusief vanaf het doelvolume, ook als de run op een andere schijf staat.
        with TemporaryDirectory(dir=destination.parent) as staging:
            candidate = Path(staging) / "kaart.zip"
            with ZipFile(candidate, "w", ZIP_DEFLATED, compresslevel=1) as zipfile:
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
    parser.add_argument(
        "--afstroomgebieden-open",
        type=Path,
        help="Berekende gebieden bij eigen punten met inlaten open",
    )
    parser.add_argument(
        "--afstroomgebieden-dicht",
        type=Path,
        help="Berekende gebieden bij eigen punten met inlaten dicht",
    )
    parser.add_argument("--zip", type=Path, help="Nieuw ZIP-bestand voor de ontvanger")
    args = parser.parse_args()
    if args.zip and args.zip.exists():
        parser.error(f"Het pakket bestaat al: {args.zip}")
    point_areas = {
        state: path
        for state, path in (
            ("open", args.afstroomgebieden_open),
            ("dicht", args.afstroomgebieden_dicht),
        )
        if path is not None
    }
    if args.afvoerkaarten:
        create_discharge_overview(
            args.afvoerkaarten,
            args.project,
            map_base=args.kaartbasis,
            distribution=args.invoer,
            open_areas=args.inlaten_open,
            closed_areas=args.inlaten_dicht,
            point_areas=point_areas,
        )
    elif (
        not args.zip
        or point_areas
        or any((args.kaartbasis, args.invoer, args.inlaten_open, args.inlaten_dicht))
    ):
        parser.error(
            "Geef afvoerkaarten op, of verpak een bestaand project met alleen --zip."
        )
    if args.zip:
        package_project(args.project, args.zip)


if __name__ == "__main__":
    main()
