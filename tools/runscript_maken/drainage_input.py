"""Lees en bewaar de drie beheertabellen voor het kaartformulier."""

import json
import sqlite3
from collections import Counter
from contextlib import closing
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
from afwateringseenheden.distribution_archive import checksum as checksum
from afwateringseenheden.distribution_archive import snapshot_package
from afwateringseenheden.management_input import (
    GROUP_FIELDS,
    LINK_FIELDS,
    METADATA_URI,
    OVERRIDES,
    POINT_FIELDS,
    POINTS,
    ManagementInput,
    _read_metadata,
    _scenario_code,
    create_management_input,
    default_scenario_load,
    managed_input,
    text,
    write_management_metadata,
)
from afwateringseenheden.point_rule_labels import rule_label, rule_settings
from afwateringseenheden.runmaker_package import (
    check_writable_package,
    package_identity,
)
from osgeo import ogr
from pyproj import Transformer


def read_input(path: Path, *, normalize_scenario_codes: bool = False) -> dict:
    data = managed_input(path, normalize_scenario_codes=normalize_scenario_codes)
    if not isinstance(data, ManagementInput):
        raise ValueError(
            "Kies een GeoPackage met scenario, inlaten_doorlaten en verdeelgroepen."
        )
    to_map = Transformer.from_crs(data.points.crs, 4326, always_xy=True).transform
    scenarios = [
        {
            "code": row.code,
            "original": row.code,
            "factor": default_scenario_load(row.code)[1]
            if pd.isna(row.afvoerfactor_pct)
            else float(row.afvoerfactor_pct),
            "calc": False,
            "load": {
                "type": "vast",
                "mmd": float(row.get("mm_per_dag") or 0)
                if pd.notna(row.get("mm_per_dag"))
                else default_scenario_load(row.code)[0],
                "raster": "eigen",
            },
        }
        for _, row in data.scenarios.iterrows()
    ]
    for item in scenarios:
        raster = text(data.scenarios.loc[item["code"]].get("rasterpad"))
        if raster:
            item["load"].update(
                type="kaart", file=str((path.parent / raster).resolve())
            )
    points = []
    for i, (code, row) in enumerate(data.points.iterrows()):
        points.append(
            {
                "id": f"P{i}",
                "original": code,
                "code": code,
                "klass": text(row.classificatie).lower(),
                **(
                    {"bronclassificatie": text(row.get("bronclassificatie"))}
                    if text(row.get("bronclassificatie"))
                    else {}
                ),
                "functie": text(row.functie),
                "bronfunctie": text(row.get("bronfunctie")),
                "eenheid": text(row.eenheid).replace("³", "3"),
                "aansl": text(row.aansluiting),
                **({"uit": True} if text(row.get("uitgeschakeld")) == "ja" else {}),
                **(
                    {"bronnotities": json.loads(text(row.bronnotities))}
                    if text(row.get("bronnotities"))
                    else {}
                ),
                **(
                    {"sluitroute": json.loads(text(row.sluitroute))}
                    if text(row.get("sluitroute"))
                    else {}
                ),
                **(
                    {"passage": json.loads(text(row.gekozen_passage))}
                    if text(row.get("gekozen_passage"))
                    else {}
                ),
                "van": text(row.van_waterloop),
                "naar": text(row.naar_waterloop),
                "waterloop": text(row.waterloop),
                "workType": text(row.kunstwerktype),
                "opmerkingen": text(row.opmerkingen),
                "xy": to_map(row.geometry.x, row.geometry.y),
                "vals": {
                    s: {
                        "v": None if pd.isna(row[s]) else float(row[s]),
                        "status": text(row.get(f"{s}_status")),
                        **{
                            field: text(row.get(f"{s}_{field}")).replace("m³/s", "m3/s")
                            for field in (
                                "functie",
                                "eenheid",
                                "van_waterloop",
                                "naar_waterloop",
                            )
                            if text(row.get(f"{s}_{field}"))
                        },
                    }
                    for s in data.scenarios.index
                },
            }
        )
    groups = {}
    for rule in data.group_rules:
        group = groups.setdefault(
            rule.group,
            {
                "name": rule.group,
                "original": rule.group,
                "id": f"G{len(groups)}",
                "ins": [],
                "outs": [],
                "rules": {},
                "pos": {},
                "bindings": {},
            },
        )
        key = rule.code or ("RWS" if rule.boundary == "rws" else rule.label)
        side = group["ins" if rule.direction == "in" else "outs"]
        if key not in side:
            side.append(key)
        group["bindings"][key] = {
            "label": rule.label,
            "code": rule.code,
            "bestemming": rule.boundary,
        }
        entry = group["rules"].setdefault(
            rule.scenario, {"active": True, "r": {}, "members": []}
        )
        entry["members"].append(key)
        field = "r" if rule.direction == "uit" else "in"
        kind = {
            "percentage": "%",
            "debiet": "m3/s",
            "maximum": "max",
            "dicht": "dicht",
            "restant": "restant",
            "berekend": "restant" if rule.direction == "uit" else "",
            "standaard": "",
        }[rule.kind]
        if kind:
            entry.setdefault(field, {})[key] = {
                "regel": kind,
                "v": rule.value,
                "prio": rule.priority,
            }
        if rule.anchor:
            group["pos"][key] = to_map(*rule.anchor)
    by_code = {p["code"]: p["xy"] for p in points}
    for name, g in groups.items():
        anchor = data.group_anchors.get(name)
        g["xy"] = (
            to_map(*anchor)
            if anchor
            else next((by_code[c] for c in g["ins"] + g["outs"] if c in by_code), None)
        )
        g["hasAnchor"] = bool(anchor)
        g["skip"] = {
            s: list(set(g["ins"] + g["outs"]) - set(section.pop("members")))
            for s, section in g["rules"].items()
        }
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        drafts = _read_metadata(db).get("inactieve_verdeelregels", {})
    for name, draft in drafts.items():
        if normalize_scenario_codes:
            draft = draft | {
                field: {
                    code.casefold(): value
                    for code, value in draft.get(field, {}).items()
                }
                for field in ("rules", "skip")
            }
        inactive = {
            s: rule for s, rule in draft["rules"].items() if s in data.scenarios.index
        }
        if not inactive:
            continue
        if name not in groups:
            groups[name] = {
                "name": name,
                "original": name,
                "id": f"G{len(groups)}",
                "ins": [],
                "outs": [],
                "pos": {},
                "bindings": {},
                "skip": {},
                "rules": {},
                "xy": draft.get("xy"),
                "hasAnchor": bool(draft.get("hasAnchor")),
            }
        group = groups[name]
        for scenario, section in inactive.items():
            if scenario in group["rules"]:
                continue
            group["rules"][scenario] = section
            group["skip"][scenario] = draft.get("skip", {}).get(scenario, [])
            for side in ("ins", "outs"):
                for key in draft[side]:
                    if key not in group[side]:
                        group[side].append(key)
                        for active_scenario, rules in group["rules"].items():
                            if rules["active"]:
                                group["skip"].setdefault(active_scenario, []).append(
                                    key
                                )
                        for field in ("pos", "bindings"):
                            if key in draft.get(field, {}):
                                group[field][key] = draft[field][key]
    return {
        "path": str(path),
        "points": points,
        "scenarios": scenarios,
        "groups": list(groups.values()),
    }


def _point_defaults(point: dict, codes: list[str]) -> tuple[str, str]:
    current = (point["functie"], point["eenheid"].replace("³", "3"))
    rules: Counter[tuple[str, str]] = Counter()
    for code in codes:
        cell = point["vals"].get(code, {})
        if cell.get("v") is None and not cell.get("status"):
            continue
        function = cell.get("functie") or current[0]
        unit = (cell.get("eenheid") or current[1]).replace("³", "3")
        rules[function, unit] += 1
    if not rules:
        return current
    preferred, frequency = rules.most_common(1)[0]
    return current if rules[current] == frequency else preferred


def _rename_scenario_fields(layer, renames):
    staged = []
    for old, new in renames.items():
        for suffix in ("", *(f"_{field}" for field in (*OVERRIDES, "regel"))):
            field = old + suffix
            index = layer.FindFieldIndex(field, True)
            if index < 0:
                continue
            temporary = f"__scenario_{index}"
            while layer.FindFieldIndex(temporary, True) >= 0:
                temporary += "_"
            if layer.AlterFieldDefn(
                index, ogr.FieldDefn(temporary), ogr.ALTER_NAME_FLAG
            ):
                raise ValueError(f"Kan scenarioveld {field} niet hernoemen.")
            staged.append((index, new + suffix))
    for index, field in staged:
        if layer.AlterFieldDefn(index, ogr.FieldDefn(field), ogr.ALTER_NAME_FLAG):
            raise ValueError(f"Kan scenarioveld {field} niet hernoemen.")


def group_value(section, direction, key):
    rule = section.get("r" if direction == "Uit" else "in", {}).get(key, {})
    kind = {"max": "m³/s max", "m3/s": "m³/s gevraagd"}.get(
        rule.get("regel"), rule.get("regel")
    )
    if kind == "dicht":
        return "m³/s gevraagd", 0, None
    return kind, rule.get("v"), rule.get("prio")


def normalise_point(point: dict) -> dict:
    """Houd een oude bronbeoordeling als notitie, los van aan/uit en de netwerkkoppeling."""
    point = dict(point)
    if point.get("aansl") == "te beoordelen":
        point["aansl"] = ""
    notes = dict(point.get("bronnotities", {}))
    cells = {code: dict(cell) for code, cell in point["vals"].items()}
    point["vals"] = cells
    for code, cell in cells.items():
        if cell.get("status") == "te beoordelen":
            notes[code] = cell.get("reden") or notes.get(code, "")
            cell["status"] = ""
    if notes:
        point["bronnotities"] = notes
    active = [
        cell
        for cell in cells.values()
        if cell.get("v") is not None or cell.get("status")
    ]
    if (
        point.get("klass") != "lozing"
        and not point.get("anker")
        and all(
            (cell.get("functie") or point.get("functie", "")).casefold()
            in {"externe aanvoer", "rwzi"}
            for cell in active or [{}]
        )
    ):
        begin = (
            point.get("aansl") == "begin"
            and point["klass"] == "inlaat"
            and point.get("bronfunctie", "").casefold() != "rwzi"
        )
        if not begin:
            point["klass"] = "lozing"
        point["functie"] = "aanvullen" if begin else "externe aanvoer"
        point["eenheid"] = "m3/s"
        for cell in cells.values():
            cell["functie"] = (
                "inlaten"
                if begin and cell.get("status") == "dicht"
                else point["functie"]
            )
            cell["eenheid"] = "m3/s"
        point["rulesChanged"] = True
    return point


def _extra_fields(point: dict) -> dict[str, str]:
    return {
        "uitgeschakeld": "ja" if point.get("uit") else "",
        "bronnotities": json.dumps(point["bronnotities"], ensure_ascii=False)
        if point.get("bronnotities")
        else "",
        "gekozen_passage": json.dumps(point["passage"]) if point.get("passage") else "",
        "sluitroute": json.dumps(point["sluitroute"])
        if point.get("sluitroute")
        else "",
    }


def validate_names(points: list[dict], codes: list[str]) -> None:
    """Controleer dezelfde puntcodes en scenarionamen bij Runnen en Opslaan."""
    seen = set()
    for point in points:
        code = point["code"].strip().casefold()
        if not code:
            raise ValueError("Geef elk punt een code.")
        if code in seen:
            raise ValueError(
                f"Kunstwerkcode {point['code']} staat al in Waterverdeling."
            )
        seen.add(code)
    if len(set(codes)) != len(codes) or not all(_scenario_code(s) for s in codes):
        raise ValueError("Kies unieke, geldige scenarionamen.")


def save_input(
    target: Path,
    run: dict,
    *,
    expected_checksum: str | None = None,
    draft: bool = False,
) -> None:
    """Valideer vóór publicatie en werk een eigen bestand alleen bij als het gelijk is gebleven."""
    if target.suffix.lower() != ".gpkg" or (
        target.exists() and expected_checksum is None
    ):
        raise ValueError("Kies een nieuwe bestandsnaam met de extensie .gpkg.")
    run = run | {"points": [normalise_point(point) for point in run["points"]]}
    scenarios = run["scenarios"]
    codes = [s["code"] for s in scenarios]
    validate_names(run["points"], codes)
    with TemporaryDirectory(dir=target.parent) as temp:
        path = Path(temp) / "waterverdeling.gpkg"
        source = run.get("source")
        if source:
            snapshot_package(Path(source), path)
        else:
            create_management_input(path, scenarios=tuple(codes))
        with closing(sqlite3.connect(path)) as db:
            meta = _read_metadata(db)
        with closing(sqlite3.connect(path)) as db:
            original_scenarios = dict(db.execute("SELECT scenario, fid FROM scenario"))
        previous_by_code = {
            s["code"]: s.get("original", s["code"]) if source else s["code"]
            for s in scenarios
        }
        deleted = original_scenarios.keys() - set(previous_by_code.values())
        renames = {
            old: code
            for code, old in previous_by_code.items()
            if old in original_scenarios and old != code
        }
        removed_fields = {
            *deleted,
            *(
                f"{code}_{suffix}"
                for code in deleted
                for suffix in (*OVERRIDES, "regel")
            ),
        }
        original_names = meta.get("scenarionamen", {})
        current_names = {
            original_names.get(str(fid), code): code
            for code, fid in original_scenarios.items()
        }
        for saved_point in meta.get("punten", {}).values():
            overrides = {
                current_names.get(key, key): value
                for key, value in saved_point.get("overrides", {}).items()
            }
            saved_point["overrides"] = {
                code: overrides[old]
                for code, old in previous_by_code.items()
                if old in overrides
            }
        for field in ("scenarios", "scenarionamen"):
            for code in deleted:
                meta.get(field, {}).pop(str(original_scenarios[code]), None)
        for code, fid in original_scenarios.items():
            if str(fid) in original_names:
                original_names[str(fid)] = renames.get(code, code)
        original_anchors = meta.get("groepen", {})
        original_bindings = meta.get("aansluitingen", {})
        with ogr.Open(str(path), update=1) as dataset:
            layer = dataset.GetLayerByName(POINTS)
            project = Transformer.from_crs(
                4326, layer.GetSpatialRef().ExportToWkt(), always_xy=True
            ).transform
            to_map = Transformer.from_crs(
                layer.GetSpatialRef().ExportToWkt(), 4326, always_xy=True
            ).transform

            def anchor(xy, original):
                if original and all(
                    abs(a - b) < 1e-10
                    for a, b in zip(to_map(*original), xy, strict=True)
                ):
                    return original
                return project(*xy)

            for field in sorted(removed_fields):
                index = layer.FindFieldIndex(field, True)
                if index >= 0 and layer.DeleteField(index) != 0:
                    raise ValueError(f"Kan scenarioveld {field} niet verwijderen.")
            _rename_scenario_fields(layer, renames)
            code_index = layer.FindFieldIndex("code", True)
            if layer.GetLayerDefn().GetFieldDefn(code_index).GetType() != ogr.OFTString:
                if (
                    layer.AlterFieldDefn(
                        code_index,
                        ogr.FieldDefn("code", ogr.OFTString),
                        ogr.ALTER_TYPE_FLAG,
                    )
                    != 0
                ):
                    raise ValueError("Kan kunstwerkcodes niet als tekst bewaren.")
            ids = {text(f.GetField("code")): f.GetFID() for f in layer}
            original_points = meta.get("punten", {})
            meta["punten"] = dict(original_points)
            for point in run["points"]:
                meta["punten"].pop(point.get("original"), None)
            for code in run.get("removedPointCodes", []):
                if code not in ids or layer.DeleteFeature(ids.pop(code)) != 0:
                    raise ValueError(f"Kan punt {code} niet verwijderen uit de kopie.")
                meta.get("punten", {}).pop(code, None)
            # Zet de oude kolommen alleen om in de tijdelijke kopie.
            if layer.FindFieldIndex("regel", True) < 0:
                index = layer.FindFieldIndex("functie", True)
                if index < 0 or layer.AlterFieldDefn(
                    index, ogr.FieldDefn("regel", ogr.OFTString), ogr.ALTER_NAME_FLAG
                ):
                    raise ValueError("Kan de kolom regel niet aanmaken.")
            for name in (
                "functie",
                "eenheid",
                *(f"{c}_{key}" for c in codes for key in ("functie", "eenheid")),
            ):
                index = layer.FindFieldIndex(name, True)
                if index >= 0 and layer.DeleteField(index):
                    raise ValueError(f"Kan {name} niet omzetten naar regel.")
            for field, typ in [(s, ogr.OFTReal) for s in codes] + [
                (s, ogr.OFTString)
                for s in (*LINK_FIELDS, *POINT_FIELDS)
                if s not in {"functie", "eenheid"}
            ]:
                if layer.FindFieldIndex(field, True) < 0:
                    layer.CreateField(ogr.FieldDefn(field, typ))
            if (
                any(p.get("bronclassificatie") for p in run["points"])
                and layer.FindFieldIndex("bronclassificatie", True) < 0
            ):
                layer.CreateField(ogr.FieldDefn("bronclassificatie", ogr.OFTString))
            for key in {
                key
                for point in run["points"]
                for key, val in _extra_fields(point).items()
                if val
            }:
                if layer.FindFieldIndex(key, True) < 0:
                    layer.CreateField(ogr.FieldDefn(key, ogr.OFTString))
            point_settings = []
            override_columns = set()
            for point in run["points"]:
                normalize = not point.get("original") or point.get(
                    "rulesChanged", False
                )
                function, unit = (
                    _point_defaults(point, codes)
                    if normalize
                    else (point["functie"], point["eenheid"])
                )
                default = rule_label(function, unit)
                if not any(
                    point["vals"].get(code, {}).get("v") is not None
                    or point["vals"].get(code, {}).get("status")
                    for code in codes
                ):
                    default = "open"
                labels = {}
                roles = {}
                if function != rule_settings(default, point["klass"])[
                    0
                ] and function in {"inlaten", "verdelen", "rijkswaterinlaat"}:
                    roles[""] = function
                for code in codes:
                    cell = point["vals"].get(code, {})
                    if cell.get("v") is None and not cell.get("status"):
                        continue
                    for name in ("van_waterloop", "naar_waterloop", "status"):
                        if cell.get(name):
                            override_columns.add(f"{code}_{name}")
                    fn = cell.get("functie") or function
                    label = rule_label(fn, cell.get("eenheid") or unit)
                    if cell.get("status") == "dicht" and cell.get("v") is None:
                        label = "dicht"
                    if (
                        fn in {"inlaten", "verdelen", "rijkswaterinlaat"}
                        and fn
                        != rule_settings(label, point["klass"], roles.get("", ""))[0]
                    ):
                        roles[code] = fn
                    if label != default:
                        labels[code] = label
                        override_columns.add(f"{code}_regel")
                point_settings.append((point, default, labels, roles))
            for column in sorted(override_columns):
                if layer.FindFieldIndex(column, True) < 0:
                    if layer.CreateField(ogr.FieldDefn(column, ogr.OFTString)) != 0:
                        raise ValueError(f"Kan scenarioveld {column} niet maken.")
            # Werk in de tijdelijke kopie. Eén transactie voorkomt een schijfsync per punt.
            if dataset.StartTransaction() != 0:
                raise ValueError("Kan de waterverdeling niet in één keer schrijven.")
            for p, default, labels, roles in point_settings:
                old = p.get("original") if source else None
                if old and old not in ids:
                    raise ValueError(f"{old} ontbreekt in het bronbestand.")
                f = (
                    layer.GetFeature(ids[old])
                    if old
                    else ogr.Feature(layer.GetLayerDefn())
                )
                if not old:
                    geom = ogr.Geometry(ogr.wkbPoint)
                    geom.AddPoint_2D(*project(*p["xy"], errcheck=True))
                    f.SetGeometry(geom)
                for key, val in {
                    "code": p["code"],
                    "classificatie": p["klass"],
                    **(
                        {"bronclassificatie": p.get("bronclassificatie", "")}
                        if layer.FindFieldIndex("bronclassificatie", True) >= 0
                        else {}
                    ),
                    "regel": default,
                    **({"bronfunctie": p["bronfunctie"]} if "bronfunctie" in p else {}),
                    "aansluiting": p["aansl"],
                    **{
                        k: v
                        for k, v in _extra_fields(p).items()
                        if layer.FindFieldIndex(k, True) >= 0
                    },
                    "van_waterloop": p["van"],
                    "naar_waterloop": p["naar"],
                    **({"waterloop": p["waterloop"]} if "waterloop" in p else {}),
                    **({"kunstwerktype": p["workType"]} if "workType" in p else {}),
                    **({"opmerkingen": p["opmerkingen"]} if "opmerkingen" in p else {}),
                }.items():
                    current = text(f.GetField(key)) if old else None
                    if val != current:
                        f.SetField(key, val)
                saved = original_points.get(old, {}) if old else {}
                if roles:
                    saved["rekenrollen"] = roles
                else:
                    saved.pop("rekenrollen", None)
                for s in codes:
                    cell = p["vals"].get(s, {})
                    if cell.get("v") is None:
                        f.SetFieldNull(s)
                    else:
                        f.SetField(s, float(cell["v"]))
                    override = saved.setdefault("overrides", {}).setdefault(s, {})
                    override.update(waarde=cell.get("v"), status=cell.get("status", ""))
                    override.pop("functie", None)
                    override.pop("eenheid", None)
                    if layer.FindFieldIndex(f"{s}_regel", True) >= 0:
                        f.SetField(f"{s}_regel", labels.get(s))
                    for field in ("van_waterloop", "naar_waterloop"):
                        column = f"{s}_{field}"
                        value = cell.get(field)
                        base = p["van" if field == "van_waterloop" else "naar"]
                        active = cell.get("v") is not None or cell.get("status")
                        if p.get("rulesChanged") and (
                            not active or not value or value == base
                        ):
                            override.pop(field, None)
                            if layer.FindFieldIndex(column, True) >= 0:
                                f.SetFieldNull(column)
                        elif value is not None:
                            override[field] = value
                            if layer.FindFieldIndex(column, True) >= 0:
                                f.SetField(column, value)
                    status = cell.get("status", "")
                    if layer.FindFieldIndex(s + "_status", True) >= 0:
                        if text(f.GetField(s + "_status")) != status:
                            f.SetField(s + "_status", status)
                saved.update({k: f.GetField(k) for k in LINK_FIELDS})
                meta.setdefault("punten", {})[p["code"]] = saved
                if (layer.SetFeature(f) if old else layer.CreateFeature(f)) != 0:
                    raise ValueError(f"Opslaan mislukt bij {p['code']}.")
                f = None
            if dataset.CommitTransaction() != 0:
                raise ValueError("Kan de waterverdeling niet vastleggen.")
            layer = None
        with closing(sqlite3.connect(path)) as db, db:
            db.executemany(
                "DELETE FROM scenario WHERE fid=?",
                ((original_scenarios[code],) for code in deleted),
            )
            db.executemany(
                "UPDATE scenario SET scenario=? WHERE fid=?",
                (
                    (f"__scenario_{original_scenarios[old]}", original_scenarios[old])
                    for old in renames
                ),
            )
            for s in scenarios:
                old = previous_by_code[s["code"]]
                factor = s.get("factor", default_scenario_load(s["code"])[1])
                if factor is not None and (not isfinite(factor) or factor < 0):
                    # Een ongeldige conceptwaarde hoort alleen in run.toml.
                    factor = None
                if old in original_scenarios:
                    db.execute(
                        "UPDATE scenario SET scenario=?, afvoerfactor_pct=? WHERE fid=?",
                        (s["code"], factor, original_scenarios[old]),
                    )
                else:
                    db.execute(
                        "INSERT INTO scenario(scenario,afvoerfactor_pct) VALUES(?,?)",
                        (s["code"], factor),
                    )
            columns = {
                row[1] for row in db.execute("PRAGMA table_info(verdeelgroepen)")
            }
            for field in ("regel", "prioriteit"):
                if field not in columns:
                    db.execute(
                        f"ALTER TABLE verdeelgroepen ADD COLUMN {field} {GROUP_FIELDS[field]}"
                    )
            db.execute("DELETE FROM verdeelgroepen")
            meta["groepen"] = {}
            meta["aansluitingen"] = {}
            meta["inactieve_verdeelregels"] = {}
            incomplete = {}
            for g in run["groups"]:
                inactive = {
                    s: rule
                    for s, rule in g["rules"].items()
                    if s in codes and not rule["active"]
                }
                if inactive:
                    draft = {
                        key: g[key]
                        for key in ("ins", "outs", "xy", "hasAnchor", "pos", "bindings")
                        if key in g
                    }
                    draft["hasAnchor"] = bool(g.get("hasAnchor", True) and g.get("xy"))
                    draft["rules"] = inactive
                    draft["skip"] = {s: g.get("skip", {}).get(s, []) for s in inactive}
                    meta["inactieve_verdeelregels"][g["name"]] = draft
                if g.get("hasAnchor", True) and g.get("xy"):
                    meta["groepen"][g["name"]] = anchor(
                        g["xy"], original_anchors.get(g.get("original"))
                    )
                bindings = meta["aansluitingen"].setdefault(g["name"], {})
                for scenario, section in g["rules"].items():
                    if scenario not in codes or not section["active"]:
                        continue
                    if draft:
                        skipped = g.get("skip", {}).get(scenario, [])
                        if g.get("spot") is False or not all(
                            any(key not in skipped for key in g[side])
                            for side in ("ins", "outs")
                        ):
                            incomplete[scenario] = (
                                f"Verdeelpunt {g['name']}: kies een locatie, aanvoer en bestemming."
                            )
                            continue
                    for direction, keys in (("In", g["ins"]), ("Uit", g["outs"])):
                        for k in keys:
                            if k in g.get("skip", {}).get(scenario, []):
                                continue
                            binding = dict(g.get("bindings", {}).get(k, {}))
                            label = binding.pop("label", k)
                            if k in g["pos"]:
                                binding["anker"] = anchor(
                                    g["pos"][k],
                                    original_bindings.get(g.get("original"), {})
                                    .get(label, {})
                                    .get("anker"),
                                )
                            bindings[label] = binding
                            kind, value, priority = group_value(section, direction, k)
                            db.execute(
                                "INSERT INTO verdeelgroepen(groep,scenario,aansluiting,richting,regel,waarde,prioriteit) VALUES(?,?,?,?,?,?,?)",
                                (
                                    g["name"],
                                    scenario,
                                    label,
                                    direction,
                                    kind,
                                    value,
                                    priority,
                                ),
                            )
            if incomplete:
                meta["onvolledige_scenarios"] = incomplete
            if (
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='gpkg_metadata'"
                ).fetchone()
                and db.execute(
                    "UPDATE gpkg_metadata SET metadata=? WHERE md_standard_uri=?",
                    (json.dumps(meta), METADATA_URI),
                ).rowcount
            ):
                pass
            else:
                write_management_metadata(db, meta)
        managed_input(path, selection="alles_open" if draft else None)
        publish_input(path, target, expected_checksum)


def publish_input(path: Path, target: Path, expected_checksum: str | None) -> None:
    """Publiceer een nieuw bestand of vervang de bevestigde versie."""
    if expected_checksum is None:
        target.hardlink_to(path)
    else:
        check_writable_package(target, "Opslaan")
        if (
            not target.is_file()
            or package_identity(target, expected_checksum) != expected_checksum
        ):
            raise ValueError(
                "Het bestand is intussen geopend of gewijzigd. Kies Opslaan als… om je wijzigingen te bewaren."
            )
        path.replace(target)
