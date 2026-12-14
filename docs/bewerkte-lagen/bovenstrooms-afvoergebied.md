---
editorial_status: ai
---

# Potentieel bovenstrooms afvoergebied

Het vlak geeft per afwateringsdoel aan welk gebied via ten minste één toegestane route aan dat doel kan bijdragen. De tekenrichting van de waterlopen geldt als afvoerrichting. De kaart beschrijft de mogelijkheden binnen het netwerk van de gekozen run. De afvoer tijdens een specifieke bui hangt ook af van peilen en de bediening van kunstwerken.

## Afbakening

Vanaf de doelcel worden de waterlopen stroomopwaarts gevolgd. Bij een samenvloeiing tellen alle instromende takken mee. Een inlaat sluit bij het kunstwerk alle overgangen naar direct aangesloten afgaande waterlopen. Doorlaten en uitlaten houden de passage open. Een bovenloop kan via een open omweg alsnog bijdragen.

Voor volledig bijdragende segmenten worden de definitieve [afwateringseenheden](afwateringseenheden.md) van dezelfde run gebruikt. Voor een doel halverwege een segment bepaalt de lokale afvoerrichting per rastercel (LDD) welk deel tot de gekozen doelcel afwatert. Binnen één doel telt elk vlakdeel één keer. Twee doelen op dezelfde beek kunnen overlappende gebieden hebben.

Het resultaat bevat het afvoergebied en de beschikbare doelcellen. Bijdragende waterlopen en deelvlakken kunnen als extra lagen worden opgeslagen. De status *mogelijk onvolledig* geeft aan dat de geselecteerde afvoer de rand van de beschikbare gegevens bereikt. Een zeer kort aanvoersegment bij een kunstwerk kan tussen rastercellen vallen. De doelenlaag vermeldt dit in `celstatus`; de aangesloten bovenstroomse takken tellen mee.

## Inlaten en doorlaten

Open in de Runmaker een voltooide basisrun en kies **Analyses → Waterverdeling** om punten te openen of in te voeren.

De bovenstroomse analyse koppelt de punten aan passages in het netwerk. Een punt met een ontbrekende klasse of koppeling krijgt een reden. Als punten dezelfde passage tegelijk open en dicht zetten, krijgen deze punten een melding. De rastercellen behouden hun eerste doelsegment.

Geef de punten aan de analyse mee met `--inlaten waterverdeling.gpkg`. Zonder eigen bestand gebruikt de analyse het bestaande `inlaten-en-doorlaten.gpkg` van een oudere basisrun, als dat aanwezig is. Met `--zonder-inlaten` blijven de inlaatblokkades buiten de analyse.

[Bereken een bovenstrooms gebied met de Runmaker of CLI](../produceren/afwateringseenheden.md#potentieel-bovenstrooms-afvoergebied-berekenen).
