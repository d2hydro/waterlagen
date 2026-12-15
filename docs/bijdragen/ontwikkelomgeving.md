---
editorial_status: ai
---

# Ontwikkelomgeving

Installeer [Pixi](https://pixi.sh/) en open een terminal. Haal de code op en installeer de projectomgeving.

```bash
git clone https://github.com/d2hydro/waterlagen.git
cd waterlagen
pixi install
```

De drie distributies staan onder `packages/waterlagen/`, `packages/wswo-lagen/`
en `packages/afwateringseenheden/`, elk met een eigen `pyproject.toml`, `src/`
en licentie. De Pixi-workspace, tests, documentatie en Runmaker blijven op
repositoryniveau. Voer onderstaande opdrachten uit vanuit de repositoryroot.

## Uw wijziging controleren

| Taak | Opdracht |
| --- | --- |
| Eén testbestand draaien | `pixi run pytest tests/test_python_examples.py` |
| Python-code opmaken | `pixi run ruff format <bestand>` |
| Python-code controleren | `pixi run ruff check <bestand>` |
| Typen controleren | `pixi run mypy` |
| Handleiding bekijken | `pixi run --environment docs docs-serve` |
| Handleiding controleren | `pixi run --environment docs docs-build` |

Vervang bij het testen het voorbeeldpad door uw testbestand. Gebruik voor tests met PCRaster `pixi run --environment afwateringseenheden pytest <testbestand>`.

Voor de Run Maker-bedieningstest hebt u Node.js nodig. Installeer de testpakketten met `npm ci --prefix tests/browser` en voer `pixi run pytest tests/test_runscript_dom.py` uit.

Draai de offline tests met dekkingscontrole.

```powershell
pixi run --environment afwateringseenheden test-cov
```

Standaard kiest pytest automatisch het aantal workers. Stel in PowerShell bijvoorbeeld twee workers in. Gebruik `0` om serieel te testen.

```powershell
$env:PYTEST_WORKERS = '2'
pixi run --environment afwateringseenheden test-cov
Remove-Item Env:PYTEST_WORKERS
```

De offline taak blokkeert externe netwerkverzoeken vanuit Python, GDAL, PyQGIS en de Edge-browsertests. Lokale testservers en mocks blijven bereikbaar. In de Linux-CI geldt netwerkisolatie voor de hele testprocesboom. Lokaal kunnen native programma's buiten deze controles en Python-subprocessen die de normale opstart overslaan nog eigen netwerkverbindingen openen.

Bij een pull request naar `main` draaien de offline tests, inclusief de productiereferenties, parallel zodra de PR klaar is voor beoordeling. De verplichte check `test-cov` vereist minimaal 90% dekking van de offline suite, inclusief subprocessen. De volledige online tests downloaden serieel AHN-, BAG- en BGT-gegevens via de afzonderlijke workflow **Tests (Online)**, elke maandag om 04.17 UTC op `main`. Lokaal kiest u met `pytest -m "not online"` of `pytest -m online` dezelfde groepen.

Start de volledige online tests handmatig op GitHub via **Actions ? Tests (Online) ? Run workflow**. Kies de gewenste branch en klik op **Run workflow**. Bekijk de testuitkomst in de run en download `test-results-online` voor testduren en foutdetails.

Werkt u aan parallel rekenen? Zie [tests en meetresultaten voor afwateringseenheden](afwateringseenheden-scaling.md).

## Brondata-wheel controleren

Bouw en installeer de `waterlagen`-wheel in de aparte Pixi-omgeving. Vervang
`<wheel>` door het gegenereerde bestand in `dist/brondata/`.

```console
pixi run --locked -e brondata-wheel python -m pip wheel --no-deps --wheel-dir dist/brondata ./packages/waterlagen
pixi run --locked -e brondata-wheel python -m pip install --no-deps --force-reinstall <wheel>
pixi run --locked -e brondata-wheel python -I tests/check_brondata_wheel.py
```

De controle gebruikt een bestaand `.datastore`-profiel en een vaste AHN-uitsnede
offline. De producties uit de checkout blijven tijdens de packageverhuizing
toetsbaar in de ontwikkelomgeving met de
[offline productiereferenties](https://github.com/d2hydro/waterlagen/issues/132).
