"""Build trial GTI and VRT indexes and verify height and source equivalence."""

import xml.etree.ElementTree as ET
from pathlib import Path

import geopandas as gpd
import numpy as np
import pyogrio
import rasterio
from rasterio.windows import from_bounds
from shapely.geometry import box

from scripts._benchmark_ahn_downloads import ENCODING, Bounds, Sheet
from waterlagen.ahn.productie import _mosaic
from wswo_lagen.dem.gebouwen import aligned_window

CRS = "EPSG:28992"
RESOLUTION = 0.5


def _gti_location(sheet: Sheet) -> str:
    # EPSG:7415 adds NAP to the same horizontal RD grid. Assign the horizontal
    # CRS without a warp so GTI does not apply vertical corrections to centimetres.
    return f"vrt://{sheet.path.as_posix()}?a_srs={CRS}"


def build_gti(path: Path, sheets: list[Sheet]) -> None:
    """Write a spatially indexed GTI from known footprints and band metadata."""
    frame = gpd.GeoDataFrame(
        {
            "location": [_gti_location(sheet) for sheet in sheets],
            "rd_location": [sheet.location for sheet in sheets],
            "generation": [sheet.generation for sheet in sheets],
        },
        geometry=[box(*sheet.bounds) for sheet in sheets],
        crs=CRS,
    )
    pyogrio.write_dataframe(
        frame,
        path,
        layer="dtm",
        driver="GPKG",
        layer_options={"SPATIAL_INDEX": "YES"},
        layer_metadata={
            "RESX": str(RESOLUTION),
            "RESY": str(RESOLUTION),
            "BAND_COUNT": "1",
            "DATA_TYPE": "Int16",
            "NODATA": str(ENCODING[3]),
            "BAND_1_SCALE": str(ENCODING[1]),
            "BAND_1_OFFSET": str(ENCODING[2]),
            "BAND_1_UNITTYPE": "m",
        },
    )


def build_vrt(path: Path, sheets: list[Sheet]) -> None:
    """Run the current production VRT builder including AHN generation output."""
    _mosaic(path, {sheet.path.resolve(): sheet.generation for sheet in sheets})


def simulate_vrt(path: Path, regional: Path, sheets: list[Sheet]) -> None:
    """Model the VRT reference count and footprint without inspecting remote rasters."""
    tree = ET.parse(regional)
    root = tree.getroot()
    xmin = min(sheet.bounds[0] for sheet in sheets)
    ymin = min(sheet.bounds[1] for sheet in sheets)
    xmax = max(sheet.bounds[2] for sheet in sheets)
    ymax = max(sheet.bounds[3] for sheet in sheets)
    root.set("rasterXSize", str(round((xmax - xmin) / RESOLUTION)))
    root.set("rasterYSize", str(round((ymax - ymin) / RESOLUTION)))
    transform = root.find("GeoTransform")
    band = root.find("VRTRasterBand")
    if transform is None or band is None:
        raise ValueError(f"Ongeldige productie-VRT: {regional}")
    transform.text = f"{xmin},{RESOLUTION},0,{ymax},0,{-RESOLUTION}"
    for source in list(band):
        if source.tag in {"SimpleSource", "ComplexSource"}:
            band.remove(source)
    pixels = str(round(1000 / RESOLUTION))
    for sheet in sheets:
        left, _, _, top = sheet.bounds
        # The frozen selection has one opaque, grid-aligned source per location.
        source = ET.SubElement(band, "SimpleSource")
        filename = ET.SubElement(source, "SourceFilename", relativeToVRT="0")
        filename.text = sheet.path.as_posix()
        ET.SubElement(source, "SourceBand").text = "1"
        ET.SubElement(source, "SrcRect", xOff="0", yOff="0", xSize=pixels, ySize=pixels)
        ET.SubElement(
            source,
            "DstRect",
            xOff=str(round((left - xmin) / RESOLUTION)),
            yOff=str(round((ymax - top) / RESOLUTION)),
            xSize=pixels,
            ySize=pixels,
        )
    tree.write(path, encoding="utf-8")


def check_index(path: Path, expected_bounds: Bounds) -> None:
    """Check that the mosaics expose the same grid and stored height encoding."""
    with rasterio.open(path) as src:
        actual = (
            src.crs.to_string() if src.crs else None,
            src.count,
            src.dtypes[0],
            src.scales[0],
            src.offsets[0],
            src.nodata,
            tuple(src.bounds),
            src.transform,
        )
    expected = (
        CRS,
        1,
        *ENCODING,
        expected_bounds,
        rasterio.transform.from_origin(
            expected_bounds[0], expected_bounds[3], RESOLUTION, RESOLUTION
        ),
    )
    if actual != expected:
        raise ValueError(
            f"Ongelijke rastermetadata in {path.name}: {actual} verwacht {expected}"
        )


def check_region(
    gti: Path, vrt: Path, sheets: list[Sheet], bounds: Bounds
) -> dict[str, int]:
    """Compare every regional pixel to the source and verify both provenance encodings."""
    check_index(gti, bounds)
    check_index(vrt, bounds)
    records = pyogrio.read_dataframe(gti, layer="dtm")
    indexed = records.set_index("rd_location", verify_integrity=True)
    if set(indexed.index) != {sheet.location for sheet in sheets}:
        raise ValueError("GTI bevat een afwijkende bladselectie")
    counts = {"valid": 0, "internal_nodata": 0}
    with (
        rasterio.open(gti) as gti_src,
        rasterio.open(vrt) as vrt_src,
        rasterio.open(vrt.with_name("ahn_versie.vrt")) as provenance,
    ):
        for sheet in sheets:
            row = indexed.loc[sheet.location]
            if (
                row.generation != sheet.generation
                or row.location != _gti_location(sheet)
                or tuple(row.geometry.bounds) != sheet.bounds
            ):
                raise ValueError(f"GTI bevat afwijkende herkomst voor {sheet.name}")
            window = from_bounds(*sheet.bounds, transform=vrt_src.transform)
            with rasterio.open(sheet.path) as source:
                heights = source.read(1)
            np.testing.assert_array_equal(vrt_src.read(1, window=window), heights)
            np.testing.assert_array_equal(gti_src.read(1, window=window), heights)
            valid = heights != ENCODING[3]
            np.testing.assert_array_equal(
                provenance.read(1, window=window),
                np.where(valid, sheet.generation, 0).astype("uint8"),
            )
            # HydroDEM reads a boundless, masked window for each building.
            np.testing.assert_array_equal(
                np.ma.getmaskarray(gti_src.read(1, window=window, masked=True)), ~valid
            )
            counts["valid"] += int(np.count_nonzero(valid))
            counts["internal_nodata"] += int(np.count_nonzero(~valid))
    if not counts["internal_nodata"]:
        raise ValueError("Geen NoData in aanwezige tegels aangetroffen")
    return counts


def check_hole(directory: Path, sheets: dict[str, Sheet]) -> None:
    """Omit one interior sheet and check that missing cells stay masked."""
    directory.mkdir(exist_ok=True)
    neighbours = [
        sheets[f"{x}_{y}"]
        for x in range(111000, 114000, 1000)
        for y in range(430000, 433000, 1000)
        if (x, y) != (112000, 431000)
    ]
    gti, vrt = directory / "gap.gti.gpkg", directory / "gap.vrt"
    build_gti(gti, neighbours)
    build_vrt(vrt, neighbours)
    for path in (gti, vrt, vrt.with_name("ahn_versie.vrt")):
        with rasterio.open(path) as source:
            if not box(*source.bounds).contains(box(112010, 431010, 112020, 431020)):
                raise ValueError("Het ontbrekende blad ligt buiten de indexgrens")
            window = aligned_window((112010, 431010, 112020, 431020), source.transform)
            if not np.ma.getmaskarray(
                source.read(1, window=window, masked=True, boundless=True)
            ).all():
                raise ValueError(
                    f"Het ontbrekende blad is niet volledig NoData: {path.name}"
                )
