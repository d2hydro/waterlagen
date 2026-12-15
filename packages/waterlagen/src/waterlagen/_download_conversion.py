"""Instellingen die het resultaat van een downloadomzetting bepalen."""

from collections.abc import Mapping
from pathlib import PurePosixPath

from pyproj import CRS
from pyproj.exceptions import CRSError

AHN_TIFF_CONVERSION = "TIFF voorbereiden en overviews opbouwen"
GEOPACKAGE_CRS_CONVERSION = "CRS controleren en zo nodig transformeren"
GEOPACKAGE_ZIP_CONVERSION = "GeoPackage uit ZIP extraheren"
GEOPACKAGE_ZIP_CRS_CONVERSION = "GeoPackage uit ZIP extraheren en CRS controleren"
OSM_DRINKING_WATER_CONVERSION = (
    "Beoordeelde OSM-objecten selecteren en geometrie opbouwen"
)
CBS_STATLINE_CONVERSION = "Buurtcodes en geselecteerde kerncijfers samenvoegen"


def _is_crs(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        CRS.from_user_input(value)
    except CRSError:
        return False
    return True


def _is_geopackage_member(value: object) -> bool:
    if not isinstance(value, str) or "\\" in value or ":" in value:
        return False
    member = PurePosixPath(value)
    return (
        not member.is_absolute()
        and ".." not in member.parts
        and member.suffix.lower() == ".gpkg"
    )


def _is_identifier(value: object) -> bool:
    return (
        isinstance(value, str)
        and value.isascii()
        and all(part.isalnum() for part in value.split("_"))
    )


def incomplete_conversion_parameter(parameters: Mapping[str, object]) -> str | None:
    """Geef voor een bekende omzetting de eerste ongeldige instelling terug."""
    conversion = parameters.get("conversion")
    if (
        conversion == AHN_TIFF_CONVERSION
        and type(parameters.get("m_to_cm")) is not bool
    ):
        return "m_to_cm"
    if conversion in (GEOPACKAGE_ZIP_CONVERSION, GEOPACKAGE_ZIP_CRS_CONVERSION):
        if not _is_geopackage_member(parameters.get("member")):
            return "member"
    if conversion in (GEOPACKAGE_CRS_CONVERSION, GEOPACKAGE_ZIP_CRS_CONVERSION):
        if not _is_crs(parameters.get("expected_crs")):
            return "expected_crs"
    if conversion == OSM_DRINKING_WATER_CONVERSION:
        if type(parameters.get("include_buildings")) is not bool:
            return "include_buildings"
        if not _is_crs(parameters.get("crs")):
            return "crs"
    if conversion == CBS_STATLINE_CONVERSION:
        year = parameters.get("report_year")
        if type(year) is not int or not 1 <= year <= 9999:
            return "report_year"
        if not _is_identifier(parameters.get("table_identifier")):
            return "table_identifier"
        measures = parameters.get("measure_codes")
        if (
            not isinstance(measures, list)
            or not measures
            or not all(_is_identifier(item) for item in measures)
            or len(set(measures)) != len(measures)
        ):
            return "measure_codes"
    return None
