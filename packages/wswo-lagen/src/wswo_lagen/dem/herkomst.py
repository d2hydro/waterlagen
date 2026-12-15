"""Cell provenance and its published legend."""

from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
import rasterio

from waterlagen._filesystem import replace_file
from waterlagen.logger import get_logger
from waterlagen.raster.gti import MosaicTile, create_gti_file
from waterlagen.raster.legenda import (
    PaletteEntry,
    build_palette_rat,
    publish_cog_with_rat,
    write_palette_qml,
)

logger = get_logger(__name__)
VERSION = "1"
INTERPOLATED = 20
BUILDING = 30
BATHYMETRY = 40
EXTERNAL = 50

PALETTE = (
    PaletteEntry(0, "NoData", 0, 0, 0, 0),
    PaletteEntry(4, "AHN4 DTM", 44, 123, 182, 255),
    PaletteEntry(5, "AHN5 DTM", 32, 142, 106, 255),
    PaletteEntry(6, "AHN6 DTM", 116, 71, 154, 255),
    PaletteEntry(INTERPOLATED, "AHN-interpolatie", 245, 163, 46, 255),
    PaletteEntry(BUILDING, "Geschat vloerpeil", 187, 67, 55, 255),
    PaletteEntry(BATHYMETRY, "Bathymetrie (gereserveerd)", 73, 193, 212, 255),
    PaletteEntry(EXTERNAL, "Extern DTM", 110, 110, 110, 255),
)
LABELS = {entry.value: entry.label for entry in PALETTE}
COLORMAP = {
    entry.value: (entry.red, entry.green, entry.blue, entry.alpha) for entry in PALETTE
}


def original_codes(
    ahn: rasterio.io.DatasetReader,
    reference: rasterio.io.DatasetReader,
    original: np.ndarray,
) -> np.ndarray:
    """Return origin codes for cells that retain the raw terrain height."""
    if ahn.driver == "GTI" and ahn.name.endswith(".gti.gpkg"):
        from waterlagen.ahn.productie import rasterize_ahn_generations

        codes = rasterize_ahn_generations(Path(ahn.name), reference)
        codes[~original] = 0
        if np.count_nonzero(codes) != np.count_nonzero(original):
            raise ValueError(f"Oorspronkelijke hoogte zonder AHN-generatie: {ahn.name}")
    else:
        codes = np.zeros(reference.shape, dtype=np.uint8)
        codes[original] = EXTERNAL
    return codes


def publish_provenance_index(target: Path, tiles: list[Path]) -> Path:
    """Publish the provenance tiles as one mosaic in the project CRS, without NAP."""
    return create_gti_file(target, [MosaicTile(tile) for tile in tiles])


def publish_provenance(output: Path, tiles: list[Path]) -> None:
    """Publish the categorical mosaic and style the resulting COG."""
    index = publish_provenance_index(output / "dem_bron.publish.gti.gpkg", tiles)
    try:
        style_provenance(index, output / "dem_bron.tif", overwrite=True)
        replace_file(index, output / "dem_bron.gti.gpkg")
    finally:
        index.unlink(missing_ok=True)


def style_provenance(mosaic: Path, cog: Path, *, overwrite: bool = False) -> None:
    """Write or repair the origin legend with the stable HydroDEM codes."""
    publish_cog_with_rat(
        mosaic,
        cog,
        build_palette_rat(PALETTE),
        overwrite=overwrite,
        validate=_validate_colormap,
    )
    write_palette_qml(cog, PALETTE)


def _validate_colormap(path: Path) -> None:
    with rasterio.open(path) as dataset:
        palette = dataset.colormap(1)
        if any(palette.get(code) != color for code, color in COLORMAP.items()):
            raise ValueError(f"Kleurentabel wijkt af: {path}")


def archive_legacy_products(output: Path) -> None:
    """Move superseded AHN exports out of the active product directory."""
    archive = output / "input" / "legacy-dem-products"
    for stem in ("ahn_bron", "ahn_versie"):
        for suffix in (
            ".tif",
            ".tif.aux.xml",
            ".tif.ovr",
            ".tif.msk",
            ".qml",
            ".vrt",
            ".vrt.aux.xml",
        ):
            source = output / f"{stem}{suffix}"
            if not source.exists():
                continue
            archive.mkdir(parents=True, exist_ok=True)
            target = archive / source.name
            if suffix == ".vrt":
                # The original VRT used paths relative to the run directory.
                tree = ET.parse(source)
                for filename in tree.iter("SourceFilename"):
                    if filename.get("relativeToVRT") == "1" and filename.text:
                        filename.text = "../../" + filename.text
                temporary = target.with_suffix(".tmp.vrt")
                try:
                    tree.write(temporary, encoding="utf-8")
                    replace_file(temporary, target)
                    source.unlink()
                finally:
                    temporary.unlink(missing_ok=True)
            else:
                replace_file(source, target)
            logger.info("Oud AHN-product verplaatst naar %s", target)
