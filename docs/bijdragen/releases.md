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

## Een package uitgeven

1. Open op GitHub **Releases → Draft a new release**.
2. Selecteer een package-tag bij **Choose a tag**, of typ de naam en kies **Create new tag**. Kies bij een nieuwe tag onder **Target** de bron voor deze release.
3. Vul de titel en release notes in, vink altijd **Set as a pre-release** aan en klik op **Publish release**.

Gebruik `YYYY.M.patch` zonder voorloopnullen in maand of patch. Voeg voor een testversie `rc1` of `.dev1` toe.

| Uitgifte | Tagvoorbeeld | Resultaat |
| --- | --- | --- |
| Stabiel | `waterlagen-v2026.12.2` | PyPI en, zodra de drie gekozen versies samen werken, beide productiezips |
| Release candidate | `wswo-lagen-v2027.1.0rc1` | PyPI en een GitHub-prerelease |
| Ontwikkelversie | `afwateringseenheden-v2027.1.0.dev1` | PyPI en een GitHub-prerelease |

De workflow bouwt vanaf de gepubliceerde tagcommit. Hij leidt versie, citatiejaar en releaselink af uit de tag, maakt de README-citatie en `CITATION.cff` in de buildkopie en controleert ze in de wheel en sdist.

De workflow controleert voor elke package of de wheel en sdist dezelfde MIT-licentie en copyrightvermelding bevatten als het bijbehorende `LICENSE`-bestand.

Na de upload controleert de workflow de SHA-256 van beide bestanden op PyPI. Zolang PyPI een bestand nog niet toont, probeert de workflow het elke tien seconden opnieuw, met in totaal vijf minuten wachttijd tussen de verzoeken. Een afwijkend bestand blokkeert de release direct.

## Ondersteunde Waterlagen-versies

Wswo-lagen en Afwateringseenheden ondersteunen aanvankelijk alleen stabiel Waterlagen `2026.12.2`. Publiceer die Waterlagen-versie eerst. Verruim de inclusieve onder- en bovengrens in het productpackage na geslaagde proeven met alle gepubliceerde stabiele versies in die band. Toets een teruggedateerde Waterlagen-versie binnen een bestaande band vóór publicatie.

Vóór publicatie test de workflow een nieuwe wheel van Wswo-lagen of Afwateringseenheden buiten de checkout. Bij stabiele Waterlagen-grenzen test hij de gepubliceerde versies in die band. De workflow geeft bij een Waterlagen-uitgifte advies op basis van de gepubliceerde productmetadata. Waterlagen wordt onafhankelijk naar PyPI gepubliceerd.

Na PyPI-verificatie van een stabiele Wswo-lagen- of Afwateringseenheden-uitgifte
controleert de workflow ook de [WSWO-proef](../produceren/cli.md#vier-wswo-lagen-testen-rond-dordrecht).
Hij kiest de nieuwste passende stabiele Wswo-lagen en vervolgens de hoogste
ondersteunde Waterlagen, zonder een bestaande pin te verlagen. Bij gelijke pins
wordt de bestaande lock gecontroleerd. Een nieuwe combinatie gaat na controle
van de Windows-installatie en CLI's als pull request naar `main`, met
`production/pixi.toml` en `production/pixi.lock`.

Schakel onder **Settings → Actions → General → Workflow permissions** de optie
**Allow GitHub Actions to create and approve pull requests** in.
[GitHub Actions-instellingen](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/enabling-features-for-your-repository/managing-github-actions-settings-for-a-repository#preventing-github-actions-from-creating-or-approving-pull-requests)

Klik in de automatisch geopende PR op **Approve workflows to run** om de
gewone PR-controles te starten. Deze goedkeuring geldt voor workflows die zijn
gestart door een PR die met `GITHUB_TOKEN` is geopend. Je hebt schrijfrechten nodig.
[GitHub-workflowtriggers](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow#triggering-a-workflow-from-a-workflow)

### Een combinatie van release candidates publiceren

1. Publiceer eerst bijvoorbeeld `waterlagen-v2026.12.3rc1`. Na verificatie van de wheel en sdist op PyPI opent de workflow één PR met `waterlagen==2026.12.3rc1` voor beide producten en de bijgewerkte ontwikkelomgeving.
2. Beoordeel de PR, klik zo nodig op **Approve workflows to run** en merge zodra de PR-controles slagen. De productproeven gebruiken de gepubliceerde Waterlagen-wheel.
3. Publiceer eventueel zelf product-RC’s vanaf de bijgewerkte bron. Gebruik de exacte gepubliceerde versies voor de [WSWO-proef met release candidates](../produceren/cli.md#testen-met-release-candidates).

Start de update voor een eerder gepubliceerde RC via **Actions → Werk productdependencies bij voor Waterlagen-RC → Run workflow** op `main`. Vul bij `version` bijvoorbeeld `2026.12.3rc1` in. Beide verwachte bestanden moeten actief op PyPI staan. De workflow hergebruikt een bestaande PR, slaat een al toegepaste update over en stopt bij een gewijzigde updatebranch of oudere versie.

Hanteer voor stabiele productreleases inclusieve stabiele Waterlagen-grenzen. De RC-publicatie levert de wheels en sdists op PyPI en laat het proefprofiel in `main` ongemoeid.

## Beide productiezips leveren

Houd GitHub-releaseassets bewerkbaar. De workflow kiest de eigen tagversie en voor de andere twee packages de nieuwste stabiele, niet-ingetrokken PyPI-versies met een wheel. Hij toetst of beide productpackages de gekozen Waterlagen-versie ondersteunen. Bij een ontbrekende of incompatibele combinatie blijft de GitHub-uitgifte een prerelease. Een volgende stabiele uitgifte toetst opnieuw de dan nieuwste combinatie.

De eerste complete levering volgt zodra Waterlagen, Wswo-lagen en Afwateringseenheden stabiel op PyPI staan en de combinatie werkt. De workflow bewaart de drie exacte pins en de unieke productierevisie in het productieplan op de prerelease.

De twee zips gebruiken de Runmaker uit de tagcommit en dezelfde bewaarde `pixi.lock`. Na tests op Windows en Ubuntu uploadt de workflow de zips en het manifest, controleert hij de downloads en promoveert hij de bestaande release met behoud van titel en release notes. De vorige levering blijft `latest` als de exacte pins niet samen kunnen worden geïnstalleerd of de tests falen. Alleen een nieuwere productierevisie zonder lagere packagepins kan `latest` worden.

Hervat een mislukte uitgifte of eerdere opstartuitgifte via **Actions → Re-run all jobs** op de oorspronkelijke run. De workflow slaat bestaande PyPI-bestanden over en hergebruikt het opgeslagen plan en de lock. Een herstelde oudere levering kan beide geteste zips krijgen terwijl de nieuwere release `latest` blijft.

## De release lokaal beproeven

Voer een proef uit zonder tag, release of PyPI-publicatie:

```console
pixi run --locked -e wswo-wheel python -m pip install build
pixi run --locked -e wswo-wheel python tests/release_rehearsal.py --output-dir ../release-proef
```

Gebruik op Linux een display, bijvoorbeeld `xvfb-run -a` vóór de tweede opdracht. De proef toetst beide productiezips voor twee Afwateringseenheden-versies en installeert ook drie lokale RC-wheels samen. Voor de RC’s draaien beide productproeven en op Windows de vier WSWO-opdrachten tot aan de bronvoorbereiding. `rehearsal.json` legt platform, duur en uitkomsten vast. CI voert dit op Windows en Linux uit.

## Een package overdragen

Neem de betreffende map onder `packages/` over, inclusief `pyproject.toml`, `src/`, benodigde gegevensbestanden, README waar aanwezig en `LICENSE`. Behoud distributie- en importnamen zodat afnemers niet hoeven te wijzigen. Neem de zelfstandige wheelproef en relevante tests mee. Leg de dependency op `waterlagen` en een geteste GIS-runtime vast. De repository-Runmaker, gezamenlijke Pixi-workspace en productiebundelprocedure blijven afzonderlijke verantwoordelijkheden; spreek af wie de nieuwe versies daarin opneemt.

Verplaats vervolgens bron- en documentatielinks, packagebeheer en PyPI Trusted Publishing naar de nieuwe beheeromgeving. Leg afspraken over rechthebbenden, credits, beheer en overdrachtsrechten vast. De datasetrechten worden per product bepaald.
