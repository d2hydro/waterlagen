---
editorial_status: ai
---

# Afwateringseenheden controleren in QGIS

Kies **Runmap openen** in de Runmaker en open het QGZ-project. Onder
**Afwateringseenheden** staan de vlakken, modelwaterlopen, gekoppelde kunstwerken
en beschikbare basiscontroles. De berekende sets en scenario’s staan in hun
eigen groepen. Bekijk de controle van een set in het eigen resultaatbestand
onder `afwateringsgebieden/`. Debieten en de waterbalans staan per scenario
onder `stationaire_afvoer/`. [Afwateringsgebieden](afstroomgebieden.md) · [Stationaire afvoer](afvoerkaarten-qgis.md)

Kies **Starten** nadat je een selectie wijzigt of resultaten uitvinkt. Na de
uitvoering toont de kaart alleen de actuele resultaten. Als de QGZ ontbreekt,
bekijk dan `productie.log` of `analyse.log` in de runmap. De GeoPackages van de
berekening blijven beschikbaar.

Kies bij **Runnen** voor **Overdrachts-ZIP maken** om de kaart met de benodigde
gegevens te delen. Pak de ZIP uit en open de QGZ in de uitgepakte map.

## Losse basislagen bekijken

1. Open `afwateringseenheden.gpkg`. Koppel een vlak aan een waterloopsegment met `segment_id`. De gerichte verbindingen en gekoppelde kunstwerken staan in `hydroobject_verbinding`. Bekijk `modeldekking` voor de modelgrens en `metadata` voor de bronnen, versies en rekeninstellingen.
2. Open `watersysteem.gpkg` om de primaire en secundaire waterlopen te bekijken. Open `controle.gpkg` voor `niet_toegewezen`, `ongekoppelde_kunstwerken` en meldingen over duikers.
3. Leg `signaalkaart.gpkg` over de afwateringseenheden. Controleer bij een gemarkeerde BGT-duiker of er een verbinding ontbreekt. Gebruik `id` en `bronhouder` om het bronobject op te zoeken.
4. Vergelijk bij twijfel over de inbranding `brandlagen.gpkg` met `berekening/tegels/<tegel>/brandbron.tif`. Die rasterlaag toont de werkelijk gebruikte brandbron per cel.

## Aansluitingen tussen primaire waterlopen controleren

Bij de basisberekening wordt een vrij einde met een vrij begin verbonden als
er binnen 2 m aan beide kanten één passende aansluiting is. Een vrij uiteinde
kan ook binnen 1 mm op een bestaande gewone knoop aansluiten. Afvoer en
bovenstroomse selectie gebruiken de opgeslagen verbinding. Een afsluiting in
het scenario blijft gelden.

Open onder **Afwateringseenheden → Controle** de laag
`primaire_aansluitingen` als die aanwezig is. Bij meerdere aansluitingen of
een mogelijke kunstwerkpassage blijft de routering behouden. De laag toont per
kandidaat de afstand in meters, de reden en de segmentnummers in
`van_segment` en `naar_segment`.

[Betekenis van de uitvoerlagen](../bewerkte-lagen/afwateringseenheden.md#uitvoer)
