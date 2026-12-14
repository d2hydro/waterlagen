# AHN-01 — GTI, VRT en downloadparallelisatie

GTI is de voorkeurskandidaat op landelijke schaal. In de landelijke simulatie daalde de gebouwrekentijd voor 485 Dordtse panden van 212,49 naar 13,38 s. Met alleen de 400 regionale tegels rekende VRT sneller. Vier downloadworkers haalden op 13 december 2026 de hoogste gemeten doorvoer.

Een GTI met rechtstreeks gekoppelde AHN-tegels kan de hoogtewaarden wijzigen door het verschil tussen de samengestelde RD/NAP-bron-CRS (EPSG:7415) en de project-CRS (EPSG:28992). Op proefblad `AHN5_M_100000_425000` verschilden 2.826.961 van de 4.000.000 pixels. Met `vrt://…?a_srs=EPSG:28992` houdt GTI hetzelfde horizontale grid en dezelfde opgeslagen NAP-hoogtes als de VRT. [GDAL GTI](https://gdal.org/en/stable/drivers/raster/gti.html)

## Selectie en downloads

RD-bereik `(100000, 421000, 120000, 441000)`, DTM 0,5 m. De nieuwste publicatie per vierkante kilometer geeft 200 AHN5- en 200 AHN6-bladen. De ETags van de twee actuele lijsten kwamen op 13 december overeen met de bewaarde stand van 30 november 2026. SHA256 van de gegenereerde bladlijst `bladen.csv` is `cd70b7a8ce833320e6f29d360971a8c13d08f57293622cbe6232a111adeed499`. [AHN-bronlaag](../docs/bronlagen/ahn.md)

| Workers | AHN5 + AHN6 | Tijd (s) | MiB/s | Piek-RSS (MiB) | Fouten |
|---:|---:|---:|---:|---:|---:|
| 4 | 24 + 24 | 27,28 | 13,65 | 491,6 | 0 |
| 8 | 24 + 24 | 28,37 | 13,49 | 509,0 | 0 |
| 16 | 24 + 24 | 28,09 | 13,41 | 544,0 | 0 |
| 4, aanvulling | 128 + 128 | 136,36 | 15,53 | 519,6 | 0 |

De doorvoer deelt ontvangen bytes door de verstreken tijd voor ophalen, omzetten naar Int16 met schaal 0,01 m, overviews maken en valideren. De steekproeven gebruiken verschillende bladen, evenveel per generatie. Het advies kiest het laagste worker-aantal dat 95% van de hoogste gemeten doorvoer haalt. Verdere opschaling tot 32 was bij dit plateau niet nodig. Overbelasting en terugschakelen zijn offline getoetst met HTTP 429 en `Retry-After`.

De eerste uitvoering haalde in 220,11 s 3,407 GB op uit de Dataroom. De actieve `.datastore` bewaart de 400 omgezette tegels (920 MB) onder `source_data/ahn/ahn{generatie}/dtm_05/km/`. Een tweede online uitvoering hergebruikte alle 400 tegels met nul downloads.

## Mozaïekproef

De regionale VRT gebruikt de huidige productiecode, inclusief de afzonderlijke generatie-VRT. De GTI is één GeoPackage met ruimtelijke index, vaste bandmetadata en generatie per blad. Beide gebruiken dezelfde gevalideerde kilometertegels. De landelijke proef simuleert 37.992 gepubliceerde locaties met bladgrenzen en lokale paden en leest alleen binnen de echte regionale dekking. De landelijke VRT bevat per blad de bronverwijzing en de lees- en plaatsingsvensters. De volledige landelijke VRT-opbouwtijd en bijbehorende opslag blijven onbekend zonder alle bronbestanden.

De leesproef gebruikt 115 kleine vensters van 16 × 16 m, plus rekenvensters van 2 × 2 en 5 × 5 km op volle resolutie. De gebouwproef roept `calculate_building_elevations` met de standaard `DemConfig` aan op complete BAG-panden met buurcontext. De stad gebruikt RD-bereik `(104500, 425000, 105000, 425500)` en het landelijk gebied `(115000, 434000, 117000, 436000)`. De proef begint met een gerasteriseerde gebouwselectie en vergelijkt de hoogte, zoekafstand en het aantal donorcellen. De voorbereiding van landgebruik valt buiten de tijdmeting. [BAG-bronlaag](../docs/bronlagen/bag.md)

De metingen gebruiken lokale opslag op Windows 11 met 32 logische cores en 31,3 GiB RAM. De Pixi-projectruntime draaide Python 3.13.8, GDAL 3.12.1 en Rasterio 1.5.0. Er was geen gedeelde opslag beschikbaar voor een vergelijkbare meting. De geheugenmeting is het piek-RSS van het benchmarkproces, elke 20 ms bemonsterd. De leesmetingen gebruiken één GDAL-thread en een rastercache van 128 MiB. De bestandscache van het besturingssysteem blijft actief.

Voor elk `boundless=True`-venster maakt Rasterio een tijdelijke VRT die het mozaïek als bron opent. Dat geldt ook voor vensters ruim binnen het proefgebied. De kleine vensters en de gebouwproef gebruiken deze route. De grote leesvensters worden rechtstreeks uit het geopende mozaïek gelezen. [Rasterio-leescode](https://github.com/rasterio/rasterio/blob/1.5.0/rasterio/_io.pyx) · [Rasterio VRT-opbouw](https://github.com/rasterio/rasterio/blob/1.5.0/rasterio/vrt.py)

### Meetresultaten

Mediane verstreken tijd in seconden over drie rondes. De landelijke kolommen gebruiken een gesimuleerde index met echte reads binnen het proefgebied.

| Bewerking | Regionale VRT | Regionale GTI | Landelijke VRT | Landelijke GTI |
|---|---:|---:|---:|---:|
| Opbouw | 3,46 | 0,10 | 0,89 voor simulatie-XML | 1,12 voor index uit metadata |
| Openen | 0,004 | 0,007 | 0,354 | 0,009 |
| Kleine vensters | 1,15 | 3,07 | 51,68 | 3,46 |
| Grote vensters | 1,08 | 1,93 | 1,62 | 2,00 |
| HydroDEM, stad (485 panden) | 4,80 | 11,14 | 212,49 | 13,38 |
| HydroDEM, land (70 panden) | 0,74 | 1,67 | 27,00 | 1,76 |
| Hoogste piek-RSS bij de leesproeven (MiB) | 949 | 974 | 994 | 972 |

De regionale gebouwproef en grote vensters pleiten voor VRT bij een kleine index. Op landelijke schaal blijft de tijd per klein GTI-venster vergelijkbaar met de regionale proef. Bij VRT stijgt juist de tijd van de kleine vensters en de gebouwberekening sterk. Het ruimtelijk geïndexeerde GeoPackage vermijdt die stijging zonder de brontegels samen te voegen. De gemeten piek-RSS kwam bij alle vier indexen voor tijdens de grote vensters. [Metingen per ronde](ahn-01-meting.json)

Alle vier varianten gaven dezelfde gebouwhoogtes, zoekafstanden en donoraantallen. De volledige regionale vergelijking met de GeoTIFF-bronnen telde 1.215.487.961 geldige en 384.512.039 interne NoData-cellen, zonder verschillen in opgeslagen rasterwaarden, geldigheid of herkomst. Het rastergrid, Int16-codering, schaal 0,01 m, offset 0 en NoData `-32768` kwamen overeen. Een opzettelijk ontbrekend binnenblad bleef gemaskeerd in beide mozaïeken.

Afwateringseenheden heeft een aparte dekkingscontrole nodig op basis van de bladselectie voor het volledige rekengebied inclusief buffer. Die controle valt onder [#154](https://github.com/d2hydro/waterlagen/issues/154).

| Indexopslag boven op de tegels | VRT | GTI |
|---|---:|---:|
| Regionaal | 185 kB hoogte + 205 kB herkomst | 238 kB |
| Landelijke simulatie | 11,75 MB voor hoogte | 13,50 MB inclusief herkomst per blad |

## Reproductie

```powershell
pixi run --locked python -m scripts.benchmark_ahn --output dev-workdocs/reviews/ahn-01/meting --allow-32
pixi run --locked python -m scripts.benchmark_ahn --output dev-workdocs/reviews/ahn-01/hergebruik --download-only
pixi run --locked pytest tests/test_benchmark_ahn.py
```

De taak gebruikt de actieve `.datastore` en vereist `M_TO_CM=true` en `CRS=EPSG:28992`. Een eerste uitvoering haalt ontbrekende AHN-tegels en twee kleine BAG-uitsneden op. Met `--offline` gebruikt de taak de bestaande tegels en de BAG-uitsneden in de opgegeven uitvoermap. `benchmark.json` bevat de timing en controles. `download-meting.json` bewaart een uitgevoerde downloadmeting ook na een tweede run zonder downloads.
