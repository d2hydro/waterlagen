---
status: accepted
editorial_status: ai
---

# Drie zelfstandig uit te geven packages in één repository

> Op 15 december 2026 verving [ADR-0003](0003-onafhankelijke-productupdates.md)
> de afspraken over GitHub Releases, de gedeelde lock en het bijwerken van
> productiezips. De packagegrenzen blijven gelden.

Besloten op 9 december 2026 voor [Waterlagen #126](https://github.com/d2hydro/waterlagen/issues/126), op basis van revisie `e9893ee`. De WSWO-basislagen en Afwateringseenheden krijgen elk een productpackage. Beide gebruiken dezelfde brondata-package. Elk van de drie krijgt een eigen versie, GitHub Release en PyPI-publicatie en kan later afzonderlijk worden overgedragen. Dit besluit beschrijft de beoogde inrichting.

| Package | Verantwoordelijkheid |
| --- | --- |
| `waterlagen` | Bronnen downloaden, opslaan, standaardiseren en generiek bewerken. Beheert DataStore, gedeelde bronmetadata en gemeenschappelijke GIS-hulpmiddelen. Kan zelfstandig worden geïnstalleerd en gebruikt. |
| `wswo-lagen` | Functioneel landgebruik, HydroDEM, inwoners en personenauto’s produceren en publiceren. HydroDEM kan landgebruik zelf aanmaken of een geschikte run hergebruiken. Inwoners en personenauto’s delen de VBO-buurtvoorbereiding. |
| `afwateringseenheden` | Afwateringseenheden produceren en analyses op een basisrun uitvoeren. Gebruikt de generieke AHN-voorbereiding rechtstreeks. PCRaster hoort bij de runtime van dit product. |

De productpackages zijn zelfstandig bruikbaar via CLI en Python. Hun enige onderlinge koppeling is het gebruik van dezelfde brondata-package. Productregels, productspecifieke uitvoerpaden en publicatieregels horen bij hun eigenaar. Een gedeelde broncache en bestaande datastoreprofielen blijven bruikbaar.

## Repository-indeling

Elke distributie krijgt een eigen map onder `packages/`: `waterlagen/`, `wswo-lagen/` en `afwateringseenheden/`. Elke map bevat de eigen `pyproject.toml`, broncode onder `src/`, benodigde packagebestanden en licentie. Daardoor is bij bouwen en latere overdracht per package zichtbaar welke bestanden erbij horen. De Pixi-workspace, Runmaker en gezamenlijke controles blijven op repositoryniveau.

Na de Runmaker-stap verhuist de brondata-package naar `packages/waterlagen/`. De distributienaam, `import waterlagen` en bestaande CLI-ingangen blijven gelijk. De verhuizing krijgt een eigen commit en onafhankelijke review op dezelfde featurebranch, vóór de releaseproeven. [Runmaker (#138)](https://github.com/d2hydro/waterlagen/issues/138) · [Verhuizing (#142)](https://github.com/d2hydro/waterlagen/issues/142) · [Releaseproeven (#139)](https://github.com/d2hydro/waterlagen/issues/139)

## Waarom deze grenzen?

Eén distributie met optionele dependencies zou PCRaster kunnen isoleren, maar koppelt de drie releasecycli. Direct werken in drie repositories maakt iedere grenswijziging tijdens de verhuizing afhankelijk van afstemming tussen repositories. Eén repository maakt een afzonderlijk getoetste en beoordeelde commit per stap mogelijk op dezelfde featurebranch. Eigen packages en releases maken een latere overdracht per onderdeel mogelijk.

De grens volgt het gebruik van gegevens. De keuze van de AHN-generatie per kilometerblad is bruikbaar voor meerdere producten. De uitsnede voor HydroDEM en de bijbehorende publicatie zijn WSWO-specifiek. Voor de stationaire afvoerkaart hoort herbruikbare ontsluiting van LHM-verdeelpunten bij de brondata. Het koppelen aan netwerkpassages, het toepassen van scenario-instellingen en de debietberekening horen bij Afwateringseenheden. [Stationaire afvoerkaart (#117)](https://github.com/d2hydro/waterlagen/issues/117)

## Producties en herkomst

Een nieuwe run legt de geïnstalleerde versies van producent en brondata-package vast. De brondata-package levert bronhouder, bronversie of peildatum, downloadlocatie, bronlicentie en bronvermelding voor zover bekend. De run bewaart de werkelijk gebruikte selectie één keer. Bij AHN kan die bijvoorbeeld bestaan uit een blad uit AHN6 en een aangrenzend blad uit AHN5. Ook na een nieuwe bronpublicatie blijft de oorspronkelijke selectie herleidbaar. Bij externe, lokaal aangeleverde bestanden blijft ontbrekende herkomst herkenbaar.

HydroDEM verwijst tevens naar de gebruikte landgebruikrun. WSWO leidt daarvan en van de bronselectie de publicatiemetadata af, inclusief makers, uitgever, distributies en rechten op het product. Het broncontract ondersteunt zowel VRT als GTI. De keuze van het mozaïek volgt uit het AHN-onderzoek. [Laagmetadata (#62)](https://github.com/d2hydro/waterlagen/issues/62) · [WSWO-publicatie (#125)](https://github.com/d2hydro/waterlagen/issues/125) · [AHN-ontsluiting (#130)](https://github.com/d2hydro/waterlagen/issues/130)

## Bediening en overstap

| Bevestigde keuze | Voorbeeld of toets |
| --- | --- |
| Eén gezamenlijke Runmaker beheert datastoreprofielen en maakt runscripts voor Pixi-taken. | De gebruiker kiest profiel, product, gebied en invoer. Op de kaart een afvoerdoel aanwijzen is invoerselectie. Een opgeslagen script kan worden heropend en aangepast. |
| Runmaker kan de taak starten en toont voortgang, fouten en logs. Het product rekent. Resultaten worden in QGIS geïnspecteerd. | Direct starten en het opgeslagen `run.bat` uitvoeren geven met dezelfde invoer hetzelfde resultaat. Een DEM-run schrijft onder `processed_data/dem/<gebied>/<run-id>/` onder meer `dem.tif`, `run.json` en `productie.log`. |
| Imports en CLI’s mogen bij de ontvlechting wijzigen. Elke productieomgeving legt een geteste combinatie van packageversies vast. | De korte overstapinstructie beschrijft installatie, nieuwe aanroepen en hergebruik van `.datastore`, broncache en bestaande resultaten. |
| Hervatten van runs van vóór de overstap is optioneel voor alle vijf producties. | Voor #117 wordt openen van een voltooide oude basisrun als analyse-invoer getoetst. Als dat niet lukt, vermelden de bekende beperkingen dat een nieuwe basisrun nodig is. Een conversiescript is optioneel. |

Een bestaand voorbeeld van de opdracht in `run.bat` is hieronder weergegeven. De gebruiker kiest in Runmaker voor HydroDEM, Alkmaar Centrum, de nieuwste AHN-generatie per blad en één worker. Bij wijziging van de CLI worden het opgeslagen commando en de directe uitvoering samen getoetst.

```bat
pixi run --locked dem --area alkmaar_centrum --run-id proef --ahn-version latest --workers 1
```

## Productie-zips bij een GitHub Release

De release biedt twee downloads. `afwateringseenheden-productie.zip` start de Pixi-omgeving voor Afwateringseenheden en `wswo-productie.zip` die voor WSWO. Beide bevatten dezelfde Runmaker rechtstreeks uit de repository op de releasetag. De Runmaker blijft buiten de drie Python-packages. Zo kan een gebruiker elk product met Runmaker bedienen of het zelfstandig via CLI en Python installeren.

Eén productie-`pixi.lock` legt beide omgevingen vast. Beide zips bevatten dit bestand byte voor byte identiek. Wijzigt de lockfile, dan bouwt de releaseworkflow beide zips opnieuw, ook als alleen de versie van Afwateringseenheden is gewijzigd. [Runmaker (#138)](https://github.com/d2hydro/waterlagen/issues/138) · [Releasecontroles (#139)](https://github.com/d2hydro/waterlagen/issues/139)

Op 10 december 2026 is de levering voor #139 verder vastgelegd. Beide zips krijgen samen één oplopend productierevisienummer, los van de drie packageversies. Zo ziet ook een WSWO-installatie een update van de gedeelde lockfile of Runmaker wanneer alleen Afwateringseenheden een nieuwe packageversie krijgt.

Eén releaseprocedure bouwt en publiceert het gekozen package en bereidt voor een stabiele tag beide productdownloads voor. De GitHub-uitgifte blijft een prerelease totdat beide zips zijn getest en met de bijbehorende lockfile en het manifest zijn toegevoegd. Alleen een complete stabiele levering kan `latest` worden. Bij een mislukte levering blijven de downloadlinks naar de vorige complete release verwijzen. [Releaseprocedure](../bijdragen/releases.md).

De documentatie verwijst per product naar het gelijknamige asset via `releases/latest/download/afwateringseenheden-productie.zip` en `releases/latest/download/wswo-productie.zip`. Beide zijn ook te vinden onder **Assets** op `releases/latest`. Eén updater gebruikt dit kanaal, vergelijkt de productierevisie en kiest de zip voor het geïnstalleerde product. Een expliciete versie verwijst naar de volledige package-releasetag. Gebruikers van de oude gecombineerde zip kiezen eenmalig handmatig hun productzip en kunnen hun bestaande datastore blijven gebruiken.

## Uitvoering en overdracht

De eerste stap legt een blijvende, versiebeheerde set kleine uitsneden van echte brondata vast. De vijf producties draaien daarmee samen binnen vijf minuten in de ingerichte CI-omgeving, offline. De referentie omvat zowel bewerkte basisdata als productielagen. Zo is bij iedere verhuizing controleerbaar welke rasterwaarden, geometrieën of attributen afwijken.

De pytest-regressie roept de vijf productie-ingangen aan met de normale algoritmen en rasterresoluties. Alleen in de test worden de rekenkernen en de positieve afwateringsbuffer verkleind. Vergelijk bij het vastleggen van de referentie hetzelfde binnengebied met een ruimere context om randeffecten te herkennen. Borg de productiestandaarden afzonderlijk: 5 km voor landgebruik en 10 km met 2 km buffer rondom voor afwateringseenheden.

Meet deze testgroep op dezelfde ingerichte CI-runner met Pixi en pytest, zowel serieel als parallel met pytest-xdist en afzonderlijke tijdelijke mappen. Kies de snelste stabiele uitvoering binnen het beschikbare geheugen, begrens zo nodig het aantal workers en leg de werkelijke CI-duur vast bij de regressietest.

De uitvoeringsvolgorde staat in de [sub-issues van #126](https://github.com/d2hydro/waterlagen/issues/126). Na het vastleggen van referentie-uitvoer en bronselectie kunnen #125 en #130 op dat contract voortbouwen. Hun publicatie- en prestatieonderzoek hoeft de packageverhuizing niet op te houden. #117 kan parallel doorwerken op de grens tussen bron en product. De definitieve Docker-image gebruikt de geteste combinatie van packages en CLI’s. [Docker-distributie (#124)](https://github.com/d2hydro/waterlagen/issues/124)

De drie packages behouden hun MIT-licentie en copyrightvermelding. De licentie van een dataset wordt per product bepaald.

## Beheer

LVO/Rijkswaterstaat beheert en onderhoudt Waterlagen en de WSWO-basislagen. D2Hydro verzorgt in 2027 het reguliere onderhoud van Afwateringseenheden. Dit omvat bugfixes, compatibiliteit met Waterlagen en releases. Nieuwe functionaliteit valt buiten het reguliere onderhoud.

Eind 2027 bespreken D2Hydro, Waterschap Aa en Maas en Waterschap Brabantse Delta hoe ze het beheer voortzetten. Daarna doen ze dit jaarlijks. Zie [de afspraken over auteurschap en beheer](https://github.com/d2hydro/waterlagen/issues/131).
