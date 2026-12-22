"""Vaste namen, betekenissen en distributies van de WSWO-pakketten."""

from dataclasses import dataclass
from typing import Literal

from wswo_lagen.publication_config import Dataset

LAYER_DIRECTORIES: dict[Dataset, str] = {
    "functioneel_landgebruik": "functioneel_landgebruik",
    "dem": "hydrodem",
    "inwoners": "inwoners",
    "autos": "autos",
}
PUBLICATION_VERSION_PATTERN = r"^[0-9]{4}\.(0[1-9]|1[0-2])\.(0|[1-9][0-9]*)$"


@dataclass(frozen=True)
class PublicationFile:
    """Eén bestand en de functie ervan in het publicatiepakket."""

    name: str
    title: str
    role: Literal["distribution", "data", "support", "manifest"]
    format: str | None = None
    media_type: str | None = None

    @property
    def embeds_metadata(self) -> bool:
        """Geef aan of het geobestand zelfstandige publicatiemetadata bevat."""
        return self.name.endswith((".tif", ".gpkg", ".parquet"))


def _raster(
    name: str, title: str, *, distribution: bool
) -> tuple[PublicationFile, ...]:
    return (
        PublicationFile(
            name + ".tif",
            title,
            "distribution" if distribution else "data",
            "GEOTIFF",
            "image/tiff",
        ),
        PublicationFile(
            name + ".tif.aux.xml", f"Rasterattribuuttabel bij {title}", "support"
        ),
        PublicationFile(name + ".qml", f"QGIS-stijl bij {title}", "support"),
    )


def _vector(name: str, title: str) -> tuple[PublicationFile, ...]:
    return (
        PublicationFile(
            name + ".gpkg",
            f"{title} (GeoPackage)",
            "distribution",
            "GPKG",
            "application/geopackage+sqlite3",
        ),
        PublicationFile(
            name + ".parquet",
            f"{title} (GeoParquet)",
            "distribution",
            "GEOPARQUET",
            "application/vnd.apache.parquet",
        ),
    )


_LAYER_FILES = {
    "functioneel_landgebruik": (
        *_raster(
            "functioneel_landgebruik", "Functioneel landgebruik", distribution=True
        ),
        *_raster(
            "functioneel_landgebruik_bronnen",
            "Herkomst van landgebruikscellen",
            distribution=False,
        ),
        PublicationFile(
            "landgebruik_met_code.csv", "Gebruikte landgebruikscodetabel", "data"
        ),
    ),
    "dem": (
        *_raster("dem", "HydroDEM met schaalfactor", distribution=True),
        *_raster("dem_float", "HydroDEM in meters NAP (Float32)", distribution=True),
        *_raster(
            "dem_bron", "Herkomst van de HydroDEM-hoogte per cel", distribution=False
        ),
        PublicationFile(
            "gebouwhoogten.gpkg", "Gebouwen en geschatte vloerpeilen", "data"
        ),
    ),
    "inwoners": _vector("inwoners", "Geschatte inwoners per woonverblijfsobject"),
    "autos": _vector("autos", "Geschatte personenauto’s per woonverblijfsobject"),
}
_COMMON_FILES = (
    PublicationFile(
        "controle.gpkg", "Ruimtelijke onderbouwing van de kwaliteitscontrole", "data"
    ),
    PublicationFile("README.md", "Toelichting op deze versie", "support"),
    PublicationFile("RIGHTS.txt", "Rechtenverklaring van deze versie", "support"),
    PublicationFile(
        "METADATA.jsonld", "Datasetmetadata volgens DCAT-AP-NL", "manifest"
    ),
    PublicationFile(
        "PROVENANCE.json",
        "Productiebewijs en definitieve bestandsidentiteiten",
        "manifest",
    ),
    PublicationFile(
        "SHA256SUMS.txt", "SHA-256-controlelijst van de uitgifte", "manifest"
    ),
)


HTML_PAGE = PublicationFile("index.html", "Landingspagina van deze versie", "support")


OSM_DATABASE = PublicationFile(
    "drinkwaterlocaties.gpkg",
    "Afgeleide OpenStreetMap-databank met drinkwaterlocaties",
    "distribution",
    "GPKG",
    "application/geopackage+sqlite3",
)
OSM_INPUT = "landuse_inputs/drinking_water_gpkg"
ODBL = "https://opendatacommons.org/licenses/odbl/1-0/"


def publication_inventory(
    dataset: Dataset, *, html: bool = False, osm: bool = False
) -> tuple[PublicationFile, ...]:
    """Geef de exacte inventaris en distributies van een laag."""
    common = (*_LAYER_FILES[dataset], *_COMMON_FILES)
    if html:
        common = (*common, HTML_PAGE)
    if osm:
        if dataset != "functioneel_landgebruik" or not html:
            raise ValueError("OSM-databank buiten de levering van landgebruik.")
        return (*common, OSM_DATABASE)
    return common
