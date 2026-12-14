---
editorial_status: ai
---

# Een waterverdelingsbestand invullen

Maak een leeg GeoPackage met de terminal en open het in QGIS.

```powershell
pixi run --locked --environment afwateringseenheden waterverdeling leeg waterverdeling.gpkg
```

Wil je een vaste opslagmap voor nieuwe waterverdelingsbestanden? Zet `WATERVERDELING_DATA_DIR` in je `.datastore` op die map. De Runmaker stelt deze map voor bij de eerste keer opslaan.

Vul de drie tabellen in.

| Laag | Wat je invult |
| --- | --- |
| `scenario` | Geef elk scenario een unieke naam. `afvoerfactor_pct` schaalt de rasterbelasting van het scenario. Zie de [standaardwaarden](afvoerkaarten.md). |
| `inlaten_doorlaten` | Gebruik één punt per fysieke locatie. Vul de kunstwerkcode, functie, eenheid (`%` of `m³/s`) en de numerieke waarde per scenario in. Gebruik de functie `externe aanvoer` met `m³/s` voor water van buiten het model. Beschrijf het punt zo nodig met kunstwerktype, classificatie, waterloop en opmerkingen. Een leeg scenarioveld levert geen afspraak op. Een waarde `0` is een expliciete opgave. |
| `verdeelgroepen` | Maak voor elke aansluiting en elk scenario één rij. Vul `groep`, `scenario`, `aansluiting` en `richting` in. Kies `%`, `m³/s` of `max m³/s` met een getal. Laat beide velden leeg bij `In` om alle aanvoer te gebruiken. Kies zo nodig `Restant` bij `Uit` en laat de waarde leeg. |

Plaats de punten op hun aansluiting. Valideer het bestand voor je de analyse start.

```powershell
pixi run --locked --environment afwateringseenheden waterverdeling controleer waterverdeling.gpkg
```

??? info "Prioriteiten, conflicten en restdebiet"

    Vul bij een positieve debietvraag eventueel `prioriteit` in. Een lager getal krijgt eerst water. Leeg telt als 0. Bij gelijke prioriteit delen de uitgangen een tekort naar verhouding. Laat de prioriteit bij `In`, `%`, `Restant` en een gesloten tak leeg.

    Gebruik bij een groepsuitgang `0` om de tak te sluiten. Een vaste vraag wordt beperkt door het beschikbare water. Zonder `Restant`-tak wordt alleen het werkelijke overschot als onverdeeld geboekt. De melding vermeldt de groep, het scenario en de aanvoer, verdeling en rest. Laat het puntveld leeg als de groep de regeling van het kunstwerk bepaalt. Ook een puntwaarde `0` botst met een groepsafspraak in hetzelfde scenario.

    Open het GeoPackage via **Waterverdeling**. Maak de gewenste scenario’s beschikbaar onder **Scenario’s**. Kies onder **Stationaire afvoer** de belasting en vink **Bereken** aan. Gebruik dezelfde belasting als je alleen het effect van de verdeelregels wilt vergelijken.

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
