---
editorial_status: ai
---

# Afwateringseenheden maken

<span id="starten"></span>

1. Open **Afwateringseenheden** in de [Runmaker](index.md). Kies **Nieuwe run**. Werk je al in een run? Kies **Wissel van run → Nieuwe run**. Klik op het potlood en geef de run een unieke naam binnen dit gebied, bijvoorbeeld `aaenmaas_metbgt`.
2. <span id="gebied-kiezen"></span>Open **Gebied** in stap 1. Kies **Waterschap** en selecteer de naam in de lijst of op de kaart.
   Kies **Eigen gebied** voor een kleiner gebied. Teken op de kaart, sleep een rechthoek of kies een bestand. Klik na minstens drie hoekpunten op **Klaar** om een tekening te sluiten.
3. <span id="waternetwerk-kiezen"></span>Open **Waternetwerk**. Kies **GKW en rijkswateren** of **Eigen HyDAMO-levering → Kies bestand…**.
4. <span id="run-controleren-en-starten"></span>Kies **Runnen**. Controleer het gebied en de instellingen. Bij een herhaling zie je welke uitkomsten **Starten** vervangt. Klik op het aantal bestanden voor de paden. Kies **Starten**.

Open stap 2 zodra de afwateringseenheden zijn berekend. Kies je scenario’s. Ook stap 3 tot en met 5 zijn nu beschikbaar.

Begin de naam met een letter of cijfer. Gebruik maximaal 100 letters (a-z, A-Z), cijfers, koppeltekens of underscores. De naam wordt ook de mapnaam en de run-ID, bijvoorbeeld `--run-id aaenmaas_metbgt`.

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

Open **Extra waterlopen + duikers** en vink bij **BGT** de optie **Duikers** aan om ze in te branden. Controleer bij **Runnen** of **BGT – duikers** in het overzicht staat. Bekijk de [instellingen voor afwateringseenheden](afwateringseenheden-instellen.md) voor de brandwaarde, hoogtebron en eisen aan eigen HyDAMO.

## Hoogtebron

Open **Gebied en afwateringseenheden → Hoogtedata**. Standaard kiest Waterlagen per kilometerblad de nieuwste beschikbare [AHN-generatie](../bronlagen/ahn.md). Kies **AHN4**, **AHN5** of **AHN6** voor één generatie. Controleer de keuze bij **Runnen**.

Start een standaardrun vanuit het productiepakket of geef AHN4 expliciet op.

```console
pixi run --locked --environment afwateringseenheden afwateringseenheden --area waterschap_38 --run-id eerste-run
pixi run --locked --environment afwateringseenheden afwateringseenheden --area waterschap_38 --run-id met-ahn4 --ahn-version 4
```

De rekentegels met hun buffer van 2 km bepalen binnen de Nederlandse landsgrens welke AHN-bladen nodig zijn. Waar geen generatie een blad van het gekozen type publiceert, blijft de hoogte NoData. Ontbrekende hoogtes binnen aanwezige bladen worden aangevuld.

Bij een vaste generatie bepalen de publicaties van AHN4 en AHN5 samen welke TOP-bladen nodig zijn. Voor kilometerbladen worden AHN4, AHN5 en AHN6 vergeleken. Ontbreekt een benodigd blad in de gekozen generatie, dan stopt de productie en vermeldt ze het blad. Kies dan **Nieuwste beschikbare AHN** of `--ahn-version latest` met een nieuwe runnaam.

Ontbrekende geselecteerde rasters worden online opgehaald. De productie stopt als een geselecteerd raster ontbreekt of ongeldig blijft, of als er geen bladen zijn geselecteerd.

Een bestaand script zonder versiekeuze kan bij een nieuwe run andere uitkomsten geven. Kies **AHN4** of voeg `--ahn-version 4` toe om de eerdere PDOK-bron te blijven gebruiken. Laat bij hervatten de oorspronkelijke keuze staan of gebruik **Standaard**. Zo blijven de vastgelegde bronbladen in gebruik, ook als inmiddels nieuwere bladen zijn gepubliceerd.

<span id="uitvoer-en-hervatten"></span>
<span id="controle-in-qgis"></span>
<span id="brandlagen-controleren-in-qgis"></span>
<span id="afwateringseenheid-aan-een-segment-koppelen"></span>
<span id="signaalkaart-beoordelen"></span>

## Uitvoer openen of hervatten

Open `afwateringseenheden.gpkg` in QGIS. Je kunt de kaart openhouden tijdens een analyse. De Runmaker controleert de modelgegevens en negeert de kaartstijl. [Bekijk de controlebestanden](afwateringseenheden-qgis.md).

Kies **Opslaan**. De runmap bevat `run.toml`, je tekening en eventuele `waterverdeling.gpkg`. Bij het rekenen komen hier `run.json`, `productie.log` en de berekende afwateringseenheden bij.

Wijzig de naam van een concept met het potlood en kies **Opslaan**. De runmap krijgt de nieuwe naam. Vanaf de eerste start staat de naam vast.

Klik op het kopieericoon onder de runnaam om het volledige pad te kopiëren. Wijs het pad aan voor de berekeningsdatum.

Kies **Wissel van run** en klik op een run om verder te werken. De Runmaker opent bij het starten de laatst gebruikte opgeslagen run.


### Een run verwijderen

Klik in **Wissel van run** op het prullenbakje naast de run. Controleer hoeveel ruimte vrijkomt en kies **Verwijderen**. Gebruikt een andere run de afwateringseenheden, dan blijven de bestanden daarvoor bewaard tot je de laatste afhankelijke run verwijdert.

Wacht tot de berekening klaar is of sluit het QGIS-project als de Runmaker meldt dat een bestand open is.

### Na een onderbreking verdergaan

Open **Gebied en afwateringseenheden**. Pas de instellingen aan en kies **Runnen → Starten**. De runnaam blijft gelijk. Bij gewijzigde instellingen zet de Runmaker eerdere tussenresultaten apart en begint stap 1 opnieuw. Met dezelfde instellingen kun je een onderbroken berekening hervatten.

### Berekende afwateringseenheden aanpassen

1. Open stap 1 en kies **Aanpassen in een nieuwe run…**. Je krijgt dezelfde instellingen, scenario’s en waterverdeling. De oorspronkelijke run blijft intact.
2. Pas de voorgestelde naam en de instellingen aan. Kies **Opslaan** om de nieuwe run te bewaren.
3. Kies **Runnen** om de afwateringseenheden opnieuw te berekenen.

### Run uit een andere map gebruiken

1. Kies **Wissel van run → Run uit andere map…** en open `run.toml`.
2. Kies een andere naam als de naam al bestaat in dit gebied.
3. Kies **Opslaan**. De Runmaker bewaart de invoer in je actieve datastore. De bronmap blijft ongewijzigd.

Kopieer bij overdracht de hele runmap. Staat er **Afwateringseenheden van …**? Kopieer die runmap ook en houd de mappen op dezelfde plek ten opzichte van elkaar. Bij verschillende schijven blijft het volledige pad nodig.

Houd de bronmap beschikbaar, ook na **Opslaan**. Als de afwateringseenheden daar veranderen, stopt **Runnen** met een melding. Kies in stap 1 **Zelf opnieuw berekenen** om onafhankelijk van die map te werken.

De eerste runmap verschijnt zodra de instellingen en invoer zijn opgeslagen. Herstel een fout vóór dat moment en probeer het opnieuw. Open een opgeslagen concept via **Wissel van run**.

Bij een herhaling worden ongewijzigde resultaten hergebruikt. Een gewijzigde zomerbelasting raakt alleen de zomerafvoer. Een wijziging van 50% naar 60% verandert bij gelijke doorgangen alleen de afvoer. Een wijziging naar 0% kan ook de afwateringsgebieden wijzigen. Uitvinken of verwijderen werkt bij de volgende uitvoering de kaartselectie bij. De bestanden blijven in de runmap.

Voor de geselecteerde analyses worden het model en de gebruikte invoer tijdelijk vastgelegd. De tijdelijke opslag moet ruimte bieden aan het model, de GeoPackages en eventuele rasters met hun zijbestanden. De resultaten verwijzen naar de oorspronkelijke bronnen.

Na opslaan of heropenen geeft de Runmaker aan of de uitgevoerde analyse bij de opgeslagen invoer past. Onder **Eerdere resultaten in de runmap** staan bestanden uit een eerdere of onvoltooide uitvoering die niet actueel zijn voor de opgeslagen selectie.

Kies **Log openen** om een analysefout te bekijken. Herstel de fout en kies **Opnieuw starten**. Is er weer genoeg schijfruimte? Kies **Analyse starten** om de resultaten bij te werken. Een eerder resultaat blijft beschikbaar totdat de vervangende berekening is geslaagd. Per run kan tegelijk één productie schrijven.

## Uitvoeren buiten de Runmaker

Kies **Runnen** en daarna **Runscript exporteren…**. Kies één vrije scriptnaam.
Bij een opgeslagen run opent de bestandskiezer in de runmap. Bewaar de export
`Zomer droog.ps1` samen met de bijbehorende momentopname `Zomer droog.toml`.

```powershell
& '.\Zomer droog.ps1'
```

In de broncheckout voert het script dit commando uit vanuit de projectmap.
`$config` is het pad naar de TOML naast het script. De twee controlesommen
worden bij export ingevuld.

```powershell
pixi run --locked --environment afwateringseenheden python -m tools.runscript_maken.run_execution $config <toml-sha256> --inputs <invoercontrole>
```

De berekening gebruikt de instellingen van het exportmoment en schrijft naar
de eigen runmap. Bij een gewijzigde momentopname stopt het script met
`De TOML is gewijzigd. Gebruik de oorspronkelijke configuratie.` Exporteer de
aangepaste berekening onder een vrije naam.

Het script heeft Pixi, de oorspronkelijke projectmap, de datastore en de gekoppelde invoerbestanden nodig. Als de waterverdeling is gewijzigd of nog niet in de runmap staat, schrijft de export bijvoorbeeld `zomer-waterverdeling.gpkg`. Houd dat bestand bij het script en de TOML. De export bewaart ook de inhoudscontroles van de gebruikte afvoerrasters en hun zijbestanden. Exporteer opnieuw na een wijziging in een gekoppeld invoerbestand.

<span id="verdeelpunten-invoeren"></span>
<span id="inlaten-en-doorlaten-instellen"></span>
<span id="regels-van-een-verdeelpunt-aanpassen"></span>
<span id="locaties-importeren-in-de-runmaker"></span>
<span id="potentieel-bovenstrooms-afvoergebied-berekenen"></span>
<span id="stationaire-afvoerkaart-berekenen"></span>

## Verder rekenen

Open via **Wissel van run** een berekende run. De Runmaker laadt het afwateringsmodel uit de bijbehorende runmap. Klik op de naam van een stap om de instellingen uit te klappen. Open je een andere stap, dan blijven je wijzigingen behouden. Kies **Opslaan** om ze in de run te bewaren.

### Koppeling herstellen

Kies bij een ontbrekend model **Ander model kiezen…** en open `run.toml` van de bronrun. Kies een nieuwe run als je een ander afwateringsmodel wilt gebruiken.

Meldt de Runmaker dat het model op de bestaande locatie is gewijzigd? Kies **Opnieuw berekenen** en controleer de invoer. Met **Starten** bereken je de analyses voor het gewijzigde model.

- [Waterverdeling invoeren](waterverdeling.md)
- [Afwateringsdeelgebieden en volledige afwateringsgebieden berekenen](afstroomgebieden.md)
- [Afvoerkaarten berekenen](afvoerkaarten.md)
