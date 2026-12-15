---
editorial_status: ai
---

# Basisinstellingen kiezen

## Extra duikers en waterlopen inbranden

1. Open **Extra waterlopen en duikers**.
2. Vink bijvoorbeeld **BGT – duikers** aan. Selecteer een eigen GeoPackage en laag via **Eigen laag uit GeoPackage…**.
3. Controleer de brandwaarde en prioriteit. Een negatieve waarde verlaagt het terrein. De hoogste prioriteit wint bij overlap.
4. Kies **Opslaan** om de instellingen in `run.toml` te bewaren. Met **Terug naar overzicht** ga je terug naar de onderdelen van de run.

[Werking van brandlagen](../bewerkte-lagen/afwateringseenheden.md#optionele-brandlagen)

## Hoofdbestand of hoogtebron kiezen

Open **Waternetwerk** voor een eigen HyDAMO-levering. Open **Bronnen en rekeninstellingen** om de [hoogtebron](afwateringseenheden.md#hoogtebron), rastermethode, koppelafstand voor duikers of het aantal workers te wijzigen.

??? info "De hoogte per rekencel kiezen"

    <span id="dem-resampling-kiezen"></span>

    Standaard gebruikt het rekenraster de laagste AHN-waarde (`min`) per cel van 2 × 2 meter. Met een andere methode kunnen ook de afwateringsgrenzen veranderen. Kies daarvoor een nieuwe runnaam.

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

1. Open **Bronnen en rekeninstellingen → Geavanceerd**. Vul bij **Waterlopen verbinden tot (m)** de maximale afstand in. Een nieuwe basisrun gebruikt standaard 2 m. Kies 0 om vrije uiteinden met een onderbreking ongemoeid te laten. Aansluitingen via kunstwerken blijven gelden.
2. Open **Controle basisrun → Aansluitingen waterlopen** in QGIS, of laad `primaire_aansluitingen` uit `controle.gpkg`. Een groen punt markeert een gelegde verbinding. Een oranje punt toont een mogelijke aansluiting die je moet beoordelen.

Klik op een punt om de segmenten, afstand en reden te zien. Verander je de snapafstand? Kies dan een nieuwe runnaam.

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

1. Open **Afwateringseenheden → Waternetwerk → Extra afwateringsdoelen** en kies een GeoPackage. Kies bij meerdere lagen de gewenste puntenlaag. Zorg dat ieder punt een geldige geometrie heeft en dat de laag een coördinatenstelsel heeft.
2. Bewaar de run om bestand en laag vast te leggen in `run.toml`.
3. Bekijk na de berekening eventuele niet-gekoppelde punten in de laag `extra_afwateringsdoelen` van `controle.gpkg`. Gebruik bij een gewijzigde puntenlaag of geometrie een nieuwe basisberekening.

Geef de puntenlaag in de terminal mee met `--extra-afwateringsdoelen` en `--extra-afwateringsdoelen-laag`. Laat de tweede optie weg als het GeoPackage één laag bevat.

```powershell
pixi run --locked --environment afwateringseenheden afwateringseenheden --waterbeheercode 38 --run-id extra-doelen --extra-afwateringsdoelen "doelen.gpkg" --extra-afwateringsdoelen-laag "gemalen"
```

[Werking van het splitsen](../bewerkte-lagen/afwateringseenheden.md#voorbewerken-watersysteem-uit-hydamo-en-rijkswateren)
