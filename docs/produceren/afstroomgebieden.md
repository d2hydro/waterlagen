---
editorial_status: ai
---

# Afwateringsgebieden berekenen

Kies één of beide kaarten. In een nieuwe run staan ze allebei uit. Vink een
kaart uit om die over te slaan bij het opslaan en rekenen. Zolang je de run
open hebt, kun je de instellingen terughalen door de kaart weer aan te vinken.

## Afwateringsdeelgebieden berekenen

1. Kies via **Wissel van run** een [run met berekende afwateringseenheden](afwateringseenheden.md#verder-rekenen).
2. Klap **Afwateringsgebieden** open en vink **Afwateringsdeelgebieden** aan.
   Laat **Volledige afwateringsgebieden** uit voor alleen de deelgebieden.
3. Kies bij **Afwateringsdoelen** voor **Alle stuwen** of **Eigen punten**.
   Klik op **Kies bestand…** en kies zo nodig de puntenlaag. Alleen die
   punten tellen mee. Gebruik bijvoorbeeld `code` en `type` om een gemaal of duiker te herkennen.
4. Kies **Runnen** en controleer de meldingen. Een punt moet binnen 2 m van de
   dichtstbijzijnde waterloop liggen. Langs die lijn kan het naar de dichtstbijzijnde
   knoop verschuiven. Geef voor een knoop op de projectie van het punt hetzelfde
   bestand bij een nieuwe basisrun mee onder
   [Waternetwerk → Extra afwateringsdoelen](afwateringseenheden-instellen.md#extra-afwateringsdoelen-kiezen).
5. Kies **Starten** en open daarna de QGZ in de runmap. De
   [deelgebieden en controles](../bewerkte-lagen/afwateringsdeelgebieden.md)
   staan onder **Afwatering → Afwateringsdeelgebieden**.

Zoom in tot **1:100.000** om stuwen als groene blokjes te zien. Vanaf **1:25.000** zie je het stuwsymbool.
Activeer **Afwateringspunten** en selecteer met de gewone selectiepijl een
punt om de bijbehorende deelgebieden te zien. Activeer **Afwateringsdeelgebieden**
en selecteer een vlak om de ontvangende punten te herkennen. Wis de selectie
op de vorige laag als je wisselt. Er zijn geen projectmacro’s nodig.

Heb je ook volledige gebieden berekend? Schakel onder **Afwatering → Afwateringsgebieden**
het gewenste scenario in. Bij overeenkomstige knopen zie je het volledige gebied
lichtblauw en je deelgebied donkerblauw. Gedeelde oppervlakken kleuren één keer.

## Volledige afwateringsgebieden berekenen

1. Kies via **Wissel van run** een [run met berekende afwateringseenheden](afwateringseenheden.md#verder-rekenen).
   Stel voor een beheerscenario zo nodig de [waterverdeling](waterverdeling.md) in.
2. Klap **Afwateringsgebieden** open en vink **Volledige afwateringsgebieden** aan.
   Kies bij **Afwateringsdoelen** voor **Alle stuwen** of **Eigen punten**.
   Klik op **Kies bestand…** en kies zo nodig de puntenlaag. Met **Ander bestand…** kies je een ander bestand.
3. Laat **Alle scenario’s** staan voor een kaart per beschikbaar scenario.
   Kies **Alles open** om het netwerk te volgen zonder inlaten te blokkeren.
   Zet **Bijbehorende waterlopen** uit als je alleen de vlakken wilt zien.
4. Kies **Opslaan → Runnen → Starten**. Bij alle stuwen met alleen Zomer en Winter
   beschikbaar krijg je `alle_stuwen-zomer.gpkg` en `alle_stuwen-winter.gpkg`.
5. Open de QGZ in de runmap. Klap onder **Afwateringsgebieden** het
   gewenste scenario en **Resultaat** open. Activeer **Selecteer een afwateringsdoel**
   en selecteer één punt met het QGIS-selectiegereedschap. De kaart toont het
   vlak en de beschikbare waterlopen en bijdragen van dat doel. Open **Controle**
   voor de toegepaste scenarioregels en eventuele meldingen.

Open de bestanden in `afwateringsgebieden`. Koppel de lagen `doelen`,
`afvoergebied`, `controle` en eventueel `waterlopen` via `doel_id`.

[Betekenis van de lagen](../bewerkte-lagen/bovenstrooms-afvoergebied.md) · [Berekenen via de terminal](afwateringseenheden-terminal.md#afwateringsgebieden-in-de-terminal-berekenen)
