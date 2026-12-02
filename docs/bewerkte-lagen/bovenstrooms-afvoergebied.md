---
editorial_status: ai
---

# Potentieel bovenstrooms afvoergebied

Het vlak geeft per afwateringsdoel aan welk gebied via ten minste één toegestane route aan dat doel kan bijdragen. De tekenrichting van de waterlopen geldt als afvoerrichting. De kaart beschrijft de mogelijkheden binnen het netwerk van de gekozen run. De afvoer tijdens een specifieke bui hangt ook af van peilen en de bediening van kunstwerken.

## Afbakening

Vanaf de doelcel worden de waterlopen stroomopwaarts gevolgd. Bij een samenvloeiing tellen alle instromende takken mee. Een inlaat sluit bij het kunstwerk alle overgangen naar direct aangesloten afgaande waterlopen. Doorlaten en uitlaten houden de passage open. Een bovenloop kan via een open omweg alsnog bijdragen.

Voor volledig bijdragende segmenten worden de definitieve [afwateringseenheden](afwateringseenheden.md) van dezelfde run gebruikt. Voor een doel halverwege een segment bepaalt de lokale afvoerrichting per rastercel (LDD) welk deel tot de gekozen doelcel afwatert. Binnen één doel telt elk vlakdeel één keer. Twee doelen op dezelfde beek kunnen overlappende gebieden hebben.

Het resultaat bevat het gebied, de geselecteerde waterloopdelen, de bijdragende vlakdelen en de beschikbare doelcellen. De status *mogelijk onvolledig* geeft aan dat de geselecteerde afvoer de rand van de beschikbare gegevens bereikt. Een zeer kort aanvoersegment bij een kunstwerk kan tussen rastercellen vallen. De doelenlaag vermeldt dit in `celstatus`; de aangesloten bovenstroomse takken tellen mee.

## Inlaten en doorlaten

Open **Basislagen maken → Afwateringseenheden → Laagopties**. Kies bij **Inlaten en doorlaten** het GeoPackage en selecteer de puntenlaag en het attribuut met de afvoerklasse. In het beoordeelde bestand van Aa en Maas is dat `classificatie`. De Runmaker herkent `Inlaat`, `Doorlaat` en `Uitlaat`, ongeacht hoofdletters en spaties voor of na de waarde.

De basisrun bewaart de punten en hun passages in `inlaten-en-doorlaten.gpkg`. Een punt met een ontbrekende klasse of koppeling krijgt een reden. Als punten dezelfde passage tegelijk open en dicht zetten, blijven de betrokken classificaties buiten de berekening totdat u de klassen hebt gecorrigeerd. De kaart toont welke punten elkaar tegenspreken. De rastercellen behouden hun eerste doelsegment. Bij het openen van de voltooide run verschijnen de punten op de bovenstroomse kaart. U kunt ze per scenario wijzigen.

Voeg voor een basisrun in de terminal bijvoorbeeld `--inlaten-doorlaten levering.gpkg --classificatielaag kunstwerkclassificaties --classificatieveld classificatie` toe. Een bovenstroomse analyse gebruikt standaard de punten van de basisrun. Kies een eigen selectie met `--kunstwerkclassificaties classificaties.gpkg` of houd alle passages open met `--zonder-basisclassificaties`.

[Bereken een bovenstrooms gebied met de Runmaker of CLI](../produceren/afwateringseenheden.md#potentieel-bovenstrooms-afvoergebied-berekenen).
