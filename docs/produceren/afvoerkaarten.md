---
editorial_status: ai
---

# Afvoerkaarten berekenen

1. Kies bij **Bestaande run** een [voltooide basisrun](afwateringseenheden.md#verder-rekenen).
2. Open **Scenario’s** in stap 2. Kies een GeoTIFF of een constante specifieke afvoer in mm/dag. Vul per scenario de afvoerfactor in. Met **5%** gebruikt de berekening vijf procent van de opgegeven afvoer.
   Staat de ligging van het raster in een los bestand, zoals `afvoer.tfw`? Bewaar dat in dezelfde map als `afvoer.tif`.
3. Kies **Gereed**. Open zo nodig **Waterverdeling** voor inlaten of verdeelregels en keer terug naar het overzicht.
4. Vink onder **3B Stationaire afvoer** de gewenste scenario’s aan. Kies **Runnen** en controleer de instellingen. Kies **Starten** of kies **Runscript exporteren…** om de [berekening buiten de Runmaker uit te voeren](afwateringseenheden.md#uitvoeren-buiten-de-runmaker).

Open `<runnaam>-scenarios.qgz` bij de uitvoer. Kies in QGIS een scenario en bekijk **Totale afvoer (m³/s)**. De groep **Afvoergebied per stuw** toont het gebied bij een gekozen stuw. [Afvoerkaarten bekijken in QGIS](afvoerkaarten-qgis.md)

Via **Meer opties** kies je of de Runmaker referentiegebieden met inlaten open en dicht opneemt en een overdrachts-ZIP maakt.

[Uitvoeren in de terminal](afwateringseenheden-terminal.md#afvoerkaarten-in-de-terminal-berekenen) · [Betekenis van de resultaten](../bewerkte-lagen/stationaire-afvoerkaart.md)
