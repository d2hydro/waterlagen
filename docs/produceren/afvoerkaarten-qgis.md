---
editorial_status: ai
---

# Afvoerkaarten bekijken in QGIS

Open de QGZ in de runmap. Kies onder **Stationaire afvoer** een scenario.
**Totale afvoer (m³/s)** toont het debiet en markeert ondergrenzen met een
stippellijn. Open **Controle** voor de waterbalans, meldingen en toegepaste regels.
De gegevens staan ook in `stationaire_afvoer/<scenario>.gpkg`. Gebruik in
`debieten` het veld `q_m3s` voor het totale debiet en `status` voor de zekerheid.

## Eerder gemaakte QGIS-projecten

1. Open de QGZ en kies onder **01 Scenario’s** het gewenste scenario. **Totale afvoer (m³/s)** toont het debiet. Een stippelpatroon over een blauwe lijn betekent dat het getoonde debiet een ondergrens is.
2. Zet **Afvoergebied per stuw** aan. Selecteer **Selecteer één stuw op de kaart**. Activeer in de QGIS-werkbalk het selectie-icoon en klik op een stuw. De kaart toont het afvoergebied en de oppervlakte van het actieve scenario.
3. Open **Aanvoer en doorvoer bij opgegeven punten (m³/s)** en klik via objectinformatie op een punt om de opgave en het berekende debiet te zien. Een rode pijlpunt op een paarse cirkel markeert externe aanvoer. Bij regionale aanvoer en doorvoer herken je het kunstwerk aan het turquoise symbool. Een kleine grijze stip betekent dat het type ontbreekt of geen eigen symbool heeft.
4. Volg de schematische pijlen bij de felgroene ruit van het verdeelpunt. De naam staat rechts van de ruit. De felblauwe stippellijn met donkerblauwe rand loopt vanaf een driehoek naar de ruit. De oranje streeplijn loopt van de ruit naar een vierkant. Klap **Waterverdeling (m³/s)** open om de debieten per aansluiting te bekijken. Klap **Controles en onzekerheden** open om de reden bij een melding te lezen.
5. Zet **02 Watersysteem → Waterlopen** aan. Klap de bron (bijvoorbeeld **GKW HyDAMO** of **Eigen HyDAMO**) open en vink **Secundaire waterlopen** aan om die ook te zien. Een doorgetrokken lijn is verbonden, een stippellijn is niet verbonden. De laag verschijnt als de basisrun secundaire waterlopen voor het gekozen gebied bevat.

De kaart opent met de afwateringseenheden op OpenStreetMap. Zoom in om de vulling en grenzen geleidelijk donkerder te zien worden.

Open een afwateringsgebiedenset via het GeoPackage van de set. Eerdere
afvoerkaarten kunnen een groep **Afstroomgebieden bij eigen punten** bevatten.
Daar kun je de gewenste inlaatstand en een afwateringsdoel kiezen. [Afwateringsgebieden berekenen](afstroomgebieden.md)

Pak voor overdracht de ZIP in één map uit. Houd de QGZ en de bijbehorende kaartlagen bij elkaar.

Meldt het maken van de kaart of ZIP dat een rasterbestand afwijkt van het manifest? Zet het genoemde bestand terug uit de oorspronkelijke editie. Heb je die kopie niet meer, bereken dan een nieuwe editie.

[Velden en balansposten](../bewerkte-lagen/stationaire-afvoerkaart.md)
