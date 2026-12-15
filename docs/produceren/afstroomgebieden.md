---
editorial_status: ai
---

# Afwateringsgebieden berekenen

1. Open een bestaande run of [kies een zelfstandig afwateringsmodel](afwateringseenheden.md#verder-rekenen).
   Stel voor een beheerscenario zo nodig de [waterverdeling](waterverdeling.md) in.
2. Open **Afwateringsgebieden → Sets instellen** en kies **Set toevoegen**. Kies per set
   **Kunstwerken → Alle stuwen** of **Punten uit een GeoPackage**. Selecteer in
   het tweede geval het GeoPackage en de puntenlaag. De kaart markeert de doelen
   van de set die je bewerkt.
3. Kies het scenario. **Alles open** is vooraf ingevuld als het actief is.
   Wijzig desgewenst de voorgestelde setnaam. Onder **Extra kaartlagen in
   GeoPackage** kun je de bijdragende waterlopen en afwateringseenheden toevoegen.
4. Bewaar de keuzes met **Opslaan**. Kies **Runnen** en daarna **Starten**.
   Sets met een uitgeschakeld scenario worden overgeslagen.
5. Kies **Runmap openen** en open de QGZ. Klap onder **Afwateringsgebieden** de
   gewenste set en **Resultaat** open. Activeer **Selecteer een afwateringsdoel**
   en selecteer één punt met het QGIS-selectiegereedschap. De kaart toont het
   vlak en de beschikbare waterlopen en bijdragen van dat doel. Open **Controle**
   voor de toegepaste scenarioregels en eventuele meldingen.

De lagen staan ook in `afwateringsgebieden/<setnaam>.gpkg`. Bekijk de lagen
`doelen`, `afvoergebied` en `controle`. Met `doel_id` vind je het gebied
en de eventuele extra kaartlagen bij een doel.

Open in de QGZ **Afwateringsgebieden** en kies een set. Selecteer een doel met het
QGIS-selectiegereedschap. Bekijk de controlelagen onder **Controle** of open het
GeoPackage van de set.

[Betekenis van de lagen](../bewerkte-lagen/bovenstrooms-afvoergebied.md) · [Berekenen via de terminal](afwateringseenheden-terminal.md#afwateringsgebieden-in-de-terminal-berekenen)
