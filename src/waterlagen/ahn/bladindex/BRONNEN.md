# Bladindeling AHN

De Runmaker gebruikt deze bestanden om de tegeldekking lokaal te controleren. Ze bevatten geen maaiveldhoogtes. De bladindeling is overgenomen op 27 november 2026. De startlijsten bevatten de publicatiestand die de uitgevers op 30 november 2026 leverden.

| Bestand | Inhoud en bron |
| --- | --- |
| `top.parquet` | Bladgrenzen en beschikbaarheid per generatie uit de [AHN4-index van PDOK](https://service.pdok.nl/rws/ahn/atom/downloads/dtm_05m/kaartbladindex.json), de [AHN5-bladwijzer](https://basisdata.nl/hwh-ahn/AUX/bladwijzer.gpkg) en de [AHN5-publicatielijst](https://basisdata.nl/hwh-portal/20230609_tmp/links/nationaal/Nederland/AHN5_DTM05.json). |
| `kilometer.parquet` | Kilometerbladen uit de [AHN6-bladwijzer](https://basisdata.nl/hwh-ahn/AUX/bladwijzer_AHN6.gpkg). |
| `ahn4-top.json.gz` | PDOK-publicaties uit de AHN4-index. |
| `ahn5-top.json.gz` | [AHN5-publicaties voor TOP-kaartbladen](https://basisdata.nl/hwh-portal/20230609_tmp/links/nationaal/Nederland/AHN5_DTM05.json). |
| `ahn4-km.json.gz`, `ahn5-km.json.gz`, `ahn6-km.json.gz` | [AHN4-](https://basisdata.nl/hwh-portal/20230609_tmp/links/nationaal/Nederland/AHN4_KM_DTM05.json), [AHN5-](https://basisdata.nl/hwh-portal/20230609_tmp/links/nationaal/Nederland/AHN5_KM_DTM05.json) en [AHN6-publicaties](https://basisdata.nl/hwh-portal/20230609_tmp/links/nationaal/Nederland/AHN6_KM_DTM05.json) voor kilometerbladen. |

De startlijsten bewaren bestandsnamen, download-URL's, RD-locaties, controledatum en ETag. Actuele lijsten komen in de datastore.

Bronhouders zijn de deelnemers aan het Actueel Hoogtebestand Nederland. Het Waterschapshuis publiceert de bladwijzers en tegellijsten.
