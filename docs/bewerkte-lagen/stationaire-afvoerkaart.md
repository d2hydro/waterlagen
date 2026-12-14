---
editorial_status: ai
---

# Stationaire afvoerkaart

## Doel

De afvoerkaart geeft het stationaire debiet in m³/s per waterloopsegment. De kaart laat zien waar water uit lokale afwateringseenheden terechtkomt bij de gekozen afvoer en kunstwerkregels. Voor een beoordeling van de capaciteit zijn ook profielen, verval en waterstanden nodig.

## Bronlagen

De kaart gebruikt een voltooide [afwateringseenhedenrun](afwateringseenheden.md), een specifieke afvoer in mm/dag en eventuele seizoensregels bij kunstwerken. Kies een constante voor het hele gebied of een GeoTIFF met ruimtelijk variërende waarden.

## Werkwijze

De lokale afvoer volgt uit de specifieke afvoer maal het oppervlak van de lokale afwateringseenheid. Zo levert 8,64 mm/dag op 1 km² een bijdrage van 0,1 m³/s. Bij rasterinvoer telt elke cel mee naar het oppervlak dat binnen de eenheid ligt. Bij ontbrekende rasterdekking blijft het volledige debiet onbekend als het van die bronterm afhangt.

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

Een gekoppelde inlaat met de bronfunctie `RWZI` of `Overige` (pomp) voegt het opgegeven debiet benedenstrooms toe. De waterloop blijft open voor de bovenstroomse afvoer. De waterbalans telt de toevoeging mee in `q_aanvoer_extern_m3s`.

Ook inname uit rijkswater telt mee in `q_aanvoer_extern_m3s`. In een run zonder rijkswateren in het rekennetwerk gebruikt Waterlagen de beschikbare lijnen met waterbeheercode 80. Bij een gekoppelde inlaat binnen 150 m van zo’n lijn kan het opgegeven debiet van buiten het netwerk komen. Waterlagen neemt dan aan dat dit debiet beschikbaar is en leidt de regionale afvoer bij een bruikbare splitsing naar de andere tak. Bij rijkswateren in het rekennetwerk geldt de gewone inlaatregel.

Bij beheerinvoer kan een inlaat of doorlaat met een vast debiet externe aanvoer krijgen via een open, onvertakte route naar water van een externe beheerder. Waterlagen vult alleen het tekort aan. Bij meerdere bronwaterlopen van dezelfde beheerder noemt de controlelaag alle mogelijke bronnen. Bij meerdere beheerders blijft de herkomst ter beoordeling.

Eenduidige bronregels krijgen de status `toegepast`. In `verdeelpunten` staat bij `q_kunstwerk_m3s` de berekende doorvoer op het kunstwerk. Een parallelle omweg gaat alleen dicht als een opgeslagen keuze of de brongegevens dat voldoende onderbouwen. Expliciete doorlaten en uitlaten houden hun passage beschikbaar. Bij een doorlaat is een expliciete nul een opgegeven debiet. Een leeg seizoensveld laat de netwerkberekening de afvoer bepalen.

Open `lusafvoer` in `controle.gpkg` om te zien welke route Waterlagen door een lus koos. Bij een enkele open uitgang volgt de afvoer de kortste gerichte route volgens de segmentlengtes. Een bestaande onderbouwde routekeuze of actieve sturing gaat voor. Een ongeregelde zijtak die naar dezelfde splitsing terugkeert, kan worden overgeslagen. Een opgegeven retourdebiet blijft via het kunstwerk lopen. Alleen de nettoaanvoer verlaat de lus. Lokale afvoer op een retourtak blijft meetellen.

Bij een eenvoudige lus met één vrije uitgang en een vaste retourvraag stroomt de nettoaanvoer eenmaal uit. De retourtak voert de opgegeven hoeveelheid als de kunstwerken onderweg die doorvoer toelaten.

Blijft een lus onopgelost, dan blijft het interne debiet onbekend. Bij één open uitgang krijgt die tak de nettoaanvoer uit lokale en bovenstroomse bronnen eenmaal door. Bij meerdere open uitgangen zonder verdeelregel krijgt elke uitgaande waterloop een gelijk deel van de nettoaanvoer. De aanname staat in `meldingen`. Bij een lokale kunstwerkregel die geen verdeling voor de hele lus vastlegt, blijft de nettoaanvoer apart in de waterbalans.

## Uitvoer

Zet **Stroomrichting** aan om de richting van de waterlopen te zien, ook bij nulafvoer of onbekend debiet. Zoom in voor de pijlen op korte segmenten.

Open in het scenario **Aanvoer en waterverdeling → Externe aanvoer (m³/s)**. De rode pijlpunt op een paarse cirkel markeert de aansluiting. Beide resultaatlagen tonen het totale debiet bij het kunstwerk. Open de kaarttip om het externe aandeel en de opgeslagen herkomst te zien. Bij deels bekende doorvoer staat er ‘minstens’.

Zoek een verdeelgroep aan de goudgele ruit met naam. In de legenda staan per scenario de groene aanvoer en de oranje afvoer, met het totale debiet en de hoeveelheid per aansluiting.

Open **Invoer voor waterverdeling → Inlaten, doorlaten en uitlaten** om de ingevoerde waarden te bekijken.

De vaste vlakken staan onder **01 Afwateringseenheden**. Zet **04 Signaalkaart** aan om de BGT-duikers uit de basiscontrole te bekijken, als die controle is uitgevoerd.

| Bestand en laag | Inhoud |
| --- | --- |
| `afvoerkaart.gpkg` · `debieten` | `q_lokaal_m3s` is de lokale bijdrage, `q_m3s` het debiet inclusief bovenstroomse aanvoer. Bij `status = ondergrens` toont `q_m3s` de bijdrage die Waterlagen al aan het segment kan toewijzen. Extra aanvoer is mogelijk. Een lege waarde betekent dat het debiet nog geheel onbekend is. Een berekende nul is 0. |
| `controle.gpkg` · `verdeelpunten` en `verdeeltakken` | Bronwaarde, eenheid, gekozen seizoen en koppelreden. Bij een eenduidige splitsing toont de kaart de gevonden lijnen en hun bronpercentage of berekend restant. Anders blijft de bronlocatie beschikbaar voor controle. |
| `controle.gpkg` · `lussen`, `meldingen` en `omwegen` | Lussegmenten, meldingen en beoordeelde omwegen bij inlaten. Bij een samenkomst noemt de melding de onzekere aanvoertak en de ondergrens in m³/s. |
| `controle.gpkg` · `onverdeelde_afvoer` | Segmenten met een positief onverdeeld debiet, met het bekende restant in m³/s, de reden en de gekoppelde kunstwerkcode indien bekend. |
| `controle.gpkg` · `waterbalans` en `balansposten` | Lokale afvoer, externe aanvoer uit rijkswater, RWZI’s en pompen, afvoer via opgegeven uitlaten, afvoer naar eindknopen met onbekende bestemming, onverdeelde of onzekere bijdragen, restant voor inlaten, rekenkundig verschil en hectares zonder bronterm. |

Zie [Stationaire afvoerkaart berekenen](../produceren/afwateringseenheden.md#stationaire-afvoerkaart-berekenen) voor Runmaker, de terminal en de invoerformaten.

Bij een ongeregelde lus met meerdere uitgangen krijgt elke doorgaande route of opgegeven uitlaat een gelijk deel. Takken die vóór de volgende splitsing of regeling samenkomen tellen één keer. De bijdrage volgt per route het kortste open pad in meters. Even korte paden delen het water. Is er een doorgaande route, dan krijgt een tak zonder bekende bestemming geen bijdrage uit de lus. De lokale afvoer op die tak blijft meetellen. Controleer het eindpunt in QGIS onder **Onverdeelde afvoer en onbekende bestemming**.
