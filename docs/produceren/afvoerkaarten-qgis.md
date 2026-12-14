---
editorial_status: ai
---

# Afvoerkaarten bekijken in QGIS

1. Open de QGZ en kies onder **02 Scenario’s** het gewenste scenario. **Totale afvoer (m³/s)** toont het debiet. Een stippelpatroon over een blauwe lijn betekent dat het getoonde debiet een ondergrens is.
2. Zet **Afwateringsgebieden** aan. Selecteer **Selecteer één stuw op de kaart**. Activeer in de QGIS-werkbalk het selectie-icoon en klik op een stuw. De kaart toont het afvoergebied en de oppervlakte van het actieve scenario.
3. Open **Aanvoer en doorvoer bij opgegeven punten (m³/s)** en klik via objectinformatie op een punt om de opgave en het berekende debiet te zien. Een rode pijlpunt op een paarse cirkel markeert externe aanvoer. Bij regionale aanvoer en doorvoer herken je het kunstwerk aan het turquoise symbool. Een kleine grijze stip betekent dat het type ontbreekt of geen eigen symbool heeft.
4. Volg de schematische pijlen bij de felgroene ruit van het verdeelpunt. De naam staat rechts van de ruit. De felblauwe stippellijn met donkerblauwe rand loopt vanaf een driehoek naar de ruit. De oranje streeplijn loopt van de ruit naar een vierkant. Klap **Waterverdeling (m³/s)** open om de debieten per aansluiting te bekijken. Klap **Controles en onzekerheden** open om de reden bij een melding te lezen.
5. Open **03 Watersysteem → Waterlopen** en zet de gewenste laag aan. De namen komen uit `watersysteem.gpkg`. `hydroobject_segment` bevat de primaire segmenten. `hydroobject_secundair` en `hydroobject_secundair_niet_verbonden` tonen de verbonden en niet-verbonden secundaire waterlopen. Bekijk `bronbestand` bij een waterloop om de herkomst te zien.

Zet **Afvoerkaart → Specifieke afvoer (mm/dag)** aan om het raster met de gebruikte scenariofactor te bekijken.

**01 Afwateringseenheden** staat bij het openen aan op OpenStreetMap. Zoom in om de vulling en grenzen geleidelijk donkerder te zien worden.

Heb je afstroomgebieden bij eigen punten berekend? Open **Afwateringsgebieden bij eigen punten**, zet de gewenste inlaatstand aan en selecteer één afwateringsdoel. Je ziet het bijbehorende gebied en, als je ze hebt aangevraagd, de bijdragende waterlopen en afwateringseenheden.

Pak voor overdracht de ZIP in één map uit. Houd de QGZ en de bijbehorende kaartlagen bij elkaar.

Meldt het maken van de kaart of ZIP dat een rasterbestand afwijkt van het manifest? Zet het genoemde bestand terug uit de oorspronkelijke editie. Heb je die kopie niet meer, bereken dan een nieuwe editie.

[Velden en balansposten](../bewerkte-lagen/stationaire-afvoerkaart.md)
