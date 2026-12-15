---
editorial_status: ai
---

# Veldcontract publicatiemetadata

Dit contract legt de WSWO-weergave vast van DCAT-AP-NL 3.0 (26 mei 2025),
DCAT-AP 3.0.0 en DQV. Per rij staat de verplichting en kardinaliteit van de
uitvoer. **V** is verplicht, **A** aanbevolen, **C** conditioneel, **O**
optioneel en **—** een WSWO-uitbreiding of een zelfstandig bewijsveld. Een
object met `@id` is een IRI. Nederlandse labels hebben `@language: nl`.
Numerieke RDF-typen worden expliciet aangegeven.
[DCAT-AP-NL](https://docs.geostandaarden.nl/dcat/def-st-dcat-ap-nl30-20250526/#klassen)
[DCAT-AP](https://semiceu.github.io/DCAT-AP/releases/3.0.0/)
[DQV](https://www.w3.org/TR/vocab-dqv/)

## Metadata per laag

Deze leesvoorbeelden gebruiken synthetische contractfixtures met illustratieve
URI’s. [Reproduceer de vier complete voorbeeldpakketten](../produceren/publicatiepakket.md#vier-offline-voorbeeldpakketten)
voor bijpassende geobestanden, controlekaarten en SHA-256-lijsten. Gebruik per
set de metadata en het productiebewijs uit dezelfde map.

| Laag | DCAT-record | Productiebewijs |
| --- | --- | --- |
| Functioneel landgebruik | [METADATA.jsonld](voorbeelden/metadata/functioneel_landgebruik/METADATA.jsonld) | [PROVENANCE.json](voorbeelden/metadata/functioneel_landgebruik/PROVENANCE.json) |
| HydroDEM | [METADATA.jsonld](voorbeelden/metadata/hydrodem/METADATA.jsonld) | [PROVENANCE.json](voorbeelden/metadata/hydrodem/PROVENANCE.json) |
| Inwoners | [METADATA.jsonld](voorbeelden/metadata/inwoners/METADATA.jsonld) | [PROVENANCE.json](voorbeelden/metadata/inwoners/PROVENANCE.json) |
| Personenauto’s | [METADATA.jsonld](voorbeelden/metadata/autos/METADATA.jsonld) | [PROVENANCE.json](voorbeelden/metadata/autos/PROVENANCE.json) |

### Datasetniveau

| Veld | Betekenis en bereik | Profiel | WSWO en voorwaarde | Herkomst en voorbeeld |
| --- | --- | --- | --- | --- |
| `@context` | Selectie van bekende voorvoegsels, inline object | — | V, 1 | Contract; `dcat` verwijst naar de DCAT-namespace |
| `@id` | Identiteit van de dataset, IRI | — | V, 1 | Rechtenprofiel, laag en publicatieversie; `…/hydrodem/2026.12.0/` |
| `@type` | RDF-klasse | — | V, 1 | `dcat:Dataset` |
| `dct:identifier` | Persistente identificatie, literal | V | V, 1 | Dezelfde versie-URI als `@id`, als tekst |
| `dct:title` | Nederlandstalige naam | V | V, 1 | Rechtenprofiel; HydroDEM Nederland |
| `dct:description` | Nederlandstalige beschrijving | V | V, 1 | Rechtenprofiel; landsdekkend hoogteraster voor hydrologische toepassingen |
| `dct:conformsTo` | Toegepaste standaard, `dct:Standard` | O | V, 1 | Vaste URI van DCAT-AP-NL 3.0 van 26 mei 2025 |
| `dct:accessRights` | Toegang, `dct:RightsStatement` | V | V, 1 | EU access-right `PUBLIC`, openbaar uitgiftepakket |
| `dct:creator` | Productieverantwoordelijke, `foaf:Agent` | V | V, 1 | Bevestigd LVO, organisatie-URI en naam |
| `dct:publisher` | Uitgevende organisatie, `foaf:Agent` | V | V, 1 | Dezelfde bevestigde LVO-organisatie |
| `dcat:contactPoint` | Contactpersoon of service, `vcard:Kind` | V | V, 1 | Bevestigde contact-URI met naam en `vcard:hasURL` |
| `dcat:theme` | EU-themaconcepten, `skos:Concept` | V | V, 1..n | ENVI voor landgebruik en HydroDEM, SOCI voor inwoners, TRAN voor auto’s |
| `dcat:keyword` | Trefwoorden, Nederlandstalige literals | A | V, 5 gemeenschappelijke en 2..n laagwoorden | Rechtenprofiel; WSWO, WaterSchadeSchatter, overstromingsschade, waterveiligheid, Nederland en bijvoorbeeld hoogte, maaiveld, vloerpeil, AHN |
| `dcat:version` | Uitgifteversie, literal | O | V, 1 | `2026.12.0` |
| `adms:versionNotes` | Versietoelichting, Nederlandstalige literal | O | V, 1 | Meegegeven toelichting bij de publicatie |
| `dct:issued` | Uitgiftedatum, `xsd:date` | O | V, 1 | Meegegeven datum; `2026-12-15` |
| `dct:language` | Taal, `dct:LinguisticSystem` | O | V, 1 | EU language `NLD` |
| `dct:spatial` | Geografische dekking, `dct:Location` | A | V, 1 | EU country `NLD` voor landelijke producties |
| `dcat:spatialResolutionInMeters` | Resolutie, `xsd:decimal` | O | C, 1 voor rasters | Wortel uit de gemeten celoppervlakte van het vierkante grid; `0.5` |
| `dct:temporal` | Tijdvak, `dct:PeriodOfTime` | A | C, 1 voor het vastgelegde CBS-verslagjaar | Kwaliteitsbewijs, bijvoorbeeld verslagjaar 2025. De rasteruitgiften combineren bronmomenten. Brondata en versies staan bij de bronnen. |
| `dcat:landingPage` | Persoonlijk raadpleegbare versie, `foaf:Document` | A | V, 1 | Vaste versie-URI |
| `foaf:page` | Functionele documentatie, `foaf:Document` | O | V, 1 | Laagdocumentatie, bijvoorbeeld `…/bewerkte-lagen/dem/` |
| `dct:bibliographicCitation` | Volledige datasetcitatie, Nederlandstalige literal | — | V, 1 | LVO, uitgiftejaar, titel, versie, [Dataset] en versie-URI |
| `prov:qualifiedAttribution` | Toeschrijving, `prov:Attribution` | O | V, 2..n | Bevestigde credits voor methodiek en software voor D2Hydro en Hoes Wateradvies |
| `prov:wasGeneratedBy` | Productieactiviteit, `prov:Activity` | O | V, 1 | Openbare runidentiteit, tijdstippen en gebruikte softwarereleases |
| `prov:wasDerivedFrom` | Compacte bronbeschrijving, `prov:Entity` | — | V, 1..n | Geverifieerde bronclaims per naam, leverancier, versie en peildatum |
| `dct:provenance` | Productiebewijs, `dct:ProvenanceStatement` | O | V, 1 | Vaste versie-URI van `PROVENANCE.json` |
| `dcat:distribution` | Hoofdbestand, `dcat:Distribution` | A | V, 1 voor landgebruik, 2 voor de andere lagen | Exact de distributies uit de vaste inventaris |
| `dct:relation` | Begeleidend bestand, resource | O | V, alle overige bestanden behalve het DCAT-record | `…/controle.gpkg` en o.a. `…/PROVENANCE.json` met SHA-256 |
| `dqv:hasQualityMeasurement` | Kwaliteitsmeting, `dqv:QualityMeasurement` | — | V, 1..n | Gemeten rasterdekking of CBS-verschillen |
| `dcatap:applicableLegislation` | Toepasselijk rechtsmiddel, `eli:LegalResource` | C | C, 1..n bij bevestigd toepasselijk besluit | Rechtenprofiel; eventueel Verordening 2023/138 |
| `dcatap:hvdCategory` | HVD-categorie, `skos:Concept` | C | C, 1..n bij bevestigd HVD-besluit | EU HVD-waardelijst; geospatiale gegevens `c_ac64a52d` |

### Distributie, relaties en herkomstnodes

| Niveau en veld | Betekenis en bereik | Profiel | WSWO en voorwaarde | Herkomst en voorbeeld |
| --- | --- | --- | --- | --- |
| Distributie `@id`, `@type` | IRI, klasse | — | V, elk 1 | Versie-URL plus bestandsnaam en `#distributie`; `dcat:Distribution` |
| Distributie `dct:title` | Bestandsbetekenis, tekst | O | V, 1 | Vaste inventaris; HydroDEM in meters NAP (Float32) |
| Distributie `dct:description` | Toelichting op het databestand | A | V, 1 | Betekenis van dit bestand in het productiebewijs |
| Distributie `dcat:accessURL` | Toegang, IRI | V | V, 1 | Versiepagina |
| Distributie `dcat:downloadURL` | Directe download, IRI | A | V, 1 | `…/2026.12.0/dem_float.tif` |
| Distributie `dct:format` | Bestandsformaat, `dct:MediaTypeOrExtent` | A | V, 1 | EU file-type `GEOTIFF`, `GPKG`, `GEOPARQUET` |
| Distributie `dcat:mediaType` | IANA-mediatype, `dct:MediaType` | A | V, 1 | `image/tiff`, `application/geopackage+sqlite3`, `application/vnd.apache.parquet` |
| Distributie `dcat:byteSize` | Definitieve grootte, `xsd:decimal` | O | V, 1 | Heel aantal bytes uit het definitieve bestand |
| Distributie, provenance-relatie `spdx:checksum` | Checksum, `spdx:Checksum` | O / — | V, 1 | SHA-256 van de definitieve distributie of van `PROVENANCE.json` |
| Checksum `spdx:algorithm` | `spdx:ChecksumAlgorithm` | V bij checksum | V, 1 | HTTPS-IRI voor SHA-256 volgens de EU-shape |
| Algoritme `owl:sameAs` | Equivalent, IRI | — | V, 1 | De HTTP-IRI van dezelfde SHA-256-definitie in SPDX |
| Checksum `spdx:checksumValue` | Hash, `xsd:hexBinary` | V bij checksum | V, 1 | 64 hexadecimale tekens |
| Distributie `dct:license` | Productlicentie, `dct:LicenseDocument` | V | V, 1 | Vastgestelde licentie-URI, bijvoorbeeld CC BY 4.0 |
| Distributie `dct:rights` | Aanvullende rechten, `dct:RightsStatement` | C | V, 1 | `…/2026.12.0/RIGHTS.txt` |
| Distributie `dcat:spatialResolutionInMeters` | Resolutie, `xsd:decimal` | O | C, 1 voor rasters | Gelijk aan de gemeten datasetresolutie |
| Distributie `dcatap:applicableLegislation` | Rechtsmiddel, `eli:LegalResource` | C | C, 1..n bij toepasselijk besluit | Rechtenprofiel, gelijk aan de dataset |
| Relatie `@id`, `dct:title` | Versie-URI en betekenis | O | V, elk 1 | Vaste naam, bijvoorbeeld `dem_bron.tif` met toelichting |
| Agent `@id`, `foaf:name` | Organisatie-IRI en naam | V voor naam | V, elk 1 | LVO, D2Hydro en Hoes Wateradvies hebben ieder een eigen IRI. Zonder expliciete ontwikkelaar-IRI wordt die versiegebonden gegenereerd. |
| Contact `vcard:fn`, `vcard:hasURL` | Naam en contact-URL | O | V, elk 1 | Bevestigde naam en contactpunt van LVO |
| EU-waardelijst `skos:inScheme`, schema-`dct:title` | Lidmaatschap en naam van het schema | A / V voor schemanaam | V, elk 1 op de gebruikte EU-termen | EU data-theme, country, language, access-right, file-type of HVD. LVO is geen gepubliceerd corporate-body-concept. |
| Thema/HVD `skos:prefLabel` | Nederlandstalig label | V voor `skos:Concept` | V, 1 | EU-concept, bijvoorbeeld Milieu |
| Tijdvak `dcat:startDate` | Eerste dag van verslagjaar, `xsd:date` | A | V bij CBS-tijdvak | `2025-01-01` |
| Tijdvak `dcat:endDate` | Laatste dag van verslagjaar, `xsd:date` | A | V bij CBS-tijdvak | `2025-12-31` |
| Tijdvak `rdfs:label` | Betekenis van de periode | — | V bij CBS-tijdvak | CBS-verslagjaar 2025 |
| Toeschrijving `prov:agent` | Ontwikkelaar, `foaf:Agent` | O | V, 1 | Bevestigde credits |
| Toeschrijving `dcat:hadRole` | Rol, `dcat:Role` | O | V, 1..n | Rol-IRI met `rdfs:label`, methodiek of software |
| Activiteit `dct:identifier` | Logische productie-ID | — | V, 1 | Run-ID uit `run.json` |
| Activiteit `prov:startedAtTime` | Begintijd, `xsd:dateTime` | — | V, 1 | `created` van de run |
| Activiteit `wswo:recordedAt` | Laatste vastlegging, `xsd:dateTime` | — | V, 1 | `updated` van de geverifieerde run |
| Activiteit `prov:wasAssociatedWith` | Software, `prov:SoftwareAgent` | — | V, 2 | Hoofdpakketten waterlagen en wswo-lagen |
| Software `foaf:name`, `wswo:softwareVersion`, `rdfs:seeAlso` | Pakketnaam, versie, release-IRI | — | V, elk 1 | Gecontroleerde pakketregistratie, versie en officiële release |
| Bron `dct:title`, `wswo:supplier` | Bronnaam en leverancier | — | V, elk 1 | Geverifieerde bronvermelding |
| Bron `wswo:sourceVersion` | Versie, tekst | — | C, 0..1 indien bewezen | Vastgelegde bronversie |
| Bron `wswo:referenceDate` | Peildatum of tijdstempel, tekst | — | C, 0..1 indien bewezen | Geregistreerde peildatum, bijvoorbeeld `2025-01-01` |

Bronbeschrijvingen krijgen stabiele IRI’s binnen deze versie. Ze zijn geen
zelfstandige DCAT-catalogusrecords van derde leveranciers. De
`wswo:`-prefix verwijst naar de documentatie van de publicatiemetadata.

### Kwaliteitsmetingen

| Veld | Betekenis en bereik | WSWO, voorwaarde en voorbeeld |
| --- | --- | --- |
| Meting `@id`, `@type` | Identiteit en klasse | 1 elk; `…/#meting-inside_landgebied-nodata_cells` en `dqv:QualityMeasurement` |
| `dqv:computedOn` | Gemeten dataset-IRI | 1; versie-URI |
| `dqv:isMeasurementOf` | Metriek, `dqv:Metric` | 1; vaste metriek-IRI en `skos:prefLabel` bij bijvoorbeeld NoData-percentage |
| Metriek `sdmx-attribute:unitMeasure` | Eenheid, benoemd concept | 1 voor numerieke telling, bijvoorbeeld cellen, procent, vierkante meter, inwoners, auto’s of buurten. Afwezig bij een boolean. |
| `dqv:value` | `xsd:integer`, `xsd:double` of `xsd:boolean` | 0..1, aanwezig bij een meting. Nul is aanwezig. |
| `prov:wasDerivedFrom` | Ruimtelijke onderbouwing | 1; versie-URL van `controle.gpkg` |
| `wswo:controlLayer` | Laag binnen de GeoPackage | 1; `raster_nodata` of `cbs_buurtcontrole` |
| `wswo:status` | Beschikbaarheid van de waarde | 1; `gemeten`, `onbekend`, `niet-van-toepassing` |
| `wswo:explanation` | Nederlandstalige uitleg van de methode | 1; onder meer de verhouding tussen inwoners, woonverblijfsobjecten en huishoudens |
| `wswo:referenceValue` | Noemer of vergelijkbare CBS-referentie | 0..1; aanwezig wanneer bekend, inclusief nul |
| `wswo:referenceUnit` | Eenheid van de noemer of referentie | 0..1; cellen, inwoners of personenauto’s |
| `wswo:method` | Voorgeschreven CBS-methodenaam | 1 bij CBS; bijvoorbeeld `inwoners_obv_woonvbo` |

Rastermetrieken worden gemeld voor het hele grid, binnen en buiten landgebied
en voor HydroDEM ook uitgesplitst naar open water en overig land. De CBS-metingen
gebruiken de buurten uit de werkelijke productie en vergelijken per methode.
Een onbekende referentie blijft afwezig als RDF-waarde en krijgt de status
`onbekend`. Een percentage met bekende noemer nul is niet van toepassing.

## Productiebewijs per laag

De velden in `PROVENANCE.json` vormen het WSWO-bewijscontract. Ze vallen
buiten de DCAT-kardinaliteiten. De tabel gebruikt puntnotatie voor geneste
velden, `[]` voor een lijst en `*` voor benoemde sleutels. Een veld met
kardinaliteit 0..1 kan `null` bevatten.

| Pad | Betekenis en type | WSWO en voorwaarde | Herkomst en voorbeeld |
| --- | --- | --- | --- |
| `schema_version` | Schemaversie, geheel getal | V, 1 | `1` |
| `profile` | Profiel-URI, tekst | V, 1 | Vastgesteld DCAT-AP-NL 3.0 van 26 mei 2025 |
| `version_notes` | Toelichting, tekst | V, 1 | Versietoelichting bij publicatie |
| `production.run_id` | Logische productie-ID, tekst | V, 1 | `test_metadata` |
| `production.scope` | Gebiedsbereik, tekst | V, 1 | `nederland` |
| `production.created` | Tijdstempel productie gestart | V, 1 | `created` in geverifieerde run |
| `production.recorded_at` | Tijdstempel productie laatst vastgelegd | V, 1 | `updated` in geverifieerde run |
| `applicability.legislation_applies` | Wetgeving van toepassing, boolean | V, 1 | Bevestigd resultaatbesluit, `false` in de gewone fixtures |
| `applicability.hvd_applies` | HVD-aanwijzing van toepassing, boolean | V, 1 | Bevestigd resultaatbesluit. Bij `true` is de uitvoeringsverordening en een code uit de HVD-waardelijst vereist. |
| `rights.dataset` | Interne laagnaam | V, 1 | `dem` |
| `rights.version` | Uitgifteversie | V, 1 | `2026.12.0` |
| `rights.issued` | Datum van uitgifte | V, 1 | `2026-12-15` |
| `rights.base_url` | Bevestigde openbare HTTP(S)-IRI | V, 1 | Vastgesteld rechtenprofiel. Geldige hostnaam of publiek IP-adres en IRI-pad zonder inloggegevens, query of fragment. |
| `rights.publisher.name`, `.abbreviation` | Uitgevende organisatie en afkorting | V, elk 1 | Landelijke Voorziening Overstromingsinformatie, LVO |
| `rights.publisher.uri`, `.contact_point` | Organisatie-IRI en contactpunt | V, elk 1 | Bevestigde adressen uit het rechtenprofiel |
| `rights.credits[].name` | Naam ontwikkelaar | V, 1 per credit | D2Hydro, Hoes Wateradvies |
| `rights.credits[].roles[]` | Onderbouwde rollen, tekst | V, 2..n voor beide ontwikkelaars | `methodiek`, `software` |
| `rights.credits[].uri` | IRI ontwikkelaar | O, 0..1 per credit | Openbaar organisatieadres indien vastgelegd |
| `rights.title`, `.description` | Titel en laagbeschrijving, tekst | V, elk 1 | Rechtenprofiel |
| `rights.themes[]`, `.keywords[]` | Thema-IRI’s en trefwoorden | V, 1..n en 7..n | Rechtenprofiel en vaste laagtermen |
| `rights.license.identifier`, `.uri` | Productlicentie en licentie-IRI | V, elk 1 | Bevestigd recht voor de laag, bijvoorbeeld CC-BY-4.0 |
| `rights.rights_statement` | Verklaring voor uitgifte, tekst | V, 1 | Bevestigde openbare verklaring |
| `rights.attribution[]` | Verplichte productvermeldingen | C, 0..n | Bevestigde vermeldingen volgens productbesluit |
| `rights.processing[]` | Functionele bewerkingen, tekst | V, 1..n | Rechtenprofiel, onder meer interpoleren van hoogtegaten |
| `rights.citation_preference` | Aanbevolen citeerwijze, tekst | V, 1 | Rechtenprofiel, citeer met de vaste versie-URL |
| `rights.applicable_legislation[]` | IRI’s van toepasselijke wetgeving | C, 0..n | Bevestigd besluit; 1..n als wetgeving van toepassing is |
| `rights.hvd_categories[]` | IRI’s uit de EU HVD-waardelijst | C, 0..n | Bevestigd besluit; 1..n voor HVD |
| `rights.sources[].source`, `.supplier` | Bronidentiteit en leverancier | V, 1 per werkelijk gebruikte bronclaim | Geverifieerd bronbewijs; Testbron, Fictieve bronhouder |
| `rights.sources[].version`, `.reference_date` | Versie en peildatum of tijdstempel | V, minstens één beschikbaar | Bevestigde bronfeiten |
| `rights.sources[].sha256` | SHA-256 van het originele bronbestand | V, 1 per claim | Geverifieerd bronbewijs |
| `rights.sources[].license.identifier`, `.uri` | Vastgestelde bronlicentie en IRI | V, elk 1 per claim | Bevestigd bronbesluit |
| `rights.sources[].attribution[]`, `.conditions[]` | Bronvermeldingen en doorwerkende voorwaarden | C, minstens één openbare verklaring | Bevestigd bronbesluit voor de publicatielaag |
| `rights.sources[].operations[]` | Gerealiseerde bewerkingen per bronclaim | C, 0..n | Bewijsroute, bijvoorbeeld brongegevens omzetten |
| `rights.sources[].via_landuse` | Via landgebruik doorwerkend, boolean | V, 1 per claim | Bronketen van HydroDEM |
| `source_files.*.*` | Brongroep en rol met bestandsbewijs | V, 1..n groepen | Gecontroleerde productie, onder meer `landuse_selection.classification` |
| Bronbestand `.operation` | `download`, `conversion`, `selection` of `use` | V, 1 | Gerealiseerde stap |
| Bronbestand `.reference.datastore_key`, `.relative_path`, `.sha256` | Logische vindplaats en identiteit | C, elk 1 bij aanwezigheid van het bestand | `source_archive` en volledige SHA-256 als relatief adres en hash |
| Bronbestand `.origin.source`, `.supplier` | Naam en herkomstleverancier | V voor een gebruikte oorsprong, elk 1 | Bronmetadata bij de concrete bytes |
| Bronbestand `.origin.version`, `.reference_date` | Versie en peildatum | V, minstens één bij een gebruikte oorsprong | Vastgelegd bronbewijs, bijvoorbeeld verslagjaar of OSM-tijdstempel |
| Bronbestand `.origin.original_filename` | Oorspronkelijke bestandsnaam | V bij gebruikte oorsprong, 1 | Basisnaam zonder pad |
| Bronbestand `.origin.download_url`, `.downloaded_at` | Publieke ontvangst-URL en downloadtijd | C, elk 0..1, tijd vereist bij iedere download met bytes | Ook vereist voor oorspronkelijke downloads onder een omzetting. De URL mag door privacyredactie zijn weggelaten. |
| Bronbestand `.origin.license`, `.rights` | Historische bronlicentie en verklaring | V bij gebruikte oorsprong, elk 1 | Bronregistratie |
| Bronbestand `.details.*` | Stapdetails als benoemd object | C, 0..n | Bijvoorbeeld omzetting, bladnaam, product, `upstream_group` of het relatieve `upstream_output` van de gebruikte landgebruikrun |
| Bronbestand `.details.acquisition_mode` | Vastgelegde wijze van bronontvangst | C, 1 bij expliciete eigen invoer of geregistreerde ontvangst | `local` voor een eigen bestand, `download` voor rechtstreekse ontvangst zoals bij beheerde BGT, LIWO en TOP10NL, `conversion` voor een omzetting met oorspronkelijke download. |
| AHN-mozaïek `.details.selected_sheets`, `.details.normalized_sheets` | Gebruikte en genormaliseerde AHN-bladen | V, elk 1 bij automatische AHN-selectie | Bronrollen met spaties ertussen, bijvoorbeeld `ahn4_M_01AA1_tif`. Zonder omzetting is `normalized_sheets` leeg. |
| Bronbestand `.parents.*` | Voorouders met hetzelfde bestandscontract | C, 0..n | Originele ZIP, CBS-pagina, andere selectie of omzetting |
| `software.name` | Naam van de productie- of bewerkingsstap | V, 1 per stap | `dem` |
| `software.parameters.*` | Vastgelegde parameters | C, 0..n | Productieparameters, bijvoorbeeld CRS of resolutie. Bij landgebruik sluiten de CSV-hash en celoppervlakte aan op bronbewijs en kwaliteitsmeting. |
| `software.parameters.cbs_year` en cacheparameter `cbs_year` | Jaar van de gebruikte CBS-gegevens | V, elk 1 bij inwoners en personenauto’s | Beide jaren zijn gelijk aan `quality.measurement.year`. |
| `software.parameters.area` | Gebiedsnaam, CRS en hash van de gebiedsgeometrie | V, 1 per hoofdproductiestap | Bij een landelijke publicatie is de gebiedsnaam `nederland`. |
| Landgebruik `software.parameters` | Instellingen voor rastergrid, gebouwen, BGT, gaten vullen en diagnostiek | V, elk 1 bij landgebruik | `crs`, `resolution_m`, `tile_size_m`, `tile_layout_version`, `building_ids`, `building_context_m`, `bgt_road_order`, `local_bgt`, `gap_fill_distance_m`, `diagnostics` en `csv_sha256`. |
| CBS `software.parameters.crs`, `.write_geoparquet` | Project-CRS en keuze voor GeoParquet | V, elk 1 bij inwoners en personenauto’s | De keuze voor GeoParquet komt overeen met de geregistreerde uitvoer. |
| `software.parameters.config`, `.ahn_m_to_cm`, `.workflow_version` | HydroDEM-instellingen voor hoogteberekening en rasteruitvoer | V, elk 1 bij HydroDEM | De gebouwzoekafstand past binnen de vastgelegde context van de gebruikte landgebruikrun. |
| `software.parameters.ahn_versions`, `.ahn_sheet_layout` | Gebruikte AHN-generaties en bladindeling | C, 1 bij beheerde selectie voor generaties en 1 bij selectie uit meerdere generaties voor bladindeling | Bijvoorbeeld `[4]` of meerdere generaties met bladindeling `kilometer`. |
| BGT-cache `parameters.layers`, `parameters.crs` | Geselecteerde vlaklagen en CRS | V, elk 1 bij beheerde BGT | De selectie bevat de lagen die landgebruik leest. Een geselecteerde optionele laag zonder actuele vlakken mag ontbreken in de uitvoer. Het CRS komt overeen met dat van de landgebruikrun. |
| BAG-index `parameters.layer`, CBS-cache `parameters.crs`, LIWO-cache `parameters.classes` en `.crs` | Laagkeuze en project-CRS per bronbewerking | V, elk 1 voor de betrokken stap | `verblijfsobject`, het CBS-project-CRS, respectievelijk LIWO-klassen 1 en 6 met het landgebruik-CRS. |
| AHN-normalisatie `parameters.generation`, `.encoding`, `.crs` | Generatie, doelcodering en project-CRS | V, elk 1 bij AHN-normalisatie | Generatie van het oorspronkelijke blad en de doelcodering met type, schaal, offset en NoData. |
| Ontvangst `parameters.conversion` | Uitgevoerde omzetting bij ontvangst | V, 1 per ontvangststap | De vastgelegde omschrijving bij omzetting, `null` bij rechtstreekse ontvangst. |
| Ontvangst `parameters.m_to_cm` | Omzetting van AHN-hoogten naar gehele centimeters bij download | C, 1 per beheerd AHN-TIFF | Booleaanse instelling van de oorspronkelijke omzetting van het blad. |
| Ontvangst `parameters.expected_crs`, `parameters.member` | Gevraagde CRS en geselecteerd ZIP-lid | C, elk 1 bij de betreffende GeoPackage-omzetting | CRS vastgelegd bij controle of transformatie. Bij extractie bevat `member` het relatieve pad van het gekozen bestand in het archief. |
| Ontvangst `parameters.include_buildings`, `parameters.crs` | Opname van gebouwen en CRS van de uitvoer | C, elk 1 bij omzetting van OSM-drinkwaterlocaties | Booleaanse instelling voor de matchlaag en CRS van de geometrie. |
| Ontvangst `parameters.table_identifier`, `parameters.report_year`, `parameters.measure_codes` | Geselecteerde CBS-tabel, verslagjaar en maatcodes | C, elk 1 bij verwerking van StatLine-responses | Het verslagjaar komt overeen met dat van de productie. De codes horen bij de opgeslagen oorspronkelijke responses. |
| `software.inputs.*`, `.outputs.*` | SHA-256 per logische invoer en oorspronkelijke uitvoer | C, 0..n per stap | Bijvoorbeeld `landuse_selection/classification` en `dem_float.tif` |
| `software.dependencies.*` | Eerdere stappen met hetzelfde softwarecontract | C, 0..n | Oorspronkelijk gemaakte tussenproducten, releases en cachebewijzen |
| `software.dependency_inputs.*.*` | Gebruikte hash per benoemde tussenuitvoer | C, 0..n | Bijvoorbeeld SHA-256 van de uit landgebruik gebruikte tegel. Naam en hash moeten bij de vastgelegde bronrol en oorspronkelijke uitvoer passen. |
| `software.required_dependencies[]` | Vereiste afhankelijke stappen | C, 0..n | Vastgelegd bij de maker van de stap |
| `software.software.packages.*.version`, `.content_sha256` | Geïnstalleerde pakketversie en inhoudshash | V, elk 1 per pakket | Bewijs van daadwerkelijk geladen bestanden |
| Pakket `.release.package`, `.version`, `.filename` | Officiële wheel-identiteit | V, elk 1 | Naam, versie en basisnaam van officiële wheel |
| Pakket `.release.sha256`, `.release_url` | Officiële wheelhash en release-IRI | V, elk 1 | Geverifieerde officiële release |
| Pakket `.problem` | Bewijsprobleem | V, `null` voor geldige uitgifte | Softwarecontrole |
| Runtime `.python`, `.gdal`, `.proj`, `.rasterio_gdal`, `.rasterio_proj` | Gebruikte bibliotheekversies | V, elk 1 | Runtime van de stap |
| Bundle `.tag`, `.revision`, `.commit`, `.versions.*` | Productieziprevisie, commit en pakketversies | C, elk 1 indien productiezip gebruikt | Officieel geverifieerde bundel |
| Bundle `.lock_sha256`, `.manifest_sha256`, `.archive_sha256`, `.problem` | Lockbestand-, manifest- en ziphash, bewijsprobleem | C bij productiezip, probleem `null` voor geldige uitgifte | Vastgelegde bundelcontroles |
| `quality.schema_version`, `.dataset`, `.scope`, `.run_id` | Versie van kwaliteitscontract en herkomst van de telling | V, elk 1 | Gemeten kwaliteitsrapport van dezelfde run |
| `quality.products.*`, `.inputs.*`, `.control_sha256` | Runhashes van gemeten uitvoer, invoer en ruimtelijke controle | V voor uitvoer, invoer en controle | Kwaliteitsbewijs vóór metadata-inbedding. De invoerrollen koppelen de gebruikte landgrens, eventuele landgebruikstegels en CBS-bronnen aan de vastgelegde bronbestanden. |
| `quality.layers.*` | Aantal objecten in de ruimtelijke controlelaag | V, 1..n | Bijvoorbeeld `raster_nodata: 1` |
| `quality.findings[].severity`, `.code`, `.message` | Niveau, herkenbare code en verklaring | C, 0..n bevindingen | Waarschuwingen uit de kwaliteitscontrole. Een blokkade verhindert uitgifte. |
| `quality.measurement.kind` | `raster` of `cbs` | V, 1 | Kwaliteitsrapport |
| Rastermeting `.cell_area_m2` | Celoppervlakte | V bij raster, 1 | `0.25` |
| Rastermeting `.total`, `.inside_landgebied`, `.outside_landgebied` | Afgebakende zones met celtellingen | V bij raster, elk 1 | Hele grid, binnen landgebied, buiten landgebied |
| Rastermeting `.open_water`, `.other_land`, `.same_dem_coverage` | Extra zones en overeenkomst tussen DEM-maskers | V voor HydroDEM, anders `null` | Gemeten water- en landzones en gelijke eindmaskers |
| Rasterzone `.cells`, `.nodata_cells`, `.nodata_denominator_cells` | Aantallen cellen, geheel getal | V, elk 1 | Totaal, eindgaten en percentage-noemer |
| Rasterzone `.nodata_percentage` | Percentage eindgaten | C, 0..1 | NoData-cellen gedeeld door alle cellen van de zone. `null` bij noemer nul. |
| Rasterzone `.area_m2`, `.nodata_area_m2` | Oppervlakten in m² | V, elk 1 | Oppervlakte van de zone en van de eindgaten |
| CBS-meting `.year`, `.neighbourhoods` | Verslagjaar en aantal buurten | V bij CBS, elk 1 | Werkelijk gebruikte jaar en volledige buurten |
| CBS-meting `.absolute_tolerance`, `.relative_tolerance` | Toetsbare afrondingstoleranties | V bij CBS, elk 1 | `1e-9` |
| CBS-meting `.methods.*` | Methode met gemeten totalen | V bij CBS, 2 voor inwoners en 1 voor auto’s | Naam uit de kwaliteitscontrole |
| CBS-methode `.reference`, `.result`, `.comparable_reference` | Oorspronkelijk CBS-totaal, berekende som en vergelijkbare referentie | C, elk 0..1 | De vergelijkbare referentie is de som voor buurten met een berekenbaar verschil. Ze ontbreekt als alle buurten onvergelijkbaar zijn. |
| CBS-methode `.shortage`, `.excess`, `.difference` | Tekort, overschot en netto verschil | C, elk 0..1 | De getallen uit de vergelijking van buurten |
| CBS-methode `.shortage_percentage`, `.excess_percentage`, `.difference_percentage` | Percentages t.o.v. vergelijkbare referentie | C, elk 0..1 | In `PROVENANCE.json` staat `null` als de vergelijkbare referentie ontbreekt of nul is. In `METADATA.jsonld` krijgt de DQV-meting respectievelijk `onbekend` of `niet-van-toepassing` als status. |
| CBS-methode `.different_neighbourhoods`, `.unknown_reference_neighbourhoods`, `.unusable_neighbourhoods` | Aantal afwijkende, onbekende en onvergelijkbare buurten | V, elk 1 | Een afwijkende buurt overschrijdt de absolute tolerantie plus de relatieve tolerantie maal de CBS-referentie. Tekort en overschot komen uit verschillende buurten. De totalen begrenzen de mogelijke tellingen. `controle.gpkg` bevat de exacte uitkomst per buurt. |
| `files[].name`, `.meaning` | Basisnaam en functionele bestandsnaam | V, elk 1 per bestand | Vaste inventaris, bijvoorbeeld `dem_float.tif` |
| `files[].size_bytes`, `.sha256` | Grootte in bytes en definitieve hash | V, elk 1 per bestand | Feitelijke pakketbytes vóór schrijven van metadata |
| `files[].production_sha256` | SHA-256 in de productie | V voor databestanden, anders `null` indien niet vastgelegd | Software-uitvoer of kwaliteitsbewijs. De codetabel heeft dezelfde bron-, productie- en pakketbytes. |
| `files[].source_inputs[]` | Logische sleutels in `source_files` en `software.inputs` | V voor databestanden | Bijvoorbeeld `landuse_selection/classification` als enige bron van de codetabel |
| `files[].derived_from_files[]` | Gecontroleerde hoofdbestanden die dit bewijs onderbouwen | V voor `controle.gpkg`, 0..n | Bijvoorbeeld `dem.tif` en `dem_float.tif` |
| `files[].software_step` | Naam van de productiestap | V voor databestanden, anders `null` | Verwijst naar de softwareketen van de run |
| `files[].license` | Bevestigde licentie-IRI | V voor databestanden, anders `null` | Productlicentie uit `rights` |

`files` bevat geen vermeldingen voor `PROVENANCE.json`, `METADATA.jsonld`
of `SHA256SUMS.txt`. Het DCAT-record bevat de hash van provenance. De
controlelijst wordt bij het samenstellen van het volledige pakket als laatste
geschreven en vermeldt alle andere publicatiebestanden.

## Offline ontwikkelproef

De programmatische controle herleidt het volledige JSON-LD-record uit
provenance en de definitieve bestanden. Die controle werkt netwerkvrij met
de vaste WSWO-serialisatie. De afzonderlijke SHACL-proef expandeert alleen de
voorbeeldrecords, zonder netwerk en zonder OWL-imports.

Zet de volgende officiële vormen in een lokale map. De ontwikkelproef
controleert voor elk bestand de vastgelegde SHA-256.

| Bestand | Officiële bron | SHA-256 |
| --- | --- | --- |
| dcat-ap-nl-SHACL.ttl | [Geonovum](https://geonovum.github.io/DCAT-AP-NL30/shapes/dcat-ap-nl-SHACL.ttl) | `bde0965ce8c0a97be3cf236dbe55b174d7d9b3646d08575edd6310a397c4e655` |
| dcat-ap-nl-SHACL-klassebereik.ttl | [Geonovum](https://geonovum.github.io/DCAT-AP-NL30/shapes/dcat-ap-nl-SHACL-klassebereik.ttl) | `76c468806b18287a3fd153902f3c9fab6979b1698ea7fd9f1ae0a7ae17fc9974` |
| dcat-ap-nl-SHACL-klassebereik-codelijsten.ttl | [Geonovum](https://geonovum.github.io/DCAT-AP-NL30/shapes/dcat-ap-nl-SHACL-klassebereik-codelijsten.ttl) | `55729a634d00820debee78f60d5ff6e4beb5cff99fa1544b2de2add38caa6a4d` |
| shapes.ttl | [SEMIC 3.0.0](https://semiceu.github.io/DCAT-AP/releases/3.0.0/html/shacl/shapes.ttl) | `1a033f9936fc3ba3eae1107c398ff8664f4475046bf185132b8097b45aaf7715` |
| range.ttl | [SEMIC 3.0.0](https://semiceu.github.io/DCAT-AP/releases/3.0.0/html/shacl/range.ttl) | `24d3bfd0fa17a3d0e877c9ebb91c8174124e5038538e1bf081b2cb679ad0f1b2` |
| mdr-vocabularies.shape.ttl | [SEMIC 3.0.0](https://semiceu.github.io/DCAT-AP/releases/3.0.0/html/shacl/mdr-vocabularies.shape.ttl) | `5e9a0969bfc18e142dfd2884a61c394022dea7f26e986740cee58fc98d150467` |

De drie Geonovum-versies staan ook als Git-objecten in de repository
`Geonovum/DCAT-AP-NL30`, respectievelijk
`8bd670511bef896910fe01255b95fda150247194`,
`9d7c17ebe1ed12d334779e437e2624997bccefba` en
`0b5a56dad99f203820c5f98e68e50294d51a4e23`.

Installeer de ontwikkelafhankelijkheden los van de productdistributies.
Onderstaande opdrachten zijn voor PowerShell vanuit de repository.
`.tmp/shapes` bevat de zes gecontroleerde bestanden.

```powershell
uv pip install --target .tmp/dcat-proef pyshacl==0.40.2 rdflib==7.6.0 html5rdf==1.2.1 owlrl==7.6.2 packaging==26.4 prettytable==3.19.0 pyparsing==3.3.3 wcwidth==0.9.6
$env:PYTHONPATH = (Resolve-Path .tmp/dcat-proef).Path
$records = Get-ChildItem docs/reference/voorbeelden/metadata -Recurse -Filter METADATA.jsonld
pixi run python tests/check_publication_shacl.py --shapes .tmp/shapes $records.FullName
```

Gebruik `.tmp/publicatievoorbeelden/pakketten` als zoekmap om de records uit
de complete proefpakketten te controleren. Beide sets van vier records
voldoen aan de vormen. Per record meldt de EU-proef een waarschuwing omdat de
proefuitgever geen EU corporate-body-IRI gebruikt. De ontwikkelproef toetst
ook of het ontbreken van elk van de acht verplichte datasetvelden wordt
afgekeurd.
