# Waterlagen

Drie Python-packages voor gedeelde GIS-brondata en de productie van kaartlagen voor het waterbeheer.

[![Tests](https://github.com/d2hydro/waterlagen/actions/workflows/test-cov.yml/badge.svg)](https://github.com/d2hydro/waterlagen/actions/workflows/test-cov.yml)
[![Coverage](https://img.shields.io/codecov/c/github/d2hydro/waterlagen)](https://app.codecov.io/github/d2hydro/waterlagen)
[![Ruff Styling/Linting](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

## Packages

| Package | Functie | PyPI-versie |
| --- | --- | --- |
| [`waterlagen`](packages/waterlagen/README.md) | GIS-bronlagen downloaden, opslaan en voorbereiden. | [![PyPI-versie van waterlagen](https://img.shields.io/pypi/v/waterlagen)](https://pypi.org/project/waterlagen/) |
| [`wswo-lagen`](packages/wswo-lagen/README.md) | Functioneel landgebruik, HydroDEM, inwoners en personenauto’s voor WSWO produceren. | [![PyPI-versie van wswo-lagen](https://img.shields.io/pypi/v/wswo-lagen)](https://pypi.org/project/wswo-lagen/) |
| [`afwateringseenheden`](packages/afwateringseenheden/README.md) | Afwateringseenheden produceren en bovenstroomse afvoergebieden analyseren. | [![PyPI-versie van afwateringseenheden](https://img.shields.io/pypi/v/afwateringseenheden)](https://pypi.org/project/afwateringseenheden/) |

`wswo-lagen` en `afwateringseenheden` gebruiken elk de brondatafuncties en gedeelde bewerkingen uit `waterlagen`.

```mermaid
flowchart LR
    Waterlagen["waterlagen"] -->|basislagen| WSWO["wswo-lagen"] 
    Waterlagen -->|basislagen| Afwatering["afwateringseenheden"] 
    
```

## Zelf produceren

Kies in de [installatiehandleiding](https://d2hydro.github.io/waterlagen/produceren/installatie/) de WSWO-productiezip of de Afwateringseenheden-productiezip. Beide bevatten de Runmaker om producties voor een gekozen gebied in te stellen en te starten. Met een gedeeld datastoreprofiel kunnen beide producten dezelfde broncache gebruiken.

De [documentatie](https://d2hydro.github.io/waterlagen/) beschrijft de bronlagen, de bewerkte lagen en het gebruik via de terminal en Python.

## Citeren

Kies de citatie bij de gebruikte package en release: [Waterlagen](packages/waterlagen/README.md#citeren), [WSWO-basislagen](packages/wswo-lagen/README.md#citeren) of [Afwateringseenheden](packages/afwateringseenheden/README.md#citeren). Elke package bevat een eigen `CITATION.cff` en voorbeelden met de releaseversie en het releasejaar.

## Ontwikkelaars

- **Waterlagen:** ontwikkeld door [D2Hydro](https://d2hydro.nl/) voor de Landelijke Voorziening Overstromingsinformatie (LVO), Hoogheemraadschap Hollands Noorderkwartier, Waterschap Aa en Maas en Waterschap Brabantse Delta.
- **WSWO-basislagen:** ontwikkeld door [D2Hydro](https://d2hydro.nl/) en [Hoes Wateradvies](https://www.tudelft.nl/en/staff/o.a.c.hoes/ "Profiel van Olivier Hoes bij TU Delft") voor de Landelijke Voorziening Overstromingsinformatie (LVO) en Hoogheemraadschap Hollands Noorderkwartier.
- **Afwateringseenheden:** ontwikkeld door [D2Hydro](https://d2hydro.nl/) voor Waterschap Aa en Maas en Waterschap Brabantse Delta.

## Licentie

Alle drie de packages zijn beschikbaar onder de MIT-licentie. Zie het licentiebestand van [Waterlagen](packages/waterlagen/LICENSE), [WSWO-basislagen](packages/wswo-lagen/LICENSE) of [Afwateringseenheden](packages/afwateringseenheden/LICENSE).
