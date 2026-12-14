---
editorial_status: ai
---

# Afvoerkaarten berekenen

1. Kies **Voltooide run openen…** en open `afwateringseenheden.gpkg`.
2. Open **Scenario’s**. Kies een GeoTIFF of een constante specifieke afvoer in mm/dag. Vul per scenario de afvoerfactor in. Met **5%** gebruikt de berekening vijf procent van de opgegeven afvoer.
   Staat de ligging van het raster in een los bestand, zoals `afvoer.tfw`? Bewaar dat in dezelfde map als `afvoer.tif`.
3. Open **Waterverdeling** als je inlaten of verdeelregels wilt gebruiken. Vink in **Scenario’s** de afvoerkaarten aan die je wilt berekenen.
4. Kies **Gereed → Controleren → Starten**. Wil je het script later draaien? Kies **Alleen opslaan** en houd het BAT- en JSON-bestand in dezelfde map.

Open `<runnaam>-scenarios.qgz` bij de uitvoer. Kies in QGIS een scenario en bekijk **Totale afvoer (m³/s)**. De groep **Afvoergebied per stuw** toont het gebied bij een gekozen stuw. [Afvoerkaarten bekijken in QGIS](afvoerkaarten-qgis.md)

Via **Meer opties** kies je of de Runmaker referentiegebieden met inlaten open en dicht opneemt en een overdrachts-ZIP maakt.

[Uitvoeren in de terminal](afwateringseenheden-terminal.md#afvoerkaarten-in-de-terminal-berekenen) · [Betekenis van de resultaten](../bewerkte-lagen/stationaire-afvoerkaart.md)
