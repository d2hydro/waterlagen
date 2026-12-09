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

De volledige testsuite met dekkingscontrole draait met `pixi run --environment afwateringseenheden test-cov`.

Bij een pull request naar `main` draaien de offline en online tests zodra de PR klaar is voor beoordeling. Lokaal kiest u met `pytest -m "not online"` of `pytest -m online` dezelfde groepen. De online tests downloaden AHN-, BAG- en BGT-gegevens.

Werkt u aan parallel rekenen? Zie [tests en meetresultaten voor afwateringseenheden](afwateringseenheden-scaling.md).

## Brondata-wheel controleren

Bouw en installeer de `waterlagen`-wheel in de aparte Pixi-omgeving. Vervang
`<wheel>` door het gegenereerde bestand in `dist/brondata/`.

```console
pixi run --locked -e brondata-wheel python -m pip wheel --no-deps --wheel-dir dist/brondata .
pixi run --locked -e brondata-wheel python -m pip install --no-deps --force-reinstall <wheel>
pixi run --locked -e brondata-wheel python -I tests/check_brondata_wheel.py
```

De controle gebruikt een bestaand `.datastore`-profiel en een vaste AHN-uitsnede
offline. De producties uit de checkout blijven tijdens de packageverhuizing
toetsbaar in de ontwikkelomgeving met de
[offline productiereferenties](https://github.com/d2hydro/waterlagen/issues/132).
