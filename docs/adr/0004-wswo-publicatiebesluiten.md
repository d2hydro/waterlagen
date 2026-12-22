---
status: accepted
editorial_status: ai
---

# WSWO-besluiten over overdracht en uitgifte

Daniel Tollenaar bevestigde de projectbesluiten op **22 december 2026** als aanvulling op *Licenties WSWO waterlagen* (D2607, 4 december 2026). Dit is de leidende vastlegging voor [#233](https://github.com/d2hydro/waterlagen/issues/233). De datum en beslisser gelden voor alle vastgestelde projectkeuzes hieronder. De technische toets en de voorlopige juridische beoordelingen van dezelfde datum zijn afzonderlijk aangegeven. Zij verlenen geen bevoegdheid namens een bronhouder.

## Hergebruik bij volgende uitgaven

Pas de bevestigde besluiten bij iedere volgende datasetversie opnieuw toe zolang bronvoorwaarden, toepassing, wetgeving en bevoegdheden overeenkomen. Vraag dan geen nieuwe bevestiging. Toets de concrete levering aan het [profiel](../reference/voorbeelden/publicatie.toml), het [bronregister](../reference/voorbeelden/source_metadata.json) en het runbewijs. Houd een conflict, veranderd gebruik of ontbrekend bewijs zichtbaar. Herbeoordeel alleen de betrokken beslissing en documenteer de wijziging in een opvolgend besluit.

| Onderwerp en scope | Besluit en grondslag | Herbeoordeling |
| --- | --- | --- |
| Vier landelijke basislagen | Overdracht aan de Landelijke Voorziening Overstromingsinformatie (LVO) is akkoord. LVO is uitgever. Gebruik [de basis-URL](https://wswo-lagen.d2hydro.nl) en [het contactpunt](https://www.overstromingsinformatie.nl/contact). | Andere uitgever, bevoegdheid of publicatievoorziening. |
| Productrechten | Openbare uitgifte is uitgangspunt. Pas [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) toe voor zover verenigbaar met de bronvoorwaarden. Rechten op bronbestanden blijven afzonderlijk gelden. | Afwijkende licentie, toepassing of wettelijke beperking. |
| Software en bijdragen | MIT voor de software. Vermeld D2Hydro en Hoes Wateradvies onderaan de leeswijzer voor methodiek en software. | Andere bijdrage of licentie. |
| Configuratiebestanden | Accepteer de codetabel en drinkwaterbeoordelingen onder MIT. Behoud de volledige toepasselijke licentie en copyrightvermelding uit iedere wheel. | Gewijzigde herkomst, licentietekst of rechthebbende. |
| Interne archivering | Binnen de opdracht toegestaan voor reproduceerbaarheid en kwaliteitsborging, tenzij een concrete wettelijke, contractuele of licentiebeperking geldt. Dit interne projectbesluit omvat LIWO en GKW. Een expliciet verbod prevaleert. | Nieuwe beperking, ander doel of andere opdrachtgever. |

Voor de eerste landelijke versie 2026.12.0 luidt de toelichting *Eerste landelijke uitgave van de WSWO-basislagen.* Neem bij latere versies de eigen toelichting over. Volg de [vastgestelde redactie](https://github.com/d2hydro/waterlagen/issues/241). Overdracht, archivering, de rechtentoets van het product en technische vrijgave zijn afzonderlijke besluiten.

## Aanvullend pakketbesluit voor functioneel landgebruik 2026.12.0

De opdrachtgever heeft op 22 december 2026 de eerdere keuze om de afgeleide
OSM-databank mee te leveren ingetrokken. Bewaar `drinkwaterlocaties.gpkg`
intern met de productiehash. Het eindproduct behoudt PUBLIC en CC BY 4.0.
Behoud de bronvermelding voor OpenStreetMap, de ODbL 1.0 en de MIT-tekst.
Verwijs naar de [selectiecode](https://github.com/d2hydro/waterlagen/blob/2026.12.3/packages/waterlagen/src/waterlagen/osm_drinkwater/download.py)
en de [drinkwaterbeoordelingen](https://github.com/d2hydro/waterlagen/blob/2026.12.3/packages/waterlagen/src/waterlagen/osm_drinkwater/drinkwater_beoordelingen.json)
van de gebruikte waterlagen-release 2026.12.3. De beoordeling van de
bronvoorwaarden door LVO blijft afzonderlijk vastgelegd. Het pakketbesluit
doet geen uitspraak over de toereikendheid van deze verwijzingen voor de ODbL.

## Leveringsgebonden beoordeling

- **BAG Light.** Het vastgestelde CC0-besluit betreft de gebruikte GeoPackage met het [PDOK-bericht](https://service.pdok.nl/lv/bag/atom/bag.xml). Pas het profiel alleen toe bij aantoonbaar dezelfde voorwaarden. Een PDM-label is geen CC0-verklaring.
- **CBS Wijk- en Buurtkaart 2025 v1.** Het bronbewijs verwijst naar de CBS-zip en [paragraaf 7](https://www.cbs.nl/nl-nl/longread/diversen/2025/toelichting-wijk-en-buurtkaart-2023-2024-en-2025/7-voorwaarden-gebruik). Het [CBS staat publicatie van geometrie met bronvermelding toe](https://www.cbs.nl/nl-nl/dossier/nederland-regionaal/geografische-data/wijk-en-buurtkaart). Daarmee zijn de buurtkoppeling en de geometrie in de controlelaag onderbouwd. Behoud CBS, Kadaster en de voorgeschreven vermeldingen en jaartallen, ook bij visualisatie. Behandel StatLine apart. [PDOK vermeldt CC BY 4.0](https://api.pdok.nl/cbs/wijken-en-buurten-2025/ogc/v1?f=html&lang=nl) voor de API. Pas die aanduiding niet zonder versie- en distributiebewijs toe op de CBS-zip. Herbeoordeel een andere kaartversie of andere voorwaarden.

## Technische toets van de afleidingen

Deze beoordeling geldt voor de onderzochte werkwijze van wswo-lagen 2026.12.3. Herhaal de gerichte afhankelijkheidstoets bij wijzigingen van regels, bronselectie, tussenbestanden, maskers of bijlagen.

- **Waterketen DAMO.** In `kassen_rwzi_drinkwater.py` bevestigt een ruimtelijke kruising met [RWZI-objecten](https://api.pdok.nl/hwh/waterschappen-waterketen-damo/ogc/v1) een TOP10NL-terrein. Een representatief BAG-punt bepaalt de classificatie. Er worden geen DAMO-geometrieën, objectrecords of bronattributen in het raster of de controlebijlagen uitgegeven. De toets geeft geen aanwijzing voor een gedeelde bewerking of overname van een substantieel deel van de bronbank als bedoeld in [CC BY-SA 4.0, artikelen 3 en 4](https://creativecommons.org/licenses/by-sa/4.0/legalcode). Behoud bron, licentie en wijzigingsvermelding. De RWZI-klasse bepaalt geen hoogte.
- **OpenStreetMap.** De tussenbank uit `osm_drinkwater/download.py` bevat geselecteerde polygonen, IDs en beoordelingen. De koppellaag en twee beoordelingslagen blijven apart. Het product gebruikt BAG-vormen. Behoud de [OSM-vermelding](https://www.openstreetmap.org/copyright). Voor landgebruik moet LVO bij uitgifte het [ODbL-aanbod volgens artikelen 4.3–4.6](https://opendatacommons.org/licenses/odbl/1-0/) borgen. Bied de afgeleide databank of alle wijzigingen met aanvullende inhoud machinaal leesbaar aan. Alleen een klikbare licentie is daarvoor onvoldoende. De OSM-selectie en drinkwaterfunctie worden niet als gegevens in HydroDEM opgenomen.
- **GKW HyDAMO.** In `gemalen.py` en `landgebruik_berekenen.py` komen capaciteit en bij ontbrekende eenduidige koppeling ook afzonderlijke gemaalpunten voor. Rasterbron 11 volgt op BAG-bron 10. Een punt kan een gebouw-ID verdringen. De aanname dat uitsluitend BAG en BGT invloed hebben is daarom te ruim. [NHI beschrijft de levering](https://nhi.nu/data/oppervlaktewater/hydamo-regionaal/). Open blijft de grondslag voor afleiding van locaties en capaciteit en de gevolgen voor het DEM-masker. Controleer de producent, rechten van derden en eventuele voorbehouden op de gebruikte levering.
- **LIWO.** De [WMCN-dekking](https://iplo.nl/thema/water/applicaties-modellen/berichtgeving-crisismanagement/liwo/) stuurt de dijkzijde. De onderzochte codetabel heeft voor BGT-water de codes 100 en 228. Beide vallen in hetzelfde watermasker. Geen codepaar wisselt van geldigheid. De gebouw-ID volgt bron 10. De dijkzijde is daarmee niet als hoogte-informatie aangetoond. Leg voor landgebruik de grondslag voor het afleiden van de begrenzing vast. Houd bij HydroDEM de producttoets op deze specifieke maskers gescheiden van herdistributie van het LIWO-raster. De bestaande broncontrole blijft open tot die afbakening is verwerkt.

Toets bij GKW en LIWO ook artikel 15b Auteurswet en artikel 8 Databankenwet aan de feitelijke openbaarmaker, de producent, eventuele voorbehouden en rechten van derden. De vindplaats van een download bewijst die feiten niet. Verlang geen afzonderlijke toestemming waar een wettelijke grondslag of toepasselijke licentie volstaat.

## Wetgeving en hoogwaardige datasets

De onderstaande inschattingen zijn voorlopig. De verantwoordelijke uitgever bepaalt per laag de houdende instelling, toepasselijkheid van de Wet hergebruik van overheidsinformatie, de [opendatarichtlijn](https://eur-lex.europa.eu/eli/dir/2019/1024/oj?locale=nl) en de [HVD-uitvoeringsverordening](https://eur-lex.europa.eu/eli/reg_impl/2023/138/oj?locale=nl). Leg de uitkomst en motivering vast in het uitgifteprofiel. Herbeoordeel bij gewijzigde taak, inhoud, regelgeving of bevoegdheid.

| Laag | Te beoordelen reikwijdte |
| --- | --- |
| Functioneel landgebruik | Potentieel HVD onder bijlage 2.1, landgebruik of bodembedekking. Toets de feitelijke classificatie en INSPIRE-reikwijdte. |
| HydroDEM | Potentieel HVD onder bijlage 2.1, hoogte. Beoordeel het samengestelde model inclusief geschatte vloerpeilen. |
| Inwoners | De modelschatting per woon-VBO verschilt van de jaarlijkse bevolkingsstatistiek in bijlage 4, tabel 3. Beoordeel het resultaat afzonderlijk. |
| Personenauto’s | Geen directe aanwijzing dat geschat autobezit per woon-VBO een vermelde statistische of mobiliteitsdataset is. Motiveer ook een negatieve uitkomst. |

Bij toepasselijkheid moet de uitgever onder meer kosteloze toegang, de toepasselijke open licentie, API-documentatie, een contactpunt, bulkdownload waar vereist, metadata met HVD-aanduiding en rapportage borgen. Een overdrachtsmap alleen vervult deze verplichtingen niet. Een open toets blijft open in het profiel en de pakketmetadata.
