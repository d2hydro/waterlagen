---
editorial_status: ai
---

# Via de terminal produceren

Open een terminal in de uitgepakte productiemap. Kies één opdracht voor een proef met Alkmaar-centrum.

```console
pixi run --locked --environment afwateringseenheden afwateringseenheden --area alkmaar_centrum
pixi run --locked --environment wswo functioneel_landgebruik --area alkmaar_centrum
pixi run --locked --environment wswo dem --area alkmaar_centrum
pixi run --locked --environment wswo inwoners --area alkmaar_centrum
pixi run --locked --environment wswo autos --area alkmaar_centrum
```

Voeg `--help` toe om de opties van een kaartlaag te zien. Gebruik je een Git-checkout? Laat bij de vier WSWO-opdrachten --environment wswo weg.

<span id="eigen-hydamo-gebruiken"></span>
<span id="gebieden"></span>
<span id="opties"></span>

[Een gebied of eigen HyDAMO kiezen](cli-opties.md)

## Vier WSWO-lagen testen rond Dordrecht

1. Zorg dat Pixi op Windows beschikbaar is en maak zo nodig een bestand
   `.datastore` in de hoofdmap van de Git-checkout. Zet hierin bijvoorbeeld
   `DATA_DIR=./data`. [Opslag kiezen](configuratie.md)
2. Start `test-productie.bat`. Bovenaan het script staan de RD-grenzen
   `101000 425000 109000 430000` (40 km²) en de gezamenlijke run-ID. Het script
   toont de geïnstalleerde PyPI-versies uit `production/pixi.lock` en maakt
   achtereenvolgens functioneel landgebruik, HydroDEM, inwoners en personenauto’s.
   HydroDEM gebruikt de landgebruikrun van deze proef. Ontbrekende bronbestanden
   worden opgehaald en kunnen groter zijn dan het proefgebied.
3. Start hetzelfde bestand na een onderbreking met dezelfde grenzen en run-ID.
   Voltooide compatibele stappen worden overgeslagen en een compatibele
   onderbroken stap gaat verder. Kies een nieuwe run-ID als `.datastore` voor
   een bestaande stap een ander bronbestand aanwijst of als een vastgelegd
   bronbestand is gewijzigd of verdwenen. Bij een fout stopt de proef en toont
   de terminal welke laag is mislukt. Open `productie.log` in de runmap als dat
   bestand aanwezig is.
4. Controleer de vier bestanden `run.json` in
   `processed_data/<laag>/<gebied>/<run-id>/` onder de gekozen gegevensmap.
   De proef is geslaagd als alle vier voor dezelfde selectie en run-ID
   `"status": "complete"` hebben.

### Testen met release candidates

1. Kies twee gepubliceerde versies die samen werken. Vervang lokaal de exacte
   pins onder `[pypi-dependencies]` in `production/pixi.toml`, bijvoorbeeld
   `waterlagen = "==2027.1.0rc1"` en `wswo-lagen = "==2027.1.1rc1"`.
2. Leg de gekozen combinatie vast met `pixi lock --manifest-path production/pixi.toml`.
   Bewaar `production/pixi.toml` en `production/pixi.lock` samen om dezelfde proef te herhalen.
3. Stel bovenaan `test-productie.bat` een nieuwe `PROEF_RUN_ID` in, bijvoorbeeld
   `wswo-dordrecht-2027.1.1rc1`. Gebruik de bestaande `.datastore` om de broncache
   te hergebruiken en start `test-productie.bat` vanuit Windows.
4. Controleer in elk `run.json` onder `packages` de exacte versies van
   `producer` (Wswo-lagen) en `source_data` (Waterlagen). De proef stopt
   vóór productie bij afwijkende versies of een module buiten de gekozen wheel.

## Voortgang, fouten en hervatten

Bekijk `productie.log` bij een fout. Controleer `run.json` voor de eindstatus. Met `--run-id NAAM --resume` hervat u een compatibele run. Met `--run-id NAAM --overwrite` berekent u de uitvoer opnieuw. [Opslag en runmappen](configuratie.md#productiemappen)

Er worden maximaal vier AHN-kilometerbladen tegelijk opgehaald. Bij tijdelijke
overbelasting pauzeren de aanvragen naar de betreffende server en gaan ze
daarna met minder gelijktijdige downloads verder. Geldige bladen die vóór een
onderbreking zijn opgeslagen, worden bij hervatten hergebruikt.

<span id="migratie-van-eerdere-scripts"></span>

??? info "Oudere scripts en hun huidige naam"

    | Eerdere ingang | Huidige ingang |
    | --- | --- |
    | `auto.py` / taak `auto` | `autos.py` / taak `autos` |
    | Taak `landgebruik` | Taak `functioneel_landgebruik` |
    | Losse downloadscripts, waaronder `bag.py`, `brp.py` en `top10nl.py` | Automatische bronvoorbereiding of de bestaande Python-downloadfuncties. |
    | `bgt_actuele_vlakken.py`, `liwo_overstromingsgevoelige_gebieden.py` | Automatische landgebruikvoorbereiding; losse bewerking via Python. |
    | `controle_bag_landgebruik.py`, `controle_gemalen_landgebruik.py` | `wswo_lagen.functioneel_landgebruik.controle` en `controle_gemalen`. |
    | `statistiek_inwoners_autos.py` | `wswo_lagen.vbo_buurt.statistiek`. |
    | `controleer_productie.py` | `pixi run --locked --environment wswo controleer` of `--environment afwateringseenheden` controleert de geïnstalleerde productomgeving. Zie [Installatie](installatie.md). |
    | Benchmarks en profilers onder `scripts/` | Ontwikkelgereedschap onder `tools/`. |

    Er zijn geen oude taakaliassen meer. Bestaande bronbestanden blijven bruikbaar.
    Runmetadata van een eerdere architectuur wordt niet automatisch gemigreerd;
    start bij gewijzigde instellingen of gebiedsidentiteit een nieuwe run.
    Voor gebruik in eigen code staan er [Python-voorbeelden](../reference/gebruik.md).
