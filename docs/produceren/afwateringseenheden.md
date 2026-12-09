---
editorial_status: ai
---

# Afwateringseenheden produceren

<span id="starten"></span>

Kies **Afwateringseenheden** in de [Run Maker](index.md). De standaardbronnen worden automatisch opgehaald. Wilt u aanvullende lagen inbranden? Zie [extra brandlagen](#test-met-eigen-gebied-en-brandlagen).

<span id="uitvoer-en-hervatten"></span>
<span id="controle-in-qgis"></span>
<span id="brandlagen-controleren-in-qgis"></span>
<span id="afwateringseenheid-aan-een-segment-koppelen"></span>


## Resultaten bekijken en controleren

De signaalkaart en de openbare brandlaag `bgt_duikers` gebruiken de aparte BGT-bron voor kunstwerkdelen. Zo blijven duikers als lijn en als vlak behouden, ook als u voor de vlaklagen een eigen `BGT_FILE` kiest.

Open in QGIS de bestanden uit `data/processed_data/afwateringseenheden/<gebied>/<run-id>/`:

1. Open `afwateringseenheden.gpkg` en `watersysteem.gpkg` samen. Koppel een vlak via `segment_id` aan `hydroobject_segment` uit **dezelfde run**.
2. Bekijk in `controle.gpkg` de laag `niet_toegewezen` en de duikermeldingen. Een vlak kan bijvoorbeeld geen route naar een afwateringsdoel hebben.
3. Vergelijk voor een controle van de inbranding `brandlagen.gpkg` (geselecteerde invoer) met `berekening/tegels/<tegel>/brandbron.tif` (gebruikte bron per cel).

[Betekenis van de lagen en velden](../bewerkte-lagen/afwateringseenheden.md#uitvoer)

## Potentieel bovenstrooms afvoergebied berekenen

Kies in de Runmaker bij **Afwateringseenheden → Laagopties** de optie **Bovenstrooms afvoergebied berekenen**. Kies **afwateringseenheden.gpkg openen…** en selecteer het bestand in zijn runmap. Zorg dat `run.json`, `watersysteem.gpkg` en de tegelrasters daar ook staan.

Kies **Vorige run openen** om de laatste run opnieuw te gebruiken, of kies **Ander bestand…**. Zet bij **Kaartlagen → Afwateringseenheden** de lichtblauwe vlakken en grenzen van de basisrun aan of uit.

1. Gebruik bij **Afwateringsdoelen kiezen** de knop **Bestand openen…** of kies **Kiezen op kaart** om waterlopen, stuwen of gemalen aan te wijzen. De aanvoerende takken van een kunstwerk vormen samen één doel.
2. Kies een bestaand doel op de kaart of in de lijst. Waterlopen die naar dat doel kunnen afwateren lichten geel op. Klik op een waterloop om één route uit te lichten.
3. Controleer boven **Analyse starten…** hoeveel doelen, inlaten en doorlaten worden toegepast. Kies **Analyse starten…** of **Runscript opslaan…**. Geef het scenario een naam. Onder de naam staat de uitvoermap. Met het mapicoon kiest u een andere locatie. Bij het starten opent een venster met het Pixi-commando. De voortgangsbalk in het venster en de Runmaker toont de berekende doelen en de verstreken tijd. Na de eerste doelen verschijnt ook een schatting van de resterende tijd. De uitvoer staat ook in `analyse.log`.

Gebruik **Alle stuwen berekenen…** bij **Afwateringsdoelen kiezen** voor één afvoergebied per gekoppelde HyDAMO-stuw. In het startvenster ziet u welke stuwen geen bruikbare aanvoertak of rastercellen hebben. De analyse gebruikt de ingestelde inlaten, doorlaten en uitlaten. Waar mogelijk gebruikt ze binnen dezelfde berekening eerder samengevoegde bovenstroomse deelgebieden opnieuw. Kies na afloop een stuw om het gebied op de kaart te zien.

De Runmaker bewaart een scenario standaard onder `<basisrun>/bovenstrooms/<scenario>/`. Daar staan `run.bat`, `doelen.gpkg`, eventueel `inlaten-en-doorlaten.gpkg`, `controle.gpkg` en na de berekening `analyse.log` en `afvoergebied.gpkg`. De kaartlaag `overgeslagen_stuwen` in het controlebestand toont de locatie en reden per overgeslagen stuw. Via **Runscript opslaan…** bereidt u een uitvoering voor die u later met `run.bat` kunt starten. Het script bevat de volledige paden naar de invoer en uitvoer. Zodra het resultaat bestaat, vraagt een volgende uitvoering om een nieuwe uitvoermap. Bij een herberekening maakt de Runmaker een map ernaast, bijvoorbeeld `alle-stuwen-2`.

Kies rechtsboven **Scenario openen…** en selecteer de map met het gewenste scenario. Bij oudere scenario’s kunt u ook de genummerde uitvoeringsmap selecteren. Als er nog geen resultaat is, opent de Runmaker de opgeslagen doelen en classificaties. Onder **Extra kaartlagen** kiest u bijdragende waterlopen en deelvlakken. Bij een berekende uitvoering opent de resultaatkaart. Kies daar **Scenario bewerken** om de opgeslagen invoer aan te passen. Geef bij het opslaan of starten een andere naam op om een apart scenario te maken.

Na de berekening opent de resultaatkaart. Bij meerdere doelen toont **Alle doelen** de gebieden samen. Doelpunt en gebiedsrand hebben dezelfde kleur. Kies een doel om in te zoomen en de andere gebieden te vervagen.

Toegepaste inlaten hebben een blauwe markering op de kaart. Klap **Niet toegepaste inlaten** uit voor de code en de reden per punt. Doorlaten en uitlaten met een koppelprobleem staan apart onder **Door- en uitlaten ter controle**. Sluit het resultaat met **×** om terug te keren naar de analyse-instellingen.

Als er geen taak actief is, opent een klik op een nieuwe locatie een kaartje met acties. Na het eerste doel of de eerste inlaat of doorlaat kunt u direct meer locaties van hetzelfde soort aanklikken. Klik opnieuw op **Kiezen op kaart** of druk op **Esc** om te stoppen met toevoegen.

De kaart opent met **OpenStreetMap** als achtergrond. Wissel linksonder tussen OpenStreetMap en de **PDOK-luchtfoto**. De blauwe pijlen tonen de tekenrichting van de waterlopen. Onder **Kaartlagen** kunt u de kaartachtergrond uitzetten. Versleep een kaartvenster aan de titel om de waterlopen eronder vrij te maken.

De betekenis van de gebiedsgrens, de afvoerrichting en de status aan de rand van de dekking staan bij [Potentieel bovenstrooms afvoergebied](../bewerkte-lagen/bovenstrooms-afvoergebied.md).

### Inlaten en doorlaten instellen

Klik bij **Inlaten, doorlaten en uitlaten (optioneel)** op **Kiezen op kaart** en wijs de locaties aan. Kies per locatie **Inlaat**, **Doorlaat** of **Uitlaat**. Klik op een locatie in de lijst om die op de kaart te openen. Gebruik de prullenbak om die te verwijderen. Onder **⋯** kunt u de lijst leegmaken.

Kies **Bestand openen…** om een GeoPackage in te laden. De Runmaker onthoudt de map voor de volgende keer dat u zo’n bestand opent. Kies de laag en het attribuut met de waarden `Inlaat`, `Doorlaat` of `Uitlaat`, bijvoorbeeld `classificatie` of `RIBASIM`.

- **Inlaat** sluit de afvoer naar alle direct aangesloten benedenstroomse waterlopen. Takken met een open omweg blijven bijdragen.
- **Doorlaat** houdt de gekoppelde passage beschikbaar in de aangenomen afvoerrichting.
- **Nog niet toegepast** markeert een inlaat met een onzekere koppeling. Controleer of de puntlocatie en het kunstwerk bij de gekozen run horen.

Klik op een inlaat om alle afgesloten takken geel op de kaart te zien. Takken die bij de stuw of het gemaal beginnen, krijgen voorrang op waterlopen die de basisrun op enige afstand aan hetzelfde knooppunt heeft gekoppeld.

Een ingevuld HyDAMO-ID (`nen3610id`) wordt op locatie gecontroleerd. Zonder dit ID koppelt de Runmaker op ligging aan een HyDAMO-kunstwerk van het opgegeven type binnen één rasterceldiagonaal. Dat kan een stuw, gemaal, sluis, afsluitmiddel of duiker/sifon/hevel zijn. Bij een punt zonder specifiek type (leeg, `Punt` of `Regelmiddel`) kiest de Runmaker automatisch het dichtstbijzijnde HyDAMO-kunstwerk binnen dezelfde afstand. Liggen meerdere kunstwerken even dichtbij, dan geeft één overeenkomende broncode de doorslag. Zonder eenduidige keuze vraagt de Runmaker om beoordeling. Bij **Nog niet toegepast** staat de oorzaak in het kaartvenster. De broncontrole gebruikt de beschikbare kunstwerklagen van HyDAMO en BGT uit de run. Bij bewaren bevat `nen3610id` het ID van het HyDAMO-object. `hydamo_id_nabij` en `bgt_id_nabij` identificeren afzonderlijk de dichtstbijzijnde gevonden kunstwerken bij een punt zonder passende objectkoppeling.

De kaart toont eerst het HyDAMO-kunstwerk binnen de zoekafstand. Alleen als dat ontbreekt, toont de kaart een BGT-kandidaat. Kies **Koppel aan** bij een nabijgelegen kunstwerk om het type en de objectcode van dat kunstwerk over te nemen. Het gekoppelde ID staat in `nen3610id` (HyDAMO) of `bgt_id` (BGT). De brongegevens en de klasse van het punt blijven bewaard.

Het gekozen attribuut bepaalt de klasse. Bronopmerkingen dienen als toelichting. Een doorlaat vraagt geen bevestiging.

Een stuw heeft een groene driehoekrand. Een gemaal heeft een oranje cirkelrand. Beide symbolen hebben een witte binnenkant. Een rode ring markeert een inlaat. Een groene ring markeert een doorlaat. Een oranje stippelring geeft aan dat de locatie nog niet wordt toegepast.

Bewaar de lijsten onderaan met **Doelen bewaren…** of **Inlaten en doorlaten bewaren…**. Beide knoppen schrijven een GeoPackage. Typ de naam van een doel direct in de lijst. Elke doelrij heeft een eigen prullenbak. Een opgeslagen scenario gebruikt de vastgelegde koppelingen ook na heropenen en bij uitvoering via `run.bat`. Bij het openen van een eigen bestand bepaalt de analyse de afgaande takken opnieuw voor de gekozen run.

### Dezelfde analyse in de terminal uitvoeren

```powershell
pixi run --locked bovenstrooms --bestaande-run "data/processed_data/afwateringseenheden/waterschap_38/aa-en-maas-metbgtduikers" --waterdoelen alle-stuwen
```

Kies met `--waterdoelen alle-stuwen` de beschikbare stuwen uit de basisrun. Voor eigen doelen geeft u een GeoPackage met de laag `doelen` op. Elke rij heeft een `doel_id`, puntgeometrie en het gekozen `segment_id` uit diezelfde run. Zet `heel_segment` op `true` om de benedenstroomse doelcel en het hele segment te gebruiken.

Zonder `--uitvoer` verschijnt het resultaat in de eerstvolgende vrije map onder `<basisrun>/bovenstrooms/`, bijvoorbeeld `scenario-1/afvoergebied.gpkg`. Met `--uitvoer` kunt u een herkenbare scenariomap en bestandsnaam kiezen, bijvoorbeeld `<basisrun>/bovenstrooms/alle-stuwen/afvoergebied.gpkg`. Met `--met-waterlopen` en `--met-deelvlakken` voegt u naar keuze de bijdragende waterlopen en vlakdelen toe.

In het voorbeeld worden de inlaten uit de basisrun gebruikt. Voeg `--zonder-inlaten` toe om die inlaten over te slaan. Geef met `--inlaten inlaten-en-doorlaten.gpkg` een eigen GeoPackage op. Standaard wordt de puntenlaag `kunstwerkclassificaties` met het veld `classificatie` gelezen. Bij andere namen geeft u de laag of het veld op, bijvoorbeeld `--inlaten levering.gpkg --classificatielaag kunstwerken --classificatieveld functie`. Het veld bevat `Inlaat`, `Doorlaat` of `Uitlaat`. Zonder vastgelegd kunstwerk-ID wordt het dichtstbijzijnde passende HyDAMO-kunstwerk gekozen. Bij gelijke afstand zonder eenduidige match blijft de koppeling ter beoordeling. Liggen bij een gekoppeld kunstwerk meerdere knooppunten binnen de zoekafstand, dan kiest de berekening het dichtstbijzijnde knooppunt bij de locatie op het kunstwerk. Bij gelijke afstand tussen knooppunten blijft het punt ter beoordeling.

De basisrun bewaart de beoordeelde koppelingen en eventuele conflicten. Een analyse met de inlaten uit die run gebruikt deze opgeslagen uitkomsten, ook bij oudere runs. Gebruik **Bestand openen…** of geef het oorspronkelijke GeoPackage mee met `--inlaten` als u de koppelingen opnieuw wilt bepalen.

### Het resultaat in QGIS openen

Vink in de Runmaker onder **Uitvoer** de optie **QGIS-project maken** aan, of voeg `--qgis-project` toe aan `pixi run bovenstrooms`. Met een bruikbare QGIS-installatie verschijnt `afvoergebied.qgz` naast de GeoPackages. Als QGIS het project niet kan maken, staat de reden in `analyse.log` en blijven de GeoPackages beschikbaar.

Open in QGIS de groep **Bovenstrooms afvoergebied**. Selecteer **Afwateringsdoelen**, activeer **Toon afvoergebied** via **Feature Action** en klik op een doel. Het bijbehorende vlak verschijnt in dezelfde groep met de doelcode in de laagnaam. Vink **Afwateringseenheden (hele gebied)** aan om de basiskaart uit `afwateringseenheden.gpkg` achter het resultaat te zien. Houd bij overdracht de mappenstructuur van de basisrun en het scenario aan. De kaart verwijst naar `afwateringseenheden.gpkg` in de basisrun en naar `afvoergebied.gpkg` en `modelwaterlopen.gpkg` naast het project. De modelwaterlopen bevatten de bron, code en segment-ID. Bij inzoomen tonen pijlen de richting die het model gebruikt, van het begin naar het eind van elk segment. Een zachtoranje achtergrondcirkel rond het vaste kunstwerksymbool markeert een afwateringsdoel. Een blauwe ring geeft een toegepaste inlaat aan. Een kunstwerk met beide rollen krijgt de zachtoranje achtergrond en de blauwe ring. Zet **Kunstwerken in het model** aan om stuwen, gemalen en duikers met een netwerkkoppeling te zien. De laag staat in `modelwaterlopen.gpkg` met type, code, bron-ID en bron. Bij uitzoomen worden de symbolen kleiner. Toegepaste inlaten staan boven de andere punten en blijven herkenbaar aan hun blauwe ring. Gemalen en stuwen staan boven de kleinere, lichtere duikers. Zet onder **Achtergrondkaarten** OpenStreetMap of de PDOK-luchtfoto aan. Beide achtergronden hebben 65% dekking. De rasterpunten zijn apart te openen uit `controle.gpkg`.

Zet **Inlaten ter controle** onder **Toegepaste inlaten** aan om opgegeven inlaten te zien die geen passage hebben afgesloten. Bekijk bij een punt de reden via **Kaarttips** of in de attributentabel. De kolom **Beoordelingsreden** staat vooraan en toont zo nodig de melding uit de broncontrole. De punten en redenen komen uit `inlaten-en-doorlaten.gpkg` van het scenario. Zet **Oorspronkelijke levering inlaten en doorlaten** aan om de punten en attributen uit de gekozen bronlaag te vergelijken. Het project verwijst naar die laag in een kopie van het bronbestand onder `bronleveringen/` in de scenariomap. Bij een ouder scenario zonder vastgelegde laagnaam verschijnt de bronlaag als het bronbestand één puntlaag heeft.

| Laag | Betekenis |
| --- | --- |
| `afvoergebied` | Potentieel bovenstrooms afvoergebied per doel, met kunstwerkcode en HyDAMO-ID als het doel een kunstwerk is. |
| `doelen` | Gekozen doelpunten met dezelfde kenmerken en `doel_id` als het bijbehorende vlak. |
| `toegepaste_inlaten` | Inlaten die in het scenario een of meer doorgangen sluiten. |
| `waterlopen` | Waterloopdelen die via een toegestane route aan het doel bijdragen. |
| `bijdragen` | De deelvlakken met hun bronsegment bij `--met-deelvlakken`. |
| `dekkingsgrens` | Locaties waar een bijdragende route de beschikbare dekking raakt. Controleer daar of het gebied mogelijk onvolledig is. |

Filter de laag `afvoergebied` in QGIS op `"kunstwerkcode" = '108TDE'` om het vlak van die stuw te bekijken. In `controle.gpkg` toont `rasterpunten_bij_doelen` de rastercelmiddens die voor de doelen zijn gebruikt. De invoerkeuzes voor alle kunstwerken staan in `inlaten-en-doorlaten.gpkg`.

<span id="signaalkaart-beoordelen"></span>

**Signaalkaart.** Leg `signaalkaart.gpkg` over de afwateringseenheden. Beoordeel bij elke gemarkeerde BGT-duiker of er een verbinding in het watersysteem ontbreekt. De velden `id` en `bronhouder` verwijzen naar het BGT-object.

??? info "Hoe worden bestaande verbindingen herkend?"

    Alle actuele BGT-duikers tellen mee. Een lijn moet een grens kruisen en eindigen in twee verschillende eenheden. Een vlak moet aan beide kanten van een grens liggen.

    Een duiker valt af als minstens de helft van zijn lengte of oppervlak binnen 2 m van het gebruikte, verbonden waternet ligt. Voor de overige duikers wordt de route gecontroleerd. Bij lijnen tellen beide uiteinden, bij vlakken één punt per overlappende eenheid, het dichtst bij het doelsegment. Alleen als alle punten binnen 2 m van een gebruikte primaire waterloop liggen én alle betrokken doelen al verbonden zijn, valt de duiker alsnog af.

<span id="1-brandlagen-downloaden-en-voorbereiden"></span>
<span id="2-de-toml-opslaan"></span>
<span id="2-instellingen-aanpassen"></span>

<span id="1-de-voorbeeld-toml-opslaan"></span>
<span id="2-instellingen-aanpassen-optioneel"></span>
<span id="3-de-productie-starten"></span>
<span id="toml-configuratie"></span>
<span id="proef-met-eigen-gebied-en-brandlagen"></span>
<span id="optionele-brandlagen"></span>
<span id="test-met-eigen-gebied-en-brandlagen"></span>

## Stationaire afvoerkaart berekenen

Kies in Runmaker bij **Afwateringseenheden** de optie **Stationaire afvoerkaart**. Open een voltooide run en kies een constante in mm/dag of een enkelbands GeoTIFF in mm/dag. Vul bij een GeoTIFF **Percentage van rasterafvoer (%)** in. Standaard telt 100% mee. Met 5 reken je met 5% van de lokale rasterbijdrage. Bij seizoensregels kies je **Zomer**, **Droge zomer** of **Winter**. Laat de velden voor eigen verdeelpunten en inlaten leeg om de gegevens uit de basisrun te gebruiken.

```powershell
pixi run afvoerkaart --bestaande-run . --mm-per-dag 8.64 --seizoen winter
pixi run afvoerkaart --bestaande-run . --afvoerraster spafvoer1_gevuld_mm_dag.tif --rasterpercentage 5 --seizoen zomer
pixi run afvoerkaart --bestaande-run . --afvoerraster afvoer.tif --seizoen winter --verdeelpunten verdeelpunten.gpkg --inlaten inlaten-en-doorlaten.gpkg
```

Beoordeel de meldingen en bevestig het scenario. Voeg bij een onbemande terminal alleen `--accepteer-waarschuwingen` toe als je akkoord bent met de gemelde aannames. Het resultaat staat onder `afvoerkaart` in de basisrun. Open `afvoerkaart.gpkg` en `controle.gpkg` in hetzelfde QGIS-project of vink **QGIS-project maken** aan voor `afvoerkaart.qgz` (`--qgis-project` in de terminal). De [laagbeschrijving](../bewerkte-lagen/stationaire-afvoerkaart.md) licht de velden en de waterbalans toe.

Open een bewaard scenario via **Afvoerkaartscenario openen** of start het bijbehorende `run.bat`. Een herhaling gebruikt de opgeslagen invoer en maakt een nieuwe scenariomap.

### Eigen seizoensregels

Maak in een GeoPackage een puntenlaag `verdeelpunten` met de volgende attributen. Gebruik de beheerderscode uit [HyDAMO](../bronlagen/hydamo.md) en geef waar beschikbaar de `waterbeheercode` op.

| Veld | Waarde |
| --- | --- |
| `code` | Beheerderscode van het kunstwerk. |
| `objecttype` | Laag van het kunstwerk in HyDAMO, bijvoorbeeld stuw of gemaal. |
| `functie` | Inlaat, Doorlaat of Uitlaat. |
| `soort_waarde` | Debiet (m³/s), Maximumdebiet (m³/s) of Percentage van de aanvoer (%). |
| `zomer`, `zomer_droog`, `winter` | Waarden voor de drie seizoenen. Laat een veld leeg als er geen waarde is opgegeven. |

Koppel een regel aan specifieke waterlooptakken via de optionele tabel `verdeelregels`. Gebruik `punt_id` uit de puntenlaag, de velden `in_waterloop` en `uit_waterloop` met de waarden uit `bron_id` van de betreffende waterlopen, en dezelfde waarde- en seizoensvelden. Plaats het punt op de betrokken netwerkknoop. Segment-ID’s horen bij één basisrun en worden bij de koppeling opnieuw bepaald.

Kies voor `--verdeelpunten` desgewenst ook de lokale FileGDB met laag `Wateraanvoersysteem` of het ZIP-archief waarin deze laag staat. Een eigen `--inlaten`-bestand bevat de volledige classificatieset voor het scenario. Opgeslagen omwegkeuzes komen uit dat bestand of uit de basisrun. Zie [Inlaten en doorlaten instellen](#inlaten-en-doorlaten-instellen).

## Extra brandlagen kiezen

Ga bij de extra opties naar **Brandlagen instellen**. Maak een nieuwe TOML of kies een bestaand bestand. Voor een openbare bron volstaat de bronnaam. Kies bij een eigen GeoPackage het bestand en de laag. Elke geselecteerde laag wordt ingebrand, ook een duiker zonder aansluiting op een waterloop.

[Download een voorbeeld-TOML](../reference/voorbeelden/brandlagen.toml){ .md-button .md-button--primary download="brandlagen.toml" }
[Hoogte en voorrang bij overlap](../bewerkte-lagen/afwateringseenheden.md#optionele-brandlagen){ .md-button }

??? info "De hoogte per rekencel kiezen"

    <span id="dem-resampling-kiezen"></span>

    Standaard gebruikt het rekenraster de laagste AHN-waarde (`min`) per cel van 2 × 2 meter. Met een andere methode kunnen ook de afwateringsgrenzen veranderen. Kies daarvoor een nieuwe runnaam.

<span id="doelmodi-en-bronnen"></span>
<span id="duikers-sifons-en-hevels"></span>
<span id="waterlopen-en-duikers"></span>

## Aanvullende instellingen

Open **HyDAMO en Rijkswateren** en vink **Rijkswateren meenemen in het rekennetwerk** aan om afvoer over rivieren en kanalen van RWS te volgen. Hier kunt u ook een eigen bron kiezen. Onder **Afstroming en duikers** staan de rekeninstellingen.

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

    In de laag `watersysteem.gpkg:hydroobject_segment` zijn afwateringsdoelen blauw en uitgesloten segmenten oranje. Bij complexen met duikers, sifons of hevels worden de interne hydroobjecten ook niet ingebrand. Bij uitsluitend stuwen of gemalen blijft de inbranding behouden. Aansluitende waterlopen buiten de lus blijven ongemoeid.

Voor een nieuwe afvoerkaart kun je dezelfde basisrun openen. Waterlagen verbindt losse lijnuiteinden tot 1 mm afstand als de stroomrichting en de aansluiting eenduidig zijn.

## Hervatten

Gebruik dezelfde runnaam, bronbestanden en rekeninstellingen. Bewaar de volledige runmap, inclusief `berekening/`, en de brandbronnen met hun JSON.
