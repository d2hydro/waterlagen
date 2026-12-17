---
editorial_status: ai
---

# Waterverdeling invoeren

1. Open **Waterverdeling** in een berekende run. Kies **Punten uit een bestand halen** om [locaties te importeren](waterverdeling-importeren.md).
2. Kies **Punten op de kaart zetten** of **Toevoegen** voor een nieuw punt. Kies het type en klik op een kunstwerk of waterloop.
3. Zet **Bewerken** aan. Vul per scenario de waarde in en kies de regel ernaast. Kies **Opslaan** om de gegevens in de runmap te bewaren.

## Controleer de regels op de kaart

Kies **Zomer**, **Winter** of een ander scenario rechtsboven op de kaart. De legenda telt de punten per regel. In **Punten** krijgt het gekozen scenario een lichte kolomkleur en staan dezelfde iconen als op de kaart. Open **Kaartlagen** om de invoerpunten aan of uit te zetten.

## Kies de regel per scenario

| Kies | Wat gebeurt er? |
| --- | --- |
| **open** | Het water volgt de waterloop zonder verdeelregel. |
| **%** | Dit aandeel van de aanvoer gaat naar het punt. |
| **m³/s max** | Er gaat hoogstens dit debiet door. |
| **m³/s gevraagd** | Het punt krijgt hoogstens het beschikbare water. Een tekort geeft een melding. |
| **m³/s altijd** | Waterlagen vult bij een inlaat of doorlaat alleen het tekort aan. Een overschot stroomt door. |
| **dicht** | Er gaat geen water door het kunstwerk. Bij een lozing stopt alleen de lozing. |

Kies **Lozing → m³/s erbij** voor een rwzi of overstort. Bij 0,3 m³/s in de waterloop geeft een lozing van 0,8 samen 1,1 m³/s. Met **m³/s altijd** van 0,8 komt er 0,5 bij. Wijs na de berekening **altijd** aan voor de verdeling.

## Controleer de oranje punten

Kies **Toon** of filter op **Aandacht nodig**. Met **Alles tonen** zie je weer alle punten.

- Klik op **kies waterloop** en kies de juiste oranje lijn. Bij **Inlaten dicht** geef je daarmee aan welke passage sluit. Deze keuze laat de groepsregeling in andere scenario’s intact.
- Wijs **geen waterloop** aan om de oorzaak te lezen. Is de status aanklikbaar? Kies dan op de kaart de waterloop die het water ontvangt. Controleer anders de locatie of de stroomrichting in de brongegevens.
- Wijs **regelprobleem** aan om te zien in welke scenario’s de regel geheel of deels vervalt. Wijs **⚠** aan voor de oorzaak per scenario.
- Wijs **ⓘ** aan voor de notitie uit het bronbestand. Die verandert de berekening niet.
- Kies **Bewerken → uit** om een punt zelf uit te zetten. Met **aan** controleert Waterlagen opnieuw de aansluiting. Je kunt rekenen met ongekoppelde punten. Hun regel wordt overgeslagen.

## Scenarioregels voor beide analyses

**Inlaten dicht** sluit gekoppelde inlaten. **Alles open** laat de gewone routes open. De overige scenario’s gebruiken hun eigen regels.

## Water over meerdere bestemmingen verdelen

Open een verdeelregel om de bijbehorende punten op de kaart te zien. De overige punten worden lichter.

1. Kies **Toevoegen → Verdeelregel (geavanceerd)**. Klik op de kaart en geef de regel een naam. Open een bestaande regel via **Verdeelregels**.
2. Klik op **Aanvoer kiezen** en kies op de kaart waar het water vandaan komt.
3. Klik op **Bestemming kiezen** en kies waar het water heen gaat. Stel per scenario een percentage, gevraagd debiet, maximum of restant in.
4. Open **Rekenvoorbeeld**. Vul de beschikbare aanvoer in en controleer hoeveel water elke bestemming krijgt.

**Restant** krijgt wat overblijft. Geef bij concurrerende uitlaten een **Volgorde** op. Houd de puntregel voor hetzelfde kunstwerk in dat scenario leeg als de verdeelregel de verdeling bepaalt.

Selecteer punten en kies **Zoom naar selectie** om ze terug te vinden. Gebruik **Veld bijwerken → Geselecteerde** om hun waarde tegelijk aan te passen.

[Zelf een GeoPackage invullen of migreren](waterverdeling-bestand.md)
