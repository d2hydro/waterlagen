---
editorial_status: ai
---

# Afwateringseenheden uitvoeren in de terminal

Bereken een basis voor waterschap 38 vanuit de projectmap. Gebruik een
[datastoreprofiel](configuratie.md) met de gewenste broncache en resultaatmap.

```powershell
pixi run --locked --environment afwateringseenheden afwateringseenheden --waterbeheercode 38 --run-id proef
```

Het model ligt onder `processed_data/afwateringseenheden/waterschap_38/proef/`.
Een eigen resultatenroot vervangt `processed_data`. Gebruik met de geïnstalleerde
wheels (`waterlagen` en `afwateringseenheden` in een omgeving met GDAL en
PCRaster) dezelfde opdrachten vanaf de programmanaam, bijvoorbeeld `bovenstrooms`.
Zie de [Python-API](../reference/afwateringseenheden.md) voor gebruik vanuit Python.

Gebruik `--extra-afwateringsdoelen BESTAND` om primaire waterlopen vóór de
basisberekening te splitsen. Geef `--extra-afwateringsdoelen-laag LAAG` op als
het bestand meerdere lagen bevat. Kies brandlagen bij **Extra waterlopen en
duikers** in de Runmaker. Voer die configuratie uit via de [Runmaker of het
runscript](afwateringseenheden.md#uitvoeren-buiten-de-runmaker).

## Afwateringsdeelgebieden in de terminal berekenen

Gebruik het zelfstandige model of de runmap. Kies de eerste opdracht voor
alle stuwen of de tweede voor alleen de punten uit je eigen bestand.

```powershell
pixi run --locked --environment afwateringseenheden afwateringsdeelgebieden --bestaande-run afwateringseenheden.gpkg
pixi run --locked --environment afwateringseenheden afwateringsdeelgebieden --bestaande-run afwateringseenheden.gpkg --waterdoelen punten.gpkg --puntenlaag gemalen
```

Laat `--puntenlaag` weg bij één laag. De opdracht gebruikt geen scenario of
tegelrasters. Open `afwateringsdeelgebieden/afwateringsdeelgebieden.gpkg`
en `controle.gpkg` in dezelfde map. Kies bij herhaling een vrije bestemming
met bijvoorbeeld `--uitvoer ".\proef2\afwateringsdeelgebieden.gpkg"`.
Bestaande uitvoer blijft behouden.

Voer voor een volledige gebiedenset ook de volgende analyse uit.

## Afwateringsgebieden in de terminal berekenen

Geef bij `--bestaande-run` het zelfstandige modelbestand of de map met
`afwateringseenheden.gpkg` op. Voor alle gekoppelde stuwen en **Alles open**
volstaat dit commando.

```powershell
pixi run --locked --environment afwateringseenheden bovenstrooms --bestaande-run afwateringseenheden.gpkg --waterdoelen alle-stuwen
```

Geef voor eigen doelen het pad naar een GeoPackage als `--waterdoelen`. Kies de
laag met `--puntenlaag` als het bestand meer dan één laag bevat. Bij
`--waterverdeling` is `--kies-scenario` verplicht. Zet oude kaartpunten eerst
in een eigen puntenlaag. Een oud vlakbestand zonder netwerk vraagt een nieuwe
basisberekening.

```powershell
pixi run --locked --environment afwateringseenheden bovenstrooms --bestaande-run ".\basisrun" --waterdoelen ".\Eigen doelen.gpkg" --puntenlaag gemalen --kies-scenario winter --waterverdeling waterverdeling.gpkg --setnaam gemalen-winter --met-waterlopen --met-deelvlakken
```

Open het resultaat onder `afwateringsgebieden/<setnaam>.gpkg` naast het model.
Zonder `--setnaam` wordt de naam afgeleid van de doelbron en het scenario, bijvoorbeeld
`alle_stuwen-alles_open`. Met `--uitvoer` kies je een ander nieuw GeoPackage.
In de terminal staan beide extra lagen standaard uit. De Runmaker voegt bij
nieuwe sets de waterlopen toe. Bekijk de controlelaag voor
punten zonder koppeling en meldingen over beperkte modeldekking.

## Afvoerkaarten in de terminal berekenen

Geef bij `--bestaande-run` het zelfstandige modelbestand of de map met
`afwateringseenheden.gpkg` op. Zonder scenariokeuze geldt **Alles open**.

```powershell
pixi run --locked --environment afwateringseenheden afvoerkaart --bestaande-run afwateringseenheden.gpkg --mm-per-dag 8.64
```

Kies desgewenst een scenario met `--kies-scenario`. Gebruik `--waterverdeling`
om de expliciete [scenarioregels](waterverdeling.md#scenarioregels-voor-beide-analyses)
mee te geven en kies de scenariocode of het blijvende scenario-ID.
**Inlaten dicht** vereist een waterverdeling met minstens één inlaat. Gebruik
voor het zelfstandige model de scenarioregels voor inlaten en verdeelpunten.

```powershell
pixi run --locked --environment afwateringseenheden afvoerkaart --bestaande-run .\basisrun --kies-scenario zomer_droog --waterverdeling waterverdeling.gpkg --afvoerraster afvoer.tif --rasterpercentage 50
```

Kies de specifieke afvoer met `--mm-per-dag` of `--afvoerraster`. Deze keuze gaat
voor de specifieke afvoer uit het beheerbestand. Zonder opgegeven specifieke afvoer wordt bij
een gekozen scenario de specifieke afvoer uit het beheerbestand of de beschikbare
[scenariostandaard](afvoerkaarten.md) gebruikt. Gebruik `--rasterpercentage`
alleen samen met `--afvoerraster`. Het opgegeven percentage gaat voor de
beheerwaarde `afvoerfactor_pct` en de standaardfactor van het scenario.

Open `stationaire_afvoer/<scenario>.gpkg` naast het model. Kies met
`--uitvoer` zo nodig het pad naar een nieuw GeoPackage. Gebruik deze optie
afzonderlijk van `--scenario`, `--scenariomap` en `--qgis-project`. Bestaande
resultaten worden beschermd. Gebruik `--zonder-kortste-lusroute` om die routekeuze uit
te zetten. Bevestig waarschuwingen in de terminal of vooraf met
`--accepteer-waarschuwingen`.

??? info "Historische afvoerkaarten vergelijken en overdragen"

    Gebruik voor de Aa en Maas-klanteditie hetzelfde afvoerraster voor beide runs. Kies voor **maatgevend** de basis zonder inlaatblokkades, 100% rasterafvoer en alleen de groepsregels. Kies voor **zomer** de basis met inlaten, 5% rasterafvoer en de zomeropgaven. Stel bij Grote Pand in beide scenario’s kanaalaflaat 201K in op maximaal 0,5 m³/s met prioriteit 1. Schabbert heeft prioriteit 2 en krijgt maximaal 16 m³/s bij maatgevend en 12 m³/s in de zomer. Kies RWS als restbestemming. Laat **Bij een onbesliste lus de kortste route gebruiken** aan. Dit is de standaard.

    Bereken beide afvoerkaarten met de twee basisruns en het ingevulde beheerbestand. Gebruik je eigen paden. Beoordeel de meldingen en bevestig ze in de terminal.

    ```powershell
    pixi run --locked --environment afwateringseenheden afvoerkaart --bestaande-run "basis-zonder-inlaten" --waterverdeling waterverdeling.gpkg --kies-scenario maatgevend --afvoerraster afvoer.tif --scenariomap . --scenario maatgevend
    pixi run --locked --environment afwateringseenheden afvoerkaart --bestaande-run "basis-met-inlaten" --waterverdeling waterverdeling.gpkg --kies-scenario zomer --afvoerraster afvoer.tif --scenariomap . --scenario zomer
    ```

    Geef bij `afvoerkaart-leveren` de resultaatbestanden op in de gewenste volgorde. Onder **Scenario’s** gebruikt QGIS de namen uit het beheerbestand. Geef voor deze kaart de basismap van het zomerscenario op voor de gedeelde kaartlagen. De vergelijking controleert of beide bases dezelfde geometrie en doelsegmenten hebben. Elk scenario gebruikt zijn eigen opgeslagen routes.

    ```powershell
    pixi run --locked --environment afwateringseenheden afvoerkaart-leveren "Aa en Maas.qgz" maatgevend/afvoerkaart.gpkg zomer/afvoerkaart.gpkg --kaartbasis "basis-met-inlaten" --invoer waterverdeling.gpkg --inlaten-open referentie/open/afvoergebied.gpkg --inlaten-dicht referentie/dicht/afvoergebied.gpkg --zip "Aa en Maas.zip"
    ```

    Pak de ZIP uit en open de QGZ. Zoek **Grote Pand** aan de ruit op de Zuid-Willemsvaart. De ZIP bevat de kaartbronnen. Voor herberekening heb je ook de oorspronkelijke basisruns en de opgeslagen scenario-invoer nodig.

??? info "Eerdere uitvoering herhalen of migreren"

    Gebruik `pixi run --locked --environment afwateringseenheden afvoerkaart --opnieuw .\basisrun\afvoerkaart\controle-droog` voor een historische scenariomap. Een herhaling gebruikt de vastgelegde invoer en maakt een nieuwe uitvoermap. Bij een afwijking van de basisbestanden of vastgelegde rekenversie vermeldt de melding het betreffende bestand.

    `--scenario` en `--scenariomap` kiezen de naam en locatie van een historische levering. `--qgis-project` vereist een volledige basisrun. Gebruik deze opties afzonderlijk van `--uitvoer`.

    Historische beheerbestanden met vijf tabellen blijven leesbaar met hun eigen scenarionamen en specifieke afvoer. Maak voor verder beheer een nieuw bestand en kies welke scenario’s je wilt meenemen. Dit voorbeeld zet de oude hoogwaternamen om naar de oorspronkelijke seizoensnamen.

    ```powershell
    pixi run --locked --environment afwateringseenheden waterverdeling migreer waterverdeling.gpkg --bron historisch.gpkg --scenario zomer_droog --scenario zomer_hoogwater=zomer --scenario winter_hoogwater=winter
    ```

    Voeg bij een bevestigde vervanging `--vervang-puntregel 'CODE=REDEN'` toe. De migratie bewaart de oude waarde en de reden. Het puntveld blijft leeg zodat de groepsregeling geldt.

    Bekijk `waterverdeling.migratie.json` voor de oude scenario-instellingen en de specifieke afvoer die je bij herberekening per scenario moet kiezen. Als dezelfde historische specifieke afvoer voor alle gekozen scenario’s geldt, geeft de migratie ook het gedeelde afvoerraster of de gedeelde constante op.
