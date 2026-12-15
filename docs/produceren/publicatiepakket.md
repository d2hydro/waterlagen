---
editorial_status: ai
---

# Een publicatiepakket samenstellen

Kies een afgeronde landelijke run, de interne datastore waarmee de bron- en
softwarebestanden te vinden zijn en een [bevestigde publicatieconfiguratie](publicatierechten.md).
Geef een datasetversie in de vorm `YYYY.MM.revisie`, een publicatiedatum
en een korte toelichting bij de uitgifte. De versie staat los van de
bronjaargangen en softwareversies.

```python
from datetime import date
from pathlib import Path

from waterlagen.datastore import DataStore
from wswo_lagen.publication_config import load_publication_config
from wswo_lagen.publication_package import assemble_publication

resultaat = assemble_publication(
    run_directory=Path("resultaten/dem/nederland/mijn-run"),
    store=DataStore(_env_file=Path("mijn-project/.datastore").resolve(strict=True)),
    config=load_publication_config(Path("mijn-project/publicatie.toml")),
    output_directory=Path("uitgiften"),
    version="2026.12.0",
    issued=date(2026, 12, 15),
    version_notes="Eerste uitgifte met de nieuwe bronselectie.",
)
print(resultaat.report.verdict, resultaat.json_report, resultaat.html_report)
```

In het voorbeeld verschijnt de nieuwe versie in
`uitgiften/hydrodem/2026.12.0/`. De andere laagmappen heten
`functioneel_landgebruik`, `inwoners` en `autos`. Een bestaande versie
blijft behouden. Geef een correctie een nieuwe revisie. Kies een uitvoermap,
rapportmap en bronarchief buiten de mappen van eerdere versies.
Gebruik op Windows padnamen zonder afsluitende punten of spaties.
Een ontbrekende of beschadigde archiefkopie kan buiten de oorspronkelijke
run worden hersteld wanneer een bestand met dezelfde SHA-256 beschikbaar is.

De [bestandsmetadata](publicatiemetadata.md), rechtenverklaring, README en
controlekaart beschrijven dezelfde uitgifte. De SHA-256-controlelijst omvat
alle overige pakketbestanden. Het pakket bevat de publicatiebestanden van de
laag en de bijbehorende stijlen. De openbare rasterbijlage bevat uitsluitend
dezelfde attribuuttabel als de GeoTIFF. Werkbestanden en originele bronnen
horen bij de productierun en de interne datastore. Lokale samenstelling
publiceert geen bestanden online.

De pakketcontrole vindt vóór vrijgave plaats. Bij een blokkade verschijnt
geen nieuwe laagversie. Een waarschuwing kan samengaan met vrijgave.
Ook bij een blokkade komen `publicatiecontrole.html` en
`publicatiecontrole.json` onder `Waterlagen/publicatiecontroles` in de
persoonlijke gebruikersmap, of in de opgegeven rapportmap. Kies een
schrijfbare rapportmap buiten de productierun en bestaande pakketten.
Als die scheiding niet vaststaat of de rapportmap niet schrijfbaar is, stopt
de poging zonder rapporten.
Het resultaat geeft de exacte paden van beide rapporten. Bekijk daar de
bevindingen en de herstelactie. Na verplaatsing naar de versiemap is het
pakket vrijgegeven. Bij onderbreking vóór het zichtbaar maken staan de
rapporten in de gereserveerde map. Een latere controle kan de
bestandschecksums vergelijken. Die vergelijking bewijst geen authenticiteit
van de uitgever.
