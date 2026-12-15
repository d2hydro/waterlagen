---
editorial_status: ai
---

# Functioneel landgebruik produceren

1. Kies **Functioneel landgebruik** in de [Runmaker](index.md).
2. Kies het gebied en vul de runnaam in.
3. Kies **Opslaan en starten**. Open daarna `functioneel_landgebruik.tif` in QGIS.

Ook voor een klein gebied kan Waterlagen landelijke bronbestanden nodig hebben.

??? info "Een eigen BGT-bestand kiezen of buurpanden meenemen?"

    <span id="vooraf"></span>
    <span id="starten"></span>

    Een eigen BGT-GeoPackage moet de voorbereide wegdelen, ondersteunende wegdelen, begroeide en onbegroeide terreindelen en waterdelen met einddatumvelden bevatten. [BGT-vlakken voorbereiden](bgt-vlakken.md)

    Als twee BGT-wegdelen dezelfde cel raken, krijgt het wegdeel met de alfabetisch laatste lokale BGT-ID voorrang. Bij gelijke of ontbrekende ID’s geeft de hoogste landgebruikscode de doorslag. Een wegdeel met ID heeft voorrang op een wegdeel zonder ID. Kies een nieuwe runnaam om eerder gemaakte tegels met deze regel te berekenen.

    Met **Buurpanden meenemen tot (m)** neemt u ook panden buiten de tegel mee. Zo kan DEM die panden uitsluiten bij het zoeken naar maaiveld. Gebruik minstens de maximale zoekafstand rond een pand. Beide afstanden zijn standaard 5 m.

## Resultaten

Open `functioneel_landgebruik.tif` in QGIS. U vindt het raster in `data/processed_data/functioneel_landgebruik/<gebied>/<run-id>/`. Bewaar voor beide GeoTIFF's de gelijknamige `.qml` en `.tif.aux.xml`. De rasterattribuuttabel zit ook in elke GeoTIFF.

??? info "Tegelmozaïeken en gebouw-ID's openen"

    De runmap bevat ook drie tegelmozaïeken: `functioneel_landgebruik.gti.gpkg`, `functioneel_landgebruik_bronnen.gti.gpkg` en `functioneel_landgebruik_gebouw_ids.gti.gpkg`. Open ze in QGIS om de rekentegels als één raster te bekijken. De gebouw-ID's zijn alleen als mozaïek beschikbaar.

    De mozaïeken verwijzen naar de tegels in `tiles/`. Verplaats of kopieer daarom altijd de hele runmap. De `.tif`-bestanden hebben geen tegels nodig.

    Een afgeronde run van vóór deze mozaïeken bevat `.vrt`-bestanden. Bij hervatten krijgt zo'n run de drie mozaïeken erbij en blijven de VRT's en geldige tegels behouden. Een GeoTIFF zonder de juiste ingebedde rasterattribuuttabel wordt opnieuw verpakt.

    Meldt hervatten dat bij een tegel gebouwbestanden ontbreken? Verwijder dan die tegelmap uit `tiles/` en hervat opnieuw. Alleen die tegel wordt dan opnieuw berekend.

<span id="gaten-aanvullen-en-bronnenraster"></span>

## NoData controleren

- **Welke bron leverde deze cel?** Bekijk `functioneel_landgebruik_bronnen.tif`. De tabel toont de bron (`Source`) en of de klasse als donor mag dienen (`DonorAllowed`). Een cel zonder landgebruiksklasse kan wel een bron hebben, bijvoorbeeld BAG (`10`). Code `0` betekent dat er geen bron is. De JSON met broncodes staat ook in de runmap.
- **Waarom ontbreekt hier een klasse?** Open `nodata.gpkg` en lees `bron` en `reden`. De controle toont resterende gaten binnen het landgebied.
- **Hoeveel cellen ontbreken?** Bekijk de [kwaliteitscontrole van het eindraster](kwaliteit.md#rasterdekking).
- **Hoe is een klasse bepaald?** Zie [indeling, bronvolgorde en beperkingen](../bewerkte-lagen/functioneel-landgebruik.md).

<span id="bag-controleren-brongegevens-en-statusselectie"></span>
<span id="stap-6-controleren"></span>
<span id="meerdere-gemalen-in-een-pand-controleren"></span>
<span id="de-codetabel-aanpassen"></span>
<span id="bewerken-in-excel"></span>

## Eigen codes of een pand controleren

[Eigen codetabel gebruiken](landgebruik-codetabel.md){ .md-button }
[BAG-indeling per pand controleren](landgebruik-bagcontrole.md){ .md-button }

<span id="tijdelijk-vergrendelde-uitvoerbestanden"></span>

**Uitvoerbestand vergrendeld?** Sluit het bestand in QGIS en hervat met dezelfde runnaam en invoer.

??? info "Uitvoeren via de terminal of Python"

    Installeer voor zelfstandig gebruik `waterlagen` en `wswo-lagen` in een GIS-omgeving. Afwateringseenheden en PCRaster zijn niet nodig. Start bijvoorbeeld:

    ```bash
    functioneel_landgebruik --datastore team.datastore --area alkmaar_centrum --run-id proef
    ```

    De Python-ingang is `wswo_lagen.functioneel_landgebruik.productie.main`. Bestaande datastoreprofielen, broncache en uitvoermappen blijven bruikbaar. De Pixi-taak `pixi run functioneel_landgebruik` gebruikt dezelfde CLI.

    Bij een ingesteld BAG_FILE gebruikt Waterlagen de bestaande zoekindex of bouwt die op in source_data/bag_zoekindex/.
