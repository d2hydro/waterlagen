"""Lees de drie beheerlagen en vertaal ze naar de interne verdeelregels."""

import json
import re
from contextlib import closing
from dataclasses import dataclass
from math import fsum, isfinite
from pathlib import Path
from sqlite3 import DatabaseError, connect
from tempfile import TemporaryDirectory
from typing import SupportsFloat, SupportsIndex
from uuid import NAMESPACE_URL, uuid5

import geopandas as gpd
import pandas as pd
import pyogrio
from waterlagen._geopandas import read_file

from .point_rule_labels import rule_settings
from .water_distribution import Scenario, WaterDistribution, read_water_distribution

POINTS = "inlaten_doorlaten"
GROUPS = "verdeelgroepen"
SCENARIOS = "scenario"
SEASONS = ("zomer_droog", "zomer", "winter")
RUN_SCENARIOS = {
    "alles_open": ("Alles open", 6.0, 100.0),
    "inlaten_dicht": ("Inlaten dicht", 6.0, 100.0),
    "winter": ("Winter", 6.0, 100.0),
    "zomer": ("Zomer", 1.0, 16.67),
    "zomer_droog": ("Zomer droog", 0.1, 5.0),
}
CUSTOM_SCENARIO_LOAD = (6.0, 100.0)
METADATA_URI = "https://waterlagen.nl/geopackage/beheer-metadata"
POINT_FIELDS = (
    "code",
    "kunstwerktype",
    "waterloop",
    "functie",
    "classificatie",
    "eenheid",
    "opmerkingen",
    "bronfunctie",
)
LINK_FIELDS = ("aansluiting", "van_waterloop", "naar_waterloop")
SCENARIO_FIELDS = {"scenario": "TEXT", "afvoerfactor_pct": "REAL"}
GROUP_FIELDS = {
    "groep": "TEXT",
    "scenario": "TEXT",
    "aansluiting": "TEXT",
    "richting": "TEXT",
    "regel": "TEXT",
    "waarde": "REAL",
    "prioriteit": "INTEGER",
}
OVERRIDES = ("functie", "eenheid", "status", "van_waterloop", "naar_waterloop")
FUNCTIONS = {
    "verdelen",
    "inlaten",
    "externe aanvoer",
    "aanvullen",
    "rijkswaterinlaat",
    "begrenzen",
}
ROLES = {
    "verdelen": "verdeling",
    "inlaten": "inname",
    "externe aanvoer": "externe bron",
    "aanvullen": "aanvullen",
    "rijkswaterinlaat": "rijkswaterinlaat",
    "begrenzen": "verdeling",
}


def default_scenario_load(code: str) -> tuple[float, float]:
    """Geef de vaste waarde in mm/dag en de rasterfactor in procent."""
    _, constant, factor = RUN_SCENARIOS.get(code, ("", *CUSTOM_SCENARIO_LOAD))
    return constant, factor


def identifier(*parts: str) -> str:
    """Leid een interne, reproduceerbare identiteit af uit de beheersleutel."""
    return str(uuid5(NAMESPACE_URL, "waterlagen:beheer:" + repr(parts)))


def text(value: object) -> str:
    """Lees optionele tekst uit een beheerveld."""
    return "" if pd.isna(value) else str(value).strip()


def _scenario_code(value: str) -> bool:
    return (
        bool(re.fullmatch(r"[a-z][a-z0-9_]*", value))
        and value not in POINT_FIELDS + LINK_FIELDS
        and value
        not in {
            "regel",
            "fid",
            "geom",
            "geometry",
            "bronclassificatie",
            "uitgeschakeld",
            "bronnotities",
            "gekozen_passage",
            "sluitroute",
        }
    )


def _numeric(value: object, label: str, maximum: float | None = None) -> float | None:
    if pd.isna(value):
        return None
    number = (
        float(value)
        if isinstance(value, (SupportsFloat, SupportsIndex))
        else float("nan")
    )
    if not isfinite(number) or number < 0 or (maximum is not None and number > maximum):
        limit = " tussen 0 en 100" if maximum is not None else " van minimaal 0"
        raise ValueError(f"{label}: vul een getal{limit} in, gevonden {value!r}.")
    return number


@dataclass(frozen=True)
class PointRule:
    code: str
    scenario: str
    function: str
    kind: str
    value: float | None
    state: str
    source: str
    target: str
    review_reason: str = ""


@dataclass(frozen=True)
class GroupRule:
    group: str
    scenario: str
    label: str
    direction: str
    kind: str
    value: float | None
    code: str
    boundary: str
    anchor: tuple[float, float] | None = None
    priority: int | None = None


@dataclass(frozen=True)
class ManagementInput:
    points: gpd.GeoDataFrame
    scenarios: pd.DataFrame
    point_rules: tuple[PointRule, ...]
    group_rules: tuple[GroupRule, ...]
    group_anchors: dict[str, tuple[float, float]]

    def select(
        self,
        selection: str,
        origin: Path,
        *,
        constant: float | None = None,
        raster: Path | None = None,
        replay: bool = False,
    ) -> Scenario:
        """Kies een scenario en pas zijn factor uitsluitend toe op het raster."""
        rows = self.scenarios.loc[
            self.scenarios.code.eq(selection) | self.scenarios.scenarioid.eq(selection)
        ]
        if len(rows) != 1:
            choices = ", ".join(self.scenarios.code) or "geen"
            raise ValueError(f"Onbekend scenario {selection!r}. Kies uit {choices}.")
        row = rows.iloc[0]
        label = f"Scenario {row.code}"
        if constant is None and raster is None:
            # De eerdere proefversie met belasting per scenariorij blijft leesbaar.
            constant = _numeric(row.get("mm_per_dag"), f"{label}, mm_per_dag")
            raster_path = text(row.get("rasterpad"))
            if raster_path:
                raster = (origin.parent / raster_path).resolve()
        if (constant is None) == (raster is None):
            raise ValueError(
                f"{label}: kies voor de run precies één --afvoerraster of --mm-per-dag."
            )
        if constant is not None:
            return Scenario(row.scenarioid, row.code, row.code, constant, None, 100.0)
        factor = _numeric(row.afvoerfactor_pct, f"{label}, afvoerfactor_pct")
        if factor is None:
            _, factor = default_scenario_load(row.code)
        return Scenario(row.scenarioid, row.code, row.code, None, raster, factor)


def create_management_input(
    path: Path, *, crs: str = "EPSG:28992", scenarios: tuple[str, ...] = SEASONS
) -> Path:
    """Maak een leeg GeoPackage met de drie beheerlagen."""
    path = path.resolve()
    if path.suffix.casefold() != ".gpkg":
        raise ValueError("Kies een bestandsnaam met de extensie .gpkg.")
    if len(set(scenarios)) != len(scenarios) or any(
        not _scenario_code(code) for code in scenarios
    ):
        raise ValueError(
            "Kies unieke scenarionamen met een kleine letter, eventueel gevolgd door kleine letters, cijfers of underscores."
        )
    if path.exists():
        raise FileExistsError(f"Het beheerbestand bestaat al: {path}")
    fields = {name: pd.Series(dtype="string") for name in POINT_FIELDS}
    for code in scenarios:
        fields[code] = pd.Series(dtype="float64")
    points = gpd.GeoDataFrame(fields, geometry=[], crs=crs)
    with TemporaryDirectory(prefix=".waterverdeling-", dir=path.parent) as work:
        staging = Path(work) / path.name
        pyogrio.write_dataframe(points, staging, layer=POINTS, geometry_type="Point")
        with closing(connect(staging)) as db, db:
            for name, columns in ((SCENARIOS, SCENARIO_FIELDS), (GROUPS, GROUP_FIELDS)):
                definitions = ", ".join(
                    f"{field} {dtype}" for field, dtype in columns.items()
                )
                db.execute(
                    f"CREATE TABLE {name} (fid INTEGER PRIMARY KEY AUTOINCREMENT, {definitions})"
                )
                db.execute(
                    "INSERT INTO gpkg_contents (table_name, data_type, identifier) VALUES (?, 'attributes', ?)",
                    (name, name),
                )
            db.executemany(
                "INSERT INTO scenario (scenario, afvoerfactor_pct) VALUES (?, ?)",
                ((code, default_scenario_load(code)[1]) for code in scenarios),
            )
        path.hardlink_to(staging)
    return path


def managed_input(
    path: Path, *, selection: str | None = None, normalize_scenario_codes: bool = False
) -> WaterDistribution | ManagementInput:
    """Lees het beheerbestand en valideer desgewenst alleen de gekozen regels."""
    try:
        layers = {name for name, _ in pyogrio.list_layers(path)}
        scenario_header = (
            pyogrio.read_info(path, layer=SCENARIOS)["fields"]
            if SCENARIOS in layers
            else ()
        )
        if layers & {POINTS, GROUPS} or "scenario" in scenario_header:
            return _read_management_input(
                path, layers, selection, normalize_scenario_codes
            )
        return read_water_distribution(path, selection=selection)
    except (OSError, RuntimeError, DatabaseError) as error:
        raise ValueError(f"Kan het beheerbestand {path} niet lezen. {error}") from error


def _read_management_input(
    path: Path, layers: set[str], selection: str | None, normalize_scenario_codes: bool
) -> ManagementInput:
    required = {SCENARIOS, POINTS, GROUPS}
    if required - layers:
        raise ValueError(
            f"Ontbrekende beheerlagen: {', '.join(sorted(required - layers))}."
        )
    with closing(connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        metadata = _read_metadata(db)
        scenarios = pd.DataFrame.from_records(
            db.execute("SELECT * FROM scenario").fetchall(),
            columns=[row[1] for row in db.execute("PRAGMA table_info(scenario)")],
        )
        _require_fields(scenarios, SCENARIOS, {"scenario"})
        scenarios["code"] = scenarios.scenario.map(text)
        if normalize_scenario_codes:
            scenarios["code"] = scenarios.code.str.casefold()
        _unique(scenarios.code, "Scenario")
        stored_ids = metadata.get("scenarios", {})
        scenarios["scenarioid"] = [
            stored_ids.get(str(fid), identifier("scenario", str(fid)))
            for fid in scenarios.get("fid", scenarios.scenario)
        ]
        location_only = selection in {"alles_open", "inlaten_dicht"}
        if selection is not None:
            scenarios = scenarios.loc[
                scenarios.code.eq(selection) | scenarios.scenarioid.eq(selection)
            ].copy()
            if len(scenarios) != 1 and not location_only:
                raise ValueError(f"Onbekend of dubbelzinnig scenario {selection!r}.")
            if not location_only:
                code = scenarios.iloc[0].code
                reason = metadata.get("onvolledige_scenarios", {}).get(code)
                if reason:
                    raise ValueError(f"Scenario {code}: {reason}")
        groups = pd.DataFrame.from_records(
            db.execute("SELECT * FROM verdeelgroepen").fetchall(),
            columns=[row[1] for row in db.execute("PRAGMA table_info(verdeelgroepen)")],
        )
        if normalize_scenario_codes and "scenario" in groups:
            groups["scenario"] = groups.scenario.map(text).str.casefold()
        if selection is not None and "scenario" in groups:
            groups = groups.loc[groups.scenario.map(text).isin(scenarios.code)]
        point_columns = {
            row[1] for row in db.execute("PRAGMA table_info(inlaten_doorlaten)")
        }
        if normalize_scenario_codes:
            point_columns = {column.casefold() for column in point_columns}
        numeric_fields = [
            code
            for code in scenarios.code
            if not location_only and _scenario_code(code) and code in point_columns
        ]
        for code in numeric_fields:
            # GDAL kan tekst in een numeriek SQLite-veld al tijdens het lezen omzetten.
            invalid = (
                db.execute(
                    f'''SELECT code, "{code}" FROM inlaten_doorlaten WHERE typeof("{code}") NOT IN ('null', 'integer', 'real') LIMIT 1'''
                ).fetchone()
                if "code" in point_columns
                else None
            )
            if invalid:
                raise ValueError(
                    f"Kunstwerk {invalid[0]}, scenario {code}: vervang {invalid[1]!r} door een numerieke waarde."
                )
    points = read_file(path, layer=POINTS)
    if normalize_scenario_codes:
        scenario_columns = set(scenarios.code)
        scenario_columns.update(
            f"{code}_{suffix}"
            for code in scenarios.code
            for suffix in (*OVERRIDES, "regel")
        )
        points = points.rename(
            columns={
                column: column.casefold()
                for column in points
                if column.casefold() in scenario_columns
            }
        )
    _require_fields(
        groups, GROUPS, {"groep", "scenario", "aansluiting", "richting", "waarde"}
    )
    if "regel" not in groups:
        _require_fields(groups, GROUPS, {"verdeelwijze", "eenheid"})
    _require_fields(
        points,
        POINTS,
        {"code", "regel"} if "regel" in points else {"code", "functie", "eenheid"},
    )
    if (
        not points.crs
        or not points.geom_type.eq("Point").all()
        or points.geometry.is_empty.any()
        or not points.geometry.is_valid.all()
    ):
        raise ValueError(f"Laag {POINTS} vereist geldige punten en een CRS.")
    for field in set(POINT_FIELDS) - set(points):
        points[field] = None
    points["code"] = points.code.map(text)
    _unique(points.code, "Kunstwerkcode", casefold=True)
    points = points.set_index("code", drop=False)
    for field in set(SCENARIO_FIELDS) - set(scenarios):
        scenarios[field] = None
    scenarios["naam"] = scenarios.code
    scenarios = scenarios.set_index("code", drop=False)
    if location_only:
        _restore_point_metadata(points, metadata.get("punten", {}), {})
        return ManagementInput(points, scenarios, (), (), {})
    for code in scenarios.index:
        if not _scenario_code(code) or any(
            f"{other}_{suffix}" == code
            for other in scenarios.index
            for suffix in (*OVERRIDES, "regel")
        ):
            raise ValueError(
                f"Ongeldige scenarionaam {code!r}. Kies een unieke kolomnaam met kleine letters, cijfers en underscores."
            )
        _require_fields(points, POINTS, {code})
        row = scenarios.loc[code]
        _numeric(row.afvoerfactor_pct, f"Scenario {code}, afvoerfactor_pct")
        _numeric(row.get("mm_per_dag"), f"Scenario {code}, mm_per_dag")
        if not pd.isna(row.get("mm_per_dag")) and text(row.get("rasterpad")):
            raise ValueError(f"Scenario {code}: kies mm_per_dag of rasterpad.")
    original_names = metadata.get("scenarionamen", {})
    renamed = {
        original_names.get(str(fid), code): code
        for fid, code in zip(
            scenarios.get("fid", scenarios.scenario), scenarios.code, strict=True
        )
    }
    if normalize_scenario_codes:
        renamed.update(zip(scenarios.scenario.map(text), scenarios.code, strict=True))
    renamed.update({code: code for code in scenarios.index if code not in renamed})
    review_reasons = _restore_point_metadata(
        points, metadata.get("punten", {}), renamed
    )
    _read_point_labels(points, list(scenarios.index), metadata.get("punten", {}))
    group_rules = _group_rules(
        groups, points, set(scenarios.index), metadata.get("aansluitingen", {})
    )
    point_rules = _point_rules(points, list(scenarios.index), review_reasons)
    _validate_group_conflicts(point_rules, group_rules)
    return ManagementInput(
        points, scenarios, point_rules, group_rules, metadata.get("groepen", {})
    )


def _read_point_labels(
    points: gpd.GeoDataFrame, scenarios: list[str], metadata: dict
) -> None:
    """Lees zichtbare regels vóór de berekening, ook na een bewerking in QGIS."""
    if "regel" not in points:
        return
    for scenario in scenarios:
        for field in ("functie", "eenheid"):
            points[f"{scenario}_{field}"] = None
    for code, row in points.iterrows():
        kind = text(row.get("classificatie"))
        base = text(row.regel) or "open"
        roles = metadata.get(code, {}).get("rekenrollen", {})
        try:
            function, unit = rule_settings(base, kind, roles.get("", ""))
        except ValueError as exc:
            raise ValueError(f"Punt {code}: {exc}") from exc
        points.at[code, "functie"] = function
        points.at[code, "eenheid"] = unit
        for scenario in scenarios:
            override = text(row.get(f"{scenario}_regel"))
            label = (override or base).casefold()
            value = row.get(scenario)
            description = f"Punt {code}, scenario {scenario}"
            try:
                fn, measure = rule_settings(
                    label, kind, roles.get(scenario, roles.get("", ""))
                )
            except ValueError as exc:
                raise ValueError(f"{description}: {exc}") from exc
            if label == "open" and not pd.isna(value):
                raise ValueError(f"{description}: laat de waarde bij open leeg.")
            if label == "dicht":
                if not pd.isna(value) and value != 0:
                    raise ValueError(f"{description}: vul bij dicht nul in.")
                if pd.isna(value):
                    points.at[code, f"{scenario}_status"] = "dicht"
            if fn != function:
                points.at[code, f"{scenario}_functie"] = fn
            if measure != unit:
                points.at[code, f"{scenario}_eenheid"] = measure


def review_context(row: pd.Series | dict, scenario: str) -> dict:
    """Leg vast voor welke locatie en beheerinstellingen de beoordeling geldt."""
    fields = ("functie", "eenheid", "van_waterloop", "naar_waterloop")
    return {
        "locatie": [row["geometry"].x, row["geometry"].y],
        "aansluiting": text(row.get("aansluiting")).casefold(),
        "status": text(row.get(f"{scenario}_status")).casefold(),
        **{
            name: (
                text(row.get(f"{scenario}_{name}")) or text(row.get(name))
            ).casefold()
            for name in fields
        },
    }


def _restore_point_metadata(
    points: gpd.GeoDataFrame, metadata: dict, renamed: dict[str, str]
) -> dict[tuple[str, str], str]:
    review_reasons = {}
    for field in LINK_FIELDS:
        if field not in points:
            points[field] = None
    for code, saved in metadata.items():
        if code not in points.index:
            continue
        for field in LINK_FIELDS:
            if not text(points.at[code, field]):
                points.at[code, field] = saved.get(field)
        for original_name, overrides in saved.get("overrides", {}).items():
            scenario = renamed.get(original_name)
            if scenario is None or scenario not in points:
                continue
            actual = points.at[code, scenario]
            original = overrides.get("waarde")
            if (pd.isna(actual) and original is not None) or (
                not pd.isna(actual) and actual != original
            ):
                continue
            for name in OVERRIDES:
                if name not in overrides:
                    continue
                field = f"{scenario}_{name}"
                if field not in points:
                    points[field] = None
                if not text(points.at[code, field]):
                    points.at[code, field] = overrides[name]
            review = overrides.get("beoordeling")
            if review and review["invoer"] == review_context(
                points.loc[code], scenario
            ):
                review_reasons[code, scenario] = review["reden"]
    return review_reasons


def _read_metadata(db) -> dict:
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='gpkg_metadata'"
    ).fetchone():
        return {}
    row = db.execute(
        "SELECT metadata FROM gpkg_metadata WHERE md_standard_uri=?", (METADATA_URI,)
    ).fetchone()
    return json.loads(row[0]) if row else {}


def write_management_metadata(db, metadata: dict) -> None:
    """Registreer migratie-identiteiten en gekozen groepsankers in GeoPackage-metadata."""
    db.execute("""CREATE TABLE IF NOT EXISTS gpkg_metadata (
        id INTEGER PRIMARY KEY, md_scope TEXT NOT NULL DEFAULT 'dataset',
        md_standard_uri TEXT NOT NULL, mime_type TEXT NOT NULL DEFAULT 'text/xml',
        metadata TEXT NOT NULL DEFAULT '')""")
    db.execute("""CREATE TABLE IF NOT EXISTS gpkg_metadata_reference (
        reference_scope TEXT NOT NULL, table_name TEXT, column_name TEXT,
        row_id_value INTEGER, timestamp DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
        md_file_id INTEGER NOT NULL REFERENCES gpkg_metadata(id),
        md_parent_id INTEGER REFERENCES gpkg_metadata(id))""")
    for table in ("gpkg_metadata", "gpkg_metadata_reference"):
        db.execute(
            """INSERT INTO gpkg_extensions (table_name, column_name, extension_name, definition, scope)
            SELECT ?, NULL, 'gpkg_metadata', 'http://www.geopackage.org/spec/#extension_metadata', 'read-write'
            WHERE NOT EXISTS (SELECT 1 FROM gpkg_extensions WHERE table_name=? AND extension_name='gpkg_metadata')""",
            (table, table),
        )
    inserted = db.execute(
        "INSERT INTO gpkg_metadata (md_standard_uri, mime_type, metadata) VALUES (?, 'application/json', ?)",
        (METADATA_URI, json.dumps(metadata)),
    )
    db.execute(
        "INSERT INTO gpkg_metadata_reference (reference_scope, md_file_id) VALUES ('geopackage', ?)",
        (inserted.lastrowid,),
    )


def _require_fields(frame: pd.DataFrame, layer: str, required: set[str]) -> None:
    if missing := required - set(frame):
        raise ValueError(
            f"Voeg ontbrekende velden aan {layer} toe: {', '.join(sorted(missing))}."
        )


def _unique(values: pd.Series, label: str, *, casefold: bool = False) -> None:
    if values.eq("").any():
        raise ValueError(f"{label} ontbreekt. Geef iedere rij een herkenbare naam.")
    keys = values.str.casefold() if casefold and len(values) else values
    duplicates = values.loc[keys.duplicated(keep=False)].unique()
    if len(duplicates):
        raise ValueError(
            f"{label} dubbel: {', '.join(duplicates)}. Geef iedere rij een unieke naam."
        )


def _point_rules(
    points: gpd.GeoDataFrame,
    scenarios: list[str],
    review_reasons: dict[tuple[str, str], str],
) -> tuple[PointRule, ...]:
    rules = []
    for _, row in points.iterrows():
        if text(row.get("uitgeschakeld")) == "ja":
            continue
        connection = text(row.aansluiting).casefold()
        if connection not in {
            "",
            "begin",
            "einde",
            "passage",
            "bron",
            "grens",
            "te beoordelen",
        }:
            raise ValueError(
                f"Kunstwerk {row.code}: kies begin, einde, passage, bron of te beoordelen als aansluiting."
            )
        for code in scenarios:
            label = f"Kunstwerk {row.code}, scenario {code}"
            state = text(row.get(f"{code}_status")).casefold()
            value = _numeric(row[code], label)
            if state not in {"", "dicht", "onbekend", "te beoordelen"}:
                raise ValueError(
                    f"{label}: kies dicht, onbekend of te beoordelen als status."
                )
            if value is None and not state:
                continue
            if (
                state == "onbekend"
                and value is not None
                or state == "dicht"
                and value not in {None, 0}
            ):
                raise ValueError(
                    f"{label}: laat de waarde leeg bij onbekend en gebruik 0 of NULL bij dicht."
                )
            function = text(row.get(f"{code}_functie"))
            function = (function or text(row.functie)).casefold()
            function = {"rwzi": "externe aanvoer", "overige": "verdelen"}.get(
                function, function
            )
            unit = (text(row.get(f"{code}_eenheid")) or text(row.eenheid)).casefold()
            classification = text(row.get("classificatie")).casefold()
            if function == "aanvullen" and classification in {"uitlaat", "lozing"}:
                raise ValueError(
                    f"{label}: m³/s altijd kan alleen bij een inlaat of doorlaat."
                )
            if classification == "lozing" and function != "externe aanvoer":
                raise ValueError(
                    f"{label}: gebruik m³/s erbij of dicht bij een lozing."
                )
            if function not in FUNCTIONS:
                raise ValueError(
                    f"{label}: gebruik als functie {', '.join(sorted(FUNCTIONS))}."
                )
            if (
                unit not in {"%", "m3/s", "m³/s"}
                or unit == "%"
                and function
                in {"externe aanvoer", "aanvullen", "rijkswaterinlaat", "begrenzen"}
            ):
                raise ValueError(f"{label}: geef een passende eenheid op (% of m3/s).")
            if unit == "%" and value is not None and value > 100:
                raise ValueError(f"{label}: vul een percentage tussen 0 en 100 in.")
            kind = (
                "percentage"
                if unit == "%"
                else "maximum"
                if function == "begrenzen"
                else "debiet"
            )
            if kind == "percentage" and value == 0:
                state = "dicht" if state != "te beoordelen" else state
            rules.append(
                PointRule(
                    row.code,
                    code,
                    function,
                    kind,
                    value,
                    state or "open",
                    text(row.get(f"{code}_van_waterloop")) or text(row.van_waterloop),
                    text(row.get(f"{code}_naar_waterloop")) or text(row.naar_waterloop),
                    review_reasons.get((row.code, code), ""),
                )
            )
    return tuple(rules)


def group_conflict(code: str, group: str, scenario: str) -> ValueError:
    """Meld hoe een overlappende beheerafspraak kan worden opgelost."""
    return ValueError(
        f"Kunstwerk {code}, groep {group}, scenario {scenario}: actieve puntregel en groepsregeling "
        "overlappen. Maak het puntveld leeg of verwijder de groepsaansluiting voor dit scenario."
    )


def _validate_group_conflicts(
    point_rules: tuple[PointRule, ...], group_rules: tuple[GroupRule, ...]
) -> None:
    groups = {
        (rule.scenario, rule.code): rule.group
        for rule in group_rules
        if rule.code and not rule.boundary
    }
    for rule in point_rules:
        group = groups.get((rule.scenario, rule.code))
        if group and (rule.value is not None or rule.state in {"dicht", "onbekend"}):
            raise group_conflict(rule.code, group, rule.scenario)


def _group_rules(
    frame: pd.DataFrame,
    points: gpd.GeoDataFrame,
    scenarios: set[str],
    bindings: dict,
) -> tuple[GroupRule, ...]:
    rules = []
    per_group: dict[tuple[str, str], list[GroupRule]] = {}
    used: set[tuple[str, str, str]] = set()
    names: set[tuple[str, str, str]] = set()
    groups_by_name: dict[str, str] = {}
    for row in frame.itertuples():
        group, scenario, name = (
            text(value) for value in (row.groep, row.scenario, row.aansluiting)
        )
        label = f"Groep {group}, aansluiting {name}, scenario {scenario}"
        if not group or not name or scenario not in scenarios:
            raise ValueError(
                f"{label}: vul een groep, aansluiting en bestaand scenario in."
            )
        group_alias = groups_by_name.setdefault(group.casefold(), group)
        if group_alias != group:
            raise ValueError(
                f"{label}: schrijf de groepsnaam steeds als {group_alias}."
            )
        direction = text(row.richting).casefold()
        if direction not in {"in", "uit"}:
            raise ValueError(f"{label}: vul In of Uit in als richting.")
        if (group, scenario, name.casefold()) in names:
            raise ValueError(
                f"{label}: dubbele aansluiting. Houd één regel per aansluiting en scenario."
            )
        names.add((group, scenario, name.casefold()))
        code, boundary = _group_binding(
            row, group, name, direction, points, bindings, label
        )
        anchor = bindings.get(group, {}).get(name, {}).get("anker")
        key = (scenario, code or f"{group}/{name}", direction)
        if key in used:
            raise ValueError(
                f"{label}: punt {code} is voor dezelfde richting dubbel gebruikt."
            )
        used.add(key)
        kind, value = _group_value(row, direction, label)
        priority = _numeric(getattr(row, "prioriteit", None), f"{label}, prioriteit")
        if priority is not None and (
            not priority.is_integer()
            or (kind not in {"debiet", "maximum"} or not value)
        ):
            raise ValueError(
                f"{label}: gebruik een gehele prioriteit bij een positief vast of maximaal debiet en laat die anders leeg."
            )
        rule = GroupRule(
            group,
            scenario,
            name,
            direction,
            kind,
            value,
            code,
            boundary,
            anchor,
            int(priority) if priority is not None else None,
        )
        rules.append(rule)
        per_group.setdefault((group, scenario), []).append(rule)
    for (group, scenario), group_rows in per_group.items():
        label = f"Groep {group}, scenario {scenario}"
        directions = {row.direction for row in group_rows}
        if "in" not in directions:
            raise ValueError(
                f"{label}: er is geen aanvoer (richting In). Kies wat op dit verdeelpunt afwatert."
            )
        if "uit" not in directions:
            raise ValueError(
                f"{label}: er is geen bestemming (richting Uit). Kies waar het water heen gaat."
            )
        exits = [row for row in group_rows if row.direction == "uit"]
        if len(exits) != 1 and any(row.kind == "standaard" for row in exits):
            raise ValueError(
                f"{label}: kies bij meerdere uitgangen voor elke uitgang een regel."
            )
        total = fsum(
            row.value
            for row in exits
            if row.kind == "percentage" and row.value is not None
        )
        if total > 100 + 1e-10:
            raise ValueError(
                f"{label}: percentages tellen op tot {total:g}%. Verlaag ze tot maximaal 100%."
            )
        rest = sum(row.kind in {"restant", "berekend", "standaard"} for row in exits)
        if rest > 1:
            raise ValueError(
                f"{label}: meerdere bestemmingen voor Restant. Houd één resttak."
            )
        if total >= 100 - 1e-10 and any(
            row.kind in {"debiet", "maximum"} and row.value for row in exits
        ):
            raise ValueError(
                f"{label}: 100% en een positief debiet strijden om dezelfde aanvoer. Verlaag de percentages of pas het debiet aan."
            )
    return tuple(rules)


def _group_binding(
    row,
    group: str,
    name: str,
    direction: str,
    points: gpd.GeoDataFrame,
    bindings: dict,
    label: str,
) -> tuple[str, str]:
    saved = bindings.get(group, {}).get(name, {})
    code = text(getattr(row, "code", None)) or text(saved.get("code"))
    boundary = text(getattr(row, "bestemming", None)).casefold() or text(
        saved.get("bestemming")
    )
    if not (code or boundary):
        if name in points.index:
            code = name
        elif direction == "uit" and name.casefold() == "rws":
            boundary = "rws"
        elif direction == "uit" and name.casefold().startswith("extern: "):
            boundary = "overig"
        else:
            matches = {point for point in points.index if name.endswith(f" {point}")}
            if len(matches) == 1:
                code = matches.pop()
    if boundary:
        if (
            direction != "uit"
            or boundary not in {"rws", "overig"}
            or code
            and code not in points.index
        ):
            raise ValueError(
                f"{label}: kies een bestaand kaartanker of een externe bestemming bij een uitgang."
            )
    elif code not in points.index:
        raise ValueError(
            f"{label}: kunstwerkcode {code or name!r} ontbreekt of is niet eenduidig in {POINTS}. Voeg de kunstwerkcode aan de aansluitingsnaam toe."
        )
    return code, boundary


def _group_value(row, direction: str, label: str) -> tuple[str, float | None]:
    if hasattr(row, "regel"):
        rule = text(row.regel).casefold()
        value = _numeric(row.waarde, label, 100 if rule == "%" else None)
        if value is None:
            if not rule:
                return ("berekend" if direction == "in" else "standaard"), None
            if rule == "dicht":
                return "dicht", None
            if rule == "restant" and direction == "uit":
                return "restant", None
        kind = {
            "%": "percentage",
            "m³/s": "debiet",
            "m3/s": "debiet",
            "m³/s gevraagd": "debiet",
            "m³/s max": "maximum",
            "max m³/s": "maximum",
            "max m3/s": "maximum",
        }.get(rule)
        if kind and value is not None:
            return kind, value
        options = "%, m³/s gevraagd of m³/s max"
        if direction == "uit":
            options += ", of Restant zonder waarde"
        raise ValueError(
            f"{label}: gebruik {options} en vul bij een eenheid een getal in."
        )
    kind, unit = (text(value).casefold() for value in (row.verdeelwijze, row.eenheid))
    value = _numeric(row.waarde, label, 100 if kind == "percentage" else None)
    numeric = kind in {"debiet", "percentage", "maximum"}
    allowed = (
        {"berekend", "dicht", "debiet", "percentage", "maximum"}
        if direction == "in"
        else {"berekend", "debiet", "percentage", "maximum", "restant", "dicht"}
    )
    units = {"%"} if kind == "percentage" else {"m3/s", "m³/s"}
    if (
        kind not in allowed
        or numeric != (value is not None)
        or unit not in units
        and (numeric or unit)
    ):
        raise ValueError(
            f"{label}: kies een passende verdeelwijze en eenheid. Vul alleen bij debiet, percentage en maximum een getal in."
        )
    return kind, value
