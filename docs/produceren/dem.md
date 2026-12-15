---
editorial_status: ai
---

# DEM produceren

<span id="starten"></span>

1. Kies **DEM (hoogte)** in de [Runmaker](index.md).
2. Kies het gebied en selecteer onder **Laagopties** de hoogtebron en zo nodig een landgebruikrun.
3. Vul de runnaam in en kies **Opslaan en starten**.

Het DEM gebruikt volledige tegels en kan buiten de gekozen gebiedsgrens doorlopen.

## Resultaten openen

Open `dem_float.tif` in QGIS voor hoogtes in meters boven NAP. Het raster staat onder `processed_data/dem/<gebied>/<run-id>/`.

<span id="landgebruik-vinden-of-produceren"></span>
<span id="hoogtebron"></span>
<span id="instellingen-en-workers"></span>

[Hoogtebron, landgebruik en rekeninstellingen kiezen](dem-bronnen.md)

<span id="hoogtelegenda-in-qgis"></span>
<span id="integer--en-floatuitvoer"></span>
<span id="controleren-en-hervatten"></span>
<span id="tijdelijk-vergrendelde-uitvoerbestanden"></span>

[Ontbrekende hoogtes controleren en een run hervatten](dem-controleren.md)
