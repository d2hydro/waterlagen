---
editorial_status: ai
---

# Opslag kiezen

<span id="beginnen-zonder-instellingen"></span>

1. Open de Runmaker en klap **Mappen en bestanden** open. Standaard staan de downloads in `data/source_data/` en de resultaten in `data/processed_data/`.
2. Kies **Andere kiezen…** om een bestaand `.datastore`-bestand te openen. Gebruik **Opslaan als…** om eigen instellingen te bewaren.
3. Kies onder **Basisbronnen** zo nodig een gedeelde bronmap of een eigen bestand. Relatieve paden beginnen in de map van het datastorebestand.

<span id="gegevens-ergens-anders-bewaren"></span>

??? info "Bronpaden, AHN en het landgebruikarchief instellen"

    ```text
    DATA_DIR=./data
    SOURCE_DATA_DIR=${DATA_DIR}/source_data
    FUNCTIONEEL_LANDGEBRUIK_DATA_DIR=//server/archief/functioneel_landgebruik
    AHN_DATA_DIR=E:/Hoogtedata/AHN
    AHN4_DATA_DIR=P:/Archief/AHN4/dtm_05
    AHN_DOWNLOAD_DIR=./data/source_data/ahn_aanvullingen
    TOP10NL_FILE=P:/Basisdata/mijn_top10nl.gpkg
    ```

    AHN-tegels staan standaard onder `source_data/ahn/ahn<generatie>/<product>/<bladtype>/`. Producten zijn `dtm_05`, `dtm_5`, `dsm_05` en `dsm_5`. Het bladtype is `top` voor TOP-bladen of `km` voor kilometerbladen. Alleen gebruikte mappen worden aangemaakt.

    Met `AHN_DATA_DIR` kies je een gedeelde hoofdmap. Met `AHN4_DATA_DIR` tot en met `AHN6_DATA_DIR` kies je een map voor één generatie. Bestaande bronmappen en eerder gedownloade tegels blijven bruikbaar. Bij een alleen-lezen bronmap worden ontbrekende tegels lokaal aangevuld onder `source_data/ahn/`. Klap **AHN** open in de datastore om **AHN-downloadmap** te wijzigen (`AHN_DOWNLOAD_DIR`). Daar krijgen aanvullingen dezelfde indeling per generatie, product en bladtype.

    Nieuwe downloads worden standaard opgeslagen als Int16-centimeters met schaal 0,01 m. Zet `M_TO_CM=false` in `.env` om nieuwe downloads als Float32-meters op te slaan. Geldige bestaande tegels blijven beschikbaar in hun oorspronkelijke opslagformaat.

    AHN-terreinbladen voor productie worden bij eerste gebruik volledig gecontroleerd. De controle wordt herhaald als het bestand of een bijbehorend masker, metadata- of overzichtsbestand verandert.

    In `source_data/ahn/` staan de indexen van de beschikbare terreinbladen, bijvoorbeeld `ahn5_dtm_05_top.gti.gpkg` en `ahn5_dtm_05_km.gti.gpkg`. `ahn_latest_dtm_05.gti.gpkg` toont per locatie de nieuwste gevalideerde kilometertegel in de lokale broncache. Bij een herdownload krijgt de nieuwe revisie een eigen pad, zodat lopende en hervatte producties hun oorspronkelijke blad behouden.

    Paden kunnen ook als omgevingsvariabele worden gezet, bijvoorbeeld `AHN_DATA_DIR`. Een relatief pad geldt dan vanaf de werkmap. Met een gekozen datastorebestand gelden alleen de paden uit dat bestand.

    Onder **Basisbronnen** kies je per bron de opslagmap. Klap **AHN** open voor de tegelmappen van AHN6, AHN5 en AHN4. Klap **BAG**, **BGT**, **BRP** of **TOP10NL** open om een eigen GeoPackage te kiezen. **Resultatenmap kiezen…** onder **Meer runinstellingen** geldt voor één run. Met `--ahn-download-dir MAP` kun je voor één run een andere AHN-downloadmap gebruiken.

    Onder **Opslag → Landgebruikarchief** kun je bestaande landgebruikruns aanwijzen. Een nieuwe DEM-run zoekt eerst in dit archief en daarna in de actieve resultatenmap. Als landgebruik automatisch wordt berekend, komt de nieuwe run in de actieve resultatenmap. Bij hervatten blijft de vastgelegde landgebruikrun gekoppeld. [DEM produceren](dem.md)


## Hoogtelegenda

De beheerde AHN-indexen en de DEM gebruiken dezelfde doorlopende omgekeerde Spectral-kleurenschaal. Deze loopt van blauw bij −2 m NAP tot rood bij 50 m NAP. Hoogtes buiten het bereik houden de eindkleur. NoData is transparant.

Stel desgewenst twee eindige, oplopende grenzen in `.env` in. Bijvoorbeeld voor 0–40 m NAP:

```dotenv
ELEVATION_STYLE_MIN_M=0
ELEVATION_STYLE_MAX_M=40
```

De stijl wordt bijgewerkt zodra een productie of download de beheerde AHN-index voorbereidt. Hervat een DEM-run met dezelfde invoer en `--resume` om de legenda bij te werken. De bestaande hoogtes en berekende tegels worden hergebruikt. [Openen in QGIS](dem-controleren.md#hoogtelegenda-in-qgis)

## Productiemappen

Open `processed_data/<product>/<gebied>/<run-id>/`. Bekijk `run.json` voor de status en `productie.log` voor de voortgang. Bewaar de runmap en tussenbestanden om te kunnen hervatten.

??? info "Bronnen van een productie terugvinden"

    Voor de vier WSWO-basislagen kun je [bronherkomst en archivering vastleggen](bronherkomst.md), ook voor eigen bestanden.

    Bij automatisch geselecteerde [AHN-invoer](../bronlagen/ahn.md) staan onder `source_provenance.ahn` de gebruikte kaartbladen met generatie, publicatiegegevens en lokale bronbestanden. Laat de TIFF's, begeleidende rasterbestanden en de GTI op hun vastgelegde paden staan om te kunnen hervatten. Bij eerste gebruik wordt een herkenbare AHN-VRT automatisch omgezet naar GTI als de oorspronkelijke bladselectie en rasterweergave aantoonbaar behouden blijven. De VRT blijft bewaard.

    Voor een oudere run met onvolledige bronregistratie is een controleerbaar AHN-bronmozaïek nodig om te kunnen hervatten. Kies een nieuwe runnaam als dat mozaïek ontbreekt of als vastgelegde bronbestanden zijn gewijzigd. Bij een DEM-run verwijst `landuse_dependency.path` naar de gebruikte landgebruikrun, ook als deze automatisch is aangemaakt.

<span id="openbare-brandbronnen"></span>

??? info "BGT, OSM en TOP10NL hergebruiken"

    BGT en OSM worden per gebied bewaard; TOP10NL wordt landelijk gedeeld. Het productielog vermeldt het gebruikte pad. Houd de bronbestanden en hun JSON bij elkaar, ook voor hervatten. [Brandlagen kiezen](afwateringseenheden.md#test-met-eigen-gebied-en-brandlagen)

<span id="workers-voor-landgebruik-en-dem"></span>

??? info "Aantal workers kiezen"

    `FUNCTIONEEL_LANDGEBRUIK_WORKERS` is standaard 4; `DEM_WORKERS` is standaard 1.
    Beide zijn positieve gehele getallen, instelbaar via `.env` of de omgeving.
    `--workers` heeft voorrang voor de aangeroepen workflow. Automatische
    landgebruikproductie vanuit DEM gebruikt de eigen landgebruikinstelling.
    Workers mogen bij hervatten veranderen zonder de uitvoer opnieuw te maken.
