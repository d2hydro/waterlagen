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

<span id="testen-met-release-candidates"></span>

1. Installeer Pixi op Windows. Maak zo nodig in de hoofdmap een
   `.datastore`-bestand met bijvoorbeeld `DATA_DIR=./data`.
   [Opslag kiezen](configuratie.md)
2. Kies de tag van een GitHub Release met een getoetste WSWO-combinatie.
   Bijvoorbeeld:

   ```console
   test-productie.bat 2026.12.3rc1
   test-productie.bat wswo-lagen-v2026.12.3
   ```

   Zonder argument vraagt het script om de tag. Het haalt het gepubliceerde
   profiel met lock op en toont de geïnstalleerde versies. Bij een
   ontbrekende of afwijkende combinatie stopt de proef vóór productie.
3. Bekijk de vier stappen voor het proefgebied van 40 km². Achtereenvolgens
   worden functioneel landgebruik, HydroDEM, inwoners en personenauto’s
   geproduceerd. HydroDEM gebruikt de landgebruikrun van dezelfde proef.
   Ontbrekende bronbestanden worden opgehaald en kunnen groter zijn dan het
   proefgebied.
4. Hervat na een onderbreking met dezelfde tag. Elke tag heeft een eigen run-ID
   zoals `wswo-dordrecht-2026-12-3rc1`. Compatibele voltooide stappen worden
   hergebruikt. Een andere tag krijgt eigen resultaten en gebruikt dezelfde
   broncache. Als een vastgelegd bronbestand wijzigt of verdwijnt, stopt de
   proef bij de betreffende laag. Bekijk zo nodig `productie.log` in de runmap.
5. Controleer `run.json` in `processed_data/<laag>/<gebied>/<run-id>/`. De
   vier lagen hebben na afloop dezelfde selectie en run-ID, de juiste
   packageversies onder `packages` en `"status": "complete"`.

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
