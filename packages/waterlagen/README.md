# Waterlagen
Deze module is bedoeld om alle GIS basislagen (rasters en features) te `downloaden` en te `bewerken` voor typische water-toepassingen.

[![Tests](https://github.com/d2hydro/waterlagen/actions/workflows/test-cov.yml/badge.svg)](https://github.com/d2hydro/waterlagen/actions/workflows/test-cov.yml)
[![Coverage](https://img.shields.io/codecov/c/github/d2hydro/waterlagen)](https://app.codecov.io/github/d2hydro/waterlagen)
[![Ruff Styling/Linting](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Release: latest](https://img.shields.io/github/v/release/d2hydro/waterlagen?include_prereleases)](https://pypi.org/project/waterlagen)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

---

**Documentatie**: [https://d2hydro.github.io/waterlagen](https://d2hydro.github.io/waterlagen)

**Broncode**: [https://github.com/d2hydro/waterlagen](https://github.com/d2hydro/waterlagen)


## Zelf produceren
Voor het zelf produceren van waterlagen zie de [documentatie](https://d2hydro.github.io/waterlagen/produceren). Hierin wordt deze module automatisch geinstalleerd.

## Zelf installeren
Zorg voor een conda (of pixi) met de juiste ondersteunende packages zie [dependencies] in de [pyproject.toml](https://github.com/d2hydro/waterlagen/blob/main/packages/waterlagen/pyproject.toml). Voeg hier waterlagen toe met

```
pip install waterlagen
```

Zonder `.datastore` staan gegevens in `data/` onder de map waarin u Waterlagen start.

## Lagen
Lagen worden altijd geconverteerd naar GeoTIFF (raster) en GeoPackage (features). Voor efficient gebruikt in de cloud wordt met Cloud-Optimized-GeoTiff (COG) en GeoParquet gewerkt.

### Bronlagen
Vanaf [PDOK](https://www.pdok.nl/), [AHN.nl](https://www.ahn.nl/), [CBS](https://www.cbs.nl) en [NHI](https://nhi.nu/data/oppervlaktewater/hydamo-regionaal) kan worden gedownload:

* AHN 3 t/m 6
* BAG
* Beheerregisters van de waterschappen
* BGT
* BRP
* CBS buurten (inwoners, huishoudens en personenautos)
* Diverse administratieve grenzen (landsgrens, waterschapsgrenzen, etc)
* Dijkringen

Lees verder bij de [bronlagen](https://d2hydro.github.io/waterlagen/bronlagen/).

### Bewerkte lagen
De volgende bewerkingen zijn beschikbaar:

* Dichtinterpoleren van AHN DTM
* Branden van BAG-panden op basis van AHN-hoogte
* Lagen voor de nieuwe WaterSchadeSchatter: auto's (punten), DEM (WSWO, raster), functioneel landgebruik (raster) en inwoners (punten)
* Afwateringseenheden

Lees verder in de [documentatie](https://d2hydro.github.io/waterlagen/bewerkte-lagen/)

## Ontwikkelaars
Ontwikkeld door D2Hydro.
Ontwikkeld voor de Landelijke Voorziening Overstromingsinformatie (LVO), Hoogheemraadschap Hollands Noorderkwartier, Waterschap Aa en Maas en Waterschap Brabantse Delta.

De software wordt aangeboden onder de MIT-licentie. Rechten, credits en beheer worden vastgelegd in [#131](https://github.com/d2hydro/waterlagen/issues/131).

<!-- citation:start -->
## Citeren

Citeer de gebruikte release. Het jaar is het releasejaar; de voorbeelden hieronder gebruiken 2026 en leggen geen publicatiedatum vast.

Kort: (LVO et al., 2026).

Volledig: Landelijke Voorziening Overstromingsinformatie, Hoogheemraadschap Hollands Noorderkwartier, Waterschap Aa en Maas en Waterschap Brabantse Delta (2026). *waterlagen* (versie 2026.12.2) [Software]. [Release 2026.12.2](https://github.com/d2hydro/waterlagen/releases/tag/waterlagen-v2026.12.2).

De machineleesbare gegevens staan in `CITATION.cff` bij deze package. Neem voor een andere gebruikte release de bijbehorende versie en het releasejaar over.
<!-- citation:end -->
