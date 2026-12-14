---
editorial_status: ai
---

# Afvoerkaarten berekenen

1. Kies bij **Bestaande run** het zelfstandige `afwateringseenheden.gpkg` uit een [voltooide basisrun](afwateringseenheden.md#verder-rekenen).
2. Open **Scenario’s** in stap 2 en vink de scenario’s aan die je beschikbaar wilt maken. Bij een nieuwe run staat **Alles open** aan. Voeg in **Waterverdeling** minstens één inlaat toe om **Inlaten dicht** beschikbaar te maken. Voeg zo nodig een eigen scenario toe. Bij uitvinken wordt het scenario overgeslagen en blijven de instellingen en verdeelregels bewaard.
3. Open **3B Stationaire afvoer**. Vink **Bereken** aan bij elk scenario waarvoor je een afvoerkaart wilt. Kies een vaste waarde in mm/dag of een eigen GeoTIFF met rasterfactor. Beide instellingen blijven bewaard als je wisselt. Ontbreekt het gekozen raster, dan wordt die berekening overgeslagen. Bewaar een eventueel bestand met de ligging, zoals `afvoer.tfw`, naast `afvoer.tif`.
4. Kies **Runnen** en controleer de instellingen. Kies **Starten** of kies **Runscript exporteren…** om de [berekening buiten de Runmaker uit te voeren](afwateringseenheden.md#uitvoeren-buiten-de-runmaker).

| Scenario | Vaste waarde (mm/dag) | Rasterfactor |
| --- | ---: | ---: |
| Alles open, Inlaten dicht, Winter en eigen scenario’s | 6 | 100% |
| Zomer | 1 | 16,67% |
| Zomer droog | 0,1 | 5% |

Bij **Zomer droog** wordt een rastercel van 6 mm/dag met de standaardfactor 0,3 mm/dag. Bij de vaste standaardwaarde wordt 0,1 mm/dag gebruikt.

Open `stationaire_afvoer/<scenario>.gpkg` naast het model. Elk gekozen scenario heeft een GeoPackage met debieten en controles. Voor een scenario zonder punten en verdeelgroepen volstaat de belasting. [Afvoerkaarten bekijken in QGIS](afvoerkaarten-qgis.md)

Kies via **Meer opties** of bij een onbesliste lus de kortste route wordt gebruikt en of je waarschuwingen vooraf accepteert.

[Uitvoeren in de terminal](afwateringseenheden-terminal.md#afvoerkaarten-in-de-terminal-berekenen) · [Betekenis van de resultaten](../bewerkte-lagen/stationaire-afvoerkaart.md)
