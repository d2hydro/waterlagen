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

Een gesloten inlaat blokkeert de bijbehorende passage. Bij een gekoppelde inlaat met de functie Verdelen geldt het opgegeven seizoensdebiet op de kunstwerkpassage. Ook bij een samenkomst geldt een opgegeven debiet op de eenduidig gekoppelde kunstwerkpassage. Voor een percentage volgt Waterlagen bij een samenkomst alle aanvoertakken terug tot hun eerste splitsing. Is er één mogelijke splitsing en leidt één uitgaande tak naar het kunstwerk, dan geldt het percentage daar. Zijwater dat verderop instroomt, telt volledig mee bij het kunstwerk. Bij een tekort gaat de beschikbare afvoer door de inlaat. De overige open takken zonder eigen regel delen het restant gelijk. Een expliciete nul sluit de inlaat. Een percentage geldt bij de splitsing vóór het kunstwerk. Bij 90% gaat 90% naar de inlaattak en delen de overige open takken zonder eigen regel de resterende 10%. Eenduidige bronregels krijgen de status `toegepast`. In `verdeelpunten` staat bij `q_kunstwerk_m3s` de berekende doorvoer op het kunstwerk. Een parallelle omweg gaat alleen dicht als een opgeslagen keuze of de brongegevens dat voldoende onderbouwen. Expliciete doorlaten en uitlaten houden hun passage beschikbaar. Bij de functie Inlaten gaat het opgegeven seizoensdebiet door de gekoppelde kunstwerkpassage, begrensd op de beschikbare aanvoer. Een overschot zonder andere open tak staat als `onverdeeld` in de waterbalans. Een leeg winterveld krijgt daarbij 0 m³/s. Bij een doorlaat is een expliciete nul een opgegeven debiet. Een leeg seizoensveld laat de netwerkberekening de afvoer bepalen.

In een lus blijft het interne debiet onbekend. Bij één open uitgang krijgt die tak de nettoaanvoer uit lokale en bovenstroomse bronnen eenmaal door. Bij meerdere open uitgangen zonder verdeelregel krijgt elke uitgaande waterloop een gelijk deel van de nettoaanvoer. De aanname staat in `meldingen`. Bij een lokale kunstwerkregel die geen verdeling voor de hele lus vastlegt, blijft de nettoaanvoer apart in de waterbalans.

## Uitvoer

| Bestand en laag | Inhoud |
| --- | --- |
| `afvoerkaart.gpkg` · `debieten` | `q_lokaal_m3s` is de lokale bijdrage, `q_m3s` het debiet inclusief bovenstroomse aanvoer. Bij `status = ondergrens` toont `q_m3s` de bijdrage die Waterlagen al aan het segment kan toewijzen. Extra aanvoer is mogelijk. Een lege waarde betekent dat het debiet nog geheel onbekend is. Een berekende nul is 0. |
| `controle.gpkg` · `verdeelpunten` en `verdeeltakken` | Bronwaarde, eenheid, gekozen seizoen en koppelreden. Bij een eenduidige splitsing toont de kaart de gevonden lijnen en hun bronpercentage of berekend restant. Anders blijft de bronlocatie beschikbaar voor controle. |
| `controle.gpkg` · `lussen`, `meldingen` en `omwegen` | Lussegmenten, meldingen en beoordeelde omwegen bij inlaten. Bij een samenkomst noemt de melding de onzekere aanvoertak en de ondergrens in m³/s. |
| `controle.gpkg` · `onverdeelde_afvoer` | Segmenten met een positief onverdeeld debiet, met het bekende restant in m³/s, de reden en de gekoppelde kunstwerkcode indien bekend. |
| `controle.gpkg` · `waterbalans` en `balansposten` | Afvoer via opgegeven uitlaten, afvoer naar eindknopen met onbekende bestemming, onverdeelde of onzekere bijdragen, rekenkundig verschil en hectares zonder bronterm. |

Zie [Stationaire afvoerkaart berekenen](../produceren/afwateringseenheden.md#stationaire-afvoerkaart-berekenen) voor Runmaker, de terminal en de invoerformaten.

