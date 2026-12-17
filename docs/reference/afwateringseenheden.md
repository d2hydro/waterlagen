---
editorial_status: ai
---

# Afwateringseenheden in Python

Voor een volledige berekening gebruikt u de [productiefunctie voor afwateringseenheden](productie.md#afwateringseenheden). [Uitvoer bekijken in QGIS](../produceren/afwateringseenheden.md#controle-in-qgis).

## Een model lezen

Open `afwateringseenheden.gpkg` met `read_model` om het netwerk, de modeldekking en de herkomst te lezen. Lees de vlakken uit `afvoergebiedaanvoergebied`.

::: afwateringseenheden.model.read_model

## Zelf tegels berekenen

<a id="rekenbuffer-instellen"></a>
Met `calculate_afwateringseenheden_tiles` kiest u zelf de rekenbuffer (`tile_buffer_m`, standaard 2.000 m). Lever een voorbereid watersysteem en een terreinraster dat ook de buffer dekt. Zonder eigen terreinraster wordt de AHN4-index uit de datastore gebruikt. Met `clip_to_area=False` behoudt u de hele kerntegels, zoals bij een productierun.

Het [voorbeeldscript](bewerkte-lagen-produceren.md#afwateringseenheden) rekent
met zelf ingestelde tegels. Gebruik `afwateringseenheden.productie.main` om
bij een volledige productie ook de netwerk- en herkomstgegevens van het
zelfstandige model vast te leggen.

??? info "Tegelberekening · `calculate_afwateringseenheden_tiles`"

    ::: afwateringseenheden.calculate_afwateringseenheden_tiles

<a id="randfilter-en-aanvulling"></a>

??? info "Hoe wordt een gat tussen tegels aangevuld?"

    Bij een gat krijgt de buurtegel met de grootste dekking voorrang. Bij gelijke dekking telt eerst de afstand tot de rekenrand en dan de tegel-ID. [Werking van het randfilter](../bewerkte-lagen/afwateringseenheden.md#tegels-buffers-en-samenvoegen).

<a id="duikervoorbereiding"></a>

??? info "Wanneer koppelt een duiker aan de primaire waterlopen?"

    `prepare_watersysteem` koppelt een duiker als beide uiteinden binnen de koppelafstand liggen (standaard 0,5 m) en de primaire waterlopen een aansluitende route langs de duiker vormen. [Waterlopen en duikers inbranden](../bewerkte-lagen/afwateringseenheden.md#waterlopen-en-duikers-inbranden).

<a id="parallelle-routes"></a>

??? info "Parallelle routes met kunstwerken instellen"

    Met `prepare_watersysteem(..., max_complex_routelengte=100.0)` stelt u de maximale lengte voor parallelle routes met kunstwerken in. Gebruik `0` om deze selectie uit te schakelen. [Werking en kaartcontrole](../produceren/afwateringseenheden-instellen.md#parallelle-routes-instellen).

## Signaalkaart opnieuw maken

Gebruik `write_duiker_signaalkaart(run_dir)` om de signaalkaart van een bestaande run te vernieuwen. [Signaalkaart beoordelen in QGIS](../produceren/afwateringseenheden-qgis.md#losse-basislagen-bekijken)

??? info "Signaalkaart · `write_duiker_signaalkaart`"

    ::: afwateringseenheden.write_duiker_signaalkaart

<span id="brandlagen-meegeven"></span>

??? info "Brandlagen meegeven"

    Maak een `BrandlagenConfig` en geef die als `brandlagen=` mee aan de productiefunctie.

    ```python
    from afwateringseenheden import Brandlaag, BrandlagenConfig

    brandlagen = BrandlagenConfig((Brandlaag(bron="bgt_duikers", brandwaarde=-2),))
    ```

## Afwateringsdeelgebieden

```python
from pathlib import Path

from afwateringseenheden.subareas import calculate_subareas

deelgebieden = calculate_subareas(Path("afwateringseenheden.gpkg"))
```

::: afwateringseenheden.subareas.calculate_subareas

## Bovenstrooms afvoergebied

Gebruik `calculate_area_set` met het zelfstandige model, de doelbron en het
scenario. De functie geeft het pad naar het GeoPackage van de set terug.

```python
from pathlib import Path

from afwateringseenheden.area_sets import calculate_area_set

afvoergebied = calculate_area_set(
    Path("afwateringseenheden.gpkg"), "alle-stuwen", "alles_open", "alle_stuwen-alles_open"
)
```

::: afwateringseenheden.area_sets.calculate_area_set

Gebruik voor een historische rasteranalyse `upstream.analyze` met de volledige
runmap. Zonder gekozen scenario of eigen classificatiebestand worden de in de
run opgeslagen inlaten en doorlaten toegepast. Zet `inherit_classifications=False`
om de opgeslagen classificaties over te slaan.

## Stationaire afvoer

Bereken debieten met `analyse_discharge` en publiceer het resultaat met
`write_stationary_discharge`. Geef het zelfstandige model en de gekozen
belasting op in `DischargeOptions`.

```python
from pathlib import Path

from afwateringseenheden.discharge_cli import (
    DischargeOptions,
    analyse_discharge,
    write_stationary_discharge,
)

resultaat = analyse_discharge(
    DischargeOptions(Path("afwateringseenheden.gpkg"), constant=8.64)
)
write_stationary_discharge(resultaat, confirmed=True)
```

Bekijk eventuele `resultaat.warnings` vóór u de publicatie bevestigt.

::: afwateringseenheden.discharge_cli.analyse_discharge

::: afwateringseenheden.discharge_cli.write_stationary_discharge
