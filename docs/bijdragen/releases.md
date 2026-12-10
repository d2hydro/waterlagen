---
editorial_status: ai
---

# Releases en overdracht

## PyPI Trusted Publishing instellen

Maak vóór publicatie de drie omgevingen aan onder **Settings → Environments** in de GitHub-repository `d2hydro/waterlagen`. De releaseworkflow kiest de omgeving op basis van het gevalideerde package.

| PyPI-project | GitHub-omgeving |
| --- | --- |
| `waterlagen` | `pypi-waterlagen` |
| `wswo-lagen` | `pypi-wswo-lagen` |
| `afwateringseenheden` | `pypi-afwateringseenheden` |

Gebruik voor alle drie de GitHub Actions-publishers eigenaar `d2hydro`, repository `waterlagen` en workflowbestand `release.yml`. Vul per project de GitHub-omgeving uit de tabel in.

- Open voor het bestaande project `waterlagen` **Manage → Publishing** op PyPI en voeg de Trusted Publisher voor `pypi-waterlagen` toe. Verwijder de oude publisher voor `pypi` zodra publicatie via de nieuwe omgeving werkt en oude tags die de vorige workflow gebruiken niet meer hoeven te worden hervat. Zie [Trusted Publisher voor een bestaand project](https://docs.pypi.org/trusted-publishers/adding-a-publisher/).
- Open voor `wswo-lagen` en `afwateringseenheden` **Publishing** in je PyPI-account en maak per nieuw project een Pending Publisher aan met de projectnaam en bijbehorende GitHub-omgeving uit de tabel. De eerste geslaagde publicatie maakt het project aan en zet de Pending Publisher om naar een Trusted Publisher. Zie [Pending Publisher voor een nieuw project](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/).

## Eén stabiel package uitgeven

Bereid vóór commit en releasetag één package lokaal voor:

```console
pixi run --locked python -m tools.prepare_release wswo-lagen 0.1.1
```

De opdracht werkt de eigen pin in `production/versions.toml`, de statische productversie, `CITATION.cff` en beide README-voorbeelden samen bij. Bij een gewijzigde pin wordt de onafhankelijke productierevisie één patch verhoogd. De andere packages behouden hun versies en citaties. Waterlagen blijft zijn versie uit eigen tags afleiden.

Voor dezelfde voorbereide versie blijft het opgeslagen releasejaar behouden, ook bij een herhaling in een later jaar. Bij een nieuwe versie geldt standaard het huidige UTC-kalenderjaar; het jaar wordt niet uit het versienummer afgeleid. Geef desgewenst `--year 2027` op om het releasejaar expliciet te kiezen. De opdracht raadt geen publicatiedatum en voert geen Git-acties of publicatie uit. Controleer de lokale wijzigingen en maak daarna zelf commit en package-releasetag, bijvoorbeeld `wswo-lagen-v0.1.1`.

De releasecontrole leest de tagbron zonder wijzigingen en weigert een afwijkende naam, versie, releaselink of README/CFF vóór de bouw en publicatie. Wheel en sdist moeten de tag-CFF en README-beschrijving behouden. De organisaties in de citatie staan los van de persoonlijke `project.authors`; deze blijven behouden. Voorbeelden met 2026 zijn releasevoorbeelden, geen verklaring dat een nog niet gepubliceerde release al is verschenen.

Gebruik een unieke productierevisie per release. Verhoog deze zelf wanneer alleen de lock of Runmaker wijzigt, of bij een eerste uitgifte waarvan de beginpin al vastligt; een herhaling met dezelfde pin reserveert geen nieuwe revisie.

De vastgestelde packageheaders staan in [#126](https://github.com/d2hydro/waterlagen/issues/126). Controleer vóór de eerste PyPI-publicatie van ieder afgesplitst package met de betrokkenen de rechten en vereiste bestaande vermeldingen in [#131](https://github.com/d2hydro/waterlagen/issues/131). De publicatiecontrole weigert een eventuele placeholder en vergelijkt de wheel en sdist byte voor byte met de package-`LICENSE`. De controle stelt geen rechthebbenden vast en bewijst geen juridische overdracht.

Voer een proef uit zonder tag, release of PyPI-publicatie:

```console
pixi run --locked -e wswo-wheel python -m pip install build
pixi run --locked -e wswo-wheel python tests/release_rehearsal.py --output-dir ../release-proef
```

Gebruik op Linux een display, bijvoorbeeld `xvfb-run -a` vóór de tweede opdracht. De proef bouwt per package uitsluitend de geselecteerde wheel en sdist. Daarna installeert en toetst zij beide zips, verandert in een tijdelijke packagekopie uitsluitend de Afwateringseenheden-versie en herhaalt de proef. `rehearsal.json` legt platform, duur en uitkomsten vast. CI voert dit op Windows en Linux uit. De bestaande wheelproeven toetsen daarnaast de zelfstandige Python-producties en vaste referentie-uitvoer.

De releaseworkflow start op een package-tag of handmatige opdracht met zo’n tag. Hij bouwt en publiceert alleen het gekozen package.

Bij de eerste uitgifte zijn de andere afgesplitste packages mogelijk nog niet gepubliceerd. Hun exacte pins moeten op PyPI staan voordat de gezamenlijke lock kan worden opgelost. De packagepublicatie kan dan al geslaagd zijn terwijl de productielevering draft blijft. Geef ieder package met een eigen tag en unieke productierevisie uit. Hervat daarna de mislukte leveringen met dezelfde tags zodra alle pins beschikbaar zijn; bestaande PyPI-versies worden overgeslagen. Een later herstelde oudere levering wordt openbaar met beide geteste zips, maar verdringt een nieuwere productierevisie niet als `latest`.

## Een release candidate of ontwikkelversie uitgeven

Bereid per package de releaselink en citatie voor. Gebruik bijvoorbeeld:

```console
pixi run --locked python -m tools.prepare_release wswo-lagen 2026.12.2rc1
```

Commit de citatiewijzigingen en push de bijbehorende tag, bijvoorbeeld `wswo-lagen-v2026.12.2rc1` of `wswo-lagen-v2026.12.2.dev1`. Dezelfde tagsyntax geldt voor `waterlagen` en `afwateringseenheden`. De bouw gebruikt de tagversie en behoudt de productiepin, productierevisie en Pixi-lock.

De workflow controleert de wheel en sdist, inclusief hun licentie, publiceert ze op PyPI en maakt een GitHub-prerelease. De productiezips van de bestaande `latest`-release blijven beschikbaar. Hervat een mislukte uitgifte met dezelfde tag.

## Beide productiezips leveren

De GitHub Release blijft draft tijdens de PyPI-publicatie, gezamenlijke lockgeneratie en proeven van beide productomgevingen op Windows en Linux. De builder neemt de Runmaker uit de releasetag mee, buiten de packages. Beide zips bevatten byte-identiek dezelfde `pixi.lock`. De workflow publiceert beide zips, lock, updater en `production-manifest.json` samen. Alleen na succesvolle tests en vergelijking van alle geüploade assethashes zet één API-aanroep de release openbaar en `latest`. Een fout laat de vorige complete release als `latest` staan.

Publiceer drafts niet handmatig buiten deze procedure. Iedere stabiele package-release moet beide zips onder **Assets** bevatten; beide vaste downloadlinks verwijzen daardoor naar een complete levering. Uitgiften worden geserialiseerd; een oudere productierevisie kan een nieuwere niet verdringen. Een herbouw gebruikt de bestaande draft-lock met `pixi lock --check`; dezelfde revisie krijgt geen nieuw opgeloste lock. Een fout na PyPI-publicatie draait het package op PyPI niet terug: herstel de draftlevering met dezelfde tag en bestaande lock, of geef een nieuwe versie uit.

## Een package overdragen

Neem de betreffende map onder `packages/` over, inclusief `pyproject.toml`, `src/`, benodigde gegevensbestanden, README waar aanwezig en `LICENSE`. Behoud distributie- en importnamen zodat afnemers niet hoeven te wijzigen. Neem de zelfstandige wheelproef en relevante tests mee. Leg de dependency op `waterlagen` en een geteste GIS-runtime vast. De repository-Runmaker, gezamenlijke Pixi-workspace en productiebundelprocedure blijven afzonderlijke verantwoordelijkheden; spreek af wie de nieuwe versies daarin opneemt.

Verplaats vervolgens bron- en documentatielinks, packagebeheer en PyPI Trusted Publishing naar de nieuwe beheeromgeving. Bevestig rechthebbenden, credits, beheer en overdrachtsrechten met de betrokkenen in [#131](https://github.com/d2hydro/waterlagen/issues/131). De drie packages behouden MIT; datasetrechten worden afzonderlijk bepaald.
