---
editorial_status: ai
---

# Afwateringseenheden maken

<span id="starten"></span>

1. Open **Afwateringseenheden** in de [Runmaker](index.md). Laat **Nieuwe afwateringseenheden berekenen** geselecteerd. Vul eventueel een **Naam** in. Zonder naam herken je de run aan het gebied, de datum en het tijdstip.
2. <span id="gebied-kiezen"></span>Open **Gebied**. Kies een of meer waterschappen, heel Nederland, een rechthoek, een bestand met polygonen of een eigen tekening. Kies voor een tekening na minimaal drie hoekpunten **Polygoon sluiten**. Bevestig het gebied met **Gereed** bovenaan. Bij het opslaan komt een getekende polygoon als GeoPackage in de runmap.
3. <span id="waternetwerk-kiezen"></span>Open **Waternetwerk**. Kies **GKW en rijkswateren** of selecteer via **Eigen HyDAMO-levering** het GeoPackage van het waterschap.
4. <span id="run-controleren-en-starten"></span>Kies bovenaan **Runnen** en controleer de instellingen. Kies **Starten** om de instellingen op te slaan en de berekening te starten.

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

Open **Afwateringseenheden → Bronnen en rekeninstellingen** en kies **Hoogtebron**. In het algemene laagoverzicht staat deze keuze bij **Afwateringseenheden → Laagopties**. Standaard kiest een nieuwe run per kilometerblad de nieuwste gepubliceerde [AHN-generatie](../bronlagen/ahn.md), in de volgorde AHN6, AHN5, AHN4. Kies **AHN4**, **AHN5** of **AHN6** om één generatie te gebruiken. Controleer de keuze bij **Runnen**. De keuze wordt bewaard bij het opslaan en exporteren van de run. Bij een bestaand model staat de vastgelegde keuze onder **Gegevens van het model**.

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

Open `afwateringseenheden.gpkg` in QGIS. Deel dit bestand om de afwateringseenheden en het netwerk op een andere machine te bekijken. [Bekijk de controlebestanden](afwateringseenheden-qgis.md).

Bevestig het gebied met **Gereed** en kies bovenaan **Opslaan**. De instellingen en alle scenario’s staan in `processed_data/afwateringseenheden/<gebied>/<run-id>/run.toml`, samen met een eventuele tekening en eigen `waterverdeling.gpkg`. Een gekozen resultatenmap vervangt `processed_data`. Kies **Runmap openen** voor de bestanden. Bij een basisberekening komen hier ook `run.json`, `productie.log` en de basisbestanden.

De eerste runmap verschijnt zodra de instellingen en invoer zijn opgeslagen. Herstel een fout vóór dat moment en probeer het opnieuw met dezelfde runnaam. Is het concept al zichtbaar, open het via **Bestaande run** om verder te gaan.

Kies **Bestaande run** om verder te werken aan een opgeslagen configuratie. Via **Runbestand openen…** kies je zelf een `run.toml`. Met **Opslaan als…** maak je een onafhankelijke kopie van de instellingen en invoer. Een ander gebied of afwateringsmodel krijgt een nieuwe runmap. De eerdere resultaten blijven beschikbaar.

Bij een herhaling worden ongewijzigde resultaten hergebruikt. Een gewijzigde zomerbelasting raakt alleen de zomerafvoer. Een wijziging van 50% naar 60% verandert bij gelijke doorgangen alleen de afvoer. Een wijziging naar 0% kan ook de afwateringsgebieden wijzigen. Uitvinken of verwijderen werkt bij de volgende uitvoering de kaartselectie bij. De bestanden blijven in de runmap.

Voor de geselecteerde analyses worden het model en de gebruikte invoer tijdelijk vastgelegd. De tijdelijke opslag moet ruimte bieden aan het model, de GeoPackages en eventuele rasters met hun zijbestanden. De resultaten verwijzen naar de oorspronkelijke bronnen.

Na opslaan of heropenen geeft de Runmaker aan of de uitgevoerde analyse bij de opgeslagen invoer past. Onder **Eerdere resultaten in de runmap** staan bestanden uit een eerdere of onvoltooide uitvoering die niet actueel zijn voor de opgeslagen selectie.

Bekijk `analyse.log` bij een afgebroken of mislukte analyse. Sluit een vergrendeld GeoPackage of herstel de invoer en start opnieuw. Een eerder resultaat blijft beschikbaar totdat de vervangende berekening is geslaagd. Per run kan tegelijk één productie schrijven.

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

Kies onder **Afwateringseenheden** voor **Bestaande afwateringseenheden gebruiken** en open via **Model kiezen…** het zelfstandige GeoPackage. De modeldekking en het netwerk verschijnen op de kaart. Open een van de onderdelen rechts om de invoer te bewerken. **Terug naar overzicht** bewaart je keuzes in het concept.

De analyse-run bewaart het pad en een inhoudscontrole van het model. Als het model is verplaatst of hernoemd, wijs hetzelfde bestand opnieuw aan. Bij ontbrekende invoer kun je de runinstellingen nog openen. Kies **Ander model kiezen…** om verder te gaan met gewijzigde modelinhoud in een nieuwe run. Controleer de meldingen bij **Waterverdeling** en **Runnen**. Een oud model zonder de vereiste modellagen vraagt om een nieuwe basisberekening.

- [Waterverdeling invoeren](waterverdeling.md)
- [Afwateringsgebieden berekenen](afstroomgebieden.md)
- [Afvoerkaarten berekenen](afvoerkaarten.md)
