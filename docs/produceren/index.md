---
editorial_status: ai
---

# Zelf produceren

1. [Installeer het productiepakket](installatie.md) voor de kaartlaag die je wilt maken.
2. Dubbelklik op **run-maken.bat**. Controleer de datastore en klik op **Runmaker openen**.
3. Kies de instructie voor je kaartlaag.

| Kaartlaag | Instructie |
| --- | --- |
| Afwateringseenheden | [Maak een basisrun](afwateringseenheden.md) of open een voltooide run voor analyses. |
| Hoogtemodel | [Kies DEM (hoogte)](dem.md). |
| Functioneel landgebruik | [Kies Functioneel landgebruik](landgebruik.md). |
| Inwoners en personenauto’s | [Kies Inwoners of Auto’s](inwoners-personenautos.md). |

Vul de runnaam in en start de productie. Open de uitvoer daarna in QGIS. In de runmap staat ook `productie.log`.

[Opslag aanpassen](configuratie.md) · [Rekenen via terminal of Linux](cli.md) · [Installatiehulp](installatie.md#als-een-opdracht-niet-werkt)

[Een landelijk WSWO-publicatiepakket maken of verifiëren](publicatiepakket.md)

<span id="citeren"></span>
<span id="een-productie-starten"></span>
<span id="bronnen-en-resultaten"></span>

??? info "Bronnen en resultaten terugvinden"

    Gedownloade bronnen staan in `source_data/`. Resultaten staan onder `processed_data/<laag>/<gebied>/<runnaam>/`, of onder de resultatenmap die je hebt gekozen. De Runmaker onthoudt de laatst gebruikte bestandsmappen.

??? info "Waterlagen en de brongegevens citeren"

    Gebruik de citatie van de gebruikte package en release. De packageversies van een productie staan in `run.json`; gebruik het releasejaar van die versie.

    | Gebruik | Citatie en machineleesbare gegevens |
    | --- | --- |
    | Functioneel landgebruik, HydroDEM, inwoners en personenauto’s | [WSWO-basislagen](https://github.com/d2hydro/waterlagen/blob/main/packages/wswo-lagen/README.md#citeren) · [CITATION.cff](https://github.com/d2hydro/waterlagen/blob/main/packages/wswo-lagen/CITATION.cff) |
    | Afwateringseenheden en bovenstroomse analyses | [Afwateringseenheden](https://github.com/d2hydro/waterlagen/blob/main/packages/afwateringseenheden/README.md#citeren) · [CITATION.cff](https://github.com/d2hydro/waterlagen/blob/main/packages/afwateringseenheden/CITATION.cff) |
    | Brondatafuncties en gedeelde bewerkingen | [Waterlagen](https://github.com/d2hydro/waterlagen/blob/main/packages/waterlagen/README.md#citeren) · [CITATION.cff](https://github.com/d2hydro/waterlagen/blob/main/packages/waterlagen/CITATION.cff) |

    Volg voor gebruikte datasets daarnaast de bronvermelding van de bronhouder op de [bronpagina’s](../bronlagen/index.md).
