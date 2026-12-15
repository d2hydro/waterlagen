---
editorial_status: ai
---

# Installatie

## Installeer Pixi

Kies op Windows de **Windows Installer** bij [Pixi installeren](https://pixi.prefix.dev/latest/installation/).

## Download het productiepakket

Kies het product dat u wilt maken. Beide downloads staan ook onder **Assets** bij de [nieuwste complete release](https://github.com/d2hydro/waterlagen/releases/latest).

- [WSWO-productiepakket](https://github.com/d2hydro/waterlagen/releases/latest/download/wswo-productie.zip): landgebruik, HydroDEM, inwoners en personenauto’s.
- [Afwateringseenheden-productiepakket](https://github.com/d2hydro/waterlagen/releases/latest/download/afwateringseenheden-productie.zip).

Pak de zip uit in een eigen map. Beide producten gebruiken de Runmaker. Elk pakket heeft een eigen omgeving en `pixi.lock` met de geteste versies van het product en Waterlagen. De eerste installatie vereist internet. [Releases en overdracht](../bijdragen/releases.md#de-productiezips-leveren)

## Controleer en start de omgeving

Open een terminal in de uitgepakte map. Gebruik voor WSWO:

```console
pixi run --locked --environment wswo controleer
pixi run --locked --environment wswo run-maken
```

Gebruik voor Afwateringseenheden:

```console
pixi run --locked --environment afwateringseenheden controleer
pixi run --locked --environment afwateringseenheden run-maken
```

De controle meldt **Imports en rastercontrole OK**. Start de Runmaker ook via `run-maken.bat` (Windows) of `sh run-maken.sh` (Linux). Kies uw datastoreprofiel en gebied. Bekijk de resultaten in QGIS. [Produceren via de terminal](cli.md) beschrijft de productcommando’s en uitvoerpaden.

<span id="bijwerken"></span>

??? info "Productiepakket bijwerken"

    Rond actieve producties af. Start `code_bijwerken.bat` (Windows) of `sh code_bijwerken.sh` (Linux) en bevestig de update. De updater kiest de zip voor uw product uit de nieuwste complete, stabiele productielevering. De updater biedt alleen een installatie aan als de zip van uw product is gewijzigd. Instellingen, broncache en resultaten blijven behouden; gewijzigde softwarebestanden worden vooraf gecontroleerd en een mislukte installatie wordt teruggedraaid.

    Kies desgewenst expliciet de volledige releasetag:

    ```console
    pixi exec --spec python=3.13 -- python tools/code_bijwerken.py --versie afwateringseenheden-v0.1.1
    ```

    Hervat onderbroken runs met de oorspronkelijke versie. [Overstappen vanaf de gecombineerde zip](overstappen.md) gebeurt eenmalig handmatig.

<span id="als-een-opdracht-niet-werkt"></span>

??? info "Een installatieprobleem oplossen"

    - Open een nieuw terminalvenster als Pixi na installatie niet wordt gevonden.
    - Open de map waarin `pixi.toml` en `pixi.lock` samen staan.
    - Kies bij een niet-schrijfbare gegevensmap een [andere opslaglocatie](configuratie.md).
    - Zie bij certificaatfouten [HTTPS-certificaatproblemen](https-certificaatproblemen.md).
