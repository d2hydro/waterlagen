---
editorial_status: ai
---

# Afwateringseenheden controleren in QGIS

1. Open `afwateringseenheden.gpkg` en `watersysteem.gpkg` uit dezelfde run. Gebruik `segment_id` om een vlak aan een waterloop in `hydroobject_segment` te koppelen.
2. Open `controle.gpkg`. Bekijk **niet_toegewezen** voor vlakken zonder afwateringsdoel en de meldingen over duikers.
3. Leg `signaalkaart.gpkg` over de afwateringseenheden. Controleer bij een gemarkeerde BGT-duiker of er een verbinding ontbreekt. Gebruik `id` en `bronhouder` om het bronobject op te zoeken.
4. Vergelijk bij twijfel over de inbranding `brandlagen.gpkg` met `berekening/tegels/<tegel>/brandbron.tif`. Die rasterlaag toont de werkelijk gebruikte brandbron per cel.

[Betekenis van de uitvoerlagen](../bewerkte-lagen/afwateringseenheden.md#uitvoer)
