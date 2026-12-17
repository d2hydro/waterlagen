---
editorial_status: ai
---

# Afwateringsdeelgebieden

Een afwateringsdeelgebied bundelt alle [afwateringseenheden](afwateringseenheden.md)
die via dezelfde eerstvolgende afwateringspunten afwateren. Zo zie je de lokale
bijdrage tussen opeenvolgende stuwen. Het [volledige afwateringsgebied](bovenstrooms-afvoergebied.md)
omvat ook de bovenstroomse deelgebieden die volgens het gekozen scenario bijdragen.

## Afbakening

De tekenrichting van de waterlopen bepaalt de afvoerrichting. De doorgangen
volgen **Alles open** op het zelfstandige model. De standaardregel voor
vispassages geldt ook hier. Seizoenswaarden en verdeelpercentages spelen geen rol.

Vanaf ieder gekozen punt loopt de afbakening op elke tak stroomopwaarts tot
het eerste andere gekozen punt. Ook de bijdrage vóór het eerste punt telt mee.
Een passeerbaar gemaal of een duiker vormt alleen een grens als het is gekozen.
Eenheden voorbij het laatste punt blijven beschikbaar in het model.

Bij een samenkomst worden de bijdragen samengevoegd. Takken die na een
splitsing weer samenkomen vóór het volgende punt horen bij hetzelfde gebied.
Bij een lus tellen alle bereikbare eerste punten mee.

## Gedeelde gebieden

Een bovenloop van 40 ha splitst zich naar A en B. Na de splitsing dragen nog
10 en 15 ha bij. De kaart bevat drie vlakken van samen 65 ha. Bij A hoort
50 ha en bij B 55 ha, ook bij een verdeling van 70/30. Tel voor het totaal
dus de unieke deelgebieden op.

## Uitvoer

Open `afwateringsdeelgebieden/afwateringsdeelgebieden.gpkg` voor de deelgebieden, punten en waterloopkoppelingen.

- `afwateringsdeelgebieden` bevat per `deelgebied_id` de `oppervlakte_ha` en de
  punt-ID's in `bovenstroomse_punten` en `benedenstroomse_punten`. Zonder vorig
  punt blijft het bovenstroomse veld leeg.
- `afwateringspunten` bevat de gekoppelde punten met `punt_id`, `code`, `type`,
  `bron`, `deelgebied_ids` en hun gezamenlijke `oppervlakte_ha`. De kaart gebruikt
  `aanvoersegmenten` om dezelfde knoop te herkennen in een volledige gebiedenset.
- `deelgebied_waterlopen` koppelt `segment_id` uit het waternetwerk aan `deelgebied_id`.

Bekijk `controle.gpkg` in dezelfde map. Gedeelde gebieden zijn informatief.
Overlap tussen deelgebieden wijst op een rekenfout. Controleer ook gesloten
lussen zonder bereikbaar punt en ongekoppelde, verschoven of dubbele punten.
Bij verschoven punten toont de controlelaag de oorspronkelijke locatie en
geven `gekozen_x` en `gekozen_y` de gebruikte knoop aan.

[Afwateringsdeelgebieden berekenen en selecteren](../produceren/afstroomgebieden.md#afwateringsdeelgebieden-berekenen)
