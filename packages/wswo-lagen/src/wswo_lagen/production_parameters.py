"""Controleer vastgelegde WSWO-instellingen aan de hand van de productiestappen."""

import re
from ast import literal_eval
from math import isfinite

from numpy import dtype
from pyproj.exceptions import CRSError

from waterlagen._crs import same_crs
from waterlagen.bgt.prepare import SURFACE_LAYERS
from waterlagen.raster.config import RasterOutputConfig
from waterlagen.software_provenance import SoftwareStep
from wswo_lagen.dem.config import DemConfig
from wswo_lagen.functioneel_landgebruik.landgebruik_berekenen import (
    FunctioneelLandgebruikLayers,
)

_DEM_DISTANCE_FIELDS = (
    "building_initial_buffer_m",
    "building_buffer_step_m",
    "building_percentile",
    "building_max_search_distance_m",
    "interpolation_max_distance_m",
    "building_offset_m",
)


def _invalid_parameter(role: str, parameter: str) -> ValueError:
    return ValueError(
        f"{role}: vastgelegde parameter {parameter} ontbreekt of wijkt af. "
        "Bereken deze stap opnieuw met aantoonbare instellingen."
    )


def _number(value: object, role: str, parameter: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise _invalid_parameter(role, parameter)
    try:
        number = float(value)
    except OverflowError as error:
        raise _invalid_parameter(role, parameter) from error
    if not isfinite(number):
        raise _invalid_parameter(role, parameter)
    return number


def _crs_value(value: object, role: str) -> str | int:
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        return value
    raise _invalid_parameter(role, "crs")


def require_matching_crs(value: object, expected: str | int, role: str) -> None:
    """Controleer of twee vastgelegde CRS-definities equivalent zijn."""
    actual = _crs_value(value, role)
    try:
        matches = same_crs(actual, expected)
    except (CRSError, ValueError) as error:
        raise _invalid_parameter(role, "crs") from error
    if not matches:
        raise _invalid_parameter(role, "crs")


def validate_run_parameters(step: SoftwareStep, scope: str | None) -> str | int:
    """Controleer de geregistreerde hoofdinstellingen en geef het project-CRS."""
    name = step.name
    parameters = step.parameters
    area = parameters.get("area")
    if (
        not isinstance(area, dict)
        or not isinstance(area.get("name"), str)
        or not area["name"].strip()
        or (scope is not None and area["name"] != scope)
        or not isinstance(area.get("sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", area["sha256"])
    ):
        raise _invalid_parameter(name, "area")
    crs = _crs_value(area.get("crs"), name)
    if name == "dem":
        require_matching_crs(crs, crs, name)
        version = parameters.get("workflow_version")
        if type(version) is not int or version <= 0:
            raise _invalid_parameter(name, "workflow_version")
        if type(parameters.get("ahn_m_to_cm")) is not bool:
            raise _invalid_parameter(name, "ahn_m_to_cm")
        _dem_config(step)
    elif name == "functioneel_landgebruik":
        require_matching_crs(parameters.get("crs"), crs, name)
        if parameters.get("building_ids") is not True:
            raise _invalid_parameter(name, "building_ids")
        for flag in ("diagnostics", "local_bgt"):
            if type(parameters.get(flag)) is not bool:
                raise _invalid_parameter(name, flag)
        layout = parameters.get("tile_layout_version")
        if type(layout) is not int or layout not in (1, 2):
            raise _invalid_parameter(name, "tile_layout_version")
        order = parameters.get("bgt_road_order")
        if not isinstance(order, str) or not order.strip():
            raise _invalid_parameter(name, "bgt_road_order")
        for key in ("building_context_m", "gap_fill_distance_m", "tile_size_m"):
            value = _number(parameters.get(key), name, key)
            if value < 0 or (key == "tile_size_m" and value == 0):
                raise _invalid_parameter(name, key)
    else:
        require_matching_crs(parameters.get("crs"), crs, name)
        write_parquet = parameters.get("write_geoparquet")
        if type(write_parquet) is not bool or write_parquet != (
            f"{name}.parquet" in step.outputs
        ):
            raise _invalid_parameter(name, "write_geoparquet")
    return crs


def _dem_config(step: SoftwareStep) -> DemConfig:
    values = step.parameters.get("config")
    if not isinstance(values, dict) or not isinstance(values.get("output"), dict):
        raise _invalid_parameter(step.name, "config")
    output = values["output"]
    try:
        raster = RasterOutputConfig(
            output["block_size"], tuple(output["overview_factors"])
        )
        return DemConfig(
            **{
                name: _number(values.get(name), step.name, name)
                for name in _DEM_DISTANCE_FIELDS
            },
            output=raster,
        )
    except (KeyError, TypeError, ValueError) as error:
        raise _invalid_parameter(step.name, "config") from error


def validate_dem_landuse_parameters(
    dem: SoftwareStep, landuse: SoftwareStep, crs: str | int
) -> None:
    """Controleer het CRS en zoekbereik van de gebruikte landgebruikrun."""
    require_matching_crs(landuse.parameters.get("crs"), crs, "functioneel_landgebruik")
    context = _number(
        landuse.parameters.get("building_context_m"), landuse.name, "building_context_m"
    )
    if context < _dem_config(dem).building_max_search_distance_m:
        raise _invalid_parameter(landuse.name, "building_context_m")


def validate_bgt_parameters(step: SoftwareStep, crs: str | int) -> None:
    """Vereis een vastgelegde laagselectie die de gebruikte BGT-lagen dekt."""
    layers = step.parameters.get("layers")
    required = {
        name.removeprefix("bgt_")
        for name in FunctioneelLandgebruikLayers().required_bgt_layers
    }
    if (
        not isinstance(layers, list)
        or any(not isinstance(layer, str) for layer in layers)
        or len(layers) != len(set(layers))
        or not required.issubset(layers)
        or not set(layers).issubset(SURFACE_LAYERS)
    ):
        raise _invalid_parameter("bgt_gpkg", "layers")
    require_matching_crs(step.parameters.get("crs"), crs, "bgt_gpkg")


def validate_ahn_encoding(
    step: SoftwareStep, role: str, generation: int, crs: str | int
) -> tuple[str, float, float, float]:
    """Controleer generatie, CRS en de volledige doelcodering van een AHN-normalisatie."""
    recorded_generation = step.parameters.get("generation")
    if type(recorded_generation) is not int or recorded_generation != generation:
        raise _invalid_parameter(role, "generation")
    require_matching_crs(step.parameters.get("crs"), crs, role)
    encoding = step.parameters.get("encoding")
    error = _invalid_parameter(role, "encoding")
    if not isinstance(encoding, str) or len(encoding) > 160:
        raise error
    try:
        fields = literal_eval(encoding)
        if not isinstance(fields, tuple) or len(fields) != 4:
            raise error
        storage, scale, offset, nodata = fields
        if not isinstance(storage, str) or dtype(storage).kind not in "iuf":
            raise error
    except (SyntaxError, TypeError, ValueError) as cause:
        raise _invalid_parameter(role, "encoding") from cause
    result = (
        storage,
        _number(scale, role, "encoding"),
        _number(offset, role, "encoding"),
        _number(nodata, role, "encoding"),
    )
    if result[1] <= 0:
        raise error
    return result
