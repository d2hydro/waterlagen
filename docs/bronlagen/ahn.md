---
editorial_status: ai
---

# AHN

## Beschrijving

Het Actueel Hoogtebestand Nederland (AHN) is een digitale hoogtekaart van
Nederland. Waterlagen gebruikt DTM (maaiveldmodel) en DSM (oppervlaktemodel)
als GeoTIFF-rastertegels, met 0,5 m of 5 m resolutie.

<span id="leverancier"></span>

## Herkomst

Waterschappen, provincies en Rijkswaterstaat zijn de initiatiefnemers. Het Waterschapshuis publiceert de gegevens namens hen op AHN.nl. [Over het AHN-programma](https://www.ahn.nl/eerste-deel-van-ahn-5-is-beschikbaar)

Voor het **terreinmodel (DTM)** vermeldt het Nationaal Georegister de **stuurgroep AHN** als eigenaar en **Rijkswaterstaat** als beheerder en distributeur. [Metadata van het AHN-DTM](https://www.nationaalgeoregister.nl/geonetwork/srv/api/records/41daef8b-155e-4608-b49c-c87ea45d931c/formatters/xml)

## Dataset of service

De kaartbladindex bepaalt welke rastertegels voor een gebied worden gedownload.
Downloads zijn mogelijk voor AHN3 tot en met AHN6. AHN4 komt van PDOK, AHN3,
AHN5 en AHN6 van AHN.nl. AHN3 tot en met AHN5 gebruiken kaartbladen van
6,25 × 5 km; AHN6 gebruikt kilometerbladen en een publicatielijst die
aangeeft welke bladen al beschikbaar zijn. De gekozen versie, het model en de
resolutie bepalen de bronbestanden.

## Gebruik in Waterlagen

AHN is invoer voor [DEM (WSWO)](../bewerkte-lagen/dem.md) en
[afwateringseenheden](../bewerkte-lagen/afwateringseenheden.md).

## Externe verwijzingen

- [AHN Dataroom](https://www.ahn.nl/dataroom)
- [AHN4-kaartbladindex van PDOK](https://service.pdok.nl/rws/ahn/atom/downloads/dtm_05m/kaartbladindex.json)
- [AHN-bladwijzer voor AHN3–AHN5](https://basisdata.nl/hwh-ahn/AUX/bladwijzer.gpkg)
- [AHN6-bladwijzer](https://basisdata.nl/hwh-ahn/AUX/bladwijzer_AHN6.gpkg)
- [AHN6-publicatielijst](https://basisdata.nl/hwh-portal/20230609_tmp/links/nationaal/Nederland/AHN6_KM_DTM05.json)
