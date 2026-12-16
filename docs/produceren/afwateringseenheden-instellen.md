---
editorial_status: ai
---

# Basisinstellingen kiezen

## Extra duikers en waterlopen inbranden

1. Open **Extra waterlopen + duikers**.
2. Vink **Duikers** bij **BGT** aan. Kies voor eigen duikers **Eigen laag toevoegen** en selecteer de laag in je GeoPackage.
3. Klik op de naam van een eigen laag om in te zoomen. Alleen eigen bestanden krijgen een kaartvoorbeeld.
4. Controleer de brandwaarde en prioriteit. Een negatieve waarde verlaagt het terrein. De hoogste prioriteit wint bij overlap.
5. Kies bovenaan **Opslaan** om de instellingen in `run.toml` te bewaren.

[Werking van brandlagen](../bewerkte-lagen/afwateringseenheden.md#optionele-brandlagen)

## Hoofdbestand of hoogtebron kiezen

Kies **Waternetwerk → Eigen HyDAMO-levering** en open je GeoPackage. Zoom in om ook de kunstwerken uit je bestand te zien.

Kies bij **Extra afwateringsdoelen** een puntenlaag. Zoom in om de oranje punten te controleren. De kaart toont maximaal 2.000 punten binnen het kaartbeeld. Kies je een ander gebied, dan ververst de selectie automatisch.

Klik op de prullenbak om een bestand uit de run te halen. Het bronbestand blijft staan.

Stel bij **Hoogtedata** de [hoogtebron](afwateringseenheden.md#hoogtebron) en rastermethode in. Kies bij **Rekeninstellingen** het aantal workers.

??? info "De hoogte per rekencel kiezen"

    <span id="dem-resampling-kiezen"></span>

    Standaard gebruikt het rekenraster de laagste AHN-waarde (`min`) per cel van 2 × 2 meter. Met een andere methode kunnen ook de afwateringsgrenzen veranderen. Kies daarvoor **Wissel van run → Nieuwe run**.

??? info "Opties voor afwateringseenheden"

    | Optie | Gebruik |
    | --- | --- |
    | `--eigen-hydamo PAD` | Vervang de GKW-gegevens van het gekozen waterschap door een eigen HYDAMO-GeoPackage. Vereist een waterschapselectie. |
    | `--overige-waterschappen` | Neem ook afwateringsdoelen van andere waterschappen mee. Vereist een waterschapselectie. |
    | `--met-rijkswateren` | Neem ook Rijkswateren mee als afwateringsdoel. Gebruik bijvoorbeeld `--waterbeheercode 38 --met-rijkswateren` bij een nieuwe basisrun. Bovenstroomse afvoergebieden en de afvoerkaart gebruiken vervolgens hetzelfde netwerk. |
    | `--rijkswateren-url URL` | Gebruik een ander downloadadres voor de [Rijkswaterenbron](../bronlagen/rijkswateren.md). |
    | `--duiker-tolerance METERS` | Koppelafstand per duikeruiteinde tot primaire waterlopen; standaard 0,5 m. |
    | `--max-aansluitlengte METERS` | Sluit ook directe aansluitstukken tot deze lengte uit als afwateringsdoel. Standaard worden deze niet extra uitgesloten. |
    | `--max-complex-routelengte METERS` | Maximale lengte per parallelle kunstwerkroute om interne hydroobjecten als doel uit te sluiten. Standaard 100 m; `0` schakelt deze regel uit. |

    HYDAMO-duikers worden gelezen uit `duikersifonhevel`; RWS-duikers alleen als
    die laag in de Rijkswaterenbron zit. Zie
    [afwateringsdoelen](../bewerkte-lagen/afwateringseenheden.md#afwateringsdoelen)
    en [waterlopen en duikers](../bewerkte-lagen/afwateringseenheden.md#waterlopen-en-duikers-inbranden)
    voor de werking.

<span id="eigen-levering"></span>

## Waterlopen verbinden

1. Open **Waternetwerk → Meer instellingen**. Vul bij **Gaten dichten** de maximale afstand in meters in. Standaard is dit 2 m. Kies 0 om open uiteinden ongemoeid te laten. Aansluitingen via kunstwerken blijven gelden.
2. Open **Controle basisrun → Aansluitingen waterlopen** in QGIS, of laad `primaire_aansluitingen` uit `controle.gpkg`. Een groen punt markeert een gelegde verbinding. Een oranje punt toont een mogelijke aansluiting die je moet beoordelen.

Klik op een punt om de segmenten, afstand en reden te zien. Zijn de afwateringseenheden al berekend? Kies dan **Aanpassen in een nieuwe run…** om de snapafstand te wijzigen.

```console
pixi run --locked --environment afwateringseenheden afwateringseenheden --area waterschap_38 --run-id snap-1m --waterloop-snapafstand 1
```

??? info "Eisen aan een eigen HYDAMO-levering"

    - De laag `sluis` is optioneel. Waterlagen knipt aangesloten waterlopen ook bij deze sluispunten.
    - De lagen `hydroobject`, `gemaal`, `stuw` en `duikersifonhevel` zijn aanwezig,
      elk met een bekend coördinatenstelsel. Kunstwerklagen mogen leeg zijn.
    - Elk object heeft een geldig `nen3610id` van het gekozen waterschap. Bij één gekozen waterschap kunnen ook [korte HyDAMO-ID’s](cli.md#eigen-hydamo-gebruiken) worden gebruikt.
    - Waterlopen hebben een categorie in `categorieoppwaterlichaam` of
      `categorieoppervlaktewater`: `primair`, `secundair`, `tertiair` of `overig`.

    Ontbrekende gegevens van het gekozen waterschap worden niet uit GKW aangevuld.
    Voor omliggende waterschappen blijft GKW de bron.

<span id="parallelle-routes-instellen"></span>

??? info "Wanneer vallen parallelle routes af als doel?"

    Met `--max-complex-routelengte` worden parallelle routes met elk een kunstwerk uitgesloten als afwateringsdoel, mits iedere volledige route maximaal 100 m lang is (instelbaar, 0 schakelt de regel uit).

    In de laag `afwateringseenheden.gpkg:hydroobject_segment` zijn afwateringsdoelen blauw en uitgesloten segmenten oranje. Bij complexen met duikers, sifons of hevels worden de interne hydroobjecten ook niet ingebrand. Bij uitsluitend stuwen of gemalen blijft de inbranding behouden. Aansluitende waterlopen buiten de lus blijven ongemoeid.

## Extra afwateringsdoelen kiezen

1. Open **Gebied en afwateringseenheden → Waternetwerk → Extra afwateringsdoelen** en kies een GeoPackage. Kies bij meerdere lagen de gewenste puntenlaag. Zorg dat ieder punt een geldige geometrie heeft en dat de laag een coördinatenstelsel heeft.
2. Kies **Runnen** en controleer de bestandsnaam en laag. Kies **Waternetwerk openen** bij de melding over een grote laag als je de keuze wilt wijzigen.
3. Kies **Starten**. De berekening gebruikt alle punten in het gekozen gebied en tot 2 m buiten de grens. Zo kunnen ook punten vlak buiten het gebied op een waterloop aansluiten.
4. Bekijk na de berekening eventuele niet-gekoppelde punten in de laag `extra_afwateringsdoelen` van `controle.gpkg`. Bereken stap 1 opnieuw als je punten in het rekengebied wijzigt.

Geef de puntenlaag in de terminal mee met `--extra-afwateringsdoelen` en `--extra-afwateringsdoelen-laag`. Laat de tweede optie weg als het GeoPackage één laag bevat.

```powershell
pixi run --locked --environment afwateringseenheden afwateringseenheden --waterbeheercode 38 --run-id extra-doelen --extra-afwateringsdoelen "doelen.gpkg" --extra-afwateringsdoelen-laag "gemalen"
```

[Werking van het splitsen](../bewerkte-lagen/afwateringseenheden.md#voorbewerken-watersysteem-uit-hydamo-en-rijkswateren)
