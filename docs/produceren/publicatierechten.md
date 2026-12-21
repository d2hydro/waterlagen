---
editorial_status: ai
---

# Publicatierechten vastleggen

Kopieer het [voorbeeldprofiel](../reference/voorbeelden/publicatie.toml) als
`publicatie.toml` naast de gekozen `.datastore`. Het profiel bevat de vaste
publicatiegegevens en besluiten per laag. Het [downloadbare profiel](https://raw.githubusercontent.com/d2hydro/waterlagen/main/docs/reference/voorbeelden/publicatie.toml)
volgt de productkeuze uit de conceptnotitie *Licenties WSWO waterlagen*
(D2607, 4 december 2026, p. 1–2). Een bevestigde productkeuze is geen
verklaring dat LVO de overdracht heeft geaccepteerd.

De basis-URL is `https://wswo-lagen.d2hydro.nl`. Het profiel bevat onder `[publisher]`
de [organisatie-URI van LVO](https://www.overstromingsinformatie.nl/) en de
[contactpagina](https://www.overstromingsinformatie.nl/contact).
Leg de bevestiging van de overdracht apart vast.

Gebruik het geverifieerde bronbewijs van de run voor de leveringsgegevens.
Bij een afwijking van tabel 1 blijft de uitgifte geblokkeerd.
Beoordeel bij BAG Light en BGT expliciet of de rechten van de geleverde
variant overeenkomen met de registratie in de notitie.


De [bronregistratie](bronherkomst.md) bewaart de gebruikte bytes, herkomst en
toestemming voor interne archivering.

## Uitgever en productlicentie

Leg de overdracht en productieverantwoordelijkheid vast. Na bevestiging is
Landelijke Voorziening Overstromingsinformatie (LVO) creator en publisher.
Controleer de uitgeversgegevens en vul de basis-URL van de uitgiften in.
D2Hydro en Hoes Wateradvies krijgen bij iedere laag credits voor methodiek en
software. De datasetcitatie gebruikt LVO, het uitgiftejaar en de vaste
versie-URL. Wettelijk verplichte vermeldingen worden afzonderlijk opgenomen.

Het profiel kiest CC BY 4.0 voor de vier lagen. Laat LVO/RWS de productlicentie en
voorwaarden per laag bevestigen en stem ze af met RWS/STOWA. De MIT-licentie
geldt voor de software. Controleer de vooraf ingevulde `rights_statement`. Beoordeel per resultaat ook de toepasselijke wetgeving
en HVD-status. Leg de uitkomst met onderbouwing vast, inclusief wanneer een
verplichting niet van toepassing is.

### Overdracht vóór beoordeling

Het voorbeeld stelt de beoordeling van wetgeving en HVD expliciet uit met
`regulation.defer_assessment = true`. Houd de status op `unconfirmed` en laat
de toepasselijkheid en URI’s leeg. Het pakket krijgt een waarschuwing in het
rapport en in `RIGHTS.txt`. Ook bij verificatie blijft de waarschuwing zichtbaar.
Gebruik een aparte uitvoermap voor overdracht. Publiceer dit pakket niet.

Verwijder na beoordeling de uitsteloptie, leg het besluit inclusief onderbouwing
en eventuele URI’s vast en maak het pakket opnieuw in de definitieve uitvoermap.
De uitgever is LVO. Voor de overdracht en voor afzonderlijke bronbesluiten
kan een open besluit met `status = "unconfirmed"` en `allow_transfer = true`
een overdrachtspakket opleveren. Alleen daadwerkelijk gebruikte bronnen tellen.
Een onbekende bronlicentie blijft onbekend. Een expliciet conflict, een afwijkend
licentiegegeven, een ontbrekende bronidentiteit of een ontbrekend profiel voor
een gebruikte bron blokkeert ook de overdracht.

Verwijder na beoordeling `allow_transfer` en leg de bevestiging vast met een
besluitreferentie en de geldende voorwaarden. Controleer vóór verspreiding of
de versiemappen via de ingestelde basis-URL daadwerkelijk bereikbaar zijn.

## Onderzoek per bron

Beoordeel alle gebruikte bronbestanden voor de volledige uitgifte, inclusief
herkomstrasters en controlebestanden. Beoordeel bij HydroDEM ook de bronnen die
via de gebruikte landgebruikrun doorwerken. De notitie veronderstelt dat DAMO- en OSM-geometrieën alleen voor
identificatie dienen. Bevestig de gevolgen voor gelijk delen vóór definitieve
publicatie. Controleer ook de voorwaarden bij de bronhouders van GKW HyDAMO
en LIWO. Voor HydroDEM veronderstelt de notitie uitsluitend doorwerking van
BAG en BGT via landgebruik. Toets dit aan de gebruikte run, inclusief de
controlebestanden.

Onderstaande tabel beschrijft de controles per levering.

| Gebruikte invoer | Vast te stellen vóór uitgifte |
| --- | --- |
| [Waterketen DAMO](../bronlagen/waterketen-damo.md) | De feed vermeldt CC BY-SA 4.0. Beoordeel bronvermelding en gelijk delen bij RWZI-classificatie en doorwerking naar HydroDEM. |
| [OSM-drinkwaterlocaties](../bronlagen/osm-drinkwater.md) | Beoordeel naamsvermelding en ODbL-verplichtingen voor de Overpass-selectie, de koppeling met BAG en de uit te geven bestanden. Beoordeel ook rechten op het beoordelingenbestand. |
| [GKW HYDAMO](../bronlagen/hydamo.md) | Stel de voorwaarden vast van de gebruikte landelijke ZIP-levering en de gemaalgegevens daarin. |
| [LIWO](../bronlagen/liwo.md) | Stel rechthebbende en uitgiftevoorwaarden vast voor de WCS-dekking en de afgeleide buitendijkse selectie. |
| [BGT](../bronlagen/bgt.md) en [BAG Light](../bronlagen/bag.md) | Verifieer de precieze levering. Verklaringen bij verschillende datasets, services en distributies kunnen uiteenlopen. |
| [BRP](../bronlagen/brp.md), [TOP10NL](../bronlagen/top10nl.md) en [Bestuurlijke Gebieden](../bronlagen/bestuurlijke-gebieden.md) | Controleer de licentieverklaring of publiekdomeinaanduiding van de gebruikte publicatie, plus de daaruit volgende bronvermelding. De landgrens telt mee wanneer die in de productie of controle is gebruikt. |
| [AHN](../bronlagen/ahn.md), rasterbijlagen en eigen hoogtebestanden | Controleer elke gebruikte generatie, productlevering en bijlage. Leg voor eigen hoogtedata de voorwaarden van de specifieke levering vast. |
| [CBS Wijk- en Buurtkaart en Kerncijfers](../bronlagen/cbs.md) | Beoordeel kaart en StatLine-levering afzonderlijk. Neem de volledige buurten in de controlelaag en de gebruikte cijfers mee in de beoordeling. |
| Landgebruikscodetabel, lokale bestanden en andere aanvullende invoer | Leg bronfeiten per SHA-256 vast en controleer toestemming voor deze uitgifte. |

## Besluiten en leveringsvoorwaarden

Gebruik de bron- en leveranciersnaam uit `run.json`. Het voorbeeld
gebruikt per bron `use_run_evidence = true`. De publicatie leest versie,
peildatum, SHA-256 en rechten uit het bronbewijs. De bronlicentie moet
overeenkomen met het profiel en de rechtenverklaring mag niet leeg zijn.
Zonder `recorded_rights` is er geen tekstvergelijking met eerdere leveringen.
Leg dit veld vast als de exacte voorwaarden gelijk moeten blijven.
De openbare vermeldingen blijven afzonderlijk vastgelegd.

Zonder deze optie blijven `recorded_rights` en ten minste één van
`version`, `reference_date` en `sha256` verplicht. In beide modi moeten
alle opgegeven filters overeenkomen. Leg onder
`uses.<laag>` de gekozen `product_license`, verplichte vermeldingen
(`attribution`) en overige toepasselijke voorwaarden (`conditions`) vast.
Houd open verplichtingen bij in `decision.open_issues`.

Gebruik `status = "confirmed"` zodra de verantwoordelijke partijen het besluit
hebben bevestigd. Leg de referentie vast en sluit de open punten. Gebruik
`unconfirmed` bij een open besluit en `conflict` bij strijdige voorwaarden. Een
gebruikte bron zonder passend bevestigd besluit blokkeert uitgifte. Een bron
die in de productie ontbreekt, telt niet mee.

Per versie bevat `RIGHTS.txt` de productlicentie, verplichte vermeldingen,
licentie-URL’s, bewerkingen en doorwerkende voorwaarden. Het bestand is ook
offline leesbaar. Dezelfde gecontroleerde gegevens zijn beschikbaar voor de
README, metadata en provenance.
