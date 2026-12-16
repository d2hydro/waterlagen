---
editorial_status: ai
---

# Afvoerkaarten berekenen

1. Kies via **Wissel van run** een [run met berekende afwateringseenheden](afwateringseenheden.md#verder-rekenen).
2. Vink bij **Scenario’s** de gewenste scenario’s aan. **Inlaten dicht** kun je alvast instellen. Zonder inlaat kun je dit scenario bij **Runnen** overslaan.
3. Vink bij **Stationaire afvoer** de scenario’s aan waarvoor je een kaart wilt. Kies per rij **Vaste waarde** in mm/dag of **GeoTIFF** met een rasterfactor in procenten. Controleer het gekozen raster op de kaart. Donkerblauw geeft hogere waarden aan. Bewaar een eventueel bestand met de ligging, zoals `afvoer.tfw`, naast `afvoer.tif`.
4. Kies **Runnen** en controleer de instellingen. Kies **Starten** of kies **Runscript exporteren…** om de [berekening buiten de Runmaker uit te voeren](afwateringseenheden.md#uitvoeren-buiten-de-runmaker).

Bekijk waarschuwingen in `analyse.log` in de runmap. De Runmaker rekent automatisch verder. Bij een fout stopt de berekening.

| Scenario | Vaste waarde (mm/dag) | Rasterfactor |
| --- | ---: | ---: |
| Alles open, Inlaten dicht, Winter en eigen scenario’s | 6 | 100% |
| Zomer | 1 | 16,67% |
| Zomer droog | 0,1 | 5% |

Bij **Zomer droog** wordt een rastercel van 6 mm/dag met de standaardfactor 0,3 mm/dag. Bij de vaste standaardwaarde wordt 0,1 mm/dag gebruikt.

Open in de runmap het bestand `stationaire_afvoer/<scenario>.gpkg`. Elk gekozen scenario heeft een GeoPackage met debieten en controles. Voor een scenario zonder punten en verdeelgroepen volstaat de specifieke afvoer. [Afvoerkaarten bekijken in QGIS](afvoerkaarten-qgis.md)

Kies via **Meer instellingen** of bij een onbesliste lus de kortste route wordt gebruikt en of je waarschuwingen vooraf accepteert.

[Uitvoeren in de terminal](afwateringseenheden-terminal.md#afvoerkaarten-in-de-terminal-berekenen) · [Betekenis van de resultaten](../bewerkte-lagen/stationaire-afvoerkaart.md)
