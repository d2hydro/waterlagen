"""Display colors for the actual codes in the land-use CSV."""

from pathlib import Path
from xml.etree import ElementTree as ET

from osgeo import gdal

from waterlagen.raster.legenda import (
    PaletteEntry,
    build_palette_rat,
    publish_cog_with_rat,
    write_palette_qml,
    write_rat_sidecar,
)
from wswo_lagen.functioneel_landgebruik.aanvullen import DONOR_ALLOWED, SOURCE_LAYERS
from wswo_lagen.functioneel_landgebruik.landgebruikstabel import LanduseTable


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
    return publish_cog_with_rat(
        vrt_path,
        raster_path,
        _build_raster_attribute_table(style_path),
        overwrite=overwrite,
    )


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


def build_landuse_palette(table: LanduseTable) -> list[PaletteEntry]:
    """Bepaal labels en kleuren voor de codes uit de gebruikte landgebruikstabel."""
    labels = {0: "0 — NoData / niet ingedeeld"}
    for row in table.rows:
        labels[row.inside] = f"{row.inside} — {row.description}"
    for code in sorted({row.outside for row in table.rows}):
        rows = [row for row in table.rows if row.outside == code]
        preferred = [row for row in rows if row.outside == row.inside + 128]
        descriptions = sorted({row.description for row in preferred or rows})
        labels[code] = f"{code} — {'; '.join(descriptions)} (buitendijks)"

    colors = build_colormap(table)
    return [
        PaletteEntry(code, label, *colors[code])
        for code, label in sorted(labels.items())
    ]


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
    return write_palette_qml(raster_path, build_landuse_palette(table))


_SOURCE_PALETTE = (
    PaletteEntry(0, "Geen bron", 0, 0, 0, 0),
    PaletteEntry(1, "Ondersteunend waterdeel", 44, 123, 182, 255),
    PaletteEntry(2, "Begroeid terreindeel", 125, 190, 90, 255),
    PaletteEntry(3, "Onbegroeid terreindeel", 166, 128, 84, 255),
    PaletteEntry(4, "Functioneel gebied (vlak)", 185, 105, 185, 255),
    PaletteEntry(5, "Functioneel gebied (multivlak)", 116, 71, 154, 255),
    PaletteEntry(6, "Terrein", 100, 155, 90, 255),
    PaletteEntry(7, "Gewasperceel", 222, 209, 94, 255),
    PaletteEntry(8, "Ondersteunend wegdeel", 230, 127, 100, 255),
    PaletteEntry(9, "Wegdeel", 210, 85, 70, 255),
    PaletteEntry(10, "Pand", 235, 180, 65, 255),
    PaletteEntry(11, "Gemaal", 78, 189, 190, 255),
    PaletteEntry(12, "Waterdeel", 0, 130, 255, 255),
)


def build_landuse_source_rat() -> gdal.RasterAttributeTable:
    """Build the land-use source table with labels and donor eligibility."""
    rat = build_palette_rat(_SOURCE_PALETTE)
    rat.CreateColumn("Source", gdal.GFT_String, gdal.GFU_Generic)
    rat.CreateColumn("DonorAllowed", gdal.GFT_Integer, gdal.GFU_Generic)
    for row, entry in enumerate(_SOURCE_PALETTE):
        rat.SetValueAsString(row, 6, SOURCE_LAYERS.get(entry.value, ""))
        rat.SetValueAsInt(row, 7, int(DONOR_ALLOWED.get(entry.value, False)))
    return rat


def create_landuse_source_cog(
    vrt_path: Path, raster_path: Path, *, overwrite: bool = False
) -> Path:
    """Publish the source codes together with labels and donor eligibility."""
    rat = build_landuse_source_rat()
    publish_cog_with_rat(vrt_path, raster_path, rat, overwrite=overwrite)
    write_palette_qml(raster_path, _SOURCE_PALETTE)
    return raster_path
