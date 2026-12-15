"""Vaste bronbenamingen en de versie van expliciet geselecteerde producten."""

from waterlagen.source_provenance import SourceOrigin

BAG = SourceOrigin(source="BAG Light", supplier="PDOK")
BGT = SourceOrigin(source="BGT", supplier="PDOK")
BRP = SourceOrigin(source="BRP", supplier="PDOK")
TOP10NL = SourceOrigin(source="TOP10NL", supplier="PDOK")
LIWO = SourceOrigin(source="LIWO overstromingsgevoelige gebieden", supplier="WMCN")
HYDAMO = SourceOrigin(source="GKW HYDAMO", supplier="NHI")
DAMO = SourceOrigin(
    source="Waterketen DAMO",
    supplier="PDOK",
    license="CC-BY-SA-4.0",
    rights="Bronvermelding en gelijk delen",
)
OSM = SourceOrigin(
    source="OpenStreetMap",
    supplier="OpenStreetMap-bijdragers",
    license="ODbL-1.0",
    rights="Bronvermelding en gelijk delen volgens de ODbL",
)
WIJK_BUURTKAART = SourceOrigin(
    source="Wijk- en Buurtkaart",
    supplier="CBS",
    version="2025 v1",
    rights="CBS en Kadaster",
)
KERNCIJFERS = SourceOrigin(
    source="Kerncijfers wijken en buurten",
    supplier="CBS",
    version="86165NED (2025)",
)
