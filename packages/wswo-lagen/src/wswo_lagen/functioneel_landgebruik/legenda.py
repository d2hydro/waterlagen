"""Display colors for the actual codes in the land-use CSV."""

import os
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET

from osgeo import gdal

from waterlagen._filesystem import replace_file
from wswo_lagen.functioneel_landgebruik.landgebruikstabel import LanduseTable
from waterlagen.logger import get_logger
from waterlagen.raster.legenda import PaletteEntry, build_palette_rat, write_rat_sidecar
from waterlagen.raster.vrt import create_cog_file, validate_raster_attribute_table

logger = get_logger(__name__)


def _read_qgis_palette(style_path: Path) -> list[PaletteEntry]:
    """Read the exact-value classes already written to the QGIS style."""
    renderer = ET.parse(style_path).find(".//rasterrenderer")
    if renderer is None or renderer.get("type") != "paletted":
        raise ValueError(
            f"QGIS-stijl gebruikt geen palet met unieke waarden: {style_path}"
        )
    palette = renderer.find("colorPalette")
    if palette is None:
        raise ValueError(f"QGIS-stijl bevat geen kleurenpalet: {style_path}")

    entries = []
    seen = set()
    for item in palette.findall("paletteEntry"):
        value = int(item.attrib["value"])
        color = item.attrib["color"]
        if value in seen or len(color) != 7 or not color.startswith("#"):
            raise ValueError(f"Ongeldige of dubbele paletwaarde {value}: {style_path}")
        seen.add(value)
        entries.append(
            PaletteEntry(
                value=value,
                label=item.attrib["label"],
                red=int(color[1:3], 16),
                green=int(color[3:5], 16),
                blue=int(color[5:7], 16),
                alpha=int(item.attrib.get("alpha", "255")),
            )
        )
    if not entries:
        raise ValueError(f"QGIS-stijl bevat geen paletwaarden: {style_path}")
    return entries


def _build_raster_attribute_table(style_path: Path) -> gdal.RasterAttributeTable:
    return build_palette_rat(_read_qgis_palette(style_path))


def write_raster_attribute_table(raster_path: Path, style_path: Path) -> Path:
    """Write the categorical RAT from a QGIS palette to the PAM sidecar.

    Parameters
    ----------
    raster_path, style_path : pathlib.Path
        Destination raster and its exact-value QGIS palette.

    Returns
    -------
    pathlib.Path
        The atomically written compatibility sidecar.
    """
    return write_rat_sidecar(raster_path, _build_raster_attribute_table(style_path))


def create_landuse_cog(
    vrt_path: Path, raster_path: Path, style_path: Path, *, overwrite: bool = False
) -> Path:
    """Publish a land-use COG with matching embedded and sidecar RATs.

    Parameters
    ----------
    vrt_path, raster_path, style_path : pathlib.Path
        Land-use mosaic (GTI or VRT), destination COG and the canonical QGIS
        palette.
    overwrite : bool
        Rebuild the COG. Otherwise reuse a matching embedded RAT, or upgrade
        a previous sidecar-only COG using the mosaic.

    Returns
    -------
    pathlib.Path
        Validated COG. Both RAT representations are required for completion.
    """
    if int(gdal.VersionInfo()) < 3120000:
        raise RuntimeError("Embedded raster attribute tables require GDAL >= 3.12")
    rat = _build_raster_attribute_table(style_path)
    reuse = raster_path.is_file() and not overwrite
    if reuse:
        try:
            validate_raster_attribute_table(raster_path, rat, embedded=True)
        except ValueError:
            reuse = False
    final_sidecar = raster_path.with_name(raster_path.name + ".aux.xml")
    backup_sidecar = final_sidecar.with_name(final_sidecar.name + ".previous")
    if reuse:
        write_raster_attribute_table(raster_path, style_path)
        backup_sidecar.unlink(missing_ok=True)
        logger.info("Reusing land-use COG with embedded RAT: %s", raster_path)
        return raster_path
    staged = raster_path.with_name(f"{raster_path.stem}.publish.tif")
    sidecar = staged.with_name(staged.name + ".aux.xml")
    preserve_staged = False
    try:
        sidecar.unlink(missing_ok=True)
        create_cog_file(vrt_path, staged, overwrite=True, raster_attribute_table=rat)
        write_raster_attribute_table(staged, style_path)
        validate_raster_attribute_table(staged, rat, embedded=True)
        validate_raster_attribute_table(staged, rat)
        # Remove the old external RAT before publishing the new embedded one;
        # otherwise an interrupted second rename could expose conflicting tables.
        if final_sidecar.exists():
            replace_file(final_sidecar, backup_sidecar)
        try:
            replace_file(staged, raster_path)
            replace_file(sidecar, final_sidecar)
        except OSError:
            if staged.exists() and backup_sidecar.exists():
                replace_file(backup_sidecar, final_sidecar)
            raise
        backup_sidecar.unlink(missing_ok=True)
    except PermissionError:
        preserve_staged = True
        logger.error("Validated land-use export retained for recovery: %s", staged)
        raise
    finally:
        if not preserve_staged:
            staged.unlink(missing_ok=True)
            sidecar.unlink(missing_ok=True)
    return raster_path


def build_colormap(table: LanduseTable) -> dict[int, tuple[int, int, int, int]]:
    """Return RGBA colors for CSV codes, with transparent NoData.

    Parameters
    ----------
    table : LanduseTable
        Validated mappings used to classify the raster.

    Returns
    -------
    dict
        Both location codes of a class share a display color. Colors do not
        determine classification or overlap priority.
    """
    colors = {0: (0, 0, 0, 0)}
    # Fixed source precedence preserves the bundled palette, regardless of CSV
    # order: water, buildings, BRP, TOP10NL, roads, other terrain/pumps.
    candidates: dict[int, tuple[int, tuple[int, int, int, int]]] = {}
    for row in table.rows:
        if row.layer == "bgt_waterdeel":
            priority = 0
            color = (0, 130, 255, 255)
        elif row.source == "BAG" or "+ BAG" in row.source:
            priority = 1
            color = (235, 180, 65, 255)
        elif row.source == "BRP":
            priority = 2
            color = (125, 190, 90, 255)
        elif row.source == "TOP10NL":
            priority = 3
            color = (185, 105, 185, 255)
        elif row.layer in {"bgt_wegdeel", "bgt_ondersteunendwegdeel"}:
            priority = 4
            color = (210, 85, 70, 255)
        else:
            priority = 5
            color = (100, 155, 90, 255)
        for code in (row.inside, row.outside):
            candidate = (priority, color)
            if code not in candidates or candidate < candidates[code]:
                candidates[code] = candidate
    colors.update({code: candidate[1] for code, candidate in candidates.items()})
    return colors


def write_qgis_style(raster_path: Path, table: LanduseTable) -> Path:
    """Write a QGIS palette with category labels beside an existing raster.

    Parameters
    ----------
    raster_path : pathlib.Path
        Raster whose same-stem ``.qml`` style is created or replaced.
        The raster itself is not modified.
    table : LanduseTable
        The mapping table used when producing this raster.

    Returns
    -------
    pathlib.Path
        Style file, written atomically. Keep it beside the raster when copying.
    """
    labels = {0: "0 — NoData / niet ingedeeld"}
    for row in table.rows:
        labels[row.inside] = f"{row.inside} — {row.description}"
    for code in sorted({row.outside for row in table.rows}):
        rows = [row for row in table.rows if row.outside == code]
        preferred = [row for row in rows if row.outside == row.inside + 128]
        descriptions = sorted({row.description for row in preferred or rows})
        labels[code] = f"{code} — {'; '.join(descriptions)} (buitendijks)"

    root = ET.Element("qgis", version="3.30", styleCategories="Symbology")
    pipe = ET.SubElement(root, "pipe")
    renderer = ET.SubElement(
        pipe, "rasterrenderer", type="paletted", band="1", opacity="1", alphaBand="-1"
    )
    palette = ET.SubElement(renderer, "colorPalette")
    colors = build_colormap(table)
    for code, label in sorted(labels.items()):
        red, green, blue, alpha = colors[code]
        ET.SubElement(
            palette,
            "paletteEntry",
            value=str(code),
            label=label,
            color=f"#{red:02x}{green:02x}{blue:02x}",
            alpha=str(alpha),
        )
    ET.indent(root)
    target = Path(raster_path).with_suffix(".qml")
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            ET.ElementTree(root).write(stream, encoding="utf-8", xml_declaration=True)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    logger.info("QGIS-legenda geschreven: %s", target)
    return target
