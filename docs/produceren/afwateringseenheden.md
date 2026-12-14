---
editorial_status: ai
---

# Afwateringseenheden maken

<span id="starten"></span>

1. Open **Afwateringseenheden** in de [Runmaker](index.md). Laat **Nieuwe afwateringseenheden berekenen** geselecteerd. Vul eventueel een **Naam** in. Zonder naam herken je de run aan het gebied, de datum en het tijdstip.
2. <span id="gebied-kiezen"></span>Open **Gebied**. Kies een of meer waterschappen, heel Nederland, een rechthoek, een bestand met polygonen of een eigen tekening. Kies voor een tekening na minimaal drie hoekpunten **Polygoon sluiten**. Bevestig het gebied met **Gereed** bovenaan. Bij het opslaan komt een getekende polygoon als GeoPackage in de runmap.
3. <span id="waternetwerk-kiezen"></span>Open **Waternetwerk**. Kies **GKW en rijkswateren** of selecteer via **Eigen HyDAMO-levering** het GeoPackage van het waterschap.
4. <span id="run-controleren-en-starten"></span>Kies bovenaan **Runnen** en controleer de instellingen. Kies **Starten** om de instellingen op te slaan en de berekening te starten.

<span id="doelmodi-en-bronnen"></span>
<span id="duikers-sifons-en-hevels"></span>
<span id="waterlopen-en-duikers"></span>
<span id="eigen-levering"></span>
<span id="parallelle-routes-instellen"></span>
<span id="toml-configuratie"></span>
<span id="extra-brandlagen-kiezen"></span>
<span id="aanvullende-instellingen"></span>
<span id="dem-resampling-kiezen"></span>
<span id="optionele-brandlagen"></span>
<span id="test-met-eigen-gebied-en-brandlagen"></span>

Kies **Extra waterlopen en duikers** om bijvoorbeeld BGT-duikers in te branden. Bekijk de [basisinstellingen](afwateringseenheden-instellen.md) voor de brandwaarde, hoogtebron en eisen aan eigen HyDAMO.

<span id="uitvoer-en-hervatten"></span>
<span id="controle-in-qgis"></span>
<span id="brandlagen-controleren-in-qgis"></span>
<span id="afwateringseenheid-aan-een-segment-koppelen"></span>
<span id="signaalkaart-beoordelen"></span>

## Uitvoer openen of hervatten

Open `afwateringseenheden.gpkg` in QGIS. Deel dit bestand om de afwateringseenheden en het netwerk op een andere machine te bekijken. [Bekijk de controlebestanden](afwateringseenheden-qgis.md).

Bevestig het gebied met **Gereed** en kies bovenaan **Opslaan**. De instellingen en alle scenario’s staan in `processed_data/afwateringseenheden/<gebied>/<run-id>/run.toml`. In dezelfde map staan bij aanwezige invoer `waterverdeling.gpkg` en na de basisberekening de uitvoer en het productielog. Een gekozen resultatenmap vervangt `processed_data`. Open zo’n run via **Runbestand openen…**.

Kies je voor een ander gebied, dan worden de instellingen bij het opslaan in een nieuwe runmap bewaard. Een afzonderlijk opgeslagen analyse heeft een eigen runmap met een verwijzing naar de bestaande basis. Met **Runmap openen** bekijk je de bestanden.

Kies **Bestaande run** om verder te werken aan een opgeslagen configuratie. De lijst toont de meest recente eerst. Via **Runbestand openen…** kies je zelf een `run.toml`. Met **Opslaan als…** maak je onder een nieuwe naam een eigen versie van de instellingen. Beide versies kunnen hetzelfde voltooide model gebruiken.

## Uitvoeren buiten de Runmaker

Kies **Runnen** en daarna **Runscript exporteren…**. Kies een vrije naam en locatie. Bewaar bijvoorbeeld `zomer.ps1` en `zomer.toml` samen. Start het script vanuit PowerShell met `.\zomer.ps1`. De berekening gebruikt de instellingen van het exportmoment. Bij wijziging van de bijbehorende TOML stopt het script. Exporteer opnieuw onder een andere naam voor een gewijzigde berekening.

Het script heeft Pixi, de oorspronkelijke projectmap, de datastore en de gekoppelde invoerbestanden nodig. Als de waterverdeling is gewijzigd of nog niet in de runmap staat, schrijft de export bijvoorbeeld `zomer-waterverdeling.gpkg`. Houd dat bestand bij het script en de TOML.

<span id="verdeelpunten-invoeren"></span>
<span id="inlaten-en-doorlaten-instellen"></span>
<span id="regels-van-een-verdeelpunt-aanpassen"></span>
<span id="locaties-importeren-in-de-runmaker"></span>
<span id="potentieel-bovenstrooms-afvoergebied-berekenen"></span>
<span id="stationaire-afvoerkaart-berekenen"></span>

## Verder rekenen

Kies onder **Afwateringseenheden** voor **Bestaande afwateringseenheden gebruiken** en open via **Model kiezen…** het zelfstandige GeoPackage. De modeldekking en het netwerk verschijnen op de kaart. Open een van de onderdelen rechts om de invoer te bewerken. **Terug naar overzicht** bewaart je keuzes in het concept.

Kies **Ander model kiezen…** om de invoer in een nieuwe run aan een andere basis te koppelen. Controleer de meldingen bij **Waterverdeling** en **Runnen** voor je opnieuw berekent. Een oud model zonder de vereiste modellagen vraagt om een nieuwe berekening.

- [Waterverdeling invoeren](waterverdeling.md)
- [Afwateringsgebieden berekenen](afstroomgebieden.md)
- [Afvoerkaarten berekenen](afvoerkaarten.md)
