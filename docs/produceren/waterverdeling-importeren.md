---
editorial_status: ai
---

# Waterverdeling importeren

1. Open **Waterverdeling**. Kies **Punten uit een bestand halen** of, bij een gevulde tabel, **Uit bestand…**. Open een GeoPackage, Shapefile of FileGDB.
2. Controleer bij een puntenbestand de laag, codekolom en soort punt. Controleer of de soort overeenkomt met de bron. Een rwzi krijgt de soort **Lozing**.
3. Controleer bij **Ook scenariowaarden importeren** de bronkolom per runscenario, ook voor uitgevinkte scenario’s. Namen zoals `ZOMER` worden gekoppeld aan `zomer`. Je kunt dezelfde kolom voor meerdere scenario’s kiezen en de regels daarna onafhankelijk bewerken. Kies **Leeg laten** voor een scenario zonder bronwaarden. Zet het vinkje uit om alleen locaties te importeren.
4. Kies bij **Eenheid** voor **m³/s**, **%** of de kolom met de eenheid. Dit veld verschijnt bij een puntenbestand zodra je een scenariowaarde koppelt.
5. Kies **Importeren**. Staan er al punten of verdeelregels in de run, kies dan **Vervangen** om de volledige waterverdeling over te nemen. **Annuleren** behoudt je invoer.

Controleer **Aandacht nodig** en de bronnotities bij **ⓘ**. Kies **Opslaan** om de wijzigingen in de run te bewaren. Het bronbestand blijft ongewijzigd.

## Levering van Aa en Maas

Kies de uitgepakte FileGDB. Controleer **RIBASIM** voor het soort punt en **FUNCTIE** voor de functie. Koppel de bronkolommen `ZOMER`, `ZOMER_DROOG` en `WINTER` aan de gewenste runscenario’s.

Bekijk na het rekenen de QGIS-controlelagen voor ontbrekende of onduidelijke koppelingen.
