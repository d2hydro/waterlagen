---
editorial_status: ai
---

# Releases en overdracht

## Eén package uitgeven

Kies een tag `waterlagen-v2026.12.2`, `wswo-lagen-v0.1.0` of `afwateringseenheden-v0.1.0`. Werk alleen de versie van het gekozen package bij; WSWO en Afwateringseenheden gebruiken hun eigen `pyproject.toml`, Waterlagen leidt zijn versie af uit eigen tags. Leg de drie exacte pins en een hogere gedeelde productierevisie vast in `production/versions.toml`. Gebruik een unieke revisie per release. Verhoog die revisie ook wanneer alleen de lock of Runmaker wijzigt.

Werk vóór de releasetag de citatie van het gekozen package bij. De opdracht gebruikt de packageversie uit `production/versions.toml` en werkt `CITATION.cff` en beide README-voorbeelden samen bij:

```console
pixi run --locked --environment docs python -m tools.update_citations --package wswo-lagen --year 2026
```

Vul het werkelijke releasejaar in, ook als dat afwijkt van het jaar in de versienaam. De opdracht raadt geen publicatiedatum. De organisaties in de citatie staan los van de persoonlijke `project.authors`; deze blijven behouden. Controleer met `pixi run --locked --environment docs pytest tests/test_citations.py` de versies, het jaar, de releaselinks en README tegen de CFF. Voorbeelden met 2026 zijn releasevoorbeelden, geen verklaring dat een nog niet gepubliceerde release al is verschenen.

De vastgestelde packageheaders staan in [#126](https://github.com/d2hydro/waterlagen/issues/126). Controleer vóór de eerste PyPI-publicatie van ieder afgesplitst package met de betrokkenen de rechten en vereiste bestaande vermeldingen in [#131](https://github.com/d2hydro/waterlagen/issues/131). De publicatiecontrole weigert een eventuele placeholder en vergelijkt de wheel en sdist byte voor byte met de package-`LICENSE`. De controle stelt geen rechthebbenden vast en bewijst geen juridische overdracht.

Voer een proef uit zonder tag, release of PyPI-publicatie:

```console
pixi run --locked -e wswo-wheel python -m pip install build
pixi run --locked -e wswo-wheel python tests/release_rehearsal.py --output-dir ../release-proef
```

Gebruik op Linux een display, bijvoorbeeld `xvfb-run -a` vóór de tweede opdracht. De proef bouwt per package uitsluitend de geselecteerde wheel en sdist. Daarna installeert en toetst zij beide zips, verandert in een tijdelijke packagekopie uitsluitend de Afwateringseenheden-versie en herhaalt de proef. `rehearsal.json` legt platform, duur en uitkomsten vast. CI voert dit op Windows en Linux uit. De bestaande wheelproeven toetsen daarnaast de zelfstandige Python-producties en vaste referentie-uitvoer.

De releaseworkflow start op een package-tag of handmatige opdracht met zo’n tag. Hij bouwt en publiceert alleen het gekozen package. Configureer daarvoor PyPI Trusted Publishing voor ieder van de drie projecten, de workflow `release.yml` en omgeving `pypi`.

Bij de eerste uitgifte zijn de andere afgesplitste packages mogelijk nog niet gepubliceerd. Hun exacte pins moeten op PyPI staan voordat de gezamenlijke lock kan worden opgelost. De packagepublicatie kan dan al geslaagd zijn terwijl de productielevering draft blijft. Geef ieder package met een eigen tag en unieke productierevisie uit. Hervat daarna de mislukte leveringen met dezelfde tags zodra alle pins beschikbaar zijn; bestaande PyPI-versies worden overgeslagen. Een later herstelde oudere levering wordt openbaar met beide geteste zips, maar verdringt een nieuwere productierevisie niet als `latest`.

## Beide productiezips leveren

De GitHub Release blijft draft tijdens de PyPI-publicatie, gezamenlijke lockgeneratie en proeven van beide productomgevingen op Windows en Linux. De builder neemt de Runmaker uit de releasetag mee, buiten de packages. Beide zips bevatten byte-identiek dezelfde `pixi.lock`. De workflow publiceert beide zips, lock, updater en `production-manifest.json` samen. Alleen na succesvolle tests en vergelijking van alle geüploade assethashes zet één API-aanroep de release openbaar en `latest`. Een fout laat de vorige complete release als `latest` staan.

Publiceer drafts niet handmatig buiten deze procedure. Iedere stabiele package-release moet beide zips onder **Assets** bevatten; beide vaste downloadlinks verwijzen daardoor naar een complete levering. Uitgiften worden geserialiseerd; een oudere productierevisie kan een nieuwere niet verdringen. Een herbouw gebruikt de bestaande draft-lock met `pixi lock --check`; dezelfde revisie krijgt geen nieuw opgeloste lock. Een fout na PyPI-publicatie draait het package op PyPI niet terug: herstel de draftlevering met dezelfde tag en bestaande lock, of geef een nieuwe versie uit.

## Een package overdragen

Neem de betreffende map onder `packages/` over, inclusief `pyproject.toml`, `src/`, benodigde gegevensbestanden, README waar aanwezig en `LICENSE`. Behoud distributie- en importnamen zodat afnemers niet hoeven te wijzigen. Neem de zelfstandige wheelproef en relevante tests mee. Leg de dependency op `waterlagen` en een geteste GIS-runtime vast. De repository-Runmaker, gezamenlijke Pixi-workspace en productiebundelprocedure blijven afzonderlijke verantwoordelijkheden; spreek af wie de nieuwe versies daarin opneemt.

Verplaats vervolgens bron- en documentatielinks, packagebeheer en PyPI Trusted Publishing naar de nieuwe beheeromgeving. Bevestig rechthebbenden, credits, beheer en overdrachtsrechten met de betrokkenen in [#131](https://github.com/d2hydro/waterlagen/issues/131). De drie packages behouden MIT; datasetrechten worden afzonderlijk bepaald.
