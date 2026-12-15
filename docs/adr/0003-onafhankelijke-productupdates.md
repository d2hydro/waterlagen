---
status: accepted
editorial_status: ai
---

# Onafhankelijke productupdates

Besloten op 15 december 2026 voor [Waterlagen #217](https://github.com/d2hydro/waterlagen/issues/217).
Dit besluit beschrijft de beoogde releaseprocedure. Het vervangt de afspraken
uit [ADR-0001](0001-ontvlechting-waterlagen.md) over GitHub Releases, de
gedeelde lock en het bijwerken van productiezips. De drie packages en de
gezamenlijke Runmaker blijven bestaan.

## Eén release kan meerdere packages uitgeven

Een algemene tag zoals `2026.12.3` geeft alle drie de packages uit.
Een tag met een packagenaam geeft dat package uit. Bij een producttag
verschijnt ook Waterlagen als er geen geschikte publicatie met dezelfde
package-inhoud bestaat. Alle nieuw uitgegeven packages krijgen de tagversie.
Hun herkomst verwijst naar de GitHub Release die ze daadwerkelijk uitgaf.

Het releaseplan legt vóór de eerste upload vast welke distributies verschijnen
en welke exacte Waterlagen-versie elk product gebruikt. Die versie komt bij
het bouwen in de productdistributie. Een stabiel product gebruikt uitsluitend
een stabiele versie. Een release candidate (RC) mag ook een RC gebruiken.
Een herhaling gebruikt hetzelfde plan en dezelfde distributies.

## Twee downloads met een eigen lock

WSWO en Afwateringseenheden kunnen verschillende Waterlagen-versies vereisen.
Daarom krijgt elk product een eigen Pixi-omgeving en lock. Zo kan WSWO
overstappen op Waterlagen `2026.12.3` terwijl Afwateringseenheden met de
geteste versie `2026.12.2` blijft werken.

| Stabiele tag bij ongewijzigde Runmaker | WSWO-zip | Afwateringseenheden-zip |
|---|---|---|
| `2026.12.3` | Opnieuw bouwen | Opnieuw bouwen |
| `wswo-lagen-v2026.12.3` | Opnieuw bouwen | Hergebruiken |
| `afwateringseenheden-v2026.12.3` | Hergebruiken | Opnieuw bouwen |
| `waterlagen-v2026.12.3` | Hergebruiken | Hergebruiken |

Bij hergebruik blijft de zip byte voor byte gelijk, inclusief de lock en
de oorspronkelijke herkomst. Wijzigt de gedeelde Runmaker, dan worden beide
zips opnieuw gebouwd en getest. Een product dat geen nieuwe versie krijgt,
behoudt ook dan zijn eigen packageversies en lock.

Elke complete stabiele levering krijgt één oplopende productierevisie.
Het manifest koppelt die revisie aan beide zips en hun herkomst. De updater
controleert per product of de zip is veranderd. Een nieuwe leveringsrevisie
alleen leidt dus niet tot een installatie.

Pas als beide downloads en het manifest zijn gecontroleerd, kan de levering
in één keer `latest` worden. Bij een fout blijft de vorige complete levering
beschikbaar via dezelfde adressen.

- `releases/latest/download/wswo-productie.zip`
- `releases/latest/download/afwateringseenheden-productie.zip`

## De WSWO-proef rond Dordrecht

`test-productie.bat 2026.12.3rc1` en `test-productie.bat wswo-lagen-v2026.12.3`
kiezen expliciet een GitHub Release. Zonder argument vraagt het script om
de tag. Het haalt de gepubliceerde WSWO-combinatie en bijbehorende lock uit
die release. Ontbreekt een geldige combinatie of lock, dan stopt de proef
vóór de eerste berekening. Er is geen lokale lockgeneratie, aanpassing van
het ontwikkelprofiel of dependency-PR nodig.

Elke tag krijgt automatisch een eigen run-ID. Dezelfde tag kan een compatibele
proef hervatten. De vier productiestappen, broncontroles en gedeelde broncache
blijven behouden.
