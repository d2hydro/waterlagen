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

## Hoogtebron

Open in Runmaker bij **Afwateringseenheden → Laagopties** de optie **Hoogtebron**. Standaard kiest een nieuwe run per kilometerblad de nieuwste gepubliceerde [AHN-generatie](../bronlagen/ahn.md), in de volgorde AHN6, AHN5, AHN4. Kies **AHN4**, **AHN5** of **AHN6** om één generatie te gebruiken. Een expliciete keuze wordt bewaard in het runscript.

Start een standaardrun vanuit het productiepakket of geef AHN4 expliciet op.

```console
pixi run --locked --environment afwateringseenheden afwateringseenheden --area waterschap_38 --run-id eerste-run
pixi run --locked --environment afwateringseenheden afwateringseenheden --area waterschap_38 --run-id met-ahn4 --ahn-version 4
```

Voor de berekening wordt gecontroleerd of de volledige rekentegels met hun buffer van 2 km binnen de Nederlandse landsgrens door AHN-bladen worden gedekt. De productie stopt als een blad ontbreekt en vermeldt welk blad nodig is. Ontbreken er bladen bij een vaste generatie, kies dan **Nieuwste beschikbare AHN** of `--ahn-version latest` en gebruik een nieuwe runnaam.

Een bestaand script zonder versiekeuze kan bij een nieuwe run andere uitkomsten geven. Kies **AHN4** of voeg `--ahn-version 4` toe om de eerdere PDOK-bron te blijven gebruiken. Laat bij hervatten de oorspronkelijke keuze staan of gebruik **Standaard**. Zo blijven de vastgelegde bronbladen in gebruik, ook als inmiddels nieuwere bladen zijn gepubliceerd.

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
