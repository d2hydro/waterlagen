---
editorial_status: ai
---

# Afwateringseenheden maken

<span id="starten"></span>

1. Open **Afwateringseenheden** in de [Runmaker](index.md). Je kunt direct beginnen. Vul eventueel een **Naam** in. Zonder naam herken je de run aan het gebied, de datum en het tijdstip.
2. <span id="gebied-kiezen"></span>Open **Gebied**, kies een waterschap en klik op **Gereed**. Voor een eigen gebied teken je de grens of open je een bestand. Bij het eerste hoekpunt verschijnt een menu dat met het laatst geplaatste punt meebeweegt. Kies na minimaal drie punten **Polygoon sluiten** en bevestig het gebied met **Gereed**. Bij het opslaan komt de polygoon als GeoPackage in de runmap.
3. <span id="waternetwerk-kiezen"></span>Open **Waternetwerk**. Kies **GKW en rijkswateren** of selecteer via **Eigen HyDAMO-levering** het GeoPackage van het waterschap.
4. <span id="run-controleren-en-starten"></span>Kies **Runnen** onder 3B. De Runmaker controleert de instellingen. Kies **Starten** om de instellingen op te slaan en de berekening te starten.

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

Kies **Bestaande run** om verder te werken aan een opgeslagen configuratie. De lijst toont de meest recente eerst. Met **Opslaan als…** maak je onder een nieuwe naam een eigen versie. De resultaten worden niet gekopieerd. Zolang stap 1 gelijk blijft, gebruiken beide versies dezelfde voltooide afwateringseenheden.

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

Kies **Bestaande run** en open een configuratie waarvan de afwateringseenheden zijn berekend. Je kunt nu de waterverdeling en de scenario’s aanpassen. Kies **Stap 1 wijzigen** om met de huidige instellingen een nieuwe basisrun te maken. De vorige resultaten blijven beschikbaar.

Kies **Nieuwe run** om opnieuw te beginnen.

- [Waterverdeling invoeren](waterverdeling.md)
- [Afwateringsgebieden berekenen](afstroomgebieden.md)
- [Afvoerkaarten berekenen](afvoerkaarten.md)
