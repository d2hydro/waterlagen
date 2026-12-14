---
editorial_status: ai
---

# Kwaliteit van een productie controleren

Open `kwaliteit.json` in de runmap voor de cijfers en bevindingen. Open
`controle.gpkg` in QGIS om de bijbehorende locaties te bekijken. In `run.json`
staat of de kwaliteitscontrole is voltooid.

Een waarschuwing vraagt aandacht en laat publicatie toe. Een ontbrekende
controle, gewijzigde gecontroleerde uitvoer of onverklaarde afwijking blokkeert
publicatie. De productiebestanden blijven beschikbaar. Hervat met dezelfde
invoer en runnaam om een afgebroken controle opnieuw uit te voeren.

## Rasterdekking

De telling gebruikt het definitieve hoofdraster, na aanvulling en verwerking
van gebouwen. Ieder celmiddelpunt op of binnen de landgrens telt mee met
`landgebied`. De cijfers geven voor het hele grid en voor iedere zone het
totale aantal cellen, het aantal NoData-cellen en de oppervlakten in m². De
noemer van een percentage is het aantal cellen in diezelfde zone. Bij een
lege zone ontbreekt het percentage.

HydroDEM splitst `landgebied` in open water en overig land op basis van het
gebruikte landgebruik. De integer- en Float32-uitvoer tellen samen als één
raster. Hun eindmaskers moeten gelijk zijn. Het landgebruik en de hoogte kunnen
dezelfde horizontale RD-coördinaten gebruiken terwijl de hoogte ook NAP
declareert.

De laag `raster_nodata` toont de werkelijke eindgaten per zone. Een lege laag
is geldig bij nul gaten. Alleen gaten binnen `landgebied` geven een
waarschuwing. De laag `diagnostiek` toont de beschikbare bronaanwijzingen uit
`nodata.gpkg`. Een ontbrekend vloerpeil met een geldige terreinhoogte levert
daarbij geen eindgat op.

## CBS-buurttotalen vergelijken

De laag `cbs_buurtcontrole` bevat per methode de volledige geselecteerde
buurtvlakken, ook zonder woon-VBO’s. Bij een regionale productie tellen alle
geselecteerde buurten volledig mee. Landelijke cijfers volgen de volledige
buurtkaart. De referentie komt uit de oorspronkelijke StatLine-buurttotalen
van dezelfde jaargang.

Bekijk `referentie`, `berekende_som`, `verschil` en `verklaring`. Het verschil
is de berekende som min de CBS-referentie. Het percentage gebruikt de
referentie van de buurt als noemer. In het rapport staan tekort en overschot
apart, naast het netto verschil. Deze percentages gebruiken de som van
referenties waarvoor een vergelijking mogelijk is. Bij nul ontbreekt het
percentage. Een onbekend cijfer blijft leeg.

De huishoudensmethode kan geldig afwijken van de primaire inwonersmethode.
De verwachte uitkomst is het CBS-inwonertal maal het aantal woon-VBO’s,
gedeeld door het aantal CBS-huishoudens. De controle gebruikt een absolute en
relatieve afrondingstolerantie van beide `1e-9`. Ontbrekende CBS-cijfers, een
ontbrekende of nul huishoudensnoemer en een positief buurttotaal zonder
woon-VBO’s worden afzonderlijk gemeld.
