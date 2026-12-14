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

Laat de beheerder vóór het downloaden vastleggen welke bronnen intern bewaard
mogen worden. Neem ook de rechten van bronbestanden mee die vóór verwerking
alleen tijdelijk beschikbaar zijn, zoals een ZIP-bestand of een antwoord van
de CBS- of OSM-dienst. Voor bekende downloadbronnen kan in
`source_metadata.json` vooraf een regel zoals `"source:Wijk- en Buurtkaart"`
worden opgenomen met de vastgestelde licentie, rechten en `archive_allowed`.
Gebruik voor een versie of peildatum die per levering verschilt een regel per
SHA-256.

Standaard staan het register en het archief onder `source_data/`. Kies
eventueel andere locaties in `.datastore`.

```dotenv
SOURCE_METADATA_FILE=./beheer/source_metadata.json
SOURCE_ARCHIVE_DIR=./beheer/bronarchief
LOCAL_SOURCES_DIR=./eigen-bronnen
```

Bestanden waarvoor archivering is toegestaan worden eenmaal per SHA-256
opgeslagen in de archiefmap. Bewaar die map bij een verhuizing en pas de
datastorepaden aan. Bij bronverversing kan het eerdere bestand op inhoud worden
teruggevonden in het archief. Bewaar `run.json` en het bronregister intern.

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
aan het archief worden toegevoegd. Een bestaande run zonder bronbewijs kan
bruikbaar blijven voor berekeningen. Voor publicatie is aantoonbaar bewijs
nodig, ook van eerdere verwerking en toegestane archivering. Ontbreken de
originele bytes van een conversie, gebruik dan een nieuwe productie met bronbewijs.
Voor zelf aangeleverde AHN-rasters kun je een eigen mozaïek kiezen met
`--ahn-vrt`. Bij automatisch geselecteerde AHN-tegels uit de downloadcache
wordt ook het ontvangstbewijs van de TIFF of ZIP gecontroleerd.
