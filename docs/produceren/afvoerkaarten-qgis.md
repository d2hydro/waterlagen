---
editorial_status: ai
---

# Afvoerkaarten bekijken in QGIS

## Afvoer en afwateringsgebieden bekijken

1. Open **01 Afvoerkaarten** en kies een scenario.
2. Bekijk **Afvoerkaart → Totale afvoer (m³/s)**. Een stippelpatroon op een blauwe lijn markeert een ondergrens.
3. Zet **Afwatering → Afwateringsgebieden** aan en selecteer een stuw of eigen afwateringsdoel op de kaart. [Afwateringsgebieden berekenen](afstroomgebieden.md)

## Aandachtspunten bekijken

1. Zet onder het scenario **Aandachtspunten** aan. De legenda toont per soort het aantal punten op de kaart.
2. Vink de soorten aan die je wilt zien. Voor **Gelijke verdeling aangenomen** moet je ook inzoomen tot 1:60.000 of verder.
3. Klik met **Objecten identificeren** op een punt om de reden te lezen.

Open voor de waterbalans de tabel `waterbalans` in `stationaire_afvoer/<scenario>.gpkg`.

## Invoer, aanvoer en waterlopen controleren

- Bekijk **Specifieke afvoer (mm/dag)** onderaan het scenario. De naam toont het toegepaste percentage. Vink de laag uit om de achtergrondkaart beter te zien.
- Open **Aanvoer en waterverdeling → Verdeelregels**. Een gele cirkel met ≥ betekent *altijd* en met + *erbij*.
- Zet **Verdeelregels** uit en kies **Externe aanvoer (m³/s)** of **Aanvoer en doorvoer (m³/s)** om de berekende debieten te bekijken.
- Klap het verdeelpunt en **Waterverdeling (m³/s)** open. Volg de blauwe aanvoerpijlen naar de ruit en de oranje afvoerpijlen vanaf de ruit. Lees het debiet per aansluiting in de legenda.
- Zet een laag onder **Watersysteem → Waterlopen** aan. In `bronbestand` staat uit welk bestand de waterloop komt.
- Zet **Afwatering → Signaalkaart** aan om mogelijke ontbrekende aansluitingen bij BGT-duikers te bekijken.

| Kaartlaag | Inhoud |
| --- | --- |
| `hydroobject_segment` | Primaire segmenten |
| `hydroobject_secundair` | Verbonden secundaire waterlopen |
| `hydroobject_secundair_niet_verbonden` | Niet-verbonden secundaire waterlopen |

## Project overdragen

Pak de ZIP uit en open de QGZ. Houd de QGZ en de kaartbestanden in dezelfde mappenstructuur.
