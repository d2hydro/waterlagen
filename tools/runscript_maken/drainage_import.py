"""Lees locaties en gekozen scenarioregels voor Waterverdeling."""

import csv
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

import pyogrio
from afwateringseenheden.import_water_supply import convert_water_supply
from afwateringseenheden.import_water_supply_source import SOURCE_LAYER
from afwateringseenheden.management_input import (
    FUNCTIONS,
    GROUPS,
    POINTS,
    SCENARIOS,
    SEASONS,
    _numeric,
    _scenario_code,
    text,
)
from afwateringseenheden.management_migration import migrate_management_input
from afwateringseenheden.water_distribution import GROUP, POINT, RELATION, RULE
from geopandas import GeoDataFrame

from . import drainage_input

KINDS = {"inlaat", "doorlaat", "uitlaat", "lozing"}


def _dataset(source: Path) -> str:
    suffix = source.suffix.lower()
    if suffix == ".zip":
        raise ValueError("Pak het ZIP-bestand uit en kies de .gdb-map.")
    if suffix == ".gdb" and source.is_dir():
        return str(source)
    if suffix not in {".shp", ".gpkg"} or not source.is_file():
        raise ValueError("Kies een GeoPackage, Shapefile of FileGDB-map.")
    return str(source)


def _water_supply(layers: dict[str, str], dataset: str, suffix: str) -> bool:
    if SOURCE_LAYER not in layers or suffix != ".gdb":
        return False
    fields = pyogrio.read_info(dataset, layer=SOURCE_LAYER)["fields"]
    return {
        "OBJECT",
        "CODE_1",
        "FUNCTIE",
        "GLOBALID",
        "OPMERKING",
        "RIBASIM",
        "ZOMER",
        "ZOMER_DROOG",
        "WINTER",
    }.issubset(fields)


def inspect_input(source: Path) -> dict:
    """Herken beheerbestanden en geef voorbeeldwaarden per puntenlaag."""
    dataset = _dataset(source)
    layers = dict(pyogrio.list_layers(dataset))
    suffix = source.suffix.lower()
    if suffix == ".gpkg" and {POINTS, GROUPS, SCENARIOS}.issubset(layers):
        scenarios = pyogrio.read_dataframe(
            dataset, layer=SCENARIOS, columns=["scenario"]
        )
        return {"format": "waterlagen", "columns": scenarios["scenario"].tolist()}
    if suffix == ".gpkg" and {POINT, GROUP, RELATION, RULE, SCENARIOS}.issubset(layers):
        scenarios = pyogrio.read_dataframe(dataset, layer=SCENARIOS, columns=["code"])
        return {"format": "historisch", "columns": scenarios["code"].tolist()}
    if _water_supply(layers, dataset, suffix):
        features = pyogrio.read_info(dataset, layer=SOURCE_LAYER)["features"]
        sample = pyogrio.read_dataframe(
            dataset, layer=SOURCE_LAYER, max_features=4, read_geometry=False
        )
        return {
            "format": "aa-en-maas",
            "count": features,
            "columns": [season.upper() for season in SEASONS],
            "classification_examples": {
                name: list(dict.fromkeys(text(v) for v in sample[name] if text(v)))[:3]
                for name in sample.select_dtypes(include=["object", "string"])
            },
        }
    previews = []
    for layer, geometry in layers.items():
        if geometry not in {"Point", "Point Z", "Point M", "Point ZM"}:
            continue
        info = pyogrio.read_info(dataset, layer=layer)
        if not info["crs"]:
            continue
        sample = pyogrio.read_dataframe(dataset, layer=layer, max_features=4)
        if sample.empty:
            continue
        columns = list(info["fields"])
        previews.append(
            {
                "name": layer,
                "count": info["features"],
                "columns": columns,
                "examples": {
                    name: [text(value)[:80] for value in sample[name]]
                    for name in columns
                },
            }
        )
    if not previews:
        raise ValueError("Geen puntenlaag met een bekend coördinatenstelsel gevonden.")
    return {"format": "points", "layers": previews}


def _scenario_fields(rows: list[dict], columns, scenarios: list[str]) -> dict[str, str]:
    """Koppel iedere opgegeven runscenariocode aan een bestaande bronkolom."""
    if len(set(scenarios)) != len(scenarios) or any(
        not _scenario_code(scenario) for scenario in scenarios
    ):
        raise ValueError("Kies unieke, geldige runscenario’s.")
    result = {}
    for row in rows:
        field, scenario = row["field"], row["scenario"]
        if field not in columns:
            raise ValueError(
                f"Kies een bestaande bronkolom voor scenario {scenario!r}."
            )
        if scenario not in scenarios or scenario in {"alles_open", "inlaten_dicht"}:
            raise ValueError(
                f"Scenario {scenario!r} is geen bewerkbaar scenario van deze run."
            )
        if scenario in result:
            raise ValueError("Kies voor elk scenario maximaal één bronkolom.")
        result[scenario] = field
    return result


def _scenario_values(attributes, fields, unit, code, function):
    values = {}
    for scenario, field in fields.items():
        raw = text(attributes[field])
        label = f"{code}, kolom {field}"
        try:
            number = float(raw.replace(",", ".")) if raw else None
        except ValueError as exc:
            raise ValueError(
                f"{label}: verwacht een getal in {unit}, gevonden {raw!r}."
            ) from exc
        value = _numeric(number, label, maximum=100 if unit == "%" else None)
        if raw and value is None:
            raise ValueError(f"{label}: verwacht een eindig getal.")
        values[scenario] = {
            "v": value,
            "status": "dicht"
            if value == 0 and function not in {"externe aanvoer", "aanvullen"}
            else "",
        }
    return values


def _point_input(
    points: GeoDataFrame,
    code_field: str,
    kind_field: str,
    kind: str,
    fields: dict,
    unit: str,
    unit_field: str,
    function_field: str,
) -> list[dict]:
    if any(
        field and field not in points
        for field in (code_field, kind_field, unit_field, function_field)
    ):
        raise ValueError("De gekozen kolom bestaat niet meer in de puntenlaag.")
    if kind not in KINDS | {""}:
        raise ValueError("Kies een bekend soort punt.")
    if (
        points.empty
        or points.crs is None
        or not points.geom_type.eq("Point").all()
        or not points.geometry.is_valid.all()
        or points.geometry.is_empty.any()
    ):
        raise ValueError(
            "De laag moet gevulde en geldige puntlocaties met een CRS bevatten."
        )
    points = points.to_crs(4326)
    result = []
    known_codes = set()
    for number, (geometry, attributes) in enumerate(
        zip(
            points.geometry,
            points.drop(columns=points.geometry.name).to_dict("records"),
            strict=True,
        ),
        start=1,
    ):
        code = text(attributes[code_field]) if code_field else f"Punt-{number}"
        if not code:
            raise ValueError(
                f"Rij {number} heeft geen code. Kies een andere codekolom of nummer de punten."
            )
        if code.casefold() in known_codes:
            raise ValueError(
                f"Code {code} komt meer dan één keer voor. Kies een unieke codekolom of nummer de punten."
            )
        known_codes.add(code.casefold())
        classification = text(attributes[kind_field]).casefold() if kind_field else kind
        if classification not in KINDS:
            classification = ""
        point_unit = (
            text(attributes[unit_field]).replace("³", "3") if unit_field else unit
        )
        if fields and point_unit not in {"m3/s", "%"}:
            raise ValueError(
                f"{code}: kies m³/s of % als eenheid voor de scenariowaarden."
            )
        raw_function = text(attributes[function_field]) if function_field else ""
        function = raw_function.casefold()
        if function == "rwzi" or classification == "lozing":
            classification = "lozing"
            function = "externe aanvoer"
            if fields and point_unit == "%":
                raise ValueError(f"{code}: geef de lozing in m³/s op.")
        unresolved = bool(function_field) and function not in FUNCTIONS
        if (not function_field or unresolved) and classification != "lozing":
            function = "inlaten" if classification == "inlaat" else "verdelen"
        values = _scenario_values(attributes, fields, point_unit, code, function)
        if unresolved:
            for cell in values.values():
                if cell["v"] is not None:
                    cell["status"] = "te beoordelen"
        result.append(
            {
                "code": code,
                "klass": classification,
                "functie": function,
                "bronfunctie": raw_function,
                "eenheid": point_unit if fields else "m3/s",
                "aansl": "" if classification and not unresolved else "te beoordelen",
                "van": "",
                "naar": "",
                "xy": (geometry.x, geometry.y),
                "vals": values,
            }
        )
    return result


def _map_management(data: dict, fields: dict[str, str]) -> dict:
    for point in data["points"]:
        values = point["vals"]
        point["vals"] = {
            scenario: deepcopy(values[field]) for scenario, field in fields.items()
        }
    for group in data["groups"]:
        rules, skip = group["rules"], group.get("skip", {})
        group["rules"] = {
            scenario: deepcopy(rules[field])
            for scenario, field in fields.items()
            if field in rules
        }
        group["skip"] = {
            scenario: list(skip[field])
            for scenario, field in fields.items()
            if field in skip
        }
    return {"points": data["points"], "groups": data["groups"]}


def import_input(source: Path, choices: dict) -> dict:
    """Lees een nieuwe waterverdeling zonder de run of de bron te wijzigen."""
    dataset = _dataset(source)
    rows, scenarios = choices.get("mapping", []), choices["scenarios"]
    if choices["format"] == "points":
        points = pyogrio.read_dataframe(dataset, layer=choices["layer"])
        fields = _scenario_fields(
            rows, points.columns.drop(points.geometry.name), scenarios
        )
        locations = _point_input(
            points,
            choices["code"],
            choices["kind_field"],
            choices["kind"],
            fields,
            choices.get("unit", ""),
            choices.get("unit_field", ""),
            choices.get("function_field", ""),
        )
        return {"points": locations, "groups": []}

    preview = inspect_input(source)
    if preview["format"] != choices["format"]:
        raise ValueError("Het type bronbestand is gewijzigd. Open de bron opnieuw.")
    fields = _scenario_fields(rows, preview["columns"], scenarios)
    if choices["format"] == "waterlagen":
        data = drainage_input.read_input(source, normalize_scenario_codes=True)
        return _map_management(
            data, {name: field.casefold() for name, field in fields.items()}
        )

    with TemporaryDirectory(prefix="waterverdeling-import-") as work:
        historical, evidence = source, None
        selection = {code: code.casefold() for code in preview["columns"]}
        if choices["format"] == "aa-en-maas":
            selection = {season: season for season in SEASONS}
            historical = Path(work) / "historisch.gpkg"
            _, report = convert_water_supply(
                source,
                historical,
                classification_field=choices.get("kind_field", "RIBASIM"),
                function_field=choices.get("function_field", "FUNCTIE"),
            )
            with report.open(encoding="utf-8-sig", newline="") as stream:
                evidence = list(csv.DictReader(stream, delimiter=";"))
        staged = Path(work) / "waterverdeling.gpkg"
        migrate_management_input(
            historical,
            staged,
            selection,
            source_evidence=evidence,
            auto_link=choices["format"] == "aa-en-maas",
        )
        return _map_management(
            drainage_input.read_input(staged),
            {name: field.casefold() for name, field in fields.items()},
        )
