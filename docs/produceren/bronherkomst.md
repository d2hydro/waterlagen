---
editorial_status: ai
---

# Bronherkomst vastleggen

Bij nieuwe producties van functioneel landgebruik, HydroDEM, inwoners en
personenauto’s staan de gebruikte bestanden en hun SHA-256 onder
`source_files` in `run.json`. Daar staan ook tussenproducten, de codetabel,
gebiedsselecties en gebruikte rasterbijlagen. Bij automatisch gekozen AHN staan
generatie en blad in de selectie. Een ontbrekende optionele bijlage heeft geen
bestandsverwijzing.

## Intern archief instellen

Volg het interne projectbesluit in [ADR-0004](../adr/0004-wswo-publicatiebesluiten.md).
Controleer vóór het downloaden of een concrete beperking geldt. Neem ook de rechten van bronbestanden mee die vóór verwerking
alleen tijdelijk beschikbaar zijn, zoals een ZIP-bestand of een antwoord van
de CBS- of OSM-dienst. Voor bekende downloadbronnen kan in
`source_metadata.json` vooraf een regel zoals `"source:Wijk- en Buurtkaart"`
worden opgenomen met de vastgestelde licentie, rechten en `archive_allowed`.
Gebruik voor een versie of peildatum die per levering verschilt een regel per
SHA-256.

Gebruik het [voorbeeldregister](../reference/voorbeelden/source_metadata.json)
als startpunt. Controleer per levering de bronnaam en de voorwaarden voordat
je regels overneemt. Een lege regel laat de toestemming open. Gebruik bij
wisselende voorwaarden een regel per SHA-256. Een herstelde download moet
exact dezelfde SHA-256 hebben als de oorspronkelijke invoer.

Het voorbeeld volgt voor [BAG Light](https://service.pdok.nl/lv/bag/atom/bag.xml)
de CC0-vermelding van het GeoPackage en voor de
[BGT-download](https://data.overheid.nl/dataset/0c9799f5-7906-49a5-950d-69e495e1a260)
de landelijke dataset. Controleer de licentie ook tegen het uitgiftebesluit
in `publicatie.toml`. Een verschil blokkeert ook een overdracht.
`archive_allowed` gaat alleen over intern bewaren.

Standaard staan het register en het archief onder `source_data/`. Kies
eventueel andere locaties in `.datastore`.

```dotenv
SOURCE_METADATA_FILE=./beheer/source_metadata.json
SOURCE_ARCHIVE_DIR=./beheer/bronarchief
LOCAL_SOURCES_DIR=./eigen-bronnen
```

Bestanden waarvoor archivering is toegestaan worden eenmaal per SHA-256
opgeslagen in de archiefmap. Neem bij een verhuizing het archief en de
bronbestanden met hun ontvangstbewijzen mee. Pas daarna de datastorepaden aan.
Bij bronverversing kan het eerdere bestand op inhoud worden
teruggevonden in het archief. Bewaar `run.json` en het bronregister intern.
Leg toestemming voor uitgifte vast in de
[publicatieconfiguratie](publicatierechten.md).

Start de productie opnieuw als het opslaan van een download is onderbroken.
Een eerdere cacheversie met ontvangstbewijs blijft beschikbaar. Ontbreekt het
bronbestand nog, dan wordt de download bij de volgende productie opnieuw geprobeerd.

## Een eigen bestand beschrijven

Bereken de SHA-256 van het gebruikte bestand, bijvoorbeeld met
`Get-FileHash -Algorithm SHA256 eigen_bag.gpkg` in PowerShell. Neem de hash
in kleine letters op als sleutel in het bronregister. Gebruik de gegevens uit
de levering. Voeg de oorspronkelijke URL toe als die bekend is.

```json
{
  "<sha256>": {
    "source": "BAG-levering",
    "supplier": "<leverancier>",
    "reference_date": "<peildatum>",
    "original_filename": "eigen_bag.gpkg",
    "license": "<licentie>",
    "rights": "<vastgestelde voorwaarden>",
    "archive_allowed": true
  }
}
```

Ook na productie kan een beheerder ontbrekende gegevens per SHA-256 aanvullen.
Staat een eigen bestand buiten de datastore, dan kan het met
`waterlagen.source_provenance.archive_local_source` en de vastgelegde SHA-256
aan het archief worden toegevoegd. Gebruik daarbij het gekozen profiel en
de hash die in het bronregister bij deze levering staat.

```python
from hashlib import file_digest
from pathlib import Path

from waterlagen.datastore import DataStore
from waterlagen.source_provenance import archive_local_source

profiel = DataStore(_env_file=Path("beheer/lvo.datastore"))
bestand = Path("levering/eigen_bag.gpkg")
with bestand.open("rb") as invoer:
    sha256 = file_digest(invoer, "sha256").hexdigest()
archive_local_source(profiel, bestand, sha256=sha256)
```

Gebruik voor publicatie een run met controleerbaar bronbewijs, inclusief
eerdere verwerking en toegestane archivering. Ontbreken de originele bytes
van een conversie, gebruik dan een nieuwe productie met bronbewijs.
Voor zelf aangeleverde AHN-rasters kun je een eigen mozaïek kiezen met
`--ahn-vrt`. Automatisch geselecteerde AHN-tegels vereisen per TIFF een
omzettingsbewijs met de oorspronkelijke download. Dezelfde eis geldt voor
beheerde BAG- en CBS-bronnen en omgezette gebiedsgrenzen. Bij de ontvangst
worden ook de gebruikte omzettingsinstellingen vastgelegd, zoals de
centimeteromzetting per AHN-blad. Voor een beheerd
BGT-archief, LIWO-raster en TOP10NL-bestand is een rechtstreeks
ontvangstbewijs vereist. Bij een expliciet gekozen eigen bestand wordt die
keuze in de bronrol vastgelegd.

## Een eerdere levering controleren

Een online levering kan veranderen. Bewaar de URL, het downloadtijdstip,
de bekende leveringsdatum of versie, de SHA-256, de voorwaarden en de
omzettingsstappen van de gebruikte levering. Houd onbekende datums open.
Een nieuwe download kan de oude alleen herstellen bij gelijke SHA-256.

Bij een ZIP met een GeoPackage kan de beheerder het gebruikte bestand
afzonderlijk archiveren met
`waterlagen.source_provenance.archive_extracted_geopackage(profiel, ontvangst)`.
Geef het omzettingsbewijs uit de bronketen mee. De functie controleert de
koppeling van ZIP-hash, bestandsnaam, omzetting en uitvoerhash, de
softwarerelease en de archieftoestemming. Het archiefexemplaar krijgt de
eigen hash van de gebruikte GeoPackage na eventuele CRS-controle.
De ZIP-hash blijft bij de oorspronkelijke download. Een ontbrekende ZIP
blijft zichtbaar bij de controle op volledige reproduceerbaarheid.

Bij een rechtstreeks ontvangen raster zoals LIWO is het raster zelf de
levering. Bij AHN blijven de ontvangen TIFF en de omzetting naar centimeters
afzonderlijke bestanden. Toets in alle gevallen de archiefrechten los van
de beschikbaarheid van een download en de toestemming voor uitgifte.

## Officiële softwarereleases bewijzen

Bereid vóór de productie een vertrouwde referentiemap voor. Gebruik
`SOFTWARE_REFERENCE_DIR` in `.datastore`; de standaardmap is
`source_data/_software_releases/`. Haal voor elke geïnstalleerde versie de
officiële wheel op. Bij gebruik van een productiezip zijn ook het officiële
GitHub-manifest en de productiezip nodig.

```python
from importlib.metadata import version

from waterlagen.datastore import DataStore
from waterlagen.official_releases import cache_official_bundle, cache_official_wheel

store = DataStore()
cache_official_wheel(store, "waterlagen", version("waterlagen"))
cache_official_wheel(store, "wswo-lagen", version("wswo-lagen"))
# Bij een productiezip: gebruik de release_tag uit productiepakket.json.
cache_official_bundle(store, "wswo-lagen-v2026.12.2")
```

Bewaar de referentiemap intern. De productie vergelijkt lokaal de werkelijk
geladen bestanden met de officiële wheels en registreert de software,
productieparameters en gebruikte tussenproducten onder `software_provenance`
in `run.json`. Een hergebruikt tussenproduct behoudt het bewijs van de
oorspronkelijke maker. De controle koppelt de gebruikte bronbestanden en
tussenuitvoer per bewerking aan hun rollen, namen en hashes. Voor de BAG-index
en de BAG/CBS-cache zijn de twee gebruikte pakketten vereist. Het CBS-verslagjaar
moet in de productie, cache en kwaliteitscontrole overeenkomen. Bij HydroDEM
staat het relatieve pad van ieder landgebruiksbestand in het bewijs en legt
het AHN-mozaïek vast welke bronbladen zijn gebruikt en welke zijn genormaliseerd.
Ook voor hergebruikt landgebruik moeten de verplichte bronnen en BAG-indexen
aanwezig zijn. Afwezige optionele bronnen blijven als lege bronrol zichtbaar.
De gebruikte codetabel moet overeenkomen met de tabel van de landgebruikrun.
Bij beheerde BGT moeten de gebruikte vlaklagen en het coördinatenstelsel
zijn vastgelegd bij de omzetting. Bij hergebruik blijft het bewijs van die
oorspronkelijke omzetting gelden. Bereken een tussenproduct opnieuw als
het bewijs van de gebruikte instellingen ontbreekt.
Bij een productiezip worden ook de bestanden, revisie, Git-commit en SHA-256
van `pixi.lock` gecontroleerd.

Regionale producties en ontwikkelruns blijven mogelijk. Publicatie vereist
passende officiële referenties en doorlopend bewijs. Maak bij ontbrekend bewijs
een nieuwe run met de officiële software. Bereken onbewezen omzettingen en
tussenproducten opnieuw. Gebruik `--refresh-sources` om bronnen opnieuw op te
halen en hun ontvangst vast te leggen. Gebruik alleen referenties uit een vertrouwde
kopie van PyPI en de GitHub-release. SHA-256 controleert de inhoud van bestanden.

## Archief en uitgifte uit elkaar houden

Een vastgelegd projectbesluit voor intern bewaren kan gelden voor meerdere
leveringen van dezelfde bron. Noteer de reikwijdte, de grondslag en de
besluitreferentie in `rights`. Benoem een onbekende bronlicentie uitdrukkelijk.
Leg alleen na zo'n besluit `archive_allowed` vast voor de betrokken bronnen.
Een expliciet verbod bij de bron, levering of ontvangst gaat voor. Een besluit
over archivering geeft geen toestemming voor openbare herdistributie. Bij een
open uitgiftebesluit blijven ook de aparte overdrachtseisen gelden.

Bij ruimtegebrek kan een beheerder `SOURCE_ARCHIVE_EXTRA_DIR` opnemen in
hetzelfde datastoreprofiel. Dit extra archief wordt alleen gelezen. Gebruik
dezelfde indeling met de eerste twee tekens van de SHA-256 als mapnaam en de
volledige hash als bestandsnaam. Een gecontroleerd exemplaar daar voorkomt een
dubbele kopie. Neem beide locaties mee bij overdracht van het interne archief.

Bij een ontbrekende transport-ZIP controleert de samenstelling ook de
gearchiveerde GeoPackage en het gekoppelde ontvangstbewijs. De interne controle
meldt de ontbrekende verpakking. Een afwijkende hash of een ontbrekende
omzettingsstap blokkeert de samenstelling. Dit geldt ook als de nieuwe online
levering inmiddels is veranderd.

## Een gepatchte release verantwoorden

Een openbaar beschikbare, reproduceerbare wijziging kan bij een stabiele
basisrelease worden verantwoord. De patch beschrijft per Python-module de
bytepositie, de verwijderde en ingevoegde UTF-8-tekst en beide bestandshashes.
Leg de SHA-256 van de wheel en de volledige module-inventaris voor en na de
wijziging vast. Publiceer de canonieke JSON in de softwarerepository onder
`docs/reference/patches/<sha256>.json`. Gebruik de volledige Git-commit.

1. Haal de openbare referentie op met
   `waterlagen.software_patch.cache_public_patch(store, commit=commit, sha256=digest)`.
   Bewaar de gecontroleerde kopie naast de releasereferenties.
2. Leg in `PatchEvidence` ook de openbare URL via `patch_url(commit, digest)`,
   de SHA-256 van de oorspronkelijke `run.json`, de hash van de controlekaart
   uit het kwaliteitsrapport en de beoordeelde impact vast.
3. Maak met `waterlagen.software_provenance.verified_patch_package(store, run, evidence)`
   het aanvullende pakketbewijs. Geef voor een tussenstap ook het pad via
   `dependency` als tuple van rollen mee. Bewaar dit bewijs in een aparte kopie
   van de metadata. Behoud de oorspronkelijke run en het volledige rapport.
4. Controleer het hele pakket. De openbare controle toetst de opgenomen patch
   en kwaliteitskoppeling zonder netwerk. De interne controle reconstrueert alle
   betrokken modules uit de officiële wheel en de afzonderlijke patchreferentie
   zonder de code uit te voeren. Controleer actuele bereikbaarheid opnieuw bij
   vrijgave. Alle reguliere eisen aan kwaliteit, licenties en uitgifte blijven gelden.

## Een wisselende TIFF-hash onderzoeken

Bij tegenstrijdige lezingen van dezelfde TIFF kan de beheerder op Windows
voor de duur van een controle `WATERLAGEN_TIFF_DIRECT_LEZEN=1` instellen.
De hashcontrole leest dan het volledige bestand in uitgelijnde blokken buiten
de Windows-bestandscache. Zie [Microsoft over file buffering](https://learn.microsoft.com/en-us/windows/win32/fileio/file-buffering).
Voor de bestanden zonder extensie in het bronarchief kan afzonderlijk
`WATERLAGEN_ARCHIEF_DIRECT_LEZEN=1` worden ingesteld. Dit geldt alleen voor
de indeling met de volledige SHA-256 als naam in de bijbehorende prefixmap.
De inhoudelijke rastercontrole blijft via GDAL lopen. Een leesfout, een
veranderde bestandsidentiteit of een afwijkende controlesom blokkeert nog
steeds de verificatie. Er is geen automatische terugval naar gebufferd lezen.

Vergelijk de uitkomsten met het oorspronkelijke bewijs. Bewaar afwijkende
metingen apart en onderzoek de computer bij wisselende uitkomsten. De directe
leeswijze levert geen diagnose van het geheugen of de opslaghardware.
