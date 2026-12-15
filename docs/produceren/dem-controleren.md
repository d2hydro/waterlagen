---
editorial_status: ai
---

# DEM controleren en hervatten

## Integer- en floatuitvoer

Open `dem_float.tif` voor hoogtes direct in meters. `dem.tif` behoudt de oorspronkelijke hoogtecodering, bijvoorbeeld gehele centimeters met schaalfactor 0,01 m. Beide staan in `data/processed_data/dem/<gebied>/<run-id>/`. [Eenheden en hoogte ten opzichte van NAP](../bewerkte-lagen/dem.md#uitvoer)

## Hoogtelegenda in QGIS

Bewaar `dem.qml` naast `dem.tif`, `dem_float.qml` naast `dem_float.tif` en bijvoorbeeld `ahn_latest_dtm_05.gti.qml` naast `ahn_latest_dtm_05.gti.gpkg`. QGIS laadt de bijbehorende stijl met de ingestelde onder- en bovengrens. [Hoogtegrenzen instellen](configuratie.md#hoogtelegenda)

Lees in QGIS bij **Identify Results** de hoogte in meters NAP af bij **Band 1**. Alleen de bronkaart `dem_bron.tif` toont daarbij een categorienaam. Hervat een bestaande run om het extra veld `Label` uit beide hoogterasters te verwijderen.

Beide hoogte-GeoTIFF's bevatten dezelfde doorlopende rasterattribuuttabel in meters NAP. Kopieer de bijbehorende `.tif.aux.xml` mee voor GIS-software die de ingebouwde tabel niet leest. Hervat de run om gewijzigde hoogtegrenzen of ontbrekende stijlen te verwerken met de berekende hoogten.

Publiceer `dem.tif` en `dem.tif.aux.xml` in dezelfde Nextcloud-map. Open de rechtstreekse WebDAV-bestands-URL als rasterbron, bijvoorbeeld `/vsicurl/https://<server>/<WebDAV-pad>/dem.tif`. QGIS LTR 3.44.15 met GDAL 3.13.3 paste in de proef de schaal en kleuren toe, ook met alleen de ingebouwde rasterattribuuttabel (RAT). De continue balk kan zonder QML tot de buitenste RAT-waarden doorlopen. Bij de geteste Int16-COG was dat −327,68 tot 327,67 m. De kleuren houden de ingestelde grenzen.

## Tegelmozaïeken openen en verplaatsen

Open `dem.gti.gpkg` of `dem_bron.gti.gpkg` in QGIS om de rekentegels als één raster te bekijken. Deze mozaïeken verwijzen naar de tegels in `tiles/`. Verplaats of kopieer daarom altijd de hele runmap. De mozaïeken blijven dan leesbaar. Voor alleen het eindresultaat zijn `dem.tif` en `dem_bron.tif` voldoende; die hebben geen tegels nodig.

Naast elke hoogtetegel staat een klein `.nap.vrt`-bestand. Daardoor krijgt `dem.gti.gpkg` het stelsel RD + NAP (EPSG:7415) zonder dat de hoogtes worden omgerekend. `dem_bron.gti.gpkg` blijft in RD (EPSG:28992).

Een afgeronde run van vóór deze mozaïeken bevat `dem.vrt` en `dem_bron.vrt`. Bij hervatten krijgt zo'n run de twee GTI-mozaïeken erbij en blijven de VRT's en geldige tegels behouden. Een GeoTIFF zonder de juiste ingebedde rasterattribuuttabel wordt opnieuw verpakt.

## Controleren en hervatten

- Open `dem_bron.tif` voor de herkomst van de uiteindelijke hoogte per cel. Bewaar `dem_bron.qml` en `dem_bron.tif.aux.xml` bij het raster. Bij een mislukte vloerpeilschatting blijft de code van het gebruikte terrein staan.
- Klik na een AHN-run in de **Laagopties** van DEM op **AHN-resultaat bekijken** of open `ahn_overzicht.html` in de runmap. Het overzicht toont de verdeling van herkomstcodes binnen het gekozen gebied. De gebruikte AHN-bladen staan in `run.json` onder `source_provenance`.
- Bekijk `nodata.gpkg` voor ontbrekende terrein- en gebouwhoogtes. Open de [kwaliteitscontrole](kwaliteit.md#rasterdekking) voor het aantal lege cellen en hun ligging in het eindraster.
- Hervat met dezelfde runnaam, invoer en rekeninstellingen. De productie gebruikt de eerder vastgelegde AHN-bladen. Het aantal workers mag wijzigen. Gebruik een nieuwe runnaam bij ontbrekende of gewijzigde bronbestanden of bij een andere AHN-selectiemethode.
- Bij hervatten of overschrijven blijft de eerder gekoppelde landgebruikrun in gebruik. Kies een nieuwe DEM-runnaam om van landgebruikrun te wisselen.

| Code | Herkomst |
| --- | --- |
| 0 | NoData |
| 4, 5, 6 | Rechtstreeks uit AHN4, AHN5 of AHN6 DTM |
| 20 | Interpolatie |
| 30 | Geschat vloerpeil |
| 40 | Gereserveerd voor bathymetrie |
| 50 | Extern DTM |

<span id="tijdelijk-vergrendelde-uitvoerbestanden"></span>

[Hulp bij vergrendelde uitvoer](landgebruik.md#tijdelijk-vergrendelde-uitvoerbestanden)
