---
editorial_status: ai
---

# Een publicatiepakket samenstellen

Kies een afgeronde landelijke run, de interne datastore waarmee de bron- en
softwarebestanden te vinden zijn en een [bevestigde publicatieconfiguratie](publicatierechten.md).
Geef een datasetversie in de vorm `YYYY.MM.revisie`, een publicatiedatum
en een korte toelichting bij de uitgifte. De versie staat los van de
bronjaargangen en softwareversies.

## Met de Runmaker

Kies **Publicatie openen** in het startvenster of open **Publicatie** naast
**Basislagen maken**. Kies **Publicatiepakket maken**, selecteer de runmap en
bevestig of kies het interne datastoreprofiel. Controleer het versievoorstel,
de datum en de bestemming. Vul een toelichting in. **Alleen opslaan** schrijft
`run.bat`. **Opslaan en starten** voert dezelfde opdracht uit. Met **Runscript
openen…** laad je de opgeslagen keuzes.

Kies **Publicatiepakket verifiëren** en selecteer de versiemap. De controle is
standaard **Openbaar**. Kies **Ook intern** en selecteer een datastoreprofiel
om bron- en releasebestanden te controleren. Het venster toont de meldingen en
links naar beide rapporten.

## Met Python of de terminal

Gebruik `pixi run maak-publicatie --help` en `pixi run verifieer-publicatie --help`
in de checkout. Voeg `--locked --environment wswo` na `pixi run` toe in de
uitgepakte WSWO-productiezip. Na installatie van `wswo-lagen` zijn beide
opdrachten ook rechtstreeks beschikbaar.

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
dezelfde attribuuttabel als de GeoTIFF. De GTI-mozaïeken, tegels en overige
werkbestanden blijven in de productierun. Originele bronnen blijven in de
interne datastore. Lokale samenstelling publiceert geen bestanden online.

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

## Een bestaand pakket verifiëren

Kies de pakketmap met `METADATA.jsonld` en `SHA256SUMS.txt`. De openbare
controle werkt offline en heeft geen productierun of datastore nodig. Zij
toetst de bestanden, checksums, versie, rechten, metadata, het openbare
softwarebewijs en de kwaliteit ten opzichte van de geleverde geobestanden.
De twee rapporten vermelden welke bron- en releasebestanden bij deze modus
niet controleerbaar zijn.
U kunt het pakket verplaatsen. Als de doelmap de vaste laag- of
versienamen gebruikt, moeten deze overeenkomen met de metadata.

```python
from pathlib import Path

from wswo_lagen.publication_verification import verify_publication

pakket = Path("uitgiften/hydrodem/2026.12.0")
openbaar = verify_publication(pakket)
print(openbaar.report.verdict, openbaar.json_report, openbaar.html_report)

intern = verify_publication(
    pakket,
    datastore_profile=Path("mijn-project/.datastore"),
)
print(intern.report.verdict, intern.json_report, intern.html_report)
```

Voor de aanvullende interne controle kiest u het profiel met het bronarchief
en de onafhankelijke releasebestanden van de productie. Een ontbrekend
profiel blokkeert de gevraagde interne controle. Als u het profielargument
weglaat, wordt alleen de openbare controle uitgevoerd, ook als eerder een
ander profiel is ingesteld. Lokale
archiefverwijzingen en SHA-256 blijven bruikbaar na verplaatsing van die
bestanden. Herstel een ontbrekend of afwijkend bestand in het gekozen
archief en voer de controle opnieuw uit. Bij een releasebestand vermeldt
het rapport ook de getroffen hergebruikte productiestappen. De verificatie
schrijft alleen nieuwe rapporten en laat het pakket, archief en de
releasebestanden intact.
Een waarschuwing staat naast het eindoordeel en de locaties die aandacht
vragen. Een blokkade maakt duidelijk welk bewijs ontbreekt of afwijkt.
