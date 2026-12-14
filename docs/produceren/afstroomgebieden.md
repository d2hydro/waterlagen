---
editorial_status: ai
---

# Afstroomgebieden berekenen

1. Kies **Voltooide run openen…** en open `afwateringseenheden.gpkg`.
2. Open **Analyses → Afstroomgebieden**. Kies **Alle stuwen**, **Punten op de kaart kiezen** of **Punten uit een GeoPackage**.
   Kies bij een GeoPackage de puntenlaag. Leg elk punt op één waterloop of geef het segment uit de basisrun op in de kolom `segment_id`. **Controleren** meldt welk punt je moet aanpassen.
3. Open zo nodig het bestand met inlaten via **Waterverdeling**. Kies onder **Inlaten** of je met inlaten dicht, open of beide wilt rekenen. Met **Meer opties** voeg je waterlopen en afwateringseenheden per doel toe.
4. Kies **Gereed → Controleren → Starten**.

Een doel op een waterloop rekent tot de aangeklikte rastercel. Bij een kunstwerk gebruikt Waterlagen de bijbehorende aanvoersegmenten.

## Gebied kiezen in QGIS

1. Open `afvoergebied.qgz` en zet **Bovenstrooms afvoergebied** aan.
2. Selecteer de laag **Afwateringsdoelen**. Kies in de QGIS-werkbalk de objectactie **Toon afvoergebied** en klik op een doel.
3. Zet **Afwateringseenheden (hele gebied)** aan om ook de basiskaart te zien.

De objectactie filtert ook de bijdragende waterlopen en afwateringseenheden als je die hebt aangevraagd.

Ontbreekt het QGIS-project? Lees `analyse.log` en open de GeoPackages rechtstreeks.

[Betekenis van de lagen](../bewerkte-lagen/bovenstrooms-afvoergebied.md) · [Berekenen via de terminal](afwateringseenheden-terminal.md#dezelfde-analyse-in-de-terminal-uitvoeren)
