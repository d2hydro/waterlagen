---
editorial_status: ai
---

# Een publicatiepakket samenstellen

Volg [ADR-0004](../adr/0004-wswo-publicatiebesluiten.md) voor de vastgestelde overdracht, voorwaarden en resterende uitgeverstoets per laag.

[Installeer het WSWO-productiepakket](installatie.md). Kies één afgeronde
landelijke run, de interne `.datastore` met het bron- en softwarebewijs en
een [bevestigde `publicatie.toml`](publicatierechten.md). Controleer eerst
de [bronherkomst](bronherkomst.md) en [kwaliteit](kwaliteit.md) van de run.

## Met de Runmaker

Kies **Publicatie openen** in het startvenster of open **Publicatie** naast
**Basislagen maken**. Kies **Publicatiepakket maken**, selecteer de runmap en
bevestig of kies het interne datastoreprofiel. Selecteer de configuratie en
uitvoermap. Controleer de herkende laag, versie, datum en bestemming. Vul een
toelichting in. **Alleen opslaan** schrijft `run.bat`. **Opslaan en starten**
voert dezelfde opdracht uit. Met **Runscript openen…** laad je de keuzes
inclusief de vastgelegde publicatiedatum. De Runmaker onthoudt de laatst
gekozen configuratie en uitvoermap.

Kies **Publicatiepakket verifiëren** en selecteer de versiemap. De controle is
standaard **Openbaar**. Kies **Ook intern** en selecteer een datastoreprofiel
om bron- en releasebestanden te controleren. Het venster toont de meldingen en
links naar beide rapporten.

## Via de terminal

Voer de opdrachten uit vanuit de uitgepakte WSWO-zip. Laat
`--locked --environment wswo` weg in een ontwikkelcheckout. Na installatie
van `wswo-lagen` zijn `maak-publicatie` en `verifieer-publicatie` rechtstreeks
beschikbaar.

```console
pixi run --locked --environment wswo maak-publicatie --run "resultaten/dem/nederland/run01" --datastore "beheer/lvo.datastore" --config "beheer/publicatie.toml" --versie 2026.12.0 --datum 2026-12-15 --toelichting "Eerste landelijke uitgifte" --uitvoer "uitgiften"
pixi run --locked --environment wswo verifieer-publicatie "uitgiften/hydrodem/2026.12.0"
pixi run --locked --environment wswo verifieer-publicatie "uitgiften/hydrodem/2026.12.0" --datastore "beheer/lvo.datastore"
```

Laat `--datum` weg om de lokale dag van uitvoering te gebruiken. Een
expliciete datum heeft de vorm `YYYY-MM-DD`.

## Met Python

```python
from pathlib import Path

from wswo_lagen.publicatie import maak_publicatie, verifieer_publicatie

datastore = Path("beheer/lvo.datastore")
resultaat = maak_publicatie(
    run=Path("resultaten/dem/nederland/run01"),
    datastore=datastore,
    config=Path("beheer/publicatie.toml"),
    versie="2026.12.0",
    datum="2026-12-15",
    toelichting="Eerste landelijke uitgifte",
    uitvoer=Path("uitgiften"),
)
print(resultaat.report.verdict, resultaat.json_report, resultaat.html_report)
if resultaat.package is not None:
    openbaar = verifieer_publicatie(resultaat.package)
    intern = verifieer_publicatie(resultaat.package, datastore=datastore)
    print(openbaar.report.verdict, intern.report.verdict)
```

## Welke bestanden krijgt een afnemer?

Iedere laagversie bevat `README.md`, `RIGHTS.txt`, `METADATA.jsonld`,
`PROVENANCE.json`, `controle.gpkg` en `SHA256SUMS.txt`. De extra bestanden
hangen af van de laag.

| Laagmap | DCAT-distributies | Overige laagbestanden | Totaal |
| --- | --- | --- | ---: |
| `functioneel_landgebruik` | `functioneel_landgebruik.tif` | `functioneel_landgebruik_bronnen.tif`, `landgebruik_met_code.csv` en rasterbijlagen bij beide TIFFs | 13 |
| `hydrodem` | `dem.tif`, `dem_float.tif` | `dem_bron.tif`, `gebouwhoogten.gpkg` en rasterbijlagen bij alle drie de TIFFs | 16 |
| `inwoners` | `inwoners.gpkg`, `inwoners.parquet` | — | 8 |
| `autos` | `autos.gpkg`, `autos.parquet` | — | 8 |

### Schijfruimte en rasterbijlagen

De publicatie probeert per GeoTIFF een hardlink te maken. Dat lukt alleen
op hetzelfde volume met ondersteuning voor hardlinks. Anders schrijft de
publicatie een byte-identieke kopie. Reserveer in dat geval ook de ruimte
voor de rasters. GeoPackages en GeoParquets krijgen een eigen kopie.

Stel voor grote rasters in de omgeving van het publicatieproces
`WSWO_TIFF_HARDLINKS_VERPLICHT=1` in om kopiëren te voorkomen.
De publicatie stopt dan als een TIFF-hardlink mislukt. Controleer vooraf
of de run en de uitvoermap op hetzelfde volume staan.

Behandel beide TIFF-paden als alleen-lezen. Een wijziging aan de inhoud
via één hardlink verandert ook de andere. Iedere uitgifte heeft een eigen
`.tif.aux.xml` met de versiegebonden publicatiemetadata. Neem deze bijlage
mee bij verspreiding. De validatie controleert de productiehash van de TIFF
en de checksum van de bijlage.

Bij iedere TIFF staat een gelijknamige `.qml` en `.tif.aux.xml`. De
attribuuttabel staat ook in de TIFF. Lees waar de overige velden staan bij
[publicatiemetadata per bestandsformaat](publicatiemetadata.md#metadata-in-afzonderlijke-geobestanden).

GTI-mozaïeken, tegels, VRT’s, `nodata.gpkg`, de JSON-bronlegenda, productielogs
en overige werkbestanden blijven in de runmap. De interne datastore houdt
de originele bronnen, ontvangstbewijzen en officiële releasebestanden bij.
In het pakket verwijst `PROVENANCE.json` logisch naar dat bewijs.

## Versies en uitgifte door LVO

De lokale map wordt bijvoorbeeld `uitgiften/hydrodem/2026.12.0/`.
De datasetversie `YYYY.MM.revisie` staat los van de bronjaargangen en
softwareversies. Per laag en publicatiemaand stelt de Runmaker revisie `0`
voor, of de hoogste aanwezige revisie plus één. Geef een correctie een
nieuwe revisie. De controle blokkeert een bestaande bestemming.

Na bevestiging van de [publicatierechten](publicatierechten.md) verzorgt LVO
de online uitgifte op `<basis-URL>/<laag>/<versie>/`, bijvoorbeeld
`https://data.example.nl/wswo/hydrodem/2026.12.0/`. Iedere datasetcitatie en
bestandslink gebruikt de vaste versie-URL. LVO kan `<basis-URL>/<laag>/latest/`
laten verwijzen naar de nieuwste uitgifte. Samenstellen geeft het pakket
lokaal vrij. De uitgifte op de website is een aparte handeling van LVO.

## Teksten corrigeren vóór vrijgave

Bij een nog niet vrijgegeven landelijke overdracht kan de datasetversie
gelijk blijven als alleen de tekst wijzigt. Bewaar de vijf oorspronkelijke
documenten apart, inclusief de eerder gecontroleerde SHA-256 van
`SHA256SUMS.txt`. Bewaar ook de controlerapporten. Een open rechtentoets,
waarschuwing of integriteitsblokkade blijft van kracht.

De Python-functie
`wswo_lagen.publication_revision.render_transfer_revision` krijgt de map
met de vijf documenten, een `TransferRevision` en de nieuwe versietoelichting.
Vul de oorspronkelijke toelichting en manifesthash in uit het bestaande
bewijs. Gebruik het EPSG-nummer, de DEM-schaalfactor en zo nodig de
LIWO-celgrootte uit de bestandskoppen. Neem de toepasselijke MIT-teksten
uit de gebruikte softwareleveringen over.

De functie geeft de documenten als bytes terug. Versie 2 voegt `index.html` toe aan de inventaris en het manifest. Bekijk bijvoorbeeld
`documenten["README.md"].decode("utf-8")`. De formuleringen voor deze
overdracht liggen vast in de wheel onder `templates/publicatie`.
Gebruik standaard `overdracht-v2`. Deze versie gebruikt de oorspronkelijke
deeltemplates waar de tekst ongewijzigd is. Versie 1 blijft beschikbaar om
bestaande pakketten met de toenmalige tekst te controleren.

Neem voor een tekstcorrectie van versie 1 de bestaande `TransferRevision`
over met `template="overdracht-v2"` en zet `corrected_manifest_sha256` op
de vooraf gecontroleerde hash van de huidige `SHA256SUMS.txt`. Behoud het
oorspronkelijke manifest, de versietoelichting en alle besluiten in de
herkomst. Geef bij deze stap geen nieuwe configuratie mee.

Lees voor de puntlagen de velden en bestaande controletellingen met
`point_evidence(pakketmap, bewijs.quality)` en vul daarmee `points` in.
De functie leest de bestandsschema’s en de bestaande buurtcontroletabel.
Voer geen nieuwe toedeling uit. De applicatie valideert bij reguliere
pakketcontrole ook deze oorzaken. Een tekort zonder onderbouwde oorzaak
wordt niet als een gevolg van ontbrekende woon-VBO’s beschreven.

Wijzig bijvoorbeeld een aandachtspunt in
`overdracht-v2/dem/aandachtspunten.md.j2` tijdens het ontwerp van deze
tekstversie. Bekijk met `documenten["README.md"].decode("utf-8")` het
resultaat en schrijf de bijbehorende pagina met
`(voorbeeldmap / "index.html").write_bytes(documenten["index.html"])`
naar een afzonderlijke voorbeeldmap. De HTML gebruikt dezelfde inhoud,
zonder externe scripts of stijlen. Gebruik na uitgifte voor wijzigingen
een volgende templateversie.

De conceptleeswijzer gebruikt de rasterpaletten en de opgeslagen
productieparameters. Controleer de weergegeven codes tegen de bronselectie,
de rasterattribuuttabellen en de stijlen. Vergelijk bij de puntlagen de
veldnamen met beide bestandsformaten. De vloerpeilregel volgt de zoekstappen,
het percentiel en de opslag van de run. De dekking buiten open water komt uit
het oorspronkelijke kwaliteitsrapport.

De conceptleeswijzer bevat geen interne statusmelding. Bij open bronvragen
zonder afzonderlijk productbesluit blijft de licentie beoogd. Dan verwijst de distributie in de metadata naar
`RIGHTS.txt` zonder een definitieve licentie toe te kennen. De toegangsstatus van de interne documenten is standaard `NON_PUBLIC`.

Een afzonderlijke bevestiging van de productlicentie voor het openbare pakket
wordt vastgelegd met `ProductLicenseDecision`. Voeg aan de bestaande redactie
`product_license` toe met de besluitreferentie, de SHA-256 van het huidige
manifest en de bestaande licentie uit `rights.license`. Pas
`render_transfer_revision` toe op de bestaande documenten. De leeswijzer,
HTML, rechtenverklaring, dataset en distributies vermelden dan de vastgestelde
licentie. De voorwaarden en beoordelingen van de bronnen blijven apart staan.

Bij een expliciete keuze voor een definitief lokaal pakket met `PUBLIC`
kan de uitgever de bestaande versie 2 afzonderlijk omzetten met
`render_transfer_revision`. Behoud de vastgelegde redactie en voeg alleen
`public_access=PublicAccess(reference=opdracht, previous_manifest_sha256=manifesthash)`
toe. Gebruik de vastgelegde SHA-256 van het direct voorgaande manifest.
De leeswijzer en HTML blijven gelijk. De rechtenverklaring noemt de
openstaande bronvragen en de uitgever die de HVD-beoordeling doet.

Deze aanduiding wijzigt geen productlicentie, technisch oordeel of
toepasselijkheid van wetgeving. Het kwaliteitsbewijs blijft gekoppeld
aan de oorspronkelijke productie. Eerdere integriteitsbevindingen blijven
van kracht bij verificatie. Deze stap verzorgt geen externe uitgifte.

De eindredactie met `Delivery` sluit aan op de SHA-256 van het manifest na
het productbesluit. Bewaar het hoofdstuk met openstaande beoordelingen in
het interne overdrachtsrapport met `render_internal_reviews`. De onderliggende
besluiten blijven behouden.
Bij inwoners komt de vergelijkbare CBS-referentie rechtstreeks uit
`comparable_reference` van de huishoudensmethode.

Bij functioneel landgebruik blijft de gebruikte OSM-tussenbank
`drinkwaterlocaties.gpkg` in het interne bronarchief. De openbare inventaris
bevat uitsluitend de productbestanden en documentatie. Geef de OSM-vermelding,
de ODbL-verwijzing en links naar de gebruikte code en beoordelingen op in de
leeswijzer, HTML en rechtenverklaring. De metadata vermeldt beide links
als relaties. De renderer ontleent de tag aan de waterlagen-release van de
omzettingsstap en vergelijkt de invoerhash van de beoordelingen met het
bronbewijs. Zie ook [ADR-0004](../adr/0004-wswo-publicatiebesluiten.md).

Gebruik een afzonderlijke stagingmap en controleer de identiteit van alle
overige bestanden tegen het oorspronkelijke pakket. Behandel hardlinks als
alleen-lezen. Een wijziging van de bestandsinhoud raakt beide mappen.
Leg vast welke controles opnieuw zijn gedaan. De documentcontrole geeft
geen nieuw oordeel over de bronbestanden of geografische gegevens. Gebruik
voor reguliere verificatie een versie van de software die het vastgelegde
templateprofiel ondersteunt.

## Een bestaand pakket verifiëren

**Openbaar** controleert de pakketbestanden, SHA-256, versie, metadata,
rechten, openbaar softwarebewijs en kwaliteitscijfers. Deze controle werkt
offline met alleen de pakketmap, ook bij een ingesteld datastoreprofiel.
Het rapport vermeldt welke interne bron- en releasecontroles ontbreken.
Bij verplaatsing moeten herkenbare laag- en versiemappen met de metadata
overeenkomen.

**Ook intern** toetst aanvullend de gebruikte bronbestanden en officiële
softwarereleases, ook van hergebruikte tussenproducten. Selecteer daarvoor
expliciet de `.datastore` die naar het interne archief en de releasebestanden
wijst. De controle werkt ook met een verplaatste datastore. Pas bij
verplaatsing de profielpaden aan of behoud de relatieve indeling. Een
ontbrekend of onleesbaar profiel blokkeert de gevraagde interne controle.
Het pakket en het interne archief blijven intact.

`SHA256SUMS.txt` omvat elk ander pakketbestand. Een geldige checksum toont
overeenkomst met de meegeleverde lijst. Authenticiteit van de uitgever
vereist een vertrouwde herkomst voor het pakket of checksummanifest.

## Rapporteer en herstel

Open `publicatiecontrole.html` voor het oordeel, de getroffen bestanden en
de herstelacties. `publicatiecontrole.json` bevat dezelfde bevindingen voor
verdere verwerking. Iedere poging krijgt een eigen map onder
`~/Waterlagen/publicatiecontroles/`. De Runmaker en terminal tonen de paden.
Rapportage vereist een schrijfbare map buiten de gekozen run of uitgifte.
Houd ook de uitvoermap en het bronarchief buiten bestaande pakketten.

- **Waarschuwing:** controleer de locaties in `controle.gpkg`. Een verklaard
  dekkingsprobleem kan samengaan met vrijgave.
- **Geblokkeerd:** herstel het genoemde bron-, release- of kwaliteitsbewijs
  of de uitgiftebesluiten. Herstel bronarchiefkopieën uitsluitend met de
  vastgelegde SHA-256. Hervat productie voor een afgebroken kwaliteitsmeting
  en gebruik een nieuwe run bij gewijzigde invoer. Stel daarna opnieuw samen.
- **Bestaande versie:** behoud de eerder vrijgegeven map en kies een nieuwe
  revisie voor de correctie.

Bij vrijgave wordt de gecontroleerde tijdelijke map verplaatst naar de
definitieve versiemap. Bij een blokkade blijven productie en bestaande
uitgiften beschikbaar. Gebruik op Windows padnamen zonder afsluitende punten
of spaties.

## Vier offline voorbeeldpakketten

Bekijk de [JSON-LD-leesvoorbeelden en het veldcontract](../reference/publicatievelden.md).
Maak de vier complete proefpakketten vanuit een ontwikkelcheckout met Pixi.
De test gebruikt kleine fixtures en bevestigde proefbesluiten. De pakketten
bevatten hun eigen metadata, controles, stijlen en checksums.

```powershell
$env:WATERLAGEN_PUBLICATIEVOORBEELDEN = '.tmp/publicatievoorbeelden'
pixi run --locked python -m pytest -q -s tests/test_publication_verification.py::test_verifies_publications_offline_without_run_or_ambient_profile
```

De vier laagmappen staan in `.tmp/publicatievoorbeelden/pakketten`. In
`controles/` staan de rapporten voor samenstellen en verificatie. Kies een
vrije mapnaam voor een volgende proef. Op Linux stel je dezelfde variabele
in met `export WATERLAGEN_PUBLICATIEVOORBEELDEN=.tmp/publicatievoorbeelden`.
De proef toont openbare verificatie zonder bron- of runmap en interne
verificatie met een verplaatst archief en releasebewijs. De SHA-256-lijsten
gelden per poging. Productietijdstippen en geobestanden kunnen tussen
omgevingen verschillen.
