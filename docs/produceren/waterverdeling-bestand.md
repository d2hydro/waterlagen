---
editorial_status: ai
---

# Een waterverdelingsbestand invullen

Maak een leeg GeoPackage met de terminal en open het in QGIS.

```powershell
pixi run --locked --environment afwateringseenheden waterverdeling leeg waterverdeling.gpkg
```

Vul de drie tabellen in.

| Laag | Wat je invult |
| --- | --- |
| `scenario` | Geef elk scenario een unieke naam. `afvoerfactor_pct` schaalt de rasterbelasting van het scenario. Zie de [standaardwaarden](afvoerkaarten.md). |
| `inlaten_doorlaten` | Geef elk punt een code en een classificatie. Kies de regel en vul per scenario een getal in. Laat het veld leeg voor open of vul 0 in voor dicht. |
| `verdeelgroepen` | Maak per aansluiting en scenario één rij. Laat bij `In` de regel en waarde leeg voor alle aanvoer. Kies bij `Uit` een percentage, gevraagd debiet, maximum of `restant`. Laat bij `restant` de waarde leeg. |

**Open een bestand uit de Runmaker.** In `regel` staat de standaardkeuze, bijvoorbeeld `%`, `m³/s gevraagd`, `m³/s max`, `m³/s altijd` of `m³/s erbij`. Een afwijkende keuze staat in bijvoorbeeld `zomer_regel`. Kies voor een lozing **m³/s erbij**. Bekijk [hoe de regels werken](waterverdeling.md).

**Open een ouder bestand of een leeg sjabloon uit de terminal.** Vul `functie` en `eenheid` in of open het bestand in de Runmaker. Bij opslaan schrijft de Runmaker de nieuwe regelnamen.

Plaats de punten op hun aansluiting. Valideer het bestand voor je de analyse start.

```powershell
pixi run --locked --environment afwateringseenheden waterverdeling controleer waterverdeling.gpkg
```

??? info "Prioriteiten, conflicten en restdebiet"

    Vul bij een positieve debietvraag eventueel `prioriteit` in. Een lager getal krijgt eerst water. Leeg telt als 0. Bij gelijke prioriteit delen de uitgangen een tekort naar verhouding. Laat de prioriteit bij `In`, `%`, `Restant` en een gesloten tak leeg.

    Gebruik bij een groepsuitgang `0` om de tak te sluiten. Een vaste vraag wordt beperkt door het beschikbare water. Zonder `Restant`-tak wordt alleen het werkelijke overschot als onverdeeld geboekt. De melding vermeldt de groep, het scenario en de aanvoer, verdeling en rest. Laat het puntveld leeg als de groep de regeling van het kunstwerk bepaalt. Ook een puntwaarde `0` botst met een groepsafspraak in hetzelfde scenario.

    Importeer het GeoPackage via [Waterverdeling](waterverdeling-importeren.md). Maak de gewenste scenario’s beschikbaar onder **Scenario’s**. Kies onder **Stationaire afvoer** de belasting en vink **Bereken** aan. Gebruik dezelfde belasting als je alleen het effect van de verdeelregels wilt vergelijken.

??? info "Oud bestand met seizoenswaarden omzetten"

    Importeer een FileGDB of ZIP met de laag `Wateraanvoersysteem` eerst naar het historische importformaat. Zet de geïmporteerde seizoenen daarna om naar het beheerbestand met drie lagen.

    ```powershell
    pixi run --locked --environment afwateringseenheden import-wateraanvoersysteem levering.zip levering-historisch.gpkg
    pixi run --locked --environment afwateringseenheden waterverdeling migreer waterverdeling.gpkg --bron levering-historisch.gpkg --scenario zomer_droog --scenario zomer --scenario winter
    ```

    Bekijk `levering-historisch.importcontrole.csv` voor oorspronkelijke waarden en punten die ter beoordeling staan. Controleer vóór gebruik de aansluiting en herkomst van aanvoer waarvan de bron nog onzeker is.

??? info "Oude eigen seizoensregels gebruiken"

    Maak in een GeoPackage een puntenlaag `verdeelpunten` met de volgende attributen. Gebruik de beheerderscode uit [HyDAMO](../bronlagen/hydamo.md) en geef waar beschikbaar de `waterbeheercode` op.

    | Veld | Waarde |
    | --- | --- |
    | `code` | Beheerderscode van het kunstwerk. |
    | `objecttype` | Laag van het kunstwerk in HyDAMO, bijvoorbeeld stuw of gemaal. |
    | `functie` | Inlaat, Doorlaat of Uitlaat. |
    | `soort_waarde` | Debiet (m³/s), Maximumdebiet (m³/s) of Percentage van de aanvoer (%). |
    | `zomer`, `zomer_droog`, `winter` | Waarden voor de drie seizoenen. Laat een veld leeg als er geen waarde is opgegeven. |

    Koppel een regel aan specifieke waterlooptakken via de optionele tabel `verdeelregels`. Gebruik `punt_id` uit de puntenlaag, de velden `in_waterloop` en `uit_waterloop` met de waarden uit `bron_id` van de betreffende waterlopen, en dezelfde waarde- en seizoensvelden. Plaats het punt op de betrokken netwerkknoop. Segment-ID’s horen bij één basisrun en worden bij de koppeling opnieuw bepaald.

    Kies voor `--verdeelpunten` desgewenst ook de lokale FileGDB met laag `Wateraanvoersysteem` of het ZIP-archief waarin deze laag staat. Een eigen `--inlaten`-bestand bevat de volledige classificatieset voor het scenario. Opgeslagen omwegkeuzes komen uit dat bestand of uit de basisrun. Zie [Inlaten en doorlaten instellen](waterverdeling.md).
