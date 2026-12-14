"""Shared continuous elevation symbology in physical metres NAP."""

from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree as ET

from osgeo import gdal

from waterlagen._filesystem import replace_file
from waterlagen.logger import get_logger
from waterlagen.settings import settings

logger = get_logger(__name__)

_REVERSED_SPECTRAL = (
    "5e4fa2",
    "3288bd",
    "66c2a5",
    "abdda4",
    "e6f598",
    "ffffbf",
    "fee08b",
    "fdae61",
    "f46d43",
    "d53e4f",
    "9e0142",
)


@dataclass(frozen=True)
class _ColorStop:
    level: float
    color: str
    label: str

    @property
    def rgba(self) -> tuple[int, ...]:
        return (*bytes.fromhex(self.color), 255)


@dataclass(frozen=True)
class ElevationStyle:
    """Set the displayed height limits in metres NAP."""

    minimum_m: float
    maximum_m: float

    def _stops(self) -> list[_ColorStop]:
        last = len(_REVERSED_SPECTRAL) - 1
        stops = []
        for index, color in enumerate(_REVERSED_SPECTRAL):
            fraction = index / last
            level = self.minimum_m * (1 - fraction) + self.maximum_m * fraction
            stops.append(_ColorStop(level, color, f"{level:.15g} m NAP"))
        return stops


def configured_elevation_style() -> ElevationStyle:
    """Read the current presentation settings."""
    return ElevationStyle(
        settings.elevation_style_min_m, settings.elevation_style_max_m
    )


def build_elevation_rat(
    style: ElevationStyle, data_bounds_m: tuple[float, float] | None
) -> gdal.RasterAttributeTable:
    """Build a continuous table whose endpoint colours cover all valid heights."""
    stops = style._stops()
    if data_bounds_m is not None:
        low, high = data_bounds_m
        if low < style.minimum_m:
            stops.insert(0, _ColorStop(low, stops[0].color, f"≤ {stops[0].label}"))
        if high > style.maximum_m:
            stops.append(_ColorStop(high, stops[-1].color, f"≥ {stops[-1].label}"))
    rat = gdal.RasterAttributeTable()
    rat.SetTableType(gdal.GRTT_ATHEMATIC)
    rat.CreateColumn("Minimum", gdal.GFT_Real, gdal.GFU_Min)
    rat.CreateColumn("Maximum", gdal.GFT_Real, gdal.GFU_Max)
    rat.CreateColumn("Label", gdal.GFT_String, gdal.GFU_Name)
    for channel_name in ("Red", "Green", "Blue", "Alpha"):
        for edge in ("Min", "Max"):
            field = channel_name + edge
            rat.CreateColumn(field, gdal.GFT_Integer, getattr(gdal, f"GFU_{field}"))
    rat.SetRowCount(len(stops))
    # QGIS places stops at row maxima and clips outside the outer rows.
    previous = stops[0]
    for row, stop in enumerate(stops):
        rat.SetValueAsDouble(row, 0, previous.level)
        rat.SetValueAsDouble(row, 1, stop.level)
        rat.SetValueAsString(row, 2, stop.label)
        for channel, (low_color, high_color) in enumerate(
            zip(previous.rgba, stop.rgba, strict=True)
        ):
            rat.SetValueAsInt(row, 3 + channel * 2, low_color)
            rat.SetValueAsInt(row, 4 + channel * 2, high_color)
        previous = stop
    return rat


def write_elevation_qml(raster_path: Path, style: ElevationStyle | None = None) -> Path:
    """Write the adjacent QGIS style, preserving the raster and its metadata."""
    style = style or configured_elevation_style()
    qml_path = raster_path.with_suffix(".qml")
    content = _qml_content(style)
    if qml_path.is_file() and qml_path.read_bytes() == content:
        return qml_path
    with NamedTemporaryFile(dir=qml_path.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        temporary.write_bytes(content)
        replace_file(temporary, qml_path)
    finally:
        temporary.unlink(missing_ok=True)
    logger.info("Hoogtelegenda geschreven: %s", qml_path)
    return qml_path


def _qml_content(style: ElevationStyle) -> bytes:
    stops = style._stops()
    root = ET.Element("qgis", styleCategories="Symbology")
    pipe = ET.SubElement(root, "pipe")
    renderer = ET.SubElement(
        pipe,
        "rasterrenderer",
        type="singlebandpseudocolor",
        band="1",
        alphaBand="-1",
        opacity="1",
        classificationMin=str(style.minimum_m),
        classificationMax=str(style.maximum_m),
    )
    shader = ET.SubElement(
        ET.SubElement(renderer, "rastershader"),
        "colorrampshader",
        minimumValue=str(style.minimum_m),
        maximumValue=str(style.maximum_m),
        colorRampType="INTERPOLATED",
        classificationMode="1",
        clip="0",
    )
    # The source ramp draws the legend; the explicit items colour raster pixels.
    ramp = ET.SubElement(shader, "colorramp", type="gradient", name="[source]")
    options = ET.SubElement(ramp, "Option", type="Map")
    rgba = [",".join(map(str, stop.rgba)) for stop in stops]
    for name, value in {
        "color1": rgba[0],
        "color2": rgba[-1],
        "spec": "rgb",
        "discrete": "0",
        "stops": ":".join(
            f"{index / (len(stops) - 1)};{color};rgb;ccw"
            for index, color in enumerate(rgba[1:-1], start=1)
        ),
    }.items():
        ET.SubElement(options, "Option", type="QString", name=name, value=value)
    for stop in stops:
        ET.SubElement(
            shader,
            "item",
            color=f"#{stop.color}",
            alpha="255",
            label=stop.label,
            value=str(stop.level),
        )
    ET.SubElement(
        shader,
        "rampLegendSettings",
        minimumLabel=stops[0].label,
        maximumLabel=stops[-1].label,
        useContinuousLegend="1",
    )
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8")
