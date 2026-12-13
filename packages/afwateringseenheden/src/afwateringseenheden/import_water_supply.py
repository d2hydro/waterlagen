"""Converteer de FileGDB-levering naar een generiek beheerbestand."""

import argparse
import csv
from datetime import date
import json
from contextlib import closing
from hashlib import file_digest, sha256
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, UUID, uuid5
from zipfile import BadZipFile

import geopandas as gpd
import pandas as pd
from shapely import force_2d
from waterlagen._geopandas import read_file

from afwateringseenheden.discharge_input import read_season_value
from afwateringseenheden.import_water_supply_source import (
    SOURCE_LAYER,
    water_supply_dataset,
)
from afwateringseenheden.water_distribution import (
    append_distribution_points,
    create_water_distribution,
    read_water_distribution,
)

SEASONS = {"ZOMER": "zomer", "ZOMER_DROOG": "zomer_droog", "WINTER": "winter"}
SCHABBERT = UUID("2b29d87b-7e8e-43fb-968b-86cb36f75cda")
SOURCE_EVIDENCE = (
    "bronbestand",
    "bron_sha256",
    "bronlaag",
    "bronrecord",
    "code",
    "verdeelpuntid",
    "scenario",
    "bronwaarde",
    "status",
    "reden",
    "verdeelregelid",
    "brongeometrie_wkt",
    "bronattributen",
    "bronfunctie",
)


def _identifier(*parts: str) -> str:
    return str(
        uuid5(
            NAMESPACE_URL, "waterlagen:waterverdeling:aanvoersysteem:" + "/".join(parts)
        )
    )


def _source_digest(path: Path) -> str:
    if path.is_file():
        with path.open("rb") as stream:
            return file_digest(stream, "sha256").hexdigest()
    digest = sha256()
    for item in sorted(path.iterdir(), key=lambda entry: entry.name.casefold()):
        if item.is_file() and item.suffix.casefold() != ".lock":
            digest.update(item.name.encode("utf-8") + b"\0")
            with item.open("rb") as stream:
                digest.update(file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def _text(value: object) -> str:
    return "" if pd.isna(value) else str(value).strip()


def convert_water_supply(
    source: Path,
    target: Path,
    *,
    classification_field: str = "RIBASIM",
    function_field: str = "FUNCTIE",
) -> tuple[Path, Path]:
    """Maak een nieuw GeoPackage en een importcontrole, met stabiele bron-ID’s."""
    source = source.resolve()
    target = target.resolve()
    if target.suffix.casefold() != ".gpkg":
        raise ValueError("Kies een nieuw uitvoerbestand met extensie .gpkg.")
    report = target.with_suffix(".importcontrole.csv")
    for path in (target, report):
        if path.exists():
            raise FileExistsError(
                f"{path} bestaat al. Kies een nieuwe naam om beheerbewerkingen te bewaren."
            )
    dataset = water_supply_dataset(source)
    source_digest = _source_digest(source)
    raw = read_file(dataset, layer=SOURCE_LAYER)
    required = {
        "OBJECT",
        "CODE_1",
        function_field,
        "GLOBALID",
        "OPMERKING",
        classification_field,
        *SEASONS,
    }
    if missing := required - set(raw):
        raise ValueError(f"Ontbrekende bronvelden: {', '.join(sorted(missing))}.")
    if (
        raw.empty
        or raw.crs is None
        or raw.geometry.is_empty.any()
        or not raw.geom_type.eq("Point").all()
        or not raw.geometry.is_valid.all()
    ):
        raise ValueError(f"{SOURCE_LAYER} vereist geldige punten met een CRS.")
    identifiers = [UUID(_text(identifier)) for identifier in raw.GLOBALID]
    if len(set(identifiers)) != len(raw):
        raise ValueError("Elk bronpunt vereist een unieke GLOBALID.")

    if _source_digest(source) != source_digest:
        raise ValueError(f"De levering is tijdens het lezen gewijzigd: {source}")
    scenario_ids = {code: _identifier("scenario", code) for code in SEASONS.values()}
    points = []
    rules = []
    evidence = []
    attributes = raw.drop(columns=raw.geometry.name)
    point_geometries = force_2d(raw.geometry.to_crs("EPSG:28992").array)
    for position, identifier in enumerate(identifiers):
        row = attributes.iloc[position]
        point_id = _identifier("punt", str(identifier))
        code = _text(row.CODE_1)
        category = _text(row[classification_field]).casefold()
        if not code:
            raise ValueError(f"Bronrecord {identifier} heeft geen code.")
        if category not in {"inlaat", "doorlaat", "uitlaat"}:
            raise ValueError(
                f"{code}: kolom {classification_field} bevat {category!r}. Kies de kolom met Inlaat, Doorlaat of Uitlaat."
            )
        function = _text(row[function_field]).casefold()
        role = {
            "rwzi": "externe bron",
            "overige": "externe bron" if category == "inlaat" else "",
            "verdelen": "verdeling",
            "inlaten": "inname",
        }.get(function, "")
        points.append(
            {
                "verdeelpuntid": point_id,
                "code": code,
                "soortverdeelpunt": category,
                "bronrol": role or None,
                "objecttype": _text(row.OBJECT) or None,
                "bron": f"urn:uuid:{identifier}",
                "toelichting": _text(row.OPMERKING) or None,
                "geometry": point_geometries[position],
            }
        )
        record = {
            "bronbestand": str(source),
            "bron_sha256": source_digest,
            "bronlaag": SOURCE_LAYER,
            "bronrecord": str(identifier),
            "code": code,
            "verdeelpuntid": point_id,
            "brongeometrie_wkt": raw.geometry.iloc[position].wkt,
            "bronfunctie": _text(row[function_field]),
            "bronattributen": json.dumps(
                {
                    key: value.isoformat() if isinstance(value, date) else value
                    for key, value in row.where(row.notna(), None).to_dict().items()
                },
                ensure_ascii=False,
            ),
        }
        for field, season in SEASONS.items():
            raw_value = _text(row[field])
            entry = record | {"scenario": season, "bronwaarde": raw_value}
            try:
                rule = read_season_value(raw_value)
            except ValueError as error:
                reason = " ".join(filter(None, (str(error), _text(row.OPMERKING))))
                evidence.append(entry | {"status": "te beoordelen", "reden": reason})
                continue
            if rule is None:
                evidence.append(entry | {"status": "leeg"})
                continue
            if (
                identifier == SCHABBERT
                and code == "257IA"
                and season != "winter"
                and rule.value == 0
            ):
                evidence.append(
                    entry
                    | {
                        "status": "vervallen",
                        "reden": "Afgesproken bronduiding: regionale terugvoer via de groepsrelatie.",
                    }
                )
                continue
            rule_id = _identifier("regel", str(identifier), season)
            external = role == "externe bron"
            closed = rule.value == 0 and not external
            rules.append(
                (
                    rule_id,
                    scenario_ids[season],
                    point_id,
                    "dicht" if closed else "open",
                    rule.kind,
                    rule.value if rule.kind == "debiet" else None,
                    rule.value if rule.kind == "percentage" else None,
                    f"urn:uuid:{identifier}#{season}",
                )
            )
            reason = "Bevestig de gerichte passage in de basisrun."
            if external:
                reason = "Bevestig de bron en aanvoerroute. De geïmporteerde waarde is nog geen externe aanvoer."
            evidence.append(
                entry
                | {
                    "status": "te beoordelen",
                    "reden": reason,
                    "verdeelregelid": rule_id,
                }
            )

    with TemporaryDirectory(
        prefix=".waterverdeling-import-", dir=target.parent
    ) as work:
        staging = create_water_distribution(Path(work) / target.name)
        append_distribution_points(staging, gpd.GeoDataFrame(points, crs="EPSG:28992"))
        with closing(connect(staging)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.executemany(
                "INSERT INTO scenario (scenarioid, code, naam) VALUES (?, ?, ?)",
                (
                    (identifier, season, season.replace("_", " ").capitalize())
                    for season, identifier in scenario_ids.items()
                ),
            )
            db.executemany(
                """INSERT INTO verdeelregel
                   (verdeelregelid, scenarioid, verdeelpuntid, toestand, soortverdeelregel,
                    debiet, percentage, herkomst)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                rules,
            )
        read_water_distribution(staging)
        staging_report = Path(work) / report.name
        with staging_report.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=SOURCE_EVIDENCE, delimiter=";")
            writer.writeheader()
            writer.writerows(evidence)
        try:
            report.hardlink_to(staging_report)
            try:
                target.hardlink_to(staging)
            except OSError:
                report.unlink()
                raise
        except FileExistsError as error:
            raise FileExistsError(
                "Het gekozen beheerbestand of de importcontrole bestaat al."
            ) from error
    return target, report


def main() -> None:
    """Converteer één lokale FileGDB- of ZIP-levering."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bron", type=Path)
    parser.add_argument("beheerbestand", type=Path)
    args = parser.parse_args()
    try:
        package, report = convert_water_supply(args.bron, args.beheerbestand)
    except (ValueError, OSError, RuntimeError, BadZipFile) as error:
        parser.exit(2, f"{error}\n")
    print(f"Beheerbestand: {package}")
    print(f"Importcontrole: {report}")
    print(
        "Vul per scenario de belasting in en beoordeel de gerichte passages en bronrollen."
    )


if __name__ == "__main__":
    main()
