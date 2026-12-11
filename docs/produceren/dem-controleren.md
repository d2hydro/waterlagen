---
editorial_status: ai
---

# DEM controleren en hervatten

## Integer- en floatuitvoer

Open `dem_float.tif` voor hoogtes direct in meters. `dem.tif` bevat dezelfde hoogtes als gehele getallen met een schaalfactor. Beide staan in `data/processed_data/dem/<gebied>/<run-id>/`. [Eenheden en hoogte ten opzichte van NAP](../bewerkte-lagen/dem.md#uitvoer)

## Controleren en hervatten

- Klik na een AHN-run in de **Laagopties** van DEM op **AHN-resultaat bekijken** of open `ahn_overzicht.html` in de runmap. Het overzicht toont voor het gekozen gebied het percentage cellen per AHN-versie en zonder bronhoogte. Open `ahn_versie.tif` voor de [bronversie per cel](../bewerkte-lagen/dem.md#bronnen).
- Bekijk `dem_bron.tif` om te zien of een hoogte uit het terreinmodel, interpolatie of een gebouwschatting komt.
- Bekijk `nodata.gpkg` voor ontbrekende terrein- en gebouwhoogtes. In `dem_coverage.json` staat hoeveel cellen in het **eindraster** leeg zijn. Een afgeronde productie kan gaten bevatten.
- Hervat met dezelfde runnaam, invoer en rekeninstellingen. Het aantal workers mag wijzigen. Gebruik een nieuwe runnaam voor een oude run met een andere AHN-selectiemethode.
- Bij hervatten of overschrijven blijft de eerder gekoppelde landgebruikrun in gebruik. Kies een nieuwe DEM-runnaam om van landgebruikrun te wisselen.

<span id="tijdelijk-vergrendelde-uitvoerbestanden"></span>

[Hulp bij vergrendelde uitvoer](landgebruik.md#tijdelijk-vergrendelde-uitvoerbestanden)
