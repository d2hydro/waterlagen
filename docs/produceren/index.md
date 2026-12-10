---
editorial_status: ai
---

# Zelf produceren

[Installeer het productiepakket](installatie.md){ .md-button .md-button--primary }

## Citeren

Gebruik de citatie van de gebruikte package en release. De packageversies van een productie staan in `run.json`; gebruik het releasejaar van die versie.

| Gebruik | Citatie en machineleesbare gegevens |
| --- | --- |
| Functioneel landgebruik, HydroDEM, inwoners en personenauto’s | [WSWO-basislagen](https://github.com/d2hydro/waterlagen/blob/main/packages/wswo-lagen/README.md#citeren) · [CITATION.cff](https://github.com/d2hydro/waterlagen/blob/main/packages/wswo-lagen/CITATION.cff) |
| Afwateringseenheden en bovenstroomse analyses | [Afwateringseenheden](https://github.com/d2hydro/waterlagen/blob/main/packages/afwateringseenheden/README.md#citeren) · [CITATION.cff](https://github.com/d2hydro/waterlagen/blob/main/packages/afwateringseenheden/CITATION.cff) |
| Brondatafuncties en gedeelde bewerkingen | [Waterlagen](https://github.com/d2hydro/waterlagen/blob/main/packages/waterlagen/README.md#citeren) · [CITATION.cff](https://github.com/d2hydro/waterlagen/blob/main/packages/waterlagen/CITATION.cff) |

Volg voor gebruikte datasets daarnaast de bronvermelding van de bronhouder op de [bronpagina’s](../bronlagen/index.md).

## Een productie starten

1. Dubbelklik op **run-maken.bat**. Controleer de datastore en klik op **Runmaker openen**. Gebruik zo nodig **Andere kiezen…** of klap **Mappen en bestanden** open.
2. Kies het gebied en vink de gewenste kaartlagen aan. Alleen de lagen van het ge?nstalleerde product zijn beschikbaar. Open rechtsboven via **Runscript openen…** een eerder runscript om de instellingen over te nemen.
3. Vul de **Runnaam** in. Gebruik zo nodig **Resultatenmap kiezen…** onder **Meer runinstellingen**.
4. Klik op **Opslaan en starten** om de productie in een apart venster te volgen. Kies **Alleen opslaan** om het `.bat`-bestand later te starten. Het script toont de commando's met de volledige bestandspaden. Direct starten voert dezelfde Pixi-taken uit. De melding noemt het `productie.log` per gekozen laag.

De voortgangsbalk toont hoeveel tegels of stappen zijn afgerond. Tijdens het berekenen van tegels verschijnt een schatting van de resterende tijd voor die tegels. Het samenvoegen en wegschrijven van de resultaten volgt daarna.

De Runmaker onthoudt per bestands- of mapkeuze de laatst gekozen map, ook na een herstart. Als de huidige run al een resultatenmap heeft, opent de mapkeuze daar.

Vanuit de terminal: voer in de WSWO-productiezip `pixi run --locked --environment wswo run-maken` uit, of gebruik `--environment afwateringseenheden` in de andere productiezip. Vanuit een Git-checkout blijft `pixi run --locked run-maken` bruikbaar. Laat de terminal open.

## Bronnen en resultaten

| Map | Inhoud |
| --- | --- |
| `source_data/` | Gedownloade bronbestanden voor hergebruik. |
| `processed_data/<laag>/<gebied>/<runnaam>/` | Resultaten van de run. Bij een eigen resultatenmap komt `<laag>/<gebied>/<runnaam>/` onder die map. |

Open resultaten in QGIS. De kaart in Runmaker dient voor invoerselectie. Bekijk de uitvoer per laag: [Afwateringseenheden](afwateringseenheden.md), [Functioneel landgebruik](landgebruik.md), [Hoogtemodel (DEM)](dem.md) en [Inwoners en personenauto’s](inwoners-personenautos.md).

## Hulp en naslag

[Opslag instellen](configuratie.md) · [Terminal en Linux](cli.md) · [Installatiehulp](installatie.md#als-een-opdracht-niet-werkt) · [Probleem melden](https://github.com/d2hydro/waterlagen/issues)
