---
editorial_status: human
---

# Digitaal Hoogtemodel

## Doel

Dit hoogtemodel voor de nieuwe WaterSchadeSchatter combineert een terreinmodel (standaard AHN) met één geschat vloerpeil per pand. Het is bedoeld voor berekeningen van overstroming op het maaiveld. De gebouwcellen zijn gedefinieerd in het bronnenraster van
[functioneel landgebruik](functioneel-landgebruik.md). Bij een [eigen DTM-VRT](../produceren/dem.md#hoogtebron) komen de maaiveldhoogtes en de hoogtes voor de vloerpeilschatting uit uw eigen raster.

<span id="zelf-produceren"></span>

[Dit hoogtemodel maken](../produceren/dem.md){ .md-button .md-button--primary }
[API-referentie](../reference/dem.md){ .meerlink }

## Uitvoer

Het HydroDEM bevat bij standaardinvoer gehele getallen met schaalfactor 0,01 en
eenheid m. Een opgeslagen waarde van 123 betekent 1,23 meter boven NAP.
EPSG:7415 legt RD en NAP vast. De floatversie bevat dezelfde hoogtes direct in
meters, met schaalfactor 1.

??? info "Bestanden en broncodes bij het hoogtemodel"

    Een volledige productie bevat:

    - dem.vrt en dem.tif (COG): hoogtemodel, bij standaardinvoer als Int16.
    - dem_float.tif (COG): dezelfde hoogtes als Float32.
    - dem_bron en ahn_bron, beide als VRT en COG: herkomst van de hoogtes, respectievelijk na en vóór toevoeging van gebouwhoogtes. Codes: 0 = ontbrekend, 1 = oorspronkelijke terreinhoogte, 2 = gebouwhoogte (alleen dem_bron), 3 = interpolatie.
    - nodata.gpkg, laag nodata: ontbrekende gebouwhoogtes en gaten in het terreinmodel.
    - gebouwhoogten.gpkg: berekende hoogtes per gebouw.
    - tiles.gpkg: tegelkernen van het productiegebied.
    Per tegel staan in `tiles/<xmin_ymin_xmax_ymax>/` de rasters ahn_aangevuld.tif, ahn_bron.tif, gebouwhoogten.tif en dem_bron.tif, plus nodata.gpkg, status.json en workflow.log.

    nodata.gpkg vermeldt per plek de bron, categorie en reden waarom een hoogte ontbreekt. Bij gebouwen worden ook de BAG-identificatie, zoekafstand en het aantal gebruikte terreincellen vastgelegd. Gebouwen staan eenmaal met hun volledige vorm in het bestand en kunnen buiten het uitvoergebied uitsteken. Gaten in het terreinmodel volgen de rastercellen.

    dem_coverage.json bevat de aantallen resterende lege cellen na het combineren van terrein- en gebouwhoogtes, uitgesplitst naar buiten het landgebied, water binnen het landgebied en overig landgebied. Ook als er gaten overblijven, worden de uitvoerbestanden aangemaakt.

## Aandachtspunten en beperkingen

Het vloerpeil is een schatting uit het omliggende terrein. Elk pand krijgt één hoogte. Geïnterpoleerde terreinhoogtes kunnen lokale verschillen missen. Ook bij centimeteropslag blijft de meetnauwkeurigheid gelijk.

Gaten kunnen overblijven. Waar een vloerpeil ontbreekt, kan wel een terreinhoogte staan. Bekijk `nodata.gpkg`, `ahn_bron` en `dem_bron`.

## Werkwijze

Ontbrekende terreinhoogtes worden per tegel aangevuld met hoogtes uit het gekozen terreinmodel, ook van buiten de tegelgrens. Op gebouwcellen krijgt het geschatte vloerpeil voorrang als het kon worden bepaald.

Bij **Nieuwste beschikbare AHN** wordt voor elk benodigd vierkant van 1 × 1 km één bronblad gekozen: AHN6, anders AHN5, anders AHN4.

<span id="ahn-interpoleren"></span>

??? info "Ontbrekende terreinhoogtes aanvullen"

    Ontbrekende terreinhoogtes worden geschat op basis van omliggende, oorspronkelijke terreinhoogtes met inverse-distance-weighting. De maximale zoekafstand is instelbaar en bedraagt standaard 250 meter. Zonder bruikbare hoogtes binnen die afstand blijft een gat open. Eerder geschatte hoogtes worden niet gebruikt om andere gaten te vullen.

    Bestaande terreinhoogtes blijven behouden. Het aanvullen gebeurt los van de berekening van gebouwhoogtes en kan ook buiten het landgebied plaatsvinden. Daarna krijgen de gebouwhoogtes voorrang op de plekken die als gebouw zijn aangemerkt.
    AHN-tegels kunnen ook afzonderlijk worden aangevuld en opgeslagen, zonder de rest van het hoogtemodel te produceren. Daarbij kan worden aangegeven waar gaten mogen worden gevuld. Dezelfde maximale zoekafstand blijft gelden.

<span id="pandhoogtes-bepalen"></span>

??? info "Vloerpeil schatten per pand"

    Alleen rastercellen waarvoor BAG de bron is in het functionele landgebruik, tellen mee als gebouw. Aangrenzende panden blijven afzonderlijk herkenbaar, ook als hun gebruik onbekend is.

    De gebouwhoogte wordt afgeleid uit de oorspronkelijke terreinhoogtes rondom het volledige pand, ook als dat over een tegelgrens ligt. Hoogtes binnen het pand of buurpanden tellen niet mee. De zoekafstand begint bij 1 meter en wordt zo nodig in stappen van 1 meter vergroot tot maximaal 5 meter.

    Voor bruikbare hoogtes wordt het 75e percentiel bepaald. Hierbij wordt standaard 0,05 m (5 cm) opgeteld als schatting van het vloerpeil boven maaiveld. Deze toeslag is instelbaar (0 = geen toeslag) en geldt alleen voor succesvol geschatte gebouwhoogtes.

    De hoogte, BAG-identificatie, zoekafstand en het aantal donors (gebruikte terreinhoogtes) worden bewaard in `gebouwhoogten.gpkg`.

<span id="bronnen"></span>

??? info "Broncode per rastercel"

    - Bij gebruik van AHN geeft `ahn_versie` de AHN-versie van de bronhoogte (4, 5 of 6). Code 0 betekent geen bronhoogte.
    - `ahn_bron` geeft per rastercel aan waar de terreinhoogte vandaan komt: het gekozen terreinmodel (1), inverse-distance-interpolatie (3) of ontbrekend (0).
    - `dem_bron` geeft de herkomst van de hoogte in het uiteindelijke hoogtemodel. Daarin krijgen cellen met een geslaagde gebouwhoogte code 2. De overige cellen behouden de code uit ahn_bron.

<span id="ontbrekende-hoogtes-nodata"></span>

??? info "Ontbrekende hoogtes verklaren"

    Per tegel wordt vastgelegd waar geen hoogte kon worden bepaald. Deze plekken worden samengevoegd in `nodata.gpkg`, met drie categorieën:
    - **AHN bij water**: ontbrekende terreinhoogtes die na het aanvullen overblijven op plekken die in het functionele landgebruik als water zijn ingedeeld.
    - **AHN bij overig landgebruik**: dezelfde ontbrekende terreinhoogtes, maar buiten de als water ingedeelde plekken.
    - **Gebouwen**: panden waarvoor binnen de maximale zoekafstand geen bruikbare terreinhoogtes zijn gevonden om een gebouwhoogte te bepalen.

    **Let op (!)**: Een melding betekent niet altijd dat het uiteindelijke hoogtemodel daar leeg is. Een ontbrekende terreinhoogte kan alsnog worden bedekt door een gebouwhoogte. En ook; waar geen pandhoogte bepaald kan worden kunnen deze cellen alsnog opgevuld zijn door terrein-interpolatie.

<span id="samenvoegen-tegels"></span>

??? info "Tegels samenvoegen"

    De berekende tegels worden met een [VRT-bestand](https://gdal.org/en/stable/drivers/raster/vrt.html) samengebracht tot één tegel mozaïek. Bewaar de tegelrasters zolang u het VRT gebruikt. Dit mozaïek wordt vervolgens opnieuw opgeslagen als één Cloud Optimized GeoTIFF (COG), met gehele getallen en een schaalfactor (scale) van 0.01 voor de hoogte. De toepassing van scale wordt ondersteund door GDAL en daarmee doorgaans ook door software die GDAL gebruikt, zoals QGIS en Rasterio (Python). Of de schaalfactor automatisch wordt toegepast bij het uitlezen of verwerken van rasterwaarden, verschilt per toepassing.

    Daaruit wordt een tweede COG gemaakt waarin de hoogtes direct in meters als kommagetallen (floats) zijn opgeslagen. Beide bestanden bevatten dezelfde hoogtes; de floatversie voegt geen nauwkeurigheid toe.

## Bronlagen

Standaard levert het [AHN-DTM](../bronlagen/ahn.md) de terreinhoogtes in en rond de tegels. [Functioneel landgebruik](functioneel-landgebruik.md) levert het bronnenraster, de gebouw-ID’s en volledige pandvormen met hun [BAG-identificatie](../bronlagen/bag.md).
