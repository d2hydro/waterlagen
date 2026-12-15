---
editorial_status: ai
---

# Afvoerkaarten bekijken in QGIS

## Afvoer en afwateringsgebieden bekijken

1. Open de QGZ en kies een scenario onder **Stationaire afvoer**. Open **Afvoerkaart → Totale afvoer (m³/s)**. Een stippelpatroon op een blauwe lijn markeert een ondergrens.
2. Open **Controletabellen** voor onder meer de waterbalans en toegepaste regels.
3. Zet **Afwateringsgebieden** aan en open de gewenste set. Selecteer een stuw of eigen afwateringsdoel op de kaart om het gebied te zien. [Afwateringsgebieden berekenen](afstroomgebieden.md)

In een los afvoerkaartproject staan de scenario’s onder **Scenario’s**. Open daar **Selecteer één stuw op de kaart** om het afwateringsgebied van het actieve scenario te zien, als die selectie is meegeleverd.

Bij het openen staan **01 Afwateringseenheden** en **OpenStreetMap** aan.

## Invoer, aanvoer en waterlopen controleren

- Zet **Afvoerkaart → Specifieke afvoer (mm/dag)** aan om het raster met de gebruikte scenariofactor te zien.
- Klik met **Objecten identificeren** op een punt in **Aanvoer en doorvoer bij opgegeven punten (m³/s)**. Je ziet de opgave en het berekende debiet. Een rode pijlpunt op een paarse cirkel markeert externe aanvoer.
- Klap het verdeelpunt en **Waterverdeling (m³/s)** open. Volg de blauwe aanvoerpijlen naar de ruit en de oranje afvoerpijlen vanaf de ruit. Lees het debiet per aansluiting in de legenda.
- Open **Controles en onzekerheden** en klik met **Objecten identificeren** op een melding om de reden te lezen.
- Zet een laag onder **Watersysteem → Waterlopen** aan. In `bronbestand` staat uit welk bestand de waterloop komt.
- Zet **Signaalkaart** aan om mogelijke ontbrekende aansluitingen bij BGT-duikers te bekijken.

| Kaartlaag | Inhoud |
| --- | --- |
| `hydroobject_segment` | Primaire segmenten |
| `hydroobject_secundair` | Verbonden secundaire waterlopen |
| `hydroobject_secundair_niet_verbonden` | Niet-verbonden secundaire waterlopen |

## Project overdragen

Pak de ZIP uit en open de QGZ. Houd de QGZ en de kaartbestanden in dezelfde mappenstructuur.
