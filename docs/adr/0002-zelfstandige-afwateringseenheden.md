---
status: accepted
editorial_status: ai
---

# Afwateringseenheden als zelfstandig rekenmodel

Besloten op 14 december 2026. De basisberekening levert het zelfstandige model.
De vervolgberekeningen gebruiken dit model ook buiten de oorspronkelijke runmap.

Een collega moet met één bestand, `afwateringseenheden.gpkg`, afwateringsgebieden
en stationaire afvoeren kunnen berekenen. De gebruiker voegt per berekening
alleen de gewenste afwateringsdoelen, waterverdeling en belasting toe.
Zo blijft het model bruikbaar buiten de oorspronkelijke datastore.

## Wat de basisberekening vastlegt

De basisberekening brengt de gekoppelde lagen samen in `afwateringseenheden.gpkg`.

| Laag | Inhoud |
|---|---|
| `afvoergebiedaanvoergebied` | Volledige afwateringseenheden, gekoppeld aan een waterloopsegment via `segment_id`. |
| `hydroobject_segment` | Waterloopsegmenten met hun richting en unieke `segment_id` binnen het model. |
| `hydroobject_verbinding` | Verbindingen tussen `van_segment` en `naar_segment`, met type, bron-ID, code, naam en beheerder van gekoppelde kunstwerken. |
| `modeldekking` | Gebiedsgrens voor meldingen over beperkte dekking in vervolgberekeningen. |
| `vispassages` | Eenduidige routes met de gerichte ingangen, de betrokken netwerkverbindingen, de bron en de herkenningsgrond. |

De twee netwerklagen verhuizen uit `watersysteem.gpkg`. **Alle stuwen** gebruikt
de gekoppelde stuwen uit de verbindingen. Eén stuw met meerdere aanvoertakken
vormt één doel. Ongekoppelde kunstwerken komen bij de basisberekening in
`controle.gpkg`.

Voor inspectie blijven de onderliggende waterlopen in `watersysteem.gpkg`
beschikbaar als `hydroobject_primair`, `hydroobject_secundair` en
`hydroobject_secundair_niet_verbonden`. Ook `brandlagen.gpkg` en
`signaalkaart.gpkg` blijven afzonderlijke bestanden in de basisrunmap.
De vervolgberekeningen kunnen zonder deze bestanden worden uitgevoerd.

De tabel `metadata` bevat gebiedsnaam, run-ID, aanmaakdatum, softwareversie,
formaatversie, bronnen en bronversies, netwerkselectie, waterschappen en
rekeninstellingen zoals rasterresolutie en maximale segmentlengte.

De gebruiker geeft externe aanvoer per punt en scenario op met **m³/s extern**
in **Waterverdeling**. De berekening leidt geen externe aanvoer af uit de
nabijheid van rijkswateren of waterlopen van andere beheerders. Daarmee
vervalt de behoefte aan een laag `hydroobject_extern`.

De basisberekening herkent vispassages aan kunstwerkdelen in de BGT en
legt de bijbehorende netwerkverbindingen vast in `afwateringseenheden.gpkg`.
De nevenfunctie van een stuw in HyDAMO geeft alleen een controlepunt.
Bij twijfel blijft de route open en komt er een melding in `controle.gpkg`.

Eenduidig herkende vispassages blijven standaard in alle scenario’s dicht,
ook bij **Alles open**. Dit geldt voor zowel afwateringsgebieden als
stationaire afvoer. Vispassages krijgen geen aparte instellingen in
**Waterverdeling**. Neemt de gebruiker een vispassage daar expliciet als
punt op, dan gelden voor dat punt de gewone scenarioregels.

Vervolgberekeningen geven zonder de oorspronkelijke bronbestanden, `run.json`,
overige GeoPackages van de basisrun en tegelrasters hetzelfde resultaat.
Elke set levert `afwateringsgebieden/<setnaam>.gpkg`. Stationaire afvoer levert
per gekozen scenario `stationaire_afvoer/<scenario>.gpkg` met debieten en
controles. De Runmaker toont de geselecteerde resultaten in één QGIS-project.

## Waar het afwateringsgebied eindigt

De netwerkberekening werkt volledig met vectorgegevens. Een afwateringsgebied
bestaat uit volledige afwateringseenheden die volgens het gekozen scenario
naar het uitstroompunt kunnen afwateren. Voor stationaire afvoer blijft een
GeoTIFF mogelijk als ruimtelijk variërende belasting.

Bij een eigen doelpunt zoekt de berekening de dichtstbijzijnde waterloop
binnen 2 meter. Op die waterloop kiest ze het dichtstbijzijnde bestaande
knooppunt langs de lijn. Alle verbonden aanvoertakken tellen mee.
De uitvoer vermeldt de opgegeven locatie, het gekozen knooppunt en de afstand
ertussen. Punten buiten de zoekafstand en onduidelijke koppelingen staan in de
laag `controle` van `afwateringsgebieden/<setnaam>.gpkg`. De controles van de
basisberekening staan in het afzonderlijke `controle.gpkg`.

Een doel op 1 meter van een waterloop kan zo 180 meter langs die waterloop
verschuiven. De eerdere afbakening per rastercel kon een deel van een
afwateringseenheid meenemen, maar vereiste de oorspronkelijke tegelrasters.
Voor een precieze begrenzing geeft de gebruiker bij de basisberekening
**Extra afwateringsdoelen** op via een puntenlaag uit een GeoPackage.
Elk punt splitst alleen de dichtstbijzijnde primaire waterloop binnen 2 meter
op de geprojecteerde locatie. Dit verbindt geen afzonderlijke waterlopen.
Bij een onduidelijke of ontbrekende koppeling komt het punt in `controle.gpkg`.

## Toets op overdraagbaarheid

Bereken beide analyses met de volledige basisrun en herhaal ze met dezelfde
softwareversie en scenario-invoer op een andere machine. Geef daar uitsluitend
`afwateringseenheden.gpkg` mee als basis. Vergelijk de gekozen uitstroompunten,
de bijdragende segmenten, de gebiedsgrenzen en de debieten per segment.
Neem ook externe aanvoer mee. Toets een inlaat met een parallelle vispassage
die ontbreekt in **Waterverdeling**. Bij **Alles open** kan alleen de route
via de inlaat bijdragen. Bij **Inlaten dicht** zijn beide routes gesloten.
Neem daarna de vispassage expliciet op als doorlaat met een positieve
verdeling in **Winter**. Controleer dat beide berekeningen deze route
in **Winter** meenemen.
