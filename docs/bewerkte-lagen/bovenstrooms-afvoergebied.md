---
editorial_status: ai
---

# Potentieel bovenstrooms afvoergebied

Het vlak geeft per afwateringsdoel aan welk gebied via ten minste één toegestane route aan dat doel kan bijdragen. De tekenrichting van de waterlopen geldt als afvoerrichting. De kaart beschrijft de mogelijkheden binnen het netwerk van de gekozen run. De afvoer tijdens een specifieke bui hangt ook af van peilen en de bediening van kunstwerken.

## Afbakening

Vanaf het doel worden de waterlopen stroomopwaarts gevolgd. Bij een samenvloeiing tellen alle instromende takken mee die volgens het gekozen scenario open zijn. Ook een actieve verdeeltak kan een bovenloop met het doel verbinden.

Voor volledig bijdragende segmenten worden de definitieve [afwateringseenheden](afwateringseenheden.md) van dezelfde run gebruikt. Voor een doel halverwege een segment bepaalt de lokale afvoerrichting per rastercel (LDD) welk deel tot de gekozen doelcel afwatert. Binnen één doel telt elk vlakdeel één keer. Twee doelen op dezelfde beek kunnen overlappende gebieden hebben.

Het resultaat bevat het afvoergebied en de beschikbare doelcellen. Bijdragende waterlopen en deelvlakken kunnen als extra lagen worden opgeslagen. De status *mogelijk onvolledig* geeft aan dat de geselecteerde afvoer de rand van de beschikbare gegevens bereikt. Een zeer kort aanvoersegment bij een kunstwerk kan tussen rastercellen vallen. De doelenlaag vermeldt dit in `celstatus`; de aangesloten bovenstroomse takken tellen mee.

## Inlaten en doorlaten

Open in de Runmaker een voltooide basisrun en kies **Analyses → Waterverdeling** om punten te openen of in te voeren.

Een ontbrekende koppeling of tegenstrijdige regel krijgt een melding. De lagen `scenarioregels` en `vispassages` leggen de toegepaste keuzes vast. Zie [Scenarioregels voor beide analyses](../produceren/waterverdeling.md#scenarioregels-voor-beide-analyses).

[Bereken een bovenstrooms gebied met de Runmaker of CLI](../produceren/afwateringseenheden.md#potentieel-bovenstrooms-afvoergebied-berekenen).
