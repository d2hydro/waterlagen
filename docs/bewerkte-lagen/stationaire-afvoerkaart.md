---
editorial_status: ai
---

# Stationaire afvoerkaart

## Doel

De afvoerkaart geeft het stationaire debiet in m³/s per waterloopsegment. De kaart laat zien waar water uit lokale afwateringseenheden terechtkomt bij de gekozen afvoer en kunstwerkregels. Voor een beoordeling van de capaciteit zijn ook profielen, verval en waterstanden nodig.

## Bronlagen

De kaart gebruikt het [zelfstandige model](afwateringseenheden.md), een
specifieke afvoer in mm/dag en eventuele expliciete scenarioregels bij
kunstwerken. Kies een constante voor het hele gebied of een GeoTIFF met
ruimtelijk variërende waarden. De oorspronkelijke bronnen en tegelrasters van
de basis zijn niet nodig. Geef externe aanvoer per punt en scenario op met
**m³/s extern** in de waterverdeling.

## Werkwijze

De lokale afvoer volgt uit de specifieke afvoer maal het oppervlak van de
volledige lokale afwateringseenheid. Zo levert 8,64 mm/dag op 1 km² een
bijdrage van 0,1 m³/s. Bij rasterinvoer telt elke cel mee naar het oppervlak
dat binnen de eenheid ligt. De rasterfactor schaalt die bijdrage. Bij 50%
levert hetzelfde raster 0,05 m³/s. Bij ontbrekende rasterdekking blijft het
volledige debiet onbekend als het van die bronterm afhangt.

Een kort verbindingsstuk bij een gemaal of stuw blijft doorstromen als de lijnen aan beide uiteinden exact aansluiten. De afvoer splitst waar de uitgaande takken beginnen. Dit geldt ook bij het openen van een eerder berekend watersysteem.

De verdeling wordt per inkomende waterloop berekend. Percentage, opgegeven debiet en maximumdebiet hebben elk een eigen betekenis. Bij een tekort worden opgegeven debieten of maxima naar verhouding begrensd. Zonder verdeelregel krijgt elke open tak een gelijk aandeel: bij drie takken elk ⅓, bij vier elk ¼. Zijn er al regels voor enkele takken, dan delen de overige open takken het restant. De aanname staat in de controlelaag. Bij andere onzekere splitsingen blijft het betrokken debiet onbekend en staat de bekende bijdrage eenmaal in de waterbalans.

Een verdeelpunt neemt standaard alle aanvoer van een aansluiting in. Bij een percentage, vast debiet of maximum gaat het overschot via open fysieke vervolgtakken volgens de regels die daar gelden. Als de vervolgtakken het overschot niet kunnen afvoeren, blijft die afvoer onverdeeld op het voedende segment.

Binnen een verdeelgroep worden eerst percentages verdeeld, daarna vaste debieten en vervolgens maxima. Per soort gaat de laagste `prioriteit` voor. Een leeg veld telt als 0. Bij gelijke prioriteit wordt een tekort naar verhouding verdeeld. Een `Restant`-tak krijgt wat overblijft. Bij één uitgang zonder eigen regel is die uitgang de resttak. Als een expliciet begrensde uitgang geen resttak naast zich heeft, blijft het overschot in de groep onverdeeld.

Bij een beek met 10 m³/s gaat bij 50% groepsinname 5 m³/s naar het verdeelpunt en 5 m³/s via open vervolgtakken. Binnen de groep krijgt een uitgang met een maximum van 2 m³/s die 2 m³/s. De resttak ontvangt 3 m³/s.

Bij de functies `Inlaten` en `Verdelen` volgt Waterlagen elke aanvoertak terug tot de eerste splitsing. Komen alle takken vóór het kunstwerk weer samen, dan telt die splitsing als aanvoer en zoekt Waterlagen verder bovenstrooms.

- Een percentage geldt op elke gevonden splitsing. Bij 90% gaat 90% naar de inlaattak. De overige open takken zonder eigen regel delen de resterende 10%.
- Een expliciete nul sluit de inlaat. Elke gevonden splitsing stuurt het water naar de andere open takken. Lokale afvoer tussen de splitsing en de inlaat kan niet terug. Die staat als `restant_inlaat` in de waterbalans.
- Een positief debiet of maximum geldt bij één bruikbare splitsing. Zijwater op de aanloop telt mee. Bij een vraag van 0,2 m³/s en lokaal 0,05 m³/s stuurt de splitsing nog 0,15 m³/s naar de inlaat als er voldoende water is. Bij meerdere of ontbrekende splitsingen geldt de begrenzing op de kunstwerkpassage. Ontbreekt een bovenstroomse splitsing, dan boekt Waterlagen het overschot als `restant_inlaat`. De oorzaak staat per segment in `onverdeelde_afvoer`. Bij de functie `Inlaten` geldt voor een leeg winterveld een inname van 0 m³/s.

Een splitsing blijft vrij als de percentages van inlaten samen boven 100% komen, of als alle open takken een regel hebben en minstens één daarvan een debiet of maximum is. Op die splitsing vervallen de betrokken inlaatregels. Andere bruikbare splitsingen houden hun regel. Vervallen alle splitsingen van een inlaat, dan krijgt die inlaat de status `te beoordelen` en noemt de waarschuwing de betrokken segmenten.

Expliciete **m³/s extern** wordt eenmaal benedenstrooms van de bevestigde aansluiting toegevoegd. Regionale doorvoer kan dezelfde passage blijven gebruiken. Een gewone inlaat op een beginsegment zonder voedende tak krijgt een melding. Bij een gewone doorlaat met een vaste vraag blijft een tekort in de controle zichtbaar. Zie [Scenarioregels voor beide analyses](../produceren/waterverdeling.md#scenarioregels-voor-beide-analyses).

Eenduidige bronregels krijgen de status `toegepast`. In `verdeelpunten` staat bij `q_kunstwerk_m3s` de berekende doorvoer op het kunstwerk. Een leeg seizoensveld laat de netwerkberekening de afvoer bepalen.

Open `lusafvoer` in het scenario-GeoPackage om te zien welke route door een lus is gekozen. Bij een enkele open uitgang volgt de afvoer de kortste gerichte route volgens de segmentlengtes. Een bestaande onderbouwde routekeuze of actieve sturing gaat voor. Een ongeregelde zijtak die naar dezelfde splitsing terugkeert, kan worden overgeslagen. Een opgegeven retourdebiet blijft via het kunstwerk lopen. Alleen de nettoaanvoer verlaat de lus. Lokale afvoer op een retourtak blijft meetellen.

Bij een bevestigde duiker toont `kunstwerkcode` de bekende beheerdercode uit de basis. Die is ook beschikbaar in een kopie van het model. Als de code niet is vastgelegd, blijft het veld leeg.

Bij een eenvoudige lus met één vrije uitgang en een vaste retourvraag stroomt de nettoaanvoer eenmaal uit. De retourtak voert de opgegeven hoeveelheid als de kunstwerken onderweg die doorvoer toelaten.

Blijft een lus onopgelost, dan blijft het interne debiet onbekend. Bij één open uitgang krijgt die tak de nettoaanvoer uit lokale en bovenstroomse bronnen eenmaal door. Bij meerdere open uitgangen zonder verdeelregel krijgt elke uitgaande waterloop een gelijk deel van de nettoaanvoer. De aanname staat in `meldingen`. Bij een lokale kunstwerkregel die geen verdeling voor de hele lus vastlegt, blijft de nettoaanvoer apart in de waterbalans.

## Uitvoer

Open `stationaire_afvoer/<scenario>.gpkg` om de debieten en controles te
bekijken. Beschikbare controlelagen hangen af van de toegepaste regels.

| Laag | Inhoud |
| --- | --- |
| `debieten` | `q_lokaal_m3s` is de lokale bijdrage, `q_m3s` het debiet inclusief bovenstroomse aanvoer. Bij `status = ondergrens` toont `q_m3s` de bekende bijdrage. Een lege waarde betekent dat het debiet geheel onbekend is. Een berekende nul is 0. |
| `scenario` | De status, het model, de gebruikte belasting, de rasterfactor en de bevestiging van eventuele meldingen. |
| `verdeelpunten` en `verdeeltakken` | Bronwaarde, eenheid en koppelreden. Bij een eenduidige splitsing zijn ook het bronpercentage of het berekende restant zichtbaar. |
| `lussen`, `meldingen` en `vispassages` | Lussegmenten, meldingen en toegepaste vispassageregels. Bij een samenkomst noemt de melding de onzekere aanvoertak en de ondergrens in m³/s. |
| `onverdeelde_afvoer` | Segmenten met een positief onverdeeld debiet, met het bekende restant in m³/s, de reden en zo mogelijk de gekoppelde kunstwerkcode. |
| `waterbalans` en `balansposten` | Lokale afvoer, externe aanvoer, afvoer via opgegeven uitlaten of eindknopen, onverdeelde of onzekere bijdragen, restant voor inlaten, rekenkundig verschil en hectares zonder bronterm. |

Zie [Stationaire afvoerkaart berekenen](../produceren/afwateringseenheden.md#stationaire-afvoerkaart-berekenen) voor Runmaker, de terminal en de invoerformaten.

Bij een ongeregelde lus met meerdere uitgangen krijgt elke doorgaande route of opgegeven uitlaat een gelijk deel. Takken die vóór de volgende splitsing of regeling samenkomen tellen één keer. De bijdrage volgt per route het kortste open pad in meters. Even korte paden delen het water. Is er een doorgaande route, dan krijgt een tak zonder bekende bestemming geen bijdrage uit de lus. De lokale afvoer op die tak blijft meetellen. Controleer het eindpunt in `balansposten`.
