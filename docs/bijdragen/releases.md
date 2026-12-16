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

## Een release publiceren

1. Open op GitHub **Releases → Draft a new release**.
2. Kies een tag of maak die aan op de commit die je wilt uitgeven. Gebruik `YYYY.M.patch` zonder voorloopnullen in maand of patch. Voeg voor een release candidate `rc1` toe.
3. Vul de titel en release notes in, vink **Set as a pre-release** aan en klik op **Publish release**. Houd de releaseassets bewerkbaar zolang de workflow loopt.

| Tag | Packages voor PyPI |
| --- | --- |
| `2026.12.3` | Waterlagen, WSWO en Afwateringseenheden |
| `waterlagen-v2026.12.3` | Waterlagen |
| `wswo-lagen-v2026.12.3` | WSWO en zo nodig Waterlagen |
| `afwateringseenheden-v2026.12.3` | Afwateringseenheden en zo nodig Waterlagen |

Dezelfde tagvormen gelden voor RC’s, bijvoorbeeld `2026.12.3rc1`. Een
productrelease hergebruikt de nieuwste geschikte Waterlagen-versie als de
package-inhoud overeenkomt. Anders krijgt Waterlagen ook de versie uit de
tag. Een stabiel product gebruikt een stabiele Waterlagen-versie. Een RC
kan ook een Waterlagen-RC gebruiken.

Het releaseplan koppelt elke publicatie aan de tagcommit en de exacte
Waterlagen-pin. Die pin en de link naar de uitgevende GitHub Release komen
via de build in de wheel en sdist. De workflow controleert onder meer
metadata, citatie en licentie en test de productcombinaties vóór publicatie.
Na Waterlagen volgen de geselecteerde producten parallel. De SHA-256 van
elk PyPI-bestand wordt gecontroleerd.

Als een exacte packageversie tijdelijk onvindbaar is op PyPI, probeert de
workflow de Pixi-lock automatisch opnieuw te genereren.
Hervat via **Actions → Re-run all jobs** op de oorspronkelijke run. De
workflow hergebruikt het opgeslagen plan en dezelfde distributiebestanden.
Een afwijkend bestand op PyPI blokkeert publicatie. Voor een
[WSWO-proef](../produceren/cli.md#vier-wswo-lagen-testen-rond-dordrecht)
verschijnt een getoetst profiel met lock bij de release.

## De productiezips leveren

Een complete stabiele levering heeft één oplopende productierevisie en
twee zips met elk een eigen omgeving, lock en herkomst. Een algemene
release bouwt beide zips. Een productrelease bouwt zijn eigen zip.
Bij ongewijzigde Runmaker gaan de overige zips byte voor byte mee.
Bij wijzigingen aan de gedeelde Runmaker worden beide zips opnieuw
gebouwd en getest. Een product zonder nieuwe packageversie behoudt zijn
geteste combinatie en lock.

Gebruik voor de eerste complete levering een algemene stabiele release.
Zelfstandige productreleases kunnen ook elk hun getoetste zip aanleveren.
Tot beide zips beschikbaar en gecontroleerd zijn, blijft de eerdere
levering op de vaste downloadadressen staan.

De workflow controleert de nieuw gebouwde zips op Windows en Linux.
Na controle van de geüploade downloads en het manifest wordt de complete
stabiele levering in één stap `latest`. De updater kijkt naar de zip
van het geïnstalleerde product. [Installeren en bijwerken](../produceren/installatie.md)

## De release lokaal beproeven

Voer de repetitie uit zonder GitHub Release of PyPI-publicatie:

```console
pixi run --locked -e wswo-wheel python -m pip install build
pixi run --locked -e wswo-wheel python tests/release_rehearsal.py --output-dir ../release-proef
```

Gebruik op Linux een display, bijvoorbeeld `xvfb-run -a` vóór de tweede
opdracht. De proef bouwt een algemene levering, werkt alleen
Afwateringseenheden bij en controleert de RC-combinaties en WSWO-proef.
`rehearsal.json` legt de resultaten vast. CI voert de proef uit op Windows
en Linux.

## Een package overdragen

Neem de betreffende map onder `packages/` over, inclusief `pyproject.toml`, `src/`, benodigde gegevensbestanden, README waar aanwezig en `LICENSE`. Behoud distributie- en importnamen zodat afnemers niet hoeven te wijzigen. Neem de zelfstandige wheelproef en relevante tests mee. Leg de dependency op `waterlagen` en een geteste GIS-runtime vast. De repository-Runmaker, gezamenlijke Pixi-workspace en productiebundelprocedure blijven afzonderlijke verantwoordelijkheden; spreek af wie de nieuwe versies daarin opneemt.

Verplaats vervolgens bron- en documentatielinks, packagebeheer en PyPI Trusted Publishing naar de nieuwe beheeromgeving. Leg afspraken over rechthebbenden, credits, beheer en overdrachtsrechten vast. De datasetrechten worden per product bepaald.
