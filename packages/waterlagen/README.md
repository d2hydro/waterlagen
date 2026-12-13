# Waterlagen

[![PyPI-versie van waterlagen](https://img.shields.io/pypi/v/waterlagen)](https://pypi.org/project/waterlagen/)

Download GIS-bronlagen voor waterbeheer en maak ze geschikt voor verder gebruik. Ondersteunde bronnen zijn onder meer AHN, BAG, BGT, BRP, Top10NL, CBS-buurtgegevens, GKW HYDAMO, bestuurlijke grenzen en dijkringen.

Beschikbare bewerkingen zijn onder meer het opvullen van ontbrekende waarden in AHN-tegels, het rasteriseren van BAG-panden op basis van een hoogteraster en het maken van VRT’s en Cloud Optimized GeoTIFFs (COG).

## Gebruik

Installeer in een GIS-omgeving met Python 3.11 of hoger en GDAL.

```console
pip install waterlagen
```

Stel de opslag in met een [`.datastore`-profiel](https://d2hydro.github.io/waterlagen/produceren/configuratie/). Bij een standaardinstallatie staan de gegevens onder `data/` in de werkmap.

Bekijk het [bronlagenoverzicht](https://d2hydro.github.io/waterlagen/bronlagen/) en de [Python-voorbeelden voor downloads](https://d2hydro.github.io/waterlagen/reference/bronlagen-downloaden/).

## Ontwikkelaars

Ontwikkeld door [D2Hydro](https://d2hydro.nl/) voor de Landelijke Voorziening Overstromingsinformatie (LVO), Hoogheemraadschap Hollands Noorderkwartier, Waterschap Aa en Maas en Waterschap Brabantse Delta.

Mail vragen over deze software naar [daniel@d2hydro.nl](mailto:daniel@d2hydro.nl).

## Licentie

Deze software is beschikbaar onder de [MIT-licentie](https://github.com/d2hydro/waterlagen/blob/main/packages/waterlagen/LICENSE).

<!-- citation:start -->
## Citeren

Citeer de gebruikte release. Het jaar is het releasejaar; de voorbeelden hieronder gebruiken 2026 en leggen geen publicatiedatum vast.

Kort: (LVO et al., 2026).

Volledig: Landelijke Voorziening Overstromingsinformatie, Hoogheemraadschap Hollands Noorderkwartier, Waterschap Aa en Maas en Waterschap Brabantse Delta (2026). *waterlagen* (versie 2026.12.2) [Software]. [Release 2026.12.2](https://github.com/d2hydro/waterlagen/releases/tag/waterlagen-v2026.12.2).

De machineleesbare gegevens staan in `CITATION.cff` bij deze package. Neem voor een andere gebruikte release de bijbehorende versie en het releasejaar over.
<!-- citation:end -->
