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
    AHN_DOWNLOAD_DIR=./data/source_data/ahn_downloads
    TOP10NL_FILE=P:/Basisdata/mijn_top10nl.gpkg
    ```

    `AHN_DATA_DIR` verwijst naar een map met de submappen `AHN4`, `AHN5` en `AHN6`. `AHN4_DATA_DIR` tot en met `AHN6_DATA_DIR` verwijzen direct naar de tegels van één generatie. Bij een alleen-lezen bronmap bewaart Waterlagen ontbrekende tegels standaard in `ahn_downloads` onder de brongegevensmap. Klap **AHN** open in de datastore om **AHN-downloadmap** te wijzigen (`AHN_DOWNLOAD_DIR`). De tegels komen in submappen `AHN4`, `AHN5` en `AHN6`.

    Paden kunnen ook als omgevingsvariabele worden gezet, bijvoorbeeld `AHN_DATA_DIR`. Een relatief pad geldt dan vanaf de werkmap. Met een gekozen datastorebestand gelden alleen de paden uit dat bestand.

    Onder **Basisbronnen** kies je per bron de opslagmap. Klap **AHN** open voor de tegelmappen van AHN6, AHN5 en AHN4. Klap **BAG**, **BGT**, **BRP** of **TOP10NL** open om een eigen GeoPackage te kiezen. **Resultatenmap kiezen…** onder **Meer runinstellingen** geldt voor één run. Met `--ahn-download-dir MAP` kun je voor één run een andere AHN-downloadmap gebruiken.

    Onder **Opslag → Landgebruikarchief** kun je bestaande landgebruikruns aanwijzen. Een nieuwe DEM-run zoekt eerst in dit archief en daarna in de actieve resultatenmap. Als landgebruik automatisch wordt berekend, komt de nieuwe run in de actieve resultatenmap. Bij hervatten blijft de vastgelegde landgebruikrun gekoppeld. [DEM produceren](dem.md)


## Productiemappen

Open `processed_data/<product>/<gebied>/<run-id>/`. Bekijk `run.json` voor de status en `productie.log` voor de voortgang. Bewaar de runmap en tussenbestanden om te kunnen hervatten.

??? info "Bronnen van een productie terugvinden"

    Bij automatisch geselecteerde [AHN-invoer](../bronlagen/ahn.md) staan onder `source_provenance.ahn` de gebruikte kaartbladen met generatie, publicatiegegevens en lokale bronbestanden. De download-URL komt uit de geraadpleegde catalogus. Bij expliciet opgegeven lokale bronbestanden is de herkomst onbekend. Bij een DEM-run verwijst `landuse_dependency.path` naar de gebruikte landgebruikrun, ook als deze automatisch is aangemaakt.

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
