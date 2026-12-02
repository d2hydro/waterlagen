---
editorial_status: ai
---

# Opslag van gegevens

## Beginnen zonder instellingen

Standaard staan downloads in `data/source_data/` en resultaten in `data/processed_data/` onder de projectmap. Opslagmappen mogen leeg zijn. Waterlagen maakt de benodigde mappen aan en haalt openbare brondata op zodra een run ze nodig heeft. Kies je zelf een GeoPackage, dan moet dat bestand op het ingestelde pad staan.

## Gegevens ergens anders bewaren

Open **Datastore kiezen** en kies een `.datastore`. Controleer de paden, wijzig zo nodig een bron en klik op **Runmaker openen**. Gebruik **Opslaan als…** voor een eigen bestand. Relatieve paden beginnen bij de map van het datastorebestand.

```text
DATA_DIR=./data
SOURCE_DATA_DIR=${DATA_DIR}/source_data
FUNCTIONEEL_LANDGEBRUIK_DATA_DIR=//server/archief/functioneel_landgebruik
AHN_DATA_DIR=E:/Hoogtedata/AHN
AHN4_DATA_DIR=P:/Archief/AHN4/dtm_05
TOP10NL_FILE=P:/Basisdata/mijn_top10nl.gpkg
```

`AHN_DATA_DIR` verwijst naar een map met de submappen `AHN4`, `AHN5` en `AHN6`. `AHN4_DATA_DIR` tot en met `AHN6_DATA_DIR` verwijzen direct naar de tegels van één generatie. Is een gedeelde map alleen-lezen, dan kiest u met `--ahn-download-dir MAP` waar ontbrekende tegels komen; ze staan dan in `MAP/AHN4` tot en met `MAP/AHN6`.

Paden kunnen ook als omgevingsvariabele worden gezet, bijvoorbeeld `AHN_DATA_DIR`. Een relatief pad geldt dan vanaf de werkmap. Met een gekozen datastorebestand gelden alleen de paden uit dat bestand.

Onder **Basisbronnen** kies je per bron de opslagmap. Klap **AHN** open voor de tegelmappen van AHN6, AHN5 en AHN4. Klap **BAG**, **BGT**, **BRP** of **TOP10NL** open om een eigen GeoPackage te kiezen. **Resultatenmap kiezen…** bij de runnaam geldt voor één run.

Onder **Opslag ? Landgebruikarchief** kun je bestaande landgebruikruns aanwijzen. Een nieuwe DEM-run zoekt eerst in dit archief en daarna in de actieve resultatenmap. Als landgebruik automatisch wordt berekend, komt de nieuwe run in de actieve resultatenmap. Bij hervatten blijft de vastgelegde landgebruikrun gekoppeld. [DEM produceren](dem.md)

## Productiemappen

Elke productie heeft een eigen map: `processed_data/<product>/<gebied>/<run-id>/`. Bekijk `run.json` voor de status en instellingen en `productie.log` voor het verloop. Gebruik een nieuwe runnaam bij gewijzigde invoer, softwareversie of rekeninstellingen. Bewaar de tussenbestanden om te kunnen hervatten.

## Openbare brandbronnen

BGT en OSM worden per gebied bewaard; TOP10NL wordt landelijk gedeeld. Het productielog vermeldt het gebruikte pad. Houd de bronbestanden en hun JSON bij elkaar, ook voor hervatten. [Brandlagen kiezen](afwateringseenheden.md#test-met-eigen-gebied-en-brandlagen)

## Workers voor landgebruik en DEM

`FUNCTIONEEL_LANDGEBRUIK_WORKERS` is standaard 4; `DEM_WORKERS` is standaard 1.
Beide zijn positieve gehele getallen, instelbaar via `.env` of de omgeving.
`--workers` heeft voorrang voor de aangeroepen workflow. Automatische
landgebruikproductie vanuit DEM gebruikt de eigen landgebruikinstelling.
Workers mogen bij hervatten veranderen zonder de uitvoer opnieuw te maken.
