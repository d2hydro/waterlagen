---
editorial_status: ai
---

# Gebied en opties kiezen in de terminal

Kies in een productiezip de omgeving van het product. Voor afwateringseenheden kun je [een PowerShell-script met de bijbehorende TOML exporteren](afwateringseenheden.md#uitvoeren-buiten-de-runmaker).

```console
pixi run --locked --environment wswo dem --area alkmaar_centrum --run-id proef --datastore profiel.datastore --output-root resultaten --ahn-version latest --workers 1
pixi run --locked --environment afwateringseenheden afwateringseenheden --area alkmaar_centrum --run-id proef --datastore profiel.datastore --output-root resultaten --workers 1
```

De uitvoer staat onder `resultaten/<laag>/alkmaar_centrum/proef/`, met `productie.log` en `run.json`. Voeg bij een bestaande run expliciet `--resume` of `--overwrite` toe. Open de resulterende rasters en GeoPackages in QGIS.

### Eigen HyDAMO gebruiken

Geef bij Afwateringseenheden een eigen GeoPackage op met `--eigen-hydamo` en kies één waterschap met `--waterbeheercode`. Waterlagen kan dan een korte `nen3610id` die gelijk is aan `code` aanvullen met de waterbeheercode en laagnaam. Bij herhaalde codes onderscheidt Waterlagen de objecten met hun bron-FID. De uitlevering zelf blijft intact.

## Gebieden

Gebruik bijvoorbeeld `--area nederland`, `--waterbeheercode 38` (Aa en Maas) of een eigen rechthoek. De selectie omvat volledige tegelkernen of CBS-buurten. Ook een klein gebied kan landelijke bronbestanden vereisen.

??? info "Omvang van de voorbeeldgebieden"

    | Product | `alkmaar` | `alkmaar_centrum` |
    | --- | --- | --- |
    | Functioneel landgebruik en DEM | 4 tegels van 5 × 5 km | 1 tegel van 5 × 5 km |
    | Afwateringseenheden | 2 tegels van 10 × 10 km | 1 tegel van 10 × 10 km |

    De buffers komen daar nog bij. Eén landgebruik-/DEM-tegel bevat bij 0,5 m
    resolutie al 100 miljoen cellen. Deze selectie verkleint dus de gebiedsbewerking,
    maar is geen garantie voor een snelle proefrun of kleine downloads. Landelijke
    bronbestanden blijven nodig. Bij inwoners en auto's gebeurt ook de gedeelde
    voorbereiding van BAG en CBS landelijk; daarna worden de volledige CBS-buurten
    geselecteerd die het voorbeeldgebied raken.

### Eigen rechthoekig gebied

`--bounds xmin ymin xmax ymax` selecteert overlappende tegels of buurten in het project-CRS (standaard RD, EPSG:28992). Gebruik een punt voor decimalen.

## Opties

??? info "Gedeelde opdrachtregelopties"

    | Optie | Gedrag |
    | --- | --- |
    | `--area GEBIED` | Kies Nederland, een vast voorbeeldgebied of een waterschap. Standaard Nederland. |
    | `--waterbeheercode CODE` | Kies een waterschap, bijvoorbeeld `--waterbeheercode 38` voor Aa en Maas. |
    | `--bounds XMIN YMIN XMAX YMAX` | Kies een eigen rechthoek in het project-CRS. |
    | `--data-dir PAD` | Bronmap en productiemap onder `PAD/source_data` en `PAD/processed_data`. |
    | `--output-root PAD` | Productiemap, ook voor automatisch geproduceerde afhankelijkheden. |
    | `--datastore BESTAND` | Gebruik de bron- en resultaatpaden uit dit datastorebestand. |
    | `--ahn-download-dir PAD` | Kies voor deze run een andere AHN-downloadmap voor ontbrekende tegels bij een alleen-lezen bronmap. |
    | `--run-id NAAM` | Eigen runnaam; standaard een UTC-tijdstempel. |
    | `--resume` | Hervat de expliciet benoemde, compatibele run. |
    | `--overwrite` | Bereken de uitvoer van die compatibele run opnieuw. |
    | `--refresh-sources` | Vernieuw bronnen voor een nieuwe run; bouw afhankelijke broncaches opnieuw op wanneer de invoer wijzigt. |
    | `--offline` | Gebruik lokale bronnen; ontbrekende bronnen geven een fout zonder download. |
    | `--debug` | Neem diagnostische meldingen op in het productielog. |
    | `--workers AANTAL` | Maximaal aantal tegels dat tegelijk wordt berekend bij landgebruik, DEM en afwateringseenheden. Met `--workers 2` worden maximaal twee tegels parallel berekend; met `--workers 1` één tegel tegelijk. |
    | `--help` | Toon de beschikbare opties voor het gekozen commando. |

    `--refresh-sources` kan niet samen met `--resume`, `--overwrite` of `--offline`.
    Bronnen vernieuwen en uitvoer overschrijven zijn dus afzonderlijke handelingen.
    De opties van de opdracht hebben voorrang op `.datastore`, `.env` en
    omgevingsvariabelen. Er is geen aanvullende configuratiefile nodig.
    Zie [Opslag van gegevens](configuratie.md) voor bronpaden en runcompatibiliteit.
