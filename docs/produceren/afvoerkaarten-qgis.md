---
editorial_status: ai
---

# Afvoerkaarten bekijken in QGIS

## Afvoer en afwateringsgebieden bekijken

1. Open de QGZ en kies een scenario onder **Scenario’s**. Lees het debiet in **Totale afvoer (m³/s)**. Een stippelpatroon over een blauwe lijn markeert een ondergrens.
2. Zet **Afwateringsgebieden** aan en selecteer **Selecteer één stuw op de kaart**. Klik met het QGIS-selectiegereedschap op een stuw. Het gebied en de oppervlakte van het actieve scenario verschijnen.
3. Open **Afwateringsgebieden bij eigen punten** als die zijn berekend. Kies een inlaatstand en selecteer een afwateringsdoel om het gebied te zien.

Bij het openen staan **01 Afwateringseenheden** en **OpenStreetMap** aan.

## Invoer, aanvoer en waterlopen controleren

- Zet **Afvoerkaart → Specifieke afvoer (mm/dag)** aan om het raster met de gebruikte scenariofactor te zien.
- Klik met **Objecten identificeren** op een punt in **Aanvoer en doorvoer bij opgegeven punten (m³/s)**. Je ziet de opgave en het berekende debiet. Een rode pijlpunt op een paarse cirkel markeert externe aanvoer.
- Klap het verdeelpunt en **Waterverdeling (m³/s)** open. Volg de blauwe aanvoerpijlen naar de ruit en de oranje afvoerpijlen vanaf de ruit. Lees het debiet per aansluiting in de legenda.
- Open **Controles en onzekerheden** en klik met **Objecten identificeren** op een melding om de reden te lezen.
- Zet een laag onder **Watersysteem → Waterlopen** aan. In `bronbestand` staat uit welk bestand de waterloop komt.

| Kaartlaag | Inhoud |
| --- | --- |
| `hydroobject_segment` | Primaire segmenten |
| `hydroobject_secundair` | Verbonden secundaire waterlopen |
| `hydroobject_secundair_niet_verbonden` | Niet-verbonden secundaire waterlopen |

## Project overdragen

Pak de ZIP uit en open de QGZ. Houd de QGZ en de kaartbestanden in dezelfde mappenstructuur.
