---
editorial_status: ai
---

# Afwateringseenheden uitvoeren in de terminal

Voer één run uit voor waterschap 38. Gebruik een bestaand [datastoreprofiel](configuratie.md) om dezelfde broncache te gebruiken.

Installeer beide wheels (`waterlagen` en `afwateringseenheden`) in een omgeving
met GDAL en PCRaster uit conda-forge. Gebruik een bestaand `.datastore`-profiel
om dezelfde broncache en resultaatmappen te gebruiken.

```text
afwateringseenheden --datastore .datastore --area waterschap_38 --run-id eerste-run
bovenstrooms --bestaande-run "data/processed_data/afwateringseenheden/waterschap_38/eerste-run" --waterdoelen alle-stuwen
```

Vervang het pad bij `--bestaande-run` als het profiel een andere resultaatmap
gebruikt. Een voltooide basisrun met het volledige netwerk en de tegelrasters
kan direct worden geopend voor analyse. Zie de [Python-API](../reference/afwateringseenheden.md)
voor productie en analyse vanuit Python.



## Dezelfde analyse in de terminal uitvoeren

```powershell
pixi run --locked --environment afwateringseenheden bovenstrooms --bestaande-run "data/processed_data/afwateringseenheden/waterschap_38/aa-en-maas-metbgtduikers" --waterdoelen alle-stuwen
```

Kies met `--waterdoelen alle-stuwen` de beschikbare stuwen uit de basisrun. Geef voor eigen punten een GeoPackage op. Kies bij meerdere puntenlagen de laag met `--puntenlaag LAAGNAAM`. Waterlagen nummert punten zonder kolom `doel_id`. Ligt een punt naast een waterloop of op een splitsing, geef dan het `segment_id` uit de basisrun op. Zet `heel_segment` op `true` om de benedenstroomse doelcel en het hele segment te gebruiken.

??? info "Opties voor doelen, uitvoer en inlaten"

    Zonder `--uitvoer` verschijnt het resultaat in de eerstvolgende vrije map onder `<basisrun>/bovenstrooms/`, bijvoorbeeld `scenario-1/afvoergebied.gpkg`. Met `--uitvoer` kunt u een herkenbare scenariomap en bestandsnaam kiezen, bijvoorbeeld `<basisrun>/bovenstrooms/alle-stuwen/afvoergebied.gpkg`. Met `--met-waterlopen` en `--met-deelvlakken` voegt u naar keuze de bijdragende waterlopen en vlakdelen toe.

    Zonder eigen bestand worden de classificaties uit een oudere basisrun gebruikt als die aanwezig zijn. Voeg `--zonder-inlaten` toe om die inlaten over te slaan. Geef met `--inlaten waterverdeling.gpkg` een eigen GeoPackage op. De analyse leest de puntenlaag `inlaten_doorlaten` uit een beheerbestand, of `kunstwerkclassificaties` uit een apart classificatiebestand, met het veld `classificatie` gelezen. Bij andere namen geeft u de laag of het veld op, bijvoorbeeld `--inlaten levering.gpkg --classificatielaag kunstwerken --classificatieveld functie`. Het veld bevat `Inlaat`, `Doorlaat` of `Uitlaat`. Zonder vastgelegd kunstwerk-ID wordt het dichtstbijzijnde passende HyDAMO-kunstwerk gekozen. Bij gelijke afstand zonder eenduidige match blijft de koppeling ter beoordeling. Liggen bij een gekoppeld kunstwerk meerdere knooppunten binnen de zoekafstand, dan kiest de berekening het dichtstbijzijnde knooppunt bij de locatie op het kunstwerk. Bij gelijke afstand tussen knooppunten blijft het punt ter beoordeling.

    Een analyse gebruikt de opgeslagen koppelingen van de basisrun. Als een oude beoordeling een aantoonbare tegenspraak bij dezelfde doorgang bevat, krijgen de betrokken punten bij het openen de status **Te beoordelen**. Gebruik **Bestand openen…** of geef het oorspronkelijke GeoPackage mee met `--inlaten` om de koppelingen opnieuw te bepalen.

??? info "Uitvoer van afstroomgebieden in QGIS"

    De Runmaker maakt een QGIS-project bij elke berekening van afvoergebieden. Voeg voor gebruik in de terminal `--qgis-project` toe aan `pixi run --locked --environment afwateringseenheden bovenstrooms`. Met een bruikbare QGIS-installatie verschijnt `afvoergebied.qgz` naast de GeoPackages. Als QGIS het project niet kan maken, staat de reden in `analyse.log` en blijven de GeoPackages beschikbaar.

    Open in QGIS de groep **Bovenstrooms afvoergebied**. Selecteer **Afwateringsdoelen**, activeer **Toon afvoergebied** via **Feature Action** en klik op een doel. Het bijbehorende vlak verschijnt in dezelfde groep met de doelcode in de laagnaam. Vink **Afwateringseenheden (hele gebied)** aan om de basiskaart uit `afwateringseenheden.gpkg` achter het resultaat te zien. Houd bij overdracht de mappenstructuur van de basisrun en het scenario aan. De kaart verwijst naar `afwateringseenheden.gpkg` in de basisrun en naar `afvoergebied.gpkg` en `modelwaterlopen.gpkg` naast het project. De modelwaterlopen bevatten de bron, code en segment-ID. Bij inzoomen tonen pijlen de richting die het model gebruikt, van het begin naar het eind van elk segment. Een gele cirkel met een stuwsymbool of een gele ruit met een gemaalsymbool markeert een inlaat. Een afsluitmiddel heeft een geel vierkant met een pijl. Deze symbolen blijven bij uitzoomen herkenbaar. **Kunstwerken in het model** toont de gekoppelde kunstwerken uit de basisrun. De laag staat in `modelwaterlopen.gpkg` met type, code, bron-ID en bron. Bij uitzoomen worden de symbolen kleiner. Toegepaste inlaten staan boven de andere kunstwerken. Gemalen en stuwen staan boven de kleinere, lichtere duikers. Zet onder **Achtergrondkaarten** OpenStreetMap of de PDOK-luchtfoto aan. Beide achtergronden hebben 65% dekking. De rasterpunten zijn apart te openen uit `controle.gpkg`.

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


## Afvoerkaarten in de terminal berekenen

Voer één beheerscenario uit voor een afgeronde basisrun.

Gebruik `--kies-scenario` bij beide analyses om dezelfde [scenarioregels](waterverdeling.md#scenarioregels-voor-beide-analyses) toe te passen. Met een los `afwateringseenheden.gpkg` kun je direct met alle gekoppelde stuwen of met een vaste afvoerbelasting rekenen.

```powershell
pixi run --locked --environment afwateringseenheden bovenstrooms --bestaande-run afwateringseenheden.gpkg --waterdoelen alle-stuwen --kies-scenario alles_open
pixi run --locked --environment afwateringseenheden afvoerkaart --bestaande-run afwateringseenheden.gpkg --kies-scenario alles_open --mm-per-dag 6
```

Meldt een oud analysescript dat de resultatenmap bezet is? Controleer of de berekening is gestopt. Verwijder dan de lege map `.runmaker-afvoerkaart.lock` en start opnieuw. Nieuwe scripts geven het slot na een onderbreking automatisch vrij.

```powershell
pixi run --locked --environment afwateringseenheden afvoerkaart --bestaande-run .\basisrun --waterverdeling waterverdeling.gpkg --kies-scenario zomer_droog --afvoerraster afvoer.tif --scenario controle-droog
```

Gebruik `--rasterpercentage 100` bij `--afvoerraster` als je het volledige raster wilt gebruiken. Laat het percentage weg om `afvoerfactor_pct` uit het beheerbestand te gebruiken. Bij `--mm-per-dag` geldt de opgegeven vaste waarde.

Gebruik `--opnieuw <scenariomap>` om een eerdere afvoerkaart met de toen opgeslagen invoer te herhalen. In de Runmaker maak je die keuze apart onder **Eerdere afvoerkaart opnieuw maken**.

??? info "Afvoerkaarten vergelijken en overdragen"

    Gebruik voor de Aa en Maas-klanteditie hetzelfde afvoerraster voor beide runs. Kies voor **maatgevend** de basis zonder inlaatblokkades, 100% rasterafvoer en alleen de groepsregels. Kies voor **zomer** de basis met inlaten, 5% rasterafvoer en de zomeropgaven. Stel bij Grote Pand in beide scenario’s kanaalaflaat 201K in op maximaal 0,5 m³/s met prioriteit 1. Schabbert heeft prioriteit 2 en krijgt maximaal 16 m³/s bij maatgevend en 12 m³/s in de zomer. Kies RWS als restbestemming. Laat **Bij een onbesliste lus de kortste route gebruiken** aan. Dit is de standaard.

    Bereken beide afvoerkaarten met de twee basisruns en het ingevulde beheerbestand. Gebruik je eigen paden. Beoordeel de meldingen en bevestig ze in de terminal.

    ```powershell
    pixi run --locked --environment afwateringseenheden afvoerkaart --bestaande-run "basis-zonder-inlaten" --waterverdeling waterverdeling.gpkg --kies-scenario maatgevend --afvoerraster afvoer.tif --scenariomap . --scenario maatgevend
    pixi run --locked --environment afwateringseenheden afvoerkaart --bestaande-run "basis-met-inlaten" --waterverdeling waterverdeling.gpkg --kies-scenario zomer --afvoerraster afvoer.tif --scenariomap . --scenario zomer
    ```

    Geef bij `afvoerkaart-leveren` de resultaatbestanden op in de gewenste volgorde. Onder **01 Scenario’s** gebruikt QGIS de namen uit het beheerbestand. Geef voor deze kaart de basismap van het zomerscenario op voor de gedeelde kaartlagen. De vergelijking controleert of beide bases dezelfde geometrie en doelsegmenten hebben. Elk scenario gebruikt zijn eigen opgeslagen routes.

    ```powershell
    pixi run --locked --environment afwateringseenheden afvoerkaart-leveren "Aa en Maas.qgz" maatgevend/afvoerkaart.gpkg zomer/afvoerkaart.gpkg --kaartbasis "basis-met-inlaten" --invoer waterverdeling.gpkg --inlaten-open referentie/open/afvoergebied.gpkg --inlaten-dicht referentie/dicht/afvoergebied.gpkg --zip "Aa en Maas.zip"
    ```

    Pak de ZIP uit en open de QGZ. Bij **Grote Pand** zie je de blauwe ruit op de Zuid-Willemsvaart. De ZIP bevat de kaartbronnen. Voor herberekening heb je ook de oorspronkelijke basisruns en de opgeslagen scenario-invoer nodig.

??? info "Eerdere uitvoering herhalen of migreren"

    Kies **3B Stationaire afvoer → Meer opties → Eerdere afvoerkaart opnieuw maken**. In de terminal gebruik je het [geëxporteerde PowerShell-script](afwateringseenheden.md#uitvoeren-buiten-de-runmaker) of `pixi run --locked --environment afwateringseenheden afvoerkaart --opnieuw .\basisrun\afvoerkaart\controle-droog`. Een herhaling gebruikt de vastgelegde invoer en maakt een nieuwe uitvoermap. De herhaling controleert de inhoud van de oorspronkelijke basisbestanden en de vastgelegde rekenversie. Bij een afwijking vermeldt de melding het betreffende bestand.

    Historische beheerbestanden met vijf tabellen blijven leesbaar met hun eigen scenarionamen en belasting. Maak voor verder beheer een nieuw bestand en kies welke scenario’s je wilt meenemen. Dit voorbeeld zet de oude hoogwaternamen om naar de oorspronkelijke seizoensnamen.

    ```powershell
    pixi run --locked --environment afwateringseenheden waterverdeling migreer waterverdeling.gpkg --bron historisch.gpkg --scenario zomer_droog --scenario zomer_hoogwater=zomer --scenario winter_hoogwater=winter
    ```

    Voeg bij een bevestigde vervanging `--vervang-puntregel 'CODE=REDEN'` toe. De migratie bewaart de oude waarde en de reden. Het puntveld blijft leeg zodat de groepsregeling geldt.

    Bekijk `waterverdeling.migratie.json` voor de oude scenario-instellingen en de belasting die je bij herberekening per scenario moet kiezen. Als dezelfde historische belasting voor alle gekozen scenario’s geldt, geeft de migratie ook het gedeelde afvoerraster of de gedeelde constante op.
