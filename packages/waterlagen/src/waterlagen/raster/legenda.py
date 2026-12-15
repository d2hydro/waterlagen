"""Shared palette tables for categorical rasters."""

from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4
from xml.etree import ElementTree as ET

from osgeo import gdal

from waterlagen._filesystem import replace_file
from waterlagen.logger import get_logger
from waterlagen.raster.vrt import create_cog_file, validate_raster_attribute_table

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
        try:
            previous = ET.parse(sidecar).getroot()
            if previous.tag == "PAMDataset":
                root = previous
            else:
                logger.warning("Ongeldige PAM vervangen: %s", sidecar)
        except ET.ParseError:
            logger.warning("Onleesbare PAM vervangen: %s", sidecar)
    band = root.find("./PAMRasterBand[@band='1']")
    if band is None:
        band = ET.SubElement(root, "PAMRasterBand", band="1")
    for previous in band.findall("GDALRasterAttributeTable"):
        band.remove(previous)
    table = generated.find("./PAMRasterBand/GDALRasterAttributeTable")
    if table is None:
        raise ValueError("GDAL schreef geen rasterattribuuttabel")
    band.append(table)
    content = ET.tostring(root, encoding="utf-8")
    if sidecar.is_file() and sidecar.read_bytes() == content:
        return sidecar
    with NamedTemporaryFile(dir=sidecar.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_bytes(content)
        replace_file(temporary, sidecar)
    finally:
        temporary.unlink(missing_ok=True)
    logger.info("Rasterattribuuttabel geschreven: %s", sidecar)
    return sidecar


def palette_qml_content(entries: Sequence[PaletteEntry]) -> str:
    """Serialize the QGIS renderer for the exact-value definitions used in a RAT."""
    root = ET.Element("qgis", version="3.30", styleCategories="Symbology")
    pipe = ET.SubElement(root, "pipe")
    renderer = ET.SubElement(
        pipe, "rasterrenderer", type="paletted", band="1", opacity="1", alphaBand="-1"
    )
    palette = ET.SubElement(renderer, "colorPalette")
    for entry in entries:
        ET.SubElement(
            palette,
            "paletteEntry",
            value=str(entry.value),
            label=entry.label,
            color=f"#{entry.red:02x}{entry.green:02x}{entry.blue:02x}",
            alpha=str(entry.alpha),
        )
    ET.indent(root)
    return ET.tostring(root, encoding="unicode", xml_declaration=True)


def write_palette_qml(raster_path: Path, entries: Sequence[PaletteEntry]) -> Path:
    """Write a QGIS palette from the exact-value definitions used in a RAT."""
    target = raster_path.with_suffix(".qml")
    content = palette_qml_content(entries).encode("utf-8")
    if target.is_file() and target.read_bytes() == content:
        return target
    with NamedTemporaryFile(dir=target.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_bytes(content)
        replace_file(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    logger.info("QGIS-legenda geschreven: %s", target)
    return target


def publish_cog_with_rat(
    source: Path,
    raster_path: Path,
    rat: gdal.RasterAttributeTable,
    *,
    overwrite: bool = False,
    overview_resampling: str = "nearest",
    floating_point_predictor: bool = False,
    validate: Callable[[Path], None] | None = None,
) -> Path:
    """Publish a COG with the same RAT embedded and in the PAM sidecar.

    Reuse a matching embedded RAT and restore a missing or stale PAM without
    replacing the TIFF. For a table upgrade, the source can be the existing
    COG. Stage and validate both representations before replacing either file.
    The optional raster check runs before reuse or replacement.
    """
    if int(gdal.VersionInfo()) < 3120000:
        raise RuntimeError("Embedded raster attribute tables require GDAL >= 3.12")
    reuse = raster_path.is_file() and not overwrite
    if reuse:
        try:
            validate_raster_attribute_table(raster_path, rat, embedded=True)
            if validate is not None:
                validate(raster_path)
        except ValueError:
            reuse = False

    final_sidecar = raster_path.with_name(f"{raster_path.name}.aux.xml")
    backup_sidecar = final_sidecar.with_name(f"{final_sidecar.name}.previous")
    if reuse:
        write_rat_sidecar(raster_path, rat)
        backup_sidecar.unlink(missing_ok=True)
        logger.info(
            "COG met ingebedde rasterattribuuttabel hergebruikt: %s", raster_path
        )
        return raster_path

    staged = raster_path.with_name(f"{raster_path.stem}.publish.tif")
    sidecar = staged.with_name(f"{staged.name}.aux.xml")
    preserve_staged = False
    try:
        sidecar.unlink(missing_ok=True)
        context = (
            gdal.config_option("GDAL_PAM_ENABLED", "NO")
            if source == raster_path
            else nullcontext()
        )
        with context:
            create_cog_file(
                source,
                staged,
                overwrite=True,
                overview_resampling=overview_resampling,
                floating_point_predictor=floating_point_predictor,
                raster_attribute_table=rat,
            )
        write_rat_sidecar(staged, rat)
        validate_raster_attribute_table(staged, rat, embedded=True)
        validate_raster_attribute_table(staged, rat)
        if validate is not None:
            validate(staged)
        # A stale PAM must not mask the new embedded table after replacement.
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
        logger.error("Gevalideerde COG bewaard voor herstel: %s", staged)
        raise
    finally:
        if not preserve_staged:
            staged.unlink(missing_ok=True)
            sidecar.unlink(missing_ok=True)
    return raster_path
