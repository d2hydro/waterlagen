---
editorial_status: ai
---

# Hoogtebron en landgebruik kiezen

## Landgebruik vinden of produceren

Open **DEM → Laagopties → Landgebruikrun (optioneel)**. DEM gebruikt die run voor de tegelindeling en de ligging van gebouwen.

- **Automatisch:** laat **Landgebruikrun (optioneel)** leeg. DEM zoekt eerst in het gekozen gebied naar een geschikte afgeronde run. Vindt DEM geen geschikte run, dan wordt landgebruik eerst berekend.
- **Eigen run:** kies met het mapicoon een afgeronde run die alle tegels en de zoekruimte rond gebouwen dekt.

## Hoogtebron

Kies onder **DEM → Laagopties → Hoogtebron**:

- **Nieuwste beschikbare AHN** (`--ahn-version latest`) gebruikt de [nieuwste versie per kilometerblad](../bewerkte-lagen/dem.md#werkwijze). De productie stopt als een blad voor het rekengebied of de zoekruimte in alle drie versies ontbreekt.
- **Vaste AHN-versie** (`--ahn-version 4`, `5` of `6`). Klik op **Controleer dekking** om te zien hoeveel bladen beschikbaar zijn en welke ontbreken. Sla het script op om de getoonde dekking te accepteren en bewaar `ahn-dekking-*.json` naast het script. Meldt de productie een nieuw ontbrekend blad, open dan hetzelfde script via **Runscript openen…**, controleer opnieuw en sla het script opnieuw op.
- **Eigen DTM (.vrt)**. Gebruik één rasterband met hoogtes in meters boven NAP en hetzelfde coördinatenstelsel, dezelfde celgrootte en celuitlijning als het landgebruik. Zorg voor dekking van de volledige tegels en de zoekruimte eromheen.

??? info "Tegelcache en ontbrekende AHN-bladen"

    **Controleer dekking** vraagt online de actuele publicatielijst op. Een gewone productie ververst de lijst na 24 uur. Met **Offline werken** of bij een storing gebruikt de productie de laatst geldige lijst.

    De productie hergebruikt de beschikbare tegels uit de AHN-broncache. Een vaste AHN4- of AHN5-keuze gebruikt TOP-bladen. AHN6 en `latest` gebruiken kilometerbladen. Ontbreekt het nieuwste gepubliceerde kilometerblad, dan wordt het opgehaald. Offline stopt de productie met de naam van het ontbrekende bronbestand. [Indeling en instellingen van de broncache](configuratie.md#gegevens-ergens-anders-bewaren)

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

??? info "Uitvoeren via de terminal of Python"

    Installeer voor zelfstandig gebruik `waterlagen` en `wswo-lagen` in een GIS-omgeving met GDAL 3.12 of hoger. Afwateringseenheden en PCRaster zijn niet nodig. Start bijvoorbeeld:

    ```bash
    dem --datastore team.datastore --area alkmaar_centrum --run-id proef
    ```

    De Python-ingang is `wswo_lagen.dem.workflow.main`. De Pixi-taak `pixi run dem` gebruikt dezelfde CLI. Bestaande datastoreprofielen, broncache en resultaten blijven bruikbaar. Hervat een nieuwe, onderbroken productie met dezelfde opties en `--resume`; de vastgelegde landgebruikrun blijft gekoppeld. Hervatten van producties van vóór de overstap is niet gegarandeerd: kies daarvoor zo nodig een nieuwe run-ID.
