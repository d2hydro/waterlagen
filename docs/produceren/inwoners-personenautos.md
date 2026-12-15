---
editorial_status: ai
---

# Inwoners en personenauto’s produceren

Kies **Inwoners** of **Auto's** in de [Run Maker](index.md). Ook voor een klein gebied worden landelijke BAG- en CBS-gegevens voorbereid. Beide kaarten gebruiken dezelfde voorbereiding.

1. Kies het gebied en vul de runnaam in.
2. Klik op **Opslaan en starten**.

Het gebied selecteert volledige CBS-buurten. Punten uit die buurten kunnen buiten de gebiedsgrens liggen.

## Uitvoer

De resultaten staan in `processed_data/<product>/<gebied>/<run-id>/`:

- `inwoners.gpkg` en `inwoners.parquet` bevatten `inwoners_obv_huishoudens` en
  `inwoners_obv_woonvbo`. Zie [Inwoners](../bewerkte-lagen/inwoners.md).
- `autos.gpkg` en `autos.parquet` bevatten `personenautos`.
  Zie [Auto's](../bewerkte-lagen/autos.md).

De productiemap bevat ook `productie.log` en `run.json`.
Voor regionale producties bevat `input/` de geselecteerde volledige buurtcontext.

[De uitkomsten per buurt vergelijken met CBS-totalen](kwaliteit.md#cbs-buurttotalen-vergelijken){ .md-button }

??? info "Uitvoeren via de terminal of Python"

    Installeer voor zelfstandig gebruik `waterlagen` en `wswo-lagen` in een GIS-omgeving. Afwateringseenheden en PCRaster zijn niet nodig. Beide CLI's gebruiken hetzelfde datastoreprofiel en dezelfde BAG- en CBS-broncache:

    ```console
    inwoners --datastore team.datastore --area alkmaar_centrum --run-id proef
    autos --datastore team.datastore --area alkmaar_centrum --run-id proef
    ```

    De Python-ingangen zijn `wswo_lagen.inwoners.productie.main` en `wswo_lagen.autos.productie.main`. De Pixi-taken `pixi run inwoners` en `pixi run autos` gebruiken dezelfde CLI's. Bestaande datastoreprofielen, broncache en resultaten blijven bruikbaar. De gedeelde VBO-buurtvoorbereiding staat onder `processed_data/vbo_buurt/`. Hervatten van producties van vóór de overstap is niet gegarandeerd: kies zo nodig een nieuwe run-ID.
