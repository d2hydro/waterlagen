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

Voor de vijf Cloud Optimized GeoTIFFs (COG), zeven GeoPackages en twee
GeoParquets bevat de uitgifte per bestand één UTF-8-JSON-record met de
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
| COG | De eigen `.tif.aux.xml` bevat één `MDI` met sleutel `WSWO_PUBLICATION` in de `Metadata` van `PAMDataset`, naast de bestaande rasterattribuuttabel. GDAL met PAM en Rasterio met `tags()` kunnen dit lezen. De TIFF blijft ongewijzigd. [GDAL COG](https://gdal.org/en/stable/drivers/raster/cog.html) |
| GeoPackage | De metadata-extensie bewaart het GDAL XML-record in `gpkg_metadata`. De koppeling in `gpkg_metadata_reference` geldt voor het hele bestand. GDAL en `pyogrio.read_info()` lezen het record op bestandsniveau. [OGC GeoPackage](https://www.geopackage.org/spec131/#extension_metadata) |
| GeoParquet | PyArrow schrijft het record in de Parquet-footer naast de gestandaardiseerde `geo`-metadata. Lees het met `pyarrow.parquet.read_metadata()`. De publicatiekopie houdt de bestaande metadata, geometriekolom, rijgroepen, ZSTD-compressie en statistieken voor het ruimtelijk selecteren van rijgroepen. [GeoParquet 1.1](https://geoparquet.org/releases/v1.1.0/) |

De eerdere proeven met interne metadata gebruikten GDAL 3.12.1 en 3.13.3, GeoPandas 1.1.2 en 1.1.4,
PyArrow 25.0.0, Pyogrio 0.12.1 en 0.13.0 en Rasterio 1.5.0 en 1.5.1.
Beide geteste Pixi-omgevingen missen de GDAL-Parquet-driver.

In QGIS 3.44.15 met GDAL 3.13.3 was het interne vectorrecord niet zichtbaar
in het metadatatabblad. Bij herschrijven met GeoPandas of de geteste
QGIS-vectorexport ging de marker bij GeoPackage en GeoParquet verloren.

Neem voor een losse rasterdownload ook de gelijknamige `.tif.aux.xml` mee.
Zonder die bijlage blijven de rasterwaarden en de interne rasterattribuuttabel
beschikbaar, maar ontbreekt het publicatierecord. Oudere uitgiften met een
intern TIFF-record blijven leesbaar. Een dubbel record wordt afgekeurd.

De publicatiechecksums worden na het toevoegen van de metadata bepaald.
De SHA-256 van iedere nieuwe TIFF blijft gelijk aan de productiehash.
De XML-bijlage heeft een eigen checksum.
