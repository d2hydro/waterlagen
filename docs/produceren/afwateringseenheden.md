---
editorial_status: ai
---

# Afwateringseenheden maken

<span id="starten"></span>

1. Open **Afwateringseenheden** in de [Runmaker](index.md) en klik op **Nieuwe run**.
2. <span id="gebied-kiezen"></span>Open **Gebied**, kies een waterschap en klik op **Gereed**. Voor een eigen gebied teken je de grens of open je een bestand.
3. <span id="waternetwerk-kiezen"></span>Open **Waternetwerk**. Kies **GKW en rijkswateren** of selecteer via **Eigen HyDAMO-levering** het GeoPackage van het waterschap.
4. <span id="run-controleren-en-starten"></span>Kies **Controleren**. Bekijk de instellingen en klik op **Starten**. Met **Alleen opslaan** bewaar je het script voor later.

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

Open `afwateringseenheden.gpkg` in QGIS en bekijk meldingen in `controle.gpkg`. [Bekijk welke bestanden je nodig hebt](afwateringseenheden-qgis.md).

Open het oorspronkelijke runscript om een onderbroken basisrun met dezelfde bronbestanden en instellingen te hervatten. Houd de runmap en de bijbehorende bronbestanden bij elkaar.

<span id="verdeelpunten-invoeren"></span>
<span id="inlaten-en-doorlaten-instellen"></span>
<span id="regels-van-een-verdeelpunt-aanpassen"></span>
<span id="locaties-importeren-in-de-runmaker"></span>
<span id="potentieel-bovenstrooms-afvoergebied-berekenen"></span>
<span id="stationaire-afvoerkaart-berekenen"></span>

## Verder rekenen

Kies **Voltooide run openen…** en selecteer `afwateringseenheden.gpkg` uit die run. Kies daarna de analyses die je op die basisrun wilt uitvoeren.

- [Waterverdeling invoeren](waterverdeling.md)
- [Afstroomgebieden berekenen](afstroomgebieden.md)
- [Afvoerkaarten berekenen](afvoerkaarten.md)
