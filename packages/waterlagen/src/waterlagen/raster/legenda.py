"""Shared palette tables for categorical rasters."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4
from xml.etree import ElementTree as ET

from osgeo import gdal

from waterlagen._filesystem import replace_file
from waterlagen.logger import get_logger
from waterlagen.raster.vrt import validate_raster_attribute_table

logger = get_logger(__name__)


@dataclass(frozen=True)
class PaletteEntry:
    value: int
    label: str
    red: int
    green: int
    blue: int
    alpha: int


def build_palette_rat(entries: Sequence[PaletteEntry]) -> gdal.RasterAttributeTable:
    """Build a thematic RAT with one labeled RGBA row per value."""
    rat = gdal.RasterAttributeTable()
    columns = (
        ("Value", gdal.GFT_Integer, gdal.GFU_MinMax),
        ("Name", gdal.GFT_String, gdal.GFU_Name),
        ("Red", gdal.GFT_Integer, gdal.GFU_Red),
        ("Green", gdal.GFT_Integer, gdal.GFU_Green),
        ("Blue", gdal.GFT_Integer, gdal.GFU_Blue),
        ("Alpha", gdal.GFT_Integer, gdal.GFU_Alpha),
    )
    for name, field_type, usage in columns:
        rat.CreateColumn(name, field_type, usage)
    rat.SetRowCount(len(entries))
    for row, entry in enumerate(entries):
        rat.SetValueAsInt(row, 0, entry.value)
        rat.SetValueAsString(row, 1, entry.label)
        for column, channel in enumerate(
            (entry.red, entry.green, entry.blue, entry.alpha), start=2
        ):
            rat.SetValueAsInt(row, column, channel)

    return rat


def write_rat_sidecar(
    raster_path: Path, rat: gdal.RasterAttributeTable, *, preserve_metadata: bool = True
) -> Path:
    """Atomically write an identical PAM RAT without modifying the raster.

    Parameters
    ----------
    raster_path : pathlib.Path
        Destination raster.
    rat : osgeo.gdal.RasterAttributeTable
        Table to serialize to PAM.
    preserve_metadata : bool, optional
        Retain existing PAM content apart from the first band's RAT.

    Returns
    -------
    pathlib.Path
        The ``.tif.aux.xml`` compatibility sidecar.
    """
    if not raster_path.is_file():
        raise ValueError(f"Raster ontbreekt voor RAT: {raster_path}")
    # Let GDAL serialize the PAM schema using a tiny disposable raster. This
    # also works when the destination already contains the same embedded RAT.
    scratch = f"/vsimem/rat-{uuid4().hex}.tif"
    dataset = None
    try:
        with gdal.config_option("GTIFF_WRITE_RAT_TO_PAM", "YES"):
            dataset = gdal.GetDriverByName("GTiff").Create(scratch, 1, 1, 1)
            dataset.GetRasterBand(1).SetDefaultRAT(rat)
            dataset = None
        validate_raster_attribute_table(Path(scratch), rat)
        generated = ET.fromstring(
            bytes(gdal.VSIGetMemFileBuffer_unsafe(scratch + ".aux.xml"))
        )
    finally:
        dataset = None
        gdal.Unlink(scratch)
        gdal.Unlink(scratch + ".aux.xml")
    sidecar = raster_path.with_name(f"{raster_path.name}.aux.xml")
    root = ET.Element("PAMDataset")
    if preserve_metadata and sidecar.is_file():
        root = ET.parse(sidecar).getroot()
    band = root.find("./PAMRasterBand[@band='1']")
    if band is None:
        band = ET.SubElement(root, "PAMRasterBand", band="1")
    for previous in band.findall("GDALRasterAttributeTable"):
        band.remove(previous)
    table = generated.find("./PAMRasterBand/GDALRasterAttributeTable")
    if table is None:
        raise ValueError("GDAL schreef geen rasterattribuuttabel")
    band.append(table)
    temporary = sidecar.with_suffix(".tmp.xml")
    try:
        ET.ElementTree(root).write(temporary, encoding="utf-8", xml_declaration=False)
        replace_file(temporary, sidecar)
    finally:
        temporary.unlink(missing_ok=True)
    logger.info("Rasterattribuuttabel geschreven: %s", sidecar)
    return sidecar
