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
gebruikt. Het zelfstandige model uit een voltooide basisrun
kan direct worden geopend voor analyse. Zie de [Python-API](../reference/afwateringseenheden.md)
voor productie en analyse vanuit Python.



## Dezelfde analyse in de terminal uitvoeren

Geef bij `--bestaande-run` het zelfstandige modelbestand of de map met
`afwateringseenheden.gpkg` op. Voor alle gekoppelde stuwen en **Alles open**
volstaat dit commando.

```powershell
pixi run --locked --environment afwateringseenheden bovenstrooms --bestaande-run afwateringseenheden.gpkg --waterdoelen alle-stuwen
```

Gebruik voor eigen doelen een GeoPackage. Kies de laag met `--puntenlaag` als
het bestand meer dan één laag bevat. Geef `--kies-scenario` op bij
`--waterverdeling`.

```powershell
pixi run --locked --environment afwateringseenheden bovenstrooms --bestaande-run ".\basisrun" --waterdoelen ".\Eigen doelen.gpkg" --puntenlaag gemalen --kies-scenario winter --waterverdeling waterverdeling.gpkg --setnaam gemalen-winter --met-waterlopen --met-deelvlakken
```

Open het resultaat onder `afwateringsgebieden/<setnaam>.gpkg` naast het model.
Zonder `--setnaam` wordt de naam afgeleid van de doelbron en het scenario, bijvoorbeeld
`alle_stuwen-alles_open`. Met `--uitvoer` kies je een ander nieuw GeoPackage.
De twee extra kaartlagen staan standaard uit. Bekijk de controlelaag voor
punten zonder koppeling en meldingen over beperkte modeldekking.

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
