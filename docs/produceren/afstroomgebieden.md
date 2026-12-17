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

## Volledige afwateringsgebieden berekenen

1. Kies via **Wissel van run** een [run met berekende afwateringseenheden](afwateringseenheden.md#verder-rekenen).
   Stel voor een beheerscenario zo nodig de [waterverdeling](waterverdeling.md) in.
2. Klap **Afwateringsgebieden** open en vink **Volledige afwateringsgebieden** aan.
   Kies bij **Afwateringsdoelen** voor **Alle stuwen** of **Eigen punten**.
   Klik op **Kies bestand…** en kies zo nodig de puntenlaag. Met **Ander bestand…** kies je een ander bestand.
3. Vink de gewenste scenario’s aan, bijvoorbeeld **Winter** en **Zomer**, of kies **Alle scenario’s**.
   Zet **Bijbehorende waterlopen** uit als je alleen de vlakken wilt zien.
4. Kies **Opslaan → Runnen → Starten**. Met **Alle stuwen**, **Winter** en **Zomer**
   krijg je `alle_stuwen-winter.gpkg` en `alle_stuwen-zomer.gpkg`.
5. Open de QGZ in de runmap. Kies een stuw zoals hieronder. Open **Controle** voor de toegepaste scenarioregels en eventuele meldingen.

## Een stuw kiezen in QGIS

1. Zoom zo nodig in tot je de stuw die je wilt goed kunt aanklikken.
2. Klik in het lagenpaneel op **Stuw kiezen**. Gebruik **Punt kiezen** bij eigen punten.
3. Klik op ![Select Features](img/qgis-select-features.png) **Select Features** (**Objecten selecteren**) op de werkbalk en klik op een stuw.
4. Bekijk de deelgebieden in **Afwateringsdeelgebieden**. Vink **Afwateringsgebieden** aan voor het volledige gebied bij één geselecteerde stuw en de bijbehorende waterlopen. Wissel van scenario om dezelfde stuw te vergelijken.

Klap **Deelgebieden** open en vink **Deelgebied** aan om alle vlakken te zien. Selecteer een vlak om de ontvangende stuw en de waterlopen in dat deelgebied te zien. Wis de vlakselectie om weer een volledig gebied bij een stuw te bekijken.

Bereken de deelgebieden opnieuw als **Waterlopen in het deelgebied** ontbreekt.

Open de bestanden in `afwateringsgebieden`. Koppel de lagen `doelen`,
`afvoergebied`, `controle` en eventueel `waterlopen` via `doel_id`.

[Betekenis van de lagen](../bewerkte-lagen/bovenstrooms-afvoergebied.md) · [Berekenen via de terminal](afwateringseenheden-terminal.md#afwateringsgebieden-in-de-terminal-berekenen)
