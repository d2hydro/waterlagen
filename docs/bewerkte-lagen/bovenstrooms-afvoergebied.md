---
editorial_status: ai
---

# Potentieel bovenstrooms afvoergebied

Het vlak geeft per afwateringsdoel aan welk gebied via ten minste één toegestane route aan dat doel kan bijdragen. De tekenrichting van de waterlopen geldt als afvoerrichting. De kaart beschrijft de mogelijkheden binnen het netwerk van de gekozen run. De afvoer tijdens een specifieke bui hangt ook af van peilen en de bediening van kunstwerken.

## Afbakening

Vanaf het doel worden de waterlopen stroomopwaarts gevolgd. Bij een samenvloeiing tellen alle instromende takken mee die volgens het gekozen scenario kunnen bijdragen. Ook een actieve verdeeltak kan een bovenloop met het doel verbinden. Een sluiting op het doel zelf blokkeert de doorgang naar een lager gelegen doel.

Alle stuwen gebruikt de in het model gekoppelde stuwen en hun aanvoertakken. Eigen punten worden gekoppeld aan de dichtstbijzijnde waterloop binnen 2 m. Langs die waterloop wordt het dichtstbijzijnde bestaande knooppunt gekozen. Een punt op 1 m naast een waterloop kan zo 180 m langs de waterloop opschuiven. Geef bij de basisberekening **Extra afwateringsdoelen** op om een knooppunt op de geprojecteerde positie te maken.

De gebieden bestaan uit volledige [afwateringseenheden](afwateringseenheden.md).
Binnen één doel telt elke eenheid één keer. Twee doelen op dezelfde beek kunnen
overlappende gebieden hebben.

## Uitvoer

Elke set levert één GeoPackage met `doelen`, `afvoergebied` en `controle`.
Koppel de lagen via `doel_id`. De doelen bevatten de oorspronkelijke coördinaten,
het gekozen knooppunt en de afstand ertussen. De controlelaag vermeldt onder
meer punten zonder eenduidige koppeling en locaties waar de dekking mogelijk
onvolledig is. De optionele lagen `waterlopen` en `bijdragen` tonen de afzonderlijke
segmenten en vlakken per doel.

De scenariotabel vermeldt de gebruikte invoer. Indien van toepassing tonen
`scenarioregels`, `passages` en `vispassages` de koppelingen, regelsoorten en
open of gesloten doorgangen. In `passages` legt `waarde` een expliciete nul of
nulmaximum vast. Het veld blijft leeg bij overige regels en standaard gesloten
doorgangen. Hoeveelheden zoals positieve verdeelpercentages en extern debiet
staan bij de [stationaire afvoerkaart](stationaire-afvoerkaart.md).

[Bereken afwateringsgebieden](../produceren/afstroomgebieden.md).
