---
editorial_status: ai
---

# Afwateringseenheden controleren in QGIS

Open in de runmap de kaart die je nodig hebt.

- **… - Afwateringseenheden.qgz** toont de basisrun met het watersysteem en de aansluitcontroles.
- **… - Scenarioresultaten.qgz** toont de gekozen analyses. De kaart opent met **zomer** als dat scenario is berekend.

## Scenarioresultaten bekijken

- Open **Afwatering → Afwateringsdeelgebieden** om [deelgebieden en ontvangende punten](afstroomgebieden.md#afwateringsdeelgebieden-berekenen) te bekijken. Deze groep staat standaard aan als de deelgebieden zijn berekend.
- Zet **Afwateringseenheden** aan voor de losse vlakken of **Afwateringsgebieden** voor het volledige gebied bij een gekozen doel.
- Open **Watersysteem** voor waterlopen, kunstwerken en controles.

Kies **Starten** nadat je een selectie wijzigt of resultaten uitvinkt. Na de
uitvoering toont de kaart alleen de actuele resultaten. Als de QGZ ontbreekt,
bekijk dan `productie.log` of `analyse.log` in de runmap. De GeoPackages van de
berekening blijven beschikbaar.

Laat `QGIS_hulplagen` naast het QGZ-bestand staan. De map met datum en tijd bevat
de kaartlagen van die versie. In `rasters` deelt de Runmaker de kaarten voor
specifieke afvoer tussen versies.

## QGIS-kaart overdragen

Verpak het bestaande QGZ-project met `afvoerkaart-leveren --zip` voor een
klantlevering. Pak de ZIP uit en open de QGZ in de uitgepakte map.

```powershell
pixi run --locked --environment afwateringseenheden afvoerkaart-leveren "Aa en Maas - Scenarioresultaten.qgz" --zip "Aa en Maas - Scenarioresultaten.zip"
```

## Losse basislagen bekijken

1. Open `afwateringseenheden.gpkg`. Koppel een vlak aan een waterloopsegment met `segment_id`. De gerichte verbindingen en gekoppelde kunstwerken staan in `hydroobject_verbinding`. Bekijk `modeldekking` voor de modelgrens en `metadata` voor de bronnen, versies en rekeninstellingen.
2. Open `watersysteem.gpkg` om de primaire en secundaire waterlopen te bekijken. Open `controle.gpkg` voor `niet_toegewezen`, `ongekoppelde_kunstwerken` en meldingen over duikers.
3. Leg `signaalkaart.gpkg` over de afwateringseenheden. Controleer bij een gemarkeerde BGT-duiker of er een verbinding ontbreekt. Gebruik `id` en `bronhouder` om het bronobject op te zoeken.
4. Vergelijk bij twijfel over de inbranding `brandlagen.gpkg` met `berekening/tegels/<tegel>/brandbron.tif`. Die rasterlaag toont de werkelijk gebruikte brandbron per cel.

## Aansluitingen tussen primaire waterlopen controleren

Bij de basisberekening wordt een vrij einde met een vrij begin verbonden als
er binnen de [gekozen afstand](afwateringseenheden-instellen.md#waterlopen-verbinden)
aan beide kanten één passende aansluiting is. De standaard is 2 m. Een vrij uiteinde
kan ook binnen 1 mm op een bestaande gewone knoop aansluiten, binnen de gekozen afstand. Afvoer en
bovenstroomse selectie gebruiken de opgeslagen verbinding. Een afsluiting in
het scenario blijft gelden.

Open **Controle basisrun → Aansluitingen waterlopen**. Groen markeert een gelegde
verbinding. Oranje markeert meerdere kandidaten of een mogelijke kunstwerkpassage.
Klik op een punt om de afstand, reden en segmentnummers te zien.

[Betekenis van de uitvoerlagen](../bewerkte-lagen/afwateringseenheden.md#uitvoer)
