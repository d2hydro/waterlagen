---
editorial_status: ai
---

# Overstappen naar de productpackages

## Bestaande projectmap behouden

1. Rond lopende producties af met de oorspronkelijke versie. Bewaar die installatie voor het hervatten van oude runs.
2. Download bij [Installatie](installatie.md) een productzip en pak deze uit in een **nieuwe map**. Gebruikers van `waterlagen-productie.zip` kiezen eenmalig handmatig WSWO of Afwateringseenheden; de oude updater kiest geen product voor u.
3. Kopieer uw `.datastore` en eventuele eigen profielbestanden. Zet relatieve bron- en resultaatpaden zo nodig om naar absolute paden naar de bestaande gegevensmap. Kopieer alleen toepasselijke instellingen uit `.env`.
4. Open het profiel in de nieuwe Runmaker. De bestaande `source_data`-broncache en `processed_data`-resultaten blijven staan; opnieuw downloaden is niet nodig. Kies voor een nieuwe productie een nieuwe run-ID.

??? info "Oude runs blijven gebruiken"

    Bestaande rasters, GeoPackages en QGIS-projecten blijven inspecteerbaar. Runmanifesten worden niet automatisch geconverteerd. Hervatten van producties van vóór de overstap is niet gegarandeerd. Bewaar de oude omgeving of maak een nieuwe run. Een voltooide oude afwateringsbasisrun kan als analyse-invoer worden geopend wanneer de benodigde bestanden en koppelingen aanwezig zijn; maak bij incompatibiliteit een nieuwe basisrun.

<span id="python-en-cli-aanpassen"></span>

??? info "Python-imports en CLI aanpassen"

    `import waterlagen` en `waterlagen.datastore.DataStore` blijven beschikbaar voor brondata en opslag. Productimports verhuizen:

    | Eerdere import | Nieuwe import |
    | --- | --- |
    | `waterlagen.functioneel_landgebruik` | `wswo_lagen.functioneel_landgebruik` |
    | `waterlagen.dem` | `wswo_lagen.dem` |
    | `waterlagen.inwoners` | `wswo_lagen.inwoners` |
    | `waterlagen.autos` | `wswo_lagen.autos` |
    | `waterlagen.vbo_buurt` | `wswo_lagen.vbo_buurt` |
    | `waterlagen.afwateringseenheden` | `afwateringseenheden` |

    Installeer voor zelfstandig Python-gebruik `waterlagen` met het gewenste productpackage: `wswo-lagen` of `afwateringseenheden`. Gebruik een GIS-omgeving met GDAL; Afwateringseenheden vereist ook PCRaster. De productzip levert daarvoor een geteste Pixi-omgeving. De CLI’s heten `functioneel_landgebruik`, `dem`, `inwoners`, `autos`, `afwateringseenheden` en `bovenstrooms`. Gebruik in de zips steeds de expliciete productomgeving; complete voorbeelden staan bij [Produceren via de terminal](cli.md).

    De productierevisie identificeert de complete levering. Het manifest koppelt die revisie aan beide productzips, elk met een eigen geteste combinatie van productversie, Waterlagen-versie en lock. Iedere nieuwe run bewaart de geïnstalleerde producent- en brondata-versies. Zie voor beheer, credits en rechten [#131](https://github.com/d2hydro/waterlagen/issues/131) en voor productleveringen en packageoverdracht [Releases en overdracht](../bijdragen/releases.md).
