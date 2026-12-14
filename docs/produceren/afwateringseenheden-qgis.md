---
editorial_status: ai
---

# Afwateringseenheden controleren in QGIS

1. Open `afwateringseenheden.gpkg`. Koppel een vlak aan een waterloopsegment met `segment_id`. De gerichte verbindingen en gekoppelde kunstwerken staan in `hydroobject_verbinding`. Bekijk `modeldekking` voor de modelgrens en `metadata` voor de bronnen, versies en rekeninstellingen.
2. Open `watersysteem.gpkg` om de primaire en secundaire waterlopen te bekijken. Open `controle.gpkg` voor `niet_toegewezen`, `ongekoppelde_kunstwerken` en meldingen over duikers.
3. Leg `signaalkaart.gpkg` over de afwateringseenheden. Controleer bij een gemarkeerde BGT-duiker of er een verbinding ontbreekt. Gebruik `id` en `bronhouder` om het bronobject op te zoeken.
4. Vergelijk bij twijfel over de inbranding `brandlagen.gpkg` met `berekening/tegels/<tegel>/brandbron.tif`. Die rasterlaag toont de werkelijk gebruikte brandbron per cel.

[Betekenis van de uitvoerlagen](../bewerkte-lagen/afwateringseenheden.md#uitvoer)
