"""Controleer de geïnstalleerde WSWO-opdrachten zonder bronnen voor te bereiden."""

import argparse
import json
import os
import runpy
import subprocess
import sys
import sysconfig
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

if TYPE_CHECKING:
    from waterlagen.areas import ProductionArea


class ProductieGecontroleerd(SystemExit):
    """Stopsignaal zodra de echte CLI de productie zou starten."""


def main() -> None:
    """Toets de wheelversies, CLI's en verwachte runparameters in Pixi."""
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--script", type=Path, default=root / "production/proefproductie.py"
    )
    args = parser.parse_args()
    proef = runpy.run_path(str(args.script))
    proef["_controleer_omgeving"].__globals__["PROFIEL"] = (
        args.script.resolve().with_name("pixi.toml")
    )
    versies = proef["_controleer_omgeving"]()

    from waterlagen.areas import area_from_bounds
    from wswo_lagen import _cbs_production
    from wswo_lagen.dem import workflow
    from wswo_lagen.functioneel_landgebruik import productie
    import wswo_lagen_entry

    bounds = ["101000", "425000", "109000", "430000"]
    run_id = "controle"
    area = area_from_bounds([float(value) for value in bounds])
    modules = {
        "functioneel_landgebruik": productie,
        "dem": workflow,
        "inwoners": _cbs_production,
        "autos": _cbs_production,
    }
    scripts = Path(sysconfig.get_path("scripts"))
    pixi = (
        os.environ["PIXI_EXE"],
        "run",
        "--locked",
        "--manifest-path",
        str(args.script.resolve().with_name("pixi.toml")),
        "--environment",
        "wswo",
    )
    with TemporaryDirectory() as temporary:
        profile = Path(temporary) / ".datastore"
        profile.write_text("PROCESSED_DATA_DIR=./resultaten\n", encoding="utf-8")
        output = profile.parent.resolve() / "resultaten"
        landgebruik = output / "functioneel_landgebruik" / area.value / run_id
        _controleer_bronhergebruik(Path(temporary), proef, area, landgebruik)
        with patch.dict(os.environ, {"WATERLAGEN_DATASTORE": str(profile)}):
            expected = proef["_verwachte_parameters"](area, landgebruik)
            for laag, opties, _ in proef["_stappen"](landgebruik):
                executable = scripts / f"{laag}.exe"
                subprocess.run(
                    (*pixi, str(executable), "--help"),
                    check=True,
                    stdout=subprocess.DEVNULL,
                )
                argv = [laag, "--bounds", *bounds, "--run-id", run_id, *opties]
                _controleer_opdracht(
                    modules[laag],
                    getattr(wswo_lagen_entry, laag),
                    argv,
                    output,
                    area.value,
                    run_id,
                    expected[laag],
                    versies,
                )
                print(f"{laag}: CLI en runparameters gecontroleerd.", flush=True)


def _controleer_bronhergebruik(
    folder: Path, proef: dict[str, Any], area: "ProductionArea", landgebruik: Path
) -> None:
    from waterlagen._production import ProductionRun
    from waterlagen.administratieve_gebieden.download import wijk_buurtkaart_2025_path
    from waterlagen.cbs import buurtgegevens_2025_path
    from waterlagen.datastore import DataStore

    bron = folder / "bron.gpkg"
    bron.write_bytes(b"vastgelegde invoer")
    store = DataStore(_env_file=(), data_dir=folder, bag_file=bron)
    run = ProductionRun(folder, {"dataset": "inwoners", "status": "complete"})
    run.record_inputs(
        {
            "bag": store.source_file("bag", "bag-light.gpkg"),
            "buurtkaart": wijk_buurtkaart_2025_path(
                download_dir=store.administratieve_gebieden_dir
            ),
            "cbs": buurtgegevens_2025_path(store.cbs_dir),
        },
        local_sources=("bag",),
    )
    manifest = folder / "run.json"
    args = (manifest, run.metadata["inputs"], "inwoners")
    controleer = proef["_controleer_bronbestanden"]
    controleer(*args, store, area, landgebruik)
    alternatief = folder / "andere-bron.gpkg"
    alternatief.write_bytes(bron.read_bytes())
    ander_bag = store.model_copy(update={"bag_file": alternatief})
    try:
        controleer(*args, ander_bag, area, landgebruik)
    except ValueError as error:
        assert str(error).endswith(
            f"{os.sep}{alternatief.name}. Kies een nieuwe run-ID."
        )
    else:
        raise AssertionError("Een andere BAG-keuze is geaccepteerd.")
    bron.write_bytes(b"gewijzigde invoer voor hervatting")
    try:
        controleer(*args, store, area, landgebruik)
    except ValueError as error:
        assert str(error).endswith(f"{os.sep}{bron.name}. Kies een nieuwe run-ID.")
    else:
        raise AssertionError(
            "Gewijzigde invoer is geaccepteerd bij de voltooide proefrun."
        )
    print(
        "Hergebruik: vastgelegde bronidentiteit en actuele BAG-keuze gecontroleerd.",
        flush=True,
    )


def _controleer_opdracht(
    module: ModuleType,
    cli: Callable[[], None],
    argv: list[str],
    output: Path,
    scope: str,
    run_id: str,
    parameters: dict[str, object],
    versies: dict[str, str],
) -> None:
    from waterlagen._production import production_run

    def controleer_parameters(
        resultaten: Path, dataset: str, gebied: str, **instellingen: object
    ) -> None:
        assert (resultaten.resolve(), dataset, gebied) == (output, argv[0], scope)
        assert instellingen["run_id"] == run_id
        assert instellingen["producer"] == "wswo-lagen"
        assert instellingen["parameters"] == parameters, instellingen["parameters"]
        # Laat de wheel het manifest schrijven en stop vóór bronvoorbereiding.
        with production_run(
            resultaten,
            dataset,
            gebied,
            run_id=run_id,
            producer="wswo-lagen",
            parameters=parameters,
        ) as run:
            data = json.loads((run.path / "run.json").read_text("utf-8"))
            assert data["software_version"] == versies["wswo-lagen"]
            assert data["packages"] == {
                "producer": {"name": "wswo-lagen", "version": versies["wswo-lagen"]},
                "source_data": {"name": "waterlagen", "version": versies["waterlagen"]},
            }
        raise ProductieGecontroleerd

    with patch.object(module, "production_run", controleer_parameters):
        with patch.object(sys, "argv", argv):
            try:
                cli()
            except ProductieGecontroleerd:
                return
    raise AssertionError(f"{argv[0]} heeft de productiestart niet bereikt.")


if __name__ == "__main__":
    main()
