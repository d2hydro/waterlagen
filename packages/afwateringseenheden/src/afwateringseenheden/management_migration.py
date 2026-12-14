"""Migreer gekozen scenario’s uit het historische beheerbestand."""

import json
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from sqlite3 import Row, connect
from tempfile import TemporaryDirectory

import geopandas as gpd
import pandas as pd
import pyogrio

from .distribution_archive import snapshot_package
from .management_input import (
    GROUP_FIELDS,
    LINK_FIELDS,
    OVERRIDES,
    POINT_FIELDS,
    POINTS,
    create_management_input,
    group_conflict,
    managed_input,
    review_context,
    text,
    write_management_metadata,
)
from .water_distribution import WaterDistribution, read_water_distribution


def migrate_management_input(
    source: Path,
    target: Path,
    selection: dict[str, str] | None = None,
    *,
    source_evidence: list[dict] | None = None,
    auto_link: bool = False,
    connection_names: dict[str, str] | None = None,
    replace_point_rules: dict[str, str] | None = None,
) -> tuple[Path, Path]:
    """Migreer historische beheerregels en bewaar hun broncontrole naast de invoer."""
    source, target = source.resolve(), target.resolve()
    report = target.with_suffix(".migratie.json")
    for path in (target, report):
        if path.exists():
            raise FileExistsError(f"{path} bestaat al. Kies een nieuwe naam.")
    with TemporaryDirectory(
        prefix=".waterverdeling-migratie-", dir=target.parent
    ) as work:
        snapshot = Path(work) / "historisch.gpkg"
        snapshot_package(source, snapshot)
        old = read_water_distribution(snapshot)
        selection = selection or dict(
            zip(old.scenarios.code, old.scenarios.code, strict=True)
        )
        if set(selection) - set(old.scenarios.index):
            missing = ", ".join(sorted(set(selection) - set(old.scenarios.index)))
            raise ValueError(f"Onbekende historische scenario’s: {missing}.")
        control = _control(snapshot)
        if source_evidence is not None:
            control["broncontrole_chris"] = source_evidence
        point_rows, group_rows, replaced = _management_rows(
            old, selection, control, replace_point_rules or {}, auto_link=auto_link
        )
        known_connections = {row["aansluiting"] for row in group_rows}
        names = connection_names or {}
        if names.keys() - known_connections:
            raise ValueError(
                f"Onbekende historische aansluitingen: {', '.join(sorted(names.keys() - known_connections))}."
            )
        for row in group_rows:
            row["aansluiting"] = names.get(row["aansluiting"], row["aansluiting"])
        staging = create_management_input(
            Path(work) / target.name,
            crs=old.points.crs,
            scenarios=tuple(selection.values()),
        )
        supply = _migration_supply(old, source, selection)
        _write_migration(
            staging, old, selection, point_rows, group_rows, supply["per_scenario"]
        )
        managed_input(staging)
        saved_report = Path(work) / report.name
        saved_report.write_text(
            json.dumps(
                {
                    "bronbestand": str(source),
                    "scenarios": selection,
                    "belasting": supply,
                    "vervallen_puntafspraken": replaced,
                    "historische_scenarios": json.loads(
                        old.scenarios.to_json(orient="records")
                    ),
                    **control,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        report.hardlink_to(saved_report)
        try:
            target.hardlink_to(staging)
        except OSError:
            report.unlink()
            raise
    return target, report


def _control(path: Path) -> dict[str, list[dict]]:
    control = {}
    with closing(connect(path)) as db:
        db.row_factory = Row
        tables = {
            name for (name,) in db.execute("SELECT table_name FROM gpkg_contents")
        }
        for name in ("broncontrole_chris", "afsprakencontrole", "externe_broncontrole"):
            if name in tables:
                control[name] = [
                    dict(row) for row in db.execute(f"SELECT * FROM {name}")
                ]
    return control


def _join(rows, field: str) -> str:
    return "; ".join(
        dict.fromkeys(
            text(getattr(row, field)) for row in rows if text(getattr(row, field))
        )
    )


def _management_rows(
    old: WaterDistribution,
    selection: dict[str, str],
    control: dict[str, list[dict]],
    replace_point_rules: dict[str, str],
    *,
    auto_link: bool,
) -> tuple[dict[str, dict], list[dict], list[dict]]:
    source_attributes, source_functions, source_states = {}, {}, {}
    for row in control.get("broncontrole_chris", ()):
        source_attributes[row["code"]] = json.loads(row["bronattributen"])
        source_functions[row["code"]] = row.get(
            "bronfunctie", source_attributes[row["code"]].get("FUNCTIE")
        )
        source_states[row["code"], row["scenario"]] = row
    agreement_reasons = defaultdict(set)
    for row in control.get("afsprakencontrole", ()):
        if text(row.get("status")) == "te beoordelen" and (
            reason := text(row.get("reden"))
        ):
            key = (
                row.get("scenario"),
                row.get("code"),
                row.get("bronpuntid"),
                row.get("soort"),
                pd.to_numeric(
                    text(row.get("waarde")).replace(",", "."), errors="coerce"
                ),
            )
            agreement_reasons[key].add(reason)
    original = {}
    all_points = defaultdict(list)
    for point in old.points.itertuples():
        if text(point.aansluiting) != "grens":
            all_points[point.code].append(point)
    for code, candidates in all_points.items():
        primary = next(
            (point for point in candidates if not text(point.aansluiting)),
            candidates[0],
        )
        if any(
            text(point.bron) != text(primary.bron)
            or point.geometry.distance(primary.geometry) > 0.001
            for point in candidates
        ):
            raise ValueError(
                f"Kunstwerkcode {code} verwijst naar verschillende fysieke bronpunten. Geef iedere locatie een unieke herkenbare code vóór migratie."
            )
        attributes = source_attributes.get(code, {})
        role = text(primary.bronrol)
        function = {
            "externe bron": "externe aanvoer",
            "rijkswaterinlaat": "rijkswaterinlaat",
            "inname": "inlaten",
        }.get(role, "verdelen")
        # Een nieuwe broninvoer krijgt haar netwerkkoppeling tijdens de analyse.
        # Bewaar expliciete beoordelingen bij migratie van een bestaand model.
        known_function = text(source_functions.get(code)).casefold() in {
            "inlaten",
            "verdelen",
            "rwzi",
            "overige",
        }
        connection = text(primary.aansluiting)
        if not connection and not (auto_link and known_function):
            connection = "te beoordelen"
        if len(candidates) > 1:
            connection = "passage"
        original[code] = {
            "code": code,
            "kunstwerktype": text(primary.objecttype) or attributes.get("OBJECT"),
            "waterloop": attributes.get("WATERLOOP") or text(primary.naam),
            "functie": function,
            "classificatie": text(primary.soortverdeelpunt)
            or attributes.get("RIBASIM"),
            "eenheid": None,
            "opmerkingen": text(primary.toelichting) or attributes.get("OPMERKING"),
            "bronfunctie": source_functions.get(code),
            "aansluiting": connection,
            "van_waterloop": _join(candidates, "bron_id"),
            "naar_waterloop": _join(candidates, "uit_bron_id"),
            "geometry": primary.geometry,
        }

    groups = []
    replaced = []
    for before, after in selection.items():
        scenario_id = old.scenarios.at[before, "scenarioid"]
        rules = old.rules.loc[old.rules.scenarioid.eq(scenario_id)]
        by_point = defaultdict(list)
        grouped_codes = {}
        for row in rules.itertuples():
            if text(row.verdeelrelatieid):
                group_row = _group_row(old, row, after)
                groups.append(group_row)
                if group_row["code"]:
                    grouped_codes[group_row["code"]] = group_row["groep"]
            else:
                point = old.points.loc[row.verdeelpuntid]
                by_point[point.code].append((point, row))
        excluded = set()
        for code, group in grouped_codes.items():
            source_row = source_states.get((code, after))
            active = by_point.get(code, [])
            if not active and not _unconfirmed_value(source_row):
                continue
            reason = text(replace_point_rules.get(code))
            if not reason:
                problem = (
                    str(group_conflict(code, group, after))
                    if active
                    else (
                        f"Kunstwerk {code}, groep {group}, scenario {after}: een onbevestigde historische bronwaarde "
                        "kan overlappen met de groepsregeling."
                    )
                )
                raise ValueError(
                    f"{problem} Leg bij migratie een bewuste vervanging vast met --vervang-puntregel {code}=REDEN."
                )
            replaced.append(
                {
                    "code": code,
                    "groep": group,
                    "scenario": after,
                    "historisch_scenario": before,
                    "reden": reason,
                    "bron": source_row,
                    "historische_regels": [
                        _original_point_rule(row) for _, row in active
                    ],
                }
            )
            by_point.pop(code, None)
            excluded.add(code)
        for code, candidates in by_point.items():
            if code not in original:
                raise ValueError(
                    f"Punt {code}, scenario {after}: neem een grensbestemming op als groepsaansluiting."
                )
            point = original[code]
            _point_values(
                point,
                candidates,
                after,
                auto_link=auto_link and not point["aansluiting"],
            )
            if point.get(f"{after}_status") == "te beoordelen":
                reasons = []
                for item, rule in candidates:
                    key = (
                        before,
                        code,
                        item.verdeelpuntid,
                        text(rule.soortverdeelregel),
                        point[after],
                    )
                    recorded = agreement_reasons.get(key, set())
                    if len(recorded) == 1:
                        reasons.append(next(iter(recorded)))
                    elif reason := text(rule.toelichting):
                        reasons.append(reason)
                if reasons:
                    point[f"{after}_reden"] = " ".join(dict.fromkeys(reasons))
        for code, point in original.items():
            source_row = source_states.get((code, after))
            if (
                code not in excluded
                and after not in point
                and source_row is not None
                and _unconfirmed_value(source_row)
            ):
                point[f"{after}_status"] = "te beoordelen"
                if not point["eenheid"]:
                    point["eenheid"] = "m³/s"
                if reason := text(source_row.get("reden")):
                    point[f"{after}_reden"] = (
                        f"Bronwaarde {text(source_row['bronwaarde'])}. {reason}"
                    )
    unused = set(replace_point_rules) - {row["code"] for row in replaced}
    if unused:
        raise ValueError(
            f"Geen overlappende bron- of puntafspraken gevonden voor {', '.join(sorted(unused))}. Controleer de code en de geselecteerde scenario's."
        )
    return original, groups, replaced


def _unconfirmed_value(row: dict | None) -> bool:
    return bool(row and row["status"] == "te beoordelen" and text(row["bronwaarde"]))


def _original_point_rule(row) -> dict:
    number_fields = "debiet", "percentage", "maximumdebiet", "prioriteit"
    return {
        "toestand": text(row.toestand),
        "soortverdeelregel": text(row.soortverdeelregel),
        "herkomst": text(row.herkomst),
        "toelichting": text(row.toelichting),
        **{
            name: None if pd.isna(value := getattr(row, name)) else float(value)
            for name in number_fields
        },
    }


def _point_values(
    point: dict, candidates: list[tuple], scenario: str, *, auto_link: bool
) -> None:
    values = set()
    for source, rule in candidates:
        kind = text(rule.soortverdeelregel)
        if (
            rule.toestand == "dicht"
            and not kind
            and pd.isna(rule.maximumdebiet)
            and pd.isna(rule.prioriteit)
        ):
            values.add(("dicht", "debiet", 0.0))
            continue
        if (
            not pd.isna(rule.prioriteit)
            or not pd.isna(rule.maximumdebiet)
            or kind not in {"debiet", "percentage"}
        ):
            raise ValueError(
                f"Kunstwerk {point['code']}, scenario {scenario}: deze combinatie van oude regels vereist welke waarde en functie per scenario geldt."
            )
        values.add(
            (
                rule.toestand,
                kind,
                rule.percentage if kind == "percentage" else rule.debiet,
            )
        )
    if len(values) != 1:
        raise ValueError(
            f"Kunstwerk {point['code']}, scenario {scenario}: passages hebben verschillende afspraken. Bevestig een gezamenlijke afspraak voordat je migreert."
        )
    state, kind, value = values.pop()
    point[scenario] = value
    unit = "%" if kind == "percentage" else "m³/s"
    if point["eenheid"] is None:
        point["eenheid"] = unit
    elif point["eenheid"] != unit:
        point[f"{scenario}_eenheid"] = unit
    if not auto_link and not any(text(source.aansluiting) for source, _ in candidates):
        point[f"{scenario}_status"] = "te beoordelen"
    elif state == "dicht":
        point[f"{scenario}_status"] = "dicht"
    if len(candidates) != 1 or point["aansluiting"] == "passage":
        for field, column in (
            ("bron_id", "van_waterloop"),
            ("uit_bron_id", "naar_waterloop"),
        ):
            selected = _join((source for source, _ in candidates), field)
            if selected and selected != point[column]:
                point[f"{scenario}_{column}"] = selected


def _group_row(old: WaterDistribution, rule, scenario: str) -> dict:
    relation = old.relations.loc[rule.verdeelrelatieid]
    group_id = text(relation.verdeelgroepid)
    if not group_id:
        raise ValueError(
            f"Relatie {relation.code}, scenario {scenario}: geef een verdeelgroep op voor deze relatie."
        )
    group = old.groups.loc[group_id]
    incoming = bool(text(relation.vanverdeelpuntid))
    point = old.points.loc[
        relation.vanverdeelpuntid if incoming else relation.naarverdeelpuntid
    ]
    label = f"Relatie {relation.code}, scenario {scenario}"
    kind = text(rule.soortverdeelregel)
    maximum = not pd.isna(rule.maximumdebiet)
    closed = rule.toestand == "dicht"
    value = None
    if incoming:
        if closed or kind not in {"", "rest"} or maximum:
            raise ValueError(
                f"{label}: een uitgeschakelde of opgelegde aanvoer past niet in een berekende In-regel."
            )
        action = None
    elif closed:
        action, value = "m³/s", 0.0
    elif maximum:
        if kind:
            raise ValueError(
                f"{label}: maximum en {kind} op dezelfde aansluiting zijn niet eenduidig om te zetten."
            )
        action, value = "m³/s", float(rule.maximumdebiet)
    elif kind == "percentage":
        action, value = "%", float(rule.percentage)
    elif kind == "debiet":
        action, value = "m³/s", float(rule.debiet)
    else:
        action = "Restant"
    boundary = text(point.grensbestemming) or None
    return {
        "groep": text(group.naam) or group.code,
        "scenario": scenario,
        "aansluiting": text(relation.naam) or relation.code,
        "richting": "In" if incoming else "Uit",
        "regel": action,
        "waarde": value,
        "prioriteit": (
            int(rule.prioriteit)
            if not pd.isna(rule.prioriteit) and not closed and value
            else None
        ),
        "maximum": maximum and not closed,
        "code": None if boundary else point.code,
        "bestemming": boundary,
        "anker": [point.geometry.x, point.geometry.y] if boundary else None,
    }


def _migrated_bindings(group_rows: list[dict]) -> dict:
    by_scenario = defaultdict(list)
    bindings: dict[str, dict[str, dict]] = defaultdict(dict)
    for row in group_rows:
        by_scenario[row["groep"], row["scenario"]].append(row)
        binding = {key: row[key] for key in ("code", "bestemming", "anker")}
        previous = bindings[row["groep"]].setdefault(row["aansluiting"], binding)
        if previous != binding:
            raise ValueError(
                f"Groep {row['groep']}, aansluiting {row['aansluiting']}: koppel dezelfde naam in ieder scenario aan hetzelfde punt of dezelfde bestemming."
            )
    for (group, scenario), rows in by_scenario.items():
        if not any(row["maximum"] for row in rows):
            continue
        active = [
            row for row in rows if row["waarde"] is not None and row["waarde"] > 0
        ]
        if len(active) != 1 or sum(row["regel"] == "Restant" for row in rows) != 1:
            raise ValueError(
                f"Groep {group}, scenario {scenario}: een maximum met andere actieve aanvragen of zonder unieke resttak kan niet zeker naar een vast debiet worden omgezet."
            )
    return dict(bindings)


def _migration_supply(
    old: WaterDistribution, source: Path, selection: dict[str, str]
) -> dict:
    per_scenario: dict[str, dict[str, str | float | None]] = {}
    supply_options = set()
    for before, after in selection.items():
        try:
            supply = old.select(before, source)
        except ValueError:
            per_scenario[after] = {
                "afvoerfactor_pct": 5.0 if after == "zomer_droog" else 100.0,
                "optie": None,
                "waarde": None,
            }
            continue
        option = "--afvoerraster" if supply.raster is not None else "--mm-per-dag"
        value = str(supply.raster) if supply.raster is not None else supply.constant
        per_scenario[after] = {
            "afvoerfactor_pct": supply.raster_percentage,
            "optie": option,
            "waarde": value,
        }
        supply_options.add((option, value))
    if len(supply_options) == 1 and all(row["optie"] for row in per_scenario.values()):
        option, value = supply_options.pop()
        shared = {"optie": option, "waarde": value}
        advice = "Gebruik deze gedeelde belasting voor dezelfde historische belasting."
    else:
        shared = None
        advice = "Er is geen eenduidige gedeelde historische belasting. Kies per run de belasting uit per_scenario om die uitvoering te reproduceren, of kies bewust een gedeelde belasting voor vergelijking. Een lege waarde vereist een nieuwe keuze."
    return {"gedeeld": shared, "per_scenario": per_scenario, "advies": advice}


def _write_migration(
    staging: Path,
    old: WaterDistribution,
    selection: dict[str, str],
    point_rows: dict[str, dict],
    group_rows: list[dict],
    supply: dict[str, dict],
) -> None:
    bindings = _migrated_bindings(group_rows)
    point_metadata = {}
    for code, row in point_rows.items():
        choices = {name: row[name] for name in LINK_FIELDS if row.get(name)}
        choices["overrides"] = {}
        for scenario in selection.values():
            overrides = {
                name: row[f"{scenario}_{name}"]
                for name in OVERRIDES
                if f"{scenario}_{name}" in row
            }
            if reason := row.get(f"{scenario}_reden"):
                overrides["beoordeling"] = {
                    "reden": reason,
                    "invoer": review_context(row, scenario),
                }
            if overrides:
                choices["overrides"][scenario] = overrides | {
                    "waarde": row.get(scenario)
                }
        point_metadata[code] = choices
    with closing(connect(staging)) as db, db:
        db.executemany(
            "UPDATE scenario SET afvoerfactor_pct=? WHERE scenario=?",
            ((row["afvoerfactor_pct"], code) for code, row in supply.items()),
        )
        scenario_rows = dict(db.execute("SELECT scenario, fid FROM scenario"))
        write_management_metadata(
            db,
            {
                "scenarios": {
                    str(scenario_rows[after]): old.scenarios.at[before, "scenarioid"]
                    for before, after in selection.items()
                },
                "groepen": {
                    text(row.naam) or row.code: [row.geometry.x, row.geometry.y]
                    for row in old.groups.itertuples()
                },
                "scenarionamen": {
                    str(fid): code for code, fid in scenario_rows.items()
                },
                "punten": point_metadata,
                "aansluitingen": bindings,
            },
        )
        placeholders = ", ".join("?" for _ in GROUP_FIELDS)
        fields = ", ".join(GROUP_FIELDS)
        db.executemany(
            f"INSERT INTO verdeelgroepen ({fields}) VALUES ({placeholders})",
            ([row[field] for field in GROUP_FIELDS] for row in group_rows),
        )
    points = gpd.GeoDataFrame(
        list(point_rows.values()),
        columns=[*POINT_FIELDS, *selection.values(), "geometry"],
        crs=old.points.crs,
    )
    for scenario in selection.values():
        points[scenario] = points[scenario].astype("float64")
    if not points.empty:
        pyogrio.write_dataframe(points, staging, layer=POINTS, append=True)
