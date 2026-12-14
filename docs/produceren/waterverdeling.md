---
editorial_status: ai
---

# Waterverdeling invoeren

1. Open **Waterverdeling**. Kies **Importeren…** om [locaties en regels uit een bestand](waterverdeling-importeren.md) over te nemen.
2. Kies **＋ Inlaat**, **＋ Doorlaat** of **＋ Uitlaat** en klik op de kaart om een punt toe te voegen. Bewerk per scenario de waarde en eenheid direct in de tabel.
3. Kies bij de run **Opslaan**. De runmap bevat daarna `run.toml` en bij aanwezige invoer `waterverdeling.gpkg`. **Opslaan als…** maakt een onafhankelijke kopie in een nieuwe runmap.

De tabel toont alleen aangevinkte bewerkbare scenario’s. Waarden van uitgevinkte scenario’s blijven bewaard. Een lege cel krijgt geen regel. Een expliciete nul sluit de passage. Met **Te beoordelen** toon je punten die aandacht vragen.

## Scenarioregels voor beide analyses

- **Alles open** laat gewone routes open. Stationaire afvoer wordt bij een ongeregelde splitsing gelijk over de open takken verdeeld.
- **Inlaten dicht** vereist minstens één inlaat. Alleen gekoppelde inlaten sluiten. Doorlaten en uitlaten blijven open. Beide vaste scenario’s gebruiken alleen puntlocaties en classificaties.
- **Winter**, **Zomer**, **Zomer droog** en eigen scenario’s gebruiken de punt- en groepsregels van het gekozen scenario. Een lege cel zonder status geeft geen regel. Een positieve regel laat een route bijdragen aan een afwateringsgebied. Een expliciete nul of status **Dicht** sluit die route.

Een eenduidig herkende vispassage is standaard dicht, ook bij **Alles open** en zonder waterverdeling. Voeg de vispassage als punt toe aan Waterverdeling om de gewone scenarioregels toe te passen. De laag `vispassages` bij het resultaat geeft de keuze en de reden.

Kies **m³/s extern** om per scenario water van buiten het model toe te voegen. Het opgegeven debiet telt eenmaal mee in de stationaire afvoer. Een vaste vraag bij een gewone passage krijgt hoogstens het beschikbare water.

## Water over meerdere bestemmingen verdelen

1. Kies **＋ Verdeelpunt** en klik op de kaart. Open een bestaand verdeelpunt door op de naam te klikken.
2. Voeg met **＋ Inlaat** de herkomst toe en met **＋ Uitlaat** de bestemming. Klik buiten het netwerk voor een bestemming in rijkswater of ander extern water.
3. Controleer **Van** en **Naar** in de tabel. Kies per scenario de regel en vul de waarde in dezelfde rij in. Vink een scenario uit om het verdeelpunt daar uit te schakelen. De regels blijven bewaard voor wanneer je het weer aanvinkt.
4. Open **Bekijk rekenvoorbeeld** en vul de beschikbare aanvoer in. Het schema toont hoeveel water elke bestemming krijgt en wat overblijft.

Een vaste vraag krijgt hoogstens het beschikbare water. **Restant** krijgt wat overblijft. Geef bij concurrerende uitlaten een **Volgorde** op. Houd de puntregel voor hetzelfde kunstwerk in dat scenario leeg als het verdeelpunt de verdeling bepaalt.

Gebruik je hetzelfde bestand op een andere basisrun? Koppel een aansluiting opnieuw als je na **Runnen** ziet dat de gekozen waterloop ontbreekt. Controleer daarna de regel.

[Zelf een GeoPackage invullen of migreren](waterverdeling-bestand.md)
