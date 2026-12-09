"""Maak en controleer een generiek beheerbestand voor waterverdeling."""

import argparse
import json
from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory

import geopandas as gpd
import pyogrio
from shapely.geometry import Point

from waterlagen.afwateringseenheden.management_input import (
    ManagementInput,
    POINT_FIELDS,
    POINTS,
    SEASONS,
    create_management_input,
    managed_input,
)
from waterlagen.afwateringseenheden.management_migration import migrate_management_input
from waterlagen.afwateringseenheden.water_distribution import (
    append_distribution_points,
    create_water_distribution,
    read_water_distribution,
)


def create_example_distribution(path: Path) -> Path:
    """Maak een voorbeeld waarin twee scenario’s een fysieke passage anders regelen."""
    path = path.resolve()
    with TemporaryDirectory(
        prefix=".waterverdeling-voorbeeld-", dir=path.parent
    ) as work:
        staging = create_water_distribution(Path(work) / path.name)
        points = gpd.GeoDataFrame(
            {
                "verdeelpuntid": ["punt-1"],
                "code": ["P1"],
                "naam": ["Voorbeeldstuw"],
                "soortverdeelpunt": ["doorlaat"],
            },
            geometry=[Point(150000, 400000)],
            crs="EPSG:28992",
        )
        append_distribution_points(staging, points)
        with closing(connect(staging)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.executemany(
                """INSERT INTO scenario (scenarioid, code, naam, belastingtype, mm_per_dag)
                   VALUES (?, ?, ?, 'constant', 8.64)""",
                [
                    ("scenario-1", "dicht", "Dichte passage"),
                    ("scenario-2", "half", "Halve aanvoer"),
                ],
            )
            db.executemany(
                """INSERT INTO verdeelregel
                   (verdeelregelid, scenarioid, verdeelpuntid, toestand, soortverdeelregel,
                    debiet, percentage) VALUES (?, ?, 'punt-1', ?, ?, ?, ?)""",
                [
                    ("regel-1", "scenario-1", "dicht", "debiet", 0.0, None),
                    ("regel-2", "scenario-2", "open", "percentage", None, 50.0),
                ],
            )
        read_water_distribution(staging)
        path.hardlink_to(staging)
    return path


def create_management_example(path: Path) -> Path:
    """Maak een bewerkbaar voorbeeld voor de drie oorspronkelijke seizoenen."""
    path = path.resolve()
    with TemporaryDirectory(
        prefix=".waterverdeling-voorbeeld-", dir=path.parent
    ) as work:
        staging = create_management_input(Path(work) / path.name)
        point = {
            "code": "P1",
            "kunstwerktype": "Stuw",
            "functie": "verdelen",
            "classificatie": "doorlaat",
            "eenheid": "%",
            "zomer_droog": 0.0,
            "zomer": 50.0,
            "winter": 90.0,
            "geometry": Point(150000, 400000),
        }
        points = gpd.GeoDataFrame(
            [point], columns=[*POINT_FIELDS, *SEASONS, "geometry"], crs="EPSG:28992"
        )
        pyogrio.write_dataframe(points, staging, layer=POINTS, append=True)
        managed_input(staging)
        path.hardlink_to(staging)
    return path


def main() -> None:
    """Maak of controleer een waterverdeling-GeoPackage."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("actie", choices=("leeg", "voorbeeld", "controleer", "migreer"))
    parser.add_argument("beheerbestand", type=Path)
    parser.add_argument(
        "--bron", type=Path, help="Historisch GeoPackage voor migratie."
    )
    parser.add_argument(
        "--scenario",
        action="append",
        default=[],
        metavar="OUD=NIEUW",
        help="Neem een bestaand scenario over, eventueel onder een nieuwe naam.",
    )
    parser.add_argument(
        "--aansluiting",
        action="append",
        default=[],
        metavar="OUD=NIEUW",
        help="Hernoem een historische groepsaansluiting bij migratie.",
    )
    parser.add_argument(
        "--vervang-puntregel",
        action="append",
        default=[],
        metavar="CODE=REDEN",
        help="Leg vast dat de groepsregeling een historische bron- of puntafspraak overneemt.",
    )
    args = parser.parse_args()
    if args.actie != "migreer" and (
        args.bron or args.scenario or args.aansluiting or args.vervang_puntregel
    ):
        parser.error("gebruik migratieopties alleen bij migreer")
    try:
        if args.actie == "leeg":
            print(create_management_input(args.beheerbestand))
        elif args.actie == "voorbeeld":
            print(create_management_example(args.beheerbestand))
        elif args.actie == "migreer":
            if args.bron is None:
                parser.error("migreer vereist --bron")
            selection = {}
            for choice in args.scenario:
                old, _, new = choice.partition("=")
                if not old or old in selection:
                    parser.error("geef elke historische scenarionaam eenmaal op")
                selection[old] = new or old
            names = {}
            for choice in args.aansluiting:
                old, _, new = choice.partition("=")
                if not old or not new or old in names:
                    parser.error(
                        "geef elke hernoeming van aansluitingen eenmaal als OUD=NIEUW op"
                    )
                names[old] = new
            replacements = {}
            for choice in args.vervang_puntregel:
                code, _, reason = choice.partition("=")
                if not code.strip() or not reason.strip() or code in replacements:
                    parser.error("geef elke vervanging eenmaal als CODE=REDEN op")
                replacements[code] = reason
            package, report = migrate_management_input(
                args.bron,
                args.beheerbestand,
                selection,
                connection_names=names,
                replace_point_rules=replacements,
            )
            print(f"Beheerbestand: {package}\nMigratiecontrole: {report}")
            advice = json.loads(report.read_text(encoding="utf-8"))["belasting"]
            print(advice["advies"])
            if shared := advice["gedeeld"]:
                print(f"{shared['optie']} {shared['waarde']}")
        else:
            data = managed_input(args.beheerbestand)
            if isinstance(data, ManagementInput):
                print(
                    f"{len(data.points)} punten, {len(data.scenarios)} scenario’s, "
                    f"{len(data.point_rules)} puntafspraken en {len(data.group_rules)} groepsaansluitingen."
                )
            else:
                print(
                    f"{len(data.points)} punten, {len(data.groups)} groepen, "
                    f"{len(data.relations)} relaties, {len(data.scenarios)} scenario’s, "
                    f"{len(data.rules)} regels."
                )
            for code in data.scenarios.index:
                try:
                    scenario = data.select(code, args.beheerbestand)
                    if scenario.raster is not None and not scenario.raster.is_file():
                        raise ValueError(f"Raster ontbreekt: {scenario.raster}")
                except ValueError as error:
                    print(f"{code}: {error}")
                else:
                    print(f"{code}: belasting ingevuld.")
    except (ValueError, OSError, RuntimeError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
