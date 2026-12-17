"""Voer de door de Runmaker geplande afvoeranalyses uit binnen de actieve Pixi-omgeving."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from waterlagen._run_lock import _file_guard

_TASKS = {
    "afwateringsdeelgebieden": ("-m", "afwateringseenheden.subareas_cli"),
    "bovenstrooms": ("-m", "afwateringseenheden.upstream_cli"),
    "afvoerkaart": ("-m", "afwateringseenheden.discharge_cli"),
    "afvoerkaart-leveren": ("-m", "afwateringseenheden.discharge_delivery"),
    "afwateringseenheden": ("-c", "from afwateringseenheden_entry import main; main()"),
}


def run_plan(path: Path) -> None:
    """Controleer de geplande uitvoer en draai de berekeningen achter elkaar."""
    plan = json.loads(path.read_text(encoding="utf-8"))
    execute_plan(
        plan["stappen"], Path(plan["resultatenmap"]), list(map(Path, plan["uitvoer"]))
    )


def execute_plan(
    steps: list[list[str]], root: Path | None, outputs: list[Path]
) -> None:
    """Voer bekende rekentaken uit en vergrendel een gedeelde afvoerkaartmap."""
    if not steps or any(not step or step[0] not in _TASKS for step in steps):
        raise ValueError("Het runbestand bevat een onbekende of ontbrekende rekenstap.")
    if root is None:
        _run_steps(steps)
        return
    root.mkdir(exist_ok=True, parents=True)
    legacy = root / ".runmaker-afvoerkaart.lock"
    with _file_guard(root / ".runmaker-afvoerkaart.guard") as acquired:
        if not acquired:
            raise ValueError(f"De resultatenmap is bezet: {root}")
        if legacy.exists():
            raise ValueError(
                f"De resultatenmap is bezet. Controleer of de oude analyse klaar is. "
                f"Verwijder daarna de lege slotmap {legacy} en start opnieuw."
            )
        for output in outputs:
            if output.exists() or output.is_symlink():
                raise ValueError(
                    f"Uitvoer bestaat al: {output}. Maak een nieuw runscript."
                )
        _run_steps(steps)


def _run_steps(steps: list[list[str]]) -> None:
    for index, (task, *args) in enumerate(steps, start=1):
        print(f"Stap {index} van {len(steps)}: {task}", flush=True)
        subprocess.run([sys.executable, *_TASKS[task], *args], check=True)


def main() -> None:
    """Start een opgeslagen afvoeranalyse."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runbestand", type=Path)
    args = parser.parse_args()
    try:
        run_plan(args.runbestand)
    except subprocess.CalledProcessError as error:
        parser.exit(error.returncode, "Berekening gestopt.\n")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Berekening gestopt: {error}\n")


if __name__ == "__main__":
    main()
