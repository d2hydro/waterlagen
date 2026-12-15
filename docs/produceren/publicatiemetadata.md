---
editorial_status: ai
---

# Publicatiemetadata lezen

`METADATA.jsonld` beschrijft één landelijke laagversie voor catalogi en
afnemers. Het record gebruikt DCAT-AP-NL 3.0 van 26 mei 2025 boven op
DCAT-AP 3.0.0. De dataset-URI bevat de laag en versie. Onder
`dcat:distribution` staan de downloadlinks naar de hoofdbestanden. Onder
`dct:relation` staan de controlekaart, legenda’s, rechten en overige
begeleidende bestanden. [Vastgesteld DCAT-AP-NL-profiel](https://docs.geostandaarden.nl/dcat/def-st-dcat-ap-nl30-20250526/)

`PROVENANCE.json` koppelt de definitieve bestanden aan de werkelijk gebruikte
bronnen, de originele productiehashes, de gebruikte releases en de
[vastgestelde rechten](publicatierechten.md). Een bestand kan na opname van
metadata een nieuwe hash hebben. De oorspronkelijke productiehash blijft
beschikbaar voor herkomstcontrole. De codetabel wordt ongewijzigd overgenomen.
De metadata bevatten de SHA-256 van het definitieve provenancebestand.

De DQV-metingen gebruiken de [kwaliteitscontrole](kwaliteit.md). Een meting
kan nul opleveren, onbekend zijn of niet van toepassing zijn. De toelichting
bij de meting benoemt de vraag, metriek, eenheid en, waar van toepassing,
noemer. In `controle.gpkg` staan de locaties bij de cijfers.

Zie het [veldcontract met vier voorbeelden](../reference/publicatievelden.md).
De voorbeelden zijn ontwikkelfixtures. Voor een echte uitgifte zijn
bevestigde rechten en toepasselijkheidsbesluiten vereist.

## Metadata in afzonderlijke geobestanden

De publicatiekopieën van de vijf Cloud Optimized GeoTIFFs (COG), zeven
GeoPackages en twee GeoParquets bevatten elk een UTF-8-JSON-record met de
sleutel `WSWO_PUBLICATION`. Het record bevat titel, beschrijving, versie,
publicatiedatum, creator, uitgever, methodiek- en softwarecredits,
licentie-URI, brondatasets, volledige citatie en de vaste versie-URL’s
naar `METADATA.jsonld`, `RIGHTS.txt` en `PROVENANCE.json`. Alle drie
formaten bevatten dezelfde velden. De samenvatting van brondatasets bevat
naam, leverancier en, voor zover bekend, versie en peildatum.
De volledige bronketen en bestandschecksums staan in de begeleidende
manifesten.

| Formaat | Opslag en geverifieerde ondersteuning |
| --- | --- |
| COG | GDAL schrijft en leest het record in de interne GeoTIFF-tag `GDAL_METADATA` (42112). Rasterio leest het via `tags()`. De publicatiekopie houdt de pixels, maskers, overviews, schaal, CRS, kleurentabel en ingebedde rasterattribuuttabel. GDAL kan bij het overnemen van de bestaande overviews het label voor hun oorspronkelijke resampling weglaten. De overzichtspixels blijven gelijk. [GDAL GeoTIFF](https://gdal.org/en/stable/drivers/raster/gtiff.html) |
| GeoPackage | De metadata-extensie bewaart het GDAL XML-record in `gpkg_metadata`. De koppeling in `gpkg_metadata_reference` geldt voor het hele bestand. GDAL en `pyogrio.read_info()` lezen het record op bestandsniveau. [OGC GeoPackage](https://www.geopackage.org/spec131/#extension_metadata) |
| GeoParquet | PyArrow schrijft het record in de Parquet-footer naast de gestandaardiseerde `geo`-metadata. Lees het met `pyarrow.parquet.read_metadata()`. De publicatiekopie houdt de bestaande metadata, geometriekolom, rijgroepen, ZSTD-compressie en statistieken voor het ruimtelijk selecteren van rijgroepen. [GeoParquet 1.1](https://geoparquet.org/releases/v1.1.0/) |

De proeven gebruikten GDAL 3.12.1 en 3.13.3, GeoPandas 1.1.2 en 1.1.4,
PyArrow 25.0.0, Pyogrio 0.12.1 en 0.13.0 en Rasterio 1.5.0 en 1.5.1.
Beide geteste Pixi-omgevingen missen de GDAL-Parquet-driver.

QGIS 3.44.15 met GDAL 3.13.3 opent alle drie formaten. Het
rasterrecord is zichtbaar in de HTML-laaginformatie. De standaard
laagtitel in het metadatatabblad wordt door deze sleutel niet ingevuld
en het vectorrecord is daar niet zichtbaar. Bij een gewone rasterexport
met GDAL Translate naar GTiff blijven marker en rasterattribuuttabel in
de proef behouden en gaan COG-indeling en overviews verloren. De geteste
QGIS-rasterexport via de ruwe provider verliest ook de marker en
rasterattribuuttabel. Opnieuw schrijven met GeoPandas of via de geteste
QGIS-vectorexport verliest de marker bij zowel GeoPackage als GeoParquet.
Andere versies en exportmethoden zijn niet getoetst.

De metadata worden toegevoegd vóór het berekenen van de
publicatiechecksums. De afgeronde productierun blijft beschikbaar met het
oorspronkelijke bestand en de productiehash. Bij de TIFFs blijven de
QGIS-stijlen en PAM-bestanden aparte begeleidende bestanden. Voor het
lezen van de publicatievelden uit een kopie zijn die bijlagen niet nodig.
