# AHN-08 — Eén AHN-lezing per HydroDEM-tegel

De volledige HydroDEM-productie ging van 1.940 naar één AHN-lezing voor de stedelijke kern en van 151 naar één voor het buitengebied. De pandhoogten, zoekafstanden, donoraantallen, rastercellen, NoData en broncodes bleven gelijk. [#156](https://github.com/d2hydro/waterlagen/issues/156)

## Invoer en meetopzet

| Gebied | Kern in EPSG:28992 | AHN5 + AHN6 | BAG-panden |
| --- | --- | ---: | ---: |
| Stad | (101000, 422000, 111000, 432000) | 120 + 24 | 1.927 |
| Buitengebied | (109000, 430000, 119000, 440000) | 24 + 120 | 149 |

Elke kern is 10 × 10 km. Het gedeelde werkvenster telt 21.002 × 21.002 cellen op 0,5 m, inclusief 250 m buffer en één extra rastercel per kant. De vaste GTI gebruikt de 400 kilometerbladen uit de Dordrecht-selectie. De BAG-panden uit de AHN-01-uitsneden liggen in circa 1 km² van de stedelijke kern en circa 6 km² van de landelijke kern. Buiten de panden hebben de synthetische landgebruikrasters dezelfde code. Resultaten gelden voor deze twee workloads. [AHN-01](ahn-01.md)

Per meting start een nieuw Windows 11-proces met Python 3.13.8, GDAL 3.12.1, één tegelworker, één pandworker en 256 MiB GDAL-cache. De machine heeft 32 logische cores en 31,3 GiB RAM. De Windows-bestandscache blijft actief. Piek-RSS is de door Windows gerapporteerde `peak_wset` van het Python-proces, inclusief imports.

De meting voert `bouw_dem_tiles` op vaste invoer uit, inclusief verificatie, interpolatie, diagnostiek en publicatie van VRT, COG, RAT en Float32. Voorbereiding van invoer, downloads en Runmaker vallen buiten de meetgrens. Staptijden sluiten geneste metingen uit.

## Metingen

| Stap | Stad vóór | Stad na | Buitengebied vóór | Buitengebied na |
| --- | ---: | ---: | ---: | ---: |
| AHN lezen (s) | 43,08 | 3,80 | 6,85 | 3,19 |
| Pandhoogten en opslag (s) | 7,70 | 7,04 | 3,68 | 3,01 |
| Interpolatie (s) | 161,07 | 149,52 | 79,14 | 69,71 |
| Tegelrasters schrijven (s) | 10,48 | 10,58 | 10,91 | 10,58 |
| Diagnostiek (s) | 9,91 | 8,52 | 10,95 | 8,89 |
| Eindproducten schrijven (s) | 41,94 | 38,81 | 44,63 | 38,20 |
| Bron verifiëren (s) | 4,95 | 4,00 | 5,67 | 3,73 |
| Overige stappen (s) | 8,29 | 5,46 | 7,41 | 5,02 |
| **Totaal (s)** | **287,42** | **227,74** | **169,24** | **142,33** |
| **Piek-RSS (GiB)** | **8,86** | **8,86** | **8,86** | **8,85** |

Een eerdere nameting gaf ook één AHN-lezing per kern en totale tijden van 273,73 s en 185,93 s. De interpolatietijd varieerde tussen beide nametingen. De tabel gebruikt de nameting waarin de SHA-256 van de productiemodules is vastgelegd. De volledige metingen en vergelijkingshashes staan in het meetbestand. [Meetbestand](ahn-08-meting.json)

De twee nametingen in de tabel startten met lege uitvoermappen en gebruikten productiecode uit `17845927fc53713b93f301197dd14b3f5a13e9b5`. Het latere herstel van de broncontrole geldt voor diagnosebestanden bij hergebruik van tegels.

De gecombineerde fase houdt de gebruikelijke tegelbestanden en de pandbatch klaar voor vrijgave. In de stadsmeting nam die batch 729.088 bytes in beslag.

## Reproductie

Gebruik de Pixi-omgeving op Windows. Stel `$work` in op een eigen werkmap met ruimte voor beide producties. Geef de bestaande AHN-GTI door als `$ahn`. `$bag` wijst naar de map met `stad-bag.gpkg` en `land-bag.gpkg`. Gebruik dezelfde werkmap bij de nulmeting op `9daecf80d5f93d802f5d27771900756cfb330011` en de nameting, en dezelfde kopie van het meetscript vanuit beide checkouts. De meetopdrachten weigeren gewijzigde voorbereide invoer.

```powershell
$tool = (Resolve-Path benchmarks/benchmark_hydrodem.py).Path
pixi run --locked --no-install python $tool --work $work prepare --ahn $ahn --bag $bag
# Voer de nulmeting uit vanuit de checkout van de uitgangsstand.
pixi run --locked --no-install python $tool --work $work measure stad voor
pixi run --locked --no-install python $tool --work $work measure land voor
# Voer de nameting uit vanuit de checkout met AHN-08.
pixi run --locked --no-install python $tool --work $work measure stad na
pixi run --locked --no-install python $tool --work $work measure land na
pixi run --locked --no-install python $tool --work $work compare stad voor na
pixi run --locked --no-install python $tool --work $work compare land voor na
```

De vergelijker controleert alle pixels en maskers in vijf eindrasters en drie tegelrasters, plus de volledige pandhoogtentabel, diagnostiek en dekkingscijfers.
