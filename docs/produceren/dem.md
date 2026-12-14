---
editorial_status: ai
---

# DEM produceren

Installeer voor zelfstandig gebruik `waterlagen` en `wswo-lagen` in een GIS-omgeving met GDAL 3.12 of hoger. Afwateringseenheden en PCRaster zijn niet nodig. Start bijvoorbeeld:

```bash
dem --datastore team.datastore --area alkmaar_centrum --run-id proef
```

De Python-ingang is `wswo_lagen.dem.workflow.main`. De Pixi-taak `pixi run dem` gebruikt dezelfde CLI. Bestaande datastoreprofielen, broncache en resultaten blijven bruikbaar. Hervat een nieuwe, onderbroken productie met dezelfde opties en `--resume`; de vastgelegde landgebruikrun blijft gekoppeld. Hervatten van producties van vóór de overstap is niet gegarandeerd: kies daarvoor zo nodig een nieuwe run-ID.

<span id="starten"></span>

Kies **DEM (hoogte)** in de [Run Maker](index.md). Het gebied selecteert volledige tegels. Het hoogtemodel kan hierdoor buiten de gekozen grens doorlopen.

## Landgebruik vinden of produceren

DEM gebruikt het landgebruik voor de tegelindeling en de ligging van gebouwen. Kies bij **DEM → Laagopties**:

- **Automatisch:** laat **Landgebruikrun (optioneel)** leeg. DEM zoekt eerst in het gekozen gebied naar een geschikte afgeronde run. Vindt DEM geen geschikte run, dan wordt landgebruik eerst berekend.
- **Eigen run:** kies met het mapicoon een afgeronde run die alle tegels en de zoekruimte rond gebouwen dekt.

## Hoogtebron

Kies onder **DEM → Laagopties → Hoogtebron**:

- **Nieuwste beschikbare AHN** (`--ahn-version latest`) gebruikt de [nieuwste versie per kilometerblad](../bewerkte-lagen/dem.md#werkwijze). De productie stopt als een blad voor het rekengebied of de zoekruimte in alle drie versies ontbreekt.
- **Vaste AHN-versie** (`--ahn-version 4`, `5` of `6`). Klik op **Controleer dekking** om te zien hoeveel bladen beschikbaar zijn en welke ontbreken. Sla het script op om de getoonde dekking te accepteren en bewaar `ahn-dekking-*.json` naast het script. Meldt de productie een nieuw ontbrekend blad, open dan hetzelfde script via **Runscript openen…**, controleer opnieuw en sla het script opnieuw op.
- **Eigen DTM (.vrt)**. Gebruik één rasterband met hoogtes in meters boven NAP en hetzelfde coördinatenstelsel, dezelfde celgrootte en celuitlijning als het landgebruik. Zorg voor dekking van de volledige tegels en de zoekruimte eromheen.

**Controleer dekking** vraagt online de actuele publicatielijst op. Een gewone productie ververst de lijst na 24 uur. Met **Offline werken** of bij een storing gebruikt de productie de laatst geldige lijst.

De productie hergebruikt de beschikbare tegels uit de AHN-broncache. Een vaste AHN4- of AHN5-keuze gebruikt TOP-bladen. AHN6 en `latest` gebruiken kilometerbladen. Ontbreekt het nieuwste gepubliceerde kilometerblad, dan wordt het opgehaald. Offline stopt de productie met de naam van het ontbrekende bronbestand. [Indeling en instellingen van de broncache](configuratie.md#gegevens-ergens-anders-bewaren)

## Integer- en floatuitvoer

Open `dem_float.tif` voor hoogtes direct in meters. `dem.tif` behoudt de oorspronkelijke hoogtecodering, bijvoorbeeld gehele centimeters met schaalfactor 0,01 m. Beide staan in `data/processed_data/dem/<gebied>/<run-id>/`. [Eenheden en hoogte ten opzichte van NAP](../bewerkte-lagen/dem.md#uitvoer)

## Hoogtelegenda in QGIS

Bewaar `dem.qml` naast `dem.tif`, `dem_float.qml` naast `dem_float.tif` en bijvoorbeeld `ahn_latest_dtm_05.gti.qml` naast `ahn_latest_dtm_05.gti.gpkg`. QGIS laadt de bijbehorende stijl met de ingestelde onder- en bovengrens. [Hoogtegrenzen instellen](configuratie.md#hoogtelegenda)

Publiceer `dem.tif` en `dem.tif.aux.xml` in dezelfde Nextcloud-map. Open de rechtstreekse WebDAV-bestands-URL als rasterbron, bijvoorbeeld `/vsicurl/https://<server>/<WebDAV-pad>/dem.tif`. QGIS LTR 3.44.15 met GDAL 3.13.3 paste in de proef de schaal, kleuren en labels in meters NAP toe, ook met alleen de ingebouwde rasterattribuuttabel (RAT). De continue balk kan zonder QML tot de buitenste RAT-waarden doorlopen. Bij de geteste Int16-COG was dat −327,68 tot 327,67 m. De kleuren houden de ingestelde grenzen.

## Controleren en hervatten

- Open `dem_bron.tif` voor de herkomst van de uiteindelijke hoogte per cel. Kopieer `dem_bron.tif.aux.xml` mee voor GIS-software die de ingebouwde rasterattribuuttabel niet leest. Bij een mislukte vloerpeilschatting blijft de code van het gebruikte terrein staan.
- Klik na een AHN-run in de **Laagopties** van DEM op **AHN-resultaat bekijken** of open `ahn_overzicht.html` in de runmap. Het overzicht toont de verdeling van herkomstcodes binnen het gekozen gebied. De gebruikte AHN-bladen staan in `run.json` onder `source_provenance`.
- Bekijk `nodata.gpkg` voor ontbrekende terrein- en gebouwhoogtes. In `dem_coverage.json` staat hoeveel cellen in het **eindraster** leeg zijn. Een afgeronde productie kan gaten bevatten.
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

## Instellingen en workers

??? info "Standaardwaarden voor gebouwhoogtes, zoekafstanden en workers"

    | Optie | Standaard | Betekenis |
    | --- | --- | --- |
    | `--area` | `nederland` | Nederland, Alkmaar, Alkmaar-centrum of waterschapscode |
    | `--workers` | `DEM_WORKERS`, anders 1 | Gelijktijdige DEM-tegels |
    | `--building-workers` | `DEM_BUILDING_WORKERS`, anders 4 | Gelijktijdige tegels die nieuwe vloerpeilen bepalen, tot het maximum van `--workers` |
    | `--building-initial-buffer-m` | 1 | Eerste gebouwzoekafstand |
    | `--building-buffer-step-m` | 1 | Toename zonder geldige donor |
    | `--building-percentile` | 75 | Percentiel bij eerste geslaagde zoekactie |
    | `--building-offset-m` | 0.05 | Toeslag op de geschatte vloerpeil t.o.v. lokaal maaiveld in meters; 0 schakelt de toeslag uit |
    | `--building-max-search-distance-m` | 5 | Maximale gebouwzoekafstand |
    | `--interpolation-max-distance-m` | 250 | Zoekafstand voor interpolatie; 0 schakelt vullen uit |

[Opslag en aantal workers instellen](configuratie.md#workers-voor-landgebruik-en-dem){ .md-button }
