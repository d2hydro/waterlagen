"""Lees punten uit een GIS-levering en bewaar Waterlagen-invoer."""

import csv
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
from geopandas import GeoDataFrame

from . import drainage_input

KINDS = {"inlaat", "doorlaat", "uitlaat"}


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
        return {"format": "waterlagen"}
    if _water_supply(layers, dataset, suffix):
        features = pyogrio.read_info(dataset, layer=SOURCE_LAYER)["features"]
        sample = pyogrio.read_dataframe(
            dataset, layer=SOURCE_LAYER, max_features=4, read_geometry=False
        )
        return {
            "format": "aa-en-maas",
            "count": features,
            "seasons": list(SEASONS),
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


def _scenario_fields(rows: list[dict], columns) -> dict[str, str]:
    """Koppel elke gekozen bronkolom aan één geldige scenarionaam."""
    result = {}
    for row in rows:
        field, scenario = row["field"], row["scenario"]
        if field not in columns:
            raise ValueError(
                f"Kies een bestaande bronkolom voor scenario {scenario!r}."
            )
        if not _scenario_code(scenario):
            raise ValueError(
                f"Ongeldige scenarionaam {scenario!r}. Gebruik kleine letters, cijfers en underscores."
            )
        if scenario in result or field in result.values():
            raise ValueError("Kies elke bronkolom en scenarionaam één keer.")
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
            "status": "dicht" if value == 0 and function != "externe aanvoer" else "",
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
        if function == "rwzi":
            function = "externe aanvoer"
        unresolved = bool(function_field) and function not in FUNCTIONS
        if not function_field or unresolved:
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


def import_input(source: Path, target: Path, choices: dict) -> dict:
    """Sla een nieuwe waterverdeling op met de geselecteerde locaties."""
    if target.suffix.lower() != ".gpkg" or target.exists():
        raise ValueError("Kies een nieuwe bestandsnaam met de extensie .gpkg.")
    dataset = _dataset(source)
    if choices["format"] == "aa-en-maas":
        seasons = choices.get("seasons", list(SEASONS))
        if (
            not seasons
            or len(set(seasons)) != len(seasons)
            or set(seasons) - set(SEASONS)
        ):
            raise ValueError("Selecteer minstens één van de drie bronseizoenen.")
        with TemporaryDirectory(
            prefix="waterverdeling-import-", dir=target.parent
        ) as work:
            historical = Path(work) / "historisch.gpkg"
            staged = Path(work) / "waterverdeling.gpkg"
            _, report = convert_water_supply(
                source,
                historical,
                classification_field=choices.get("kind_field", "RIBASIM"),
                function_field=choices.get("function_field", "FUNCTIE"),
            )
            with report.open(encoding="utf-8-sig", newline="") as stream:
                evidence = list(csv.DictReader(stream, delimiter=";"))
            migrate_management_input(
                historical,
                staged,
                {season: season for season in seasons},
                source_evidence=evidence,
                auto_link=True,
            )
            target.hardlink_to(staged)
    else:
        points = pyogrio.read_dataframe(dataset, layer=choices["layer"])
        fields = _scenario_fields(
            choices.get("mapping", []), points.columns.drop(points.geometry.name)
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
        drainage_input.save_input(
            target,
            {
                "scenarios": [
                    {"code": name, "factor": 5 if name == "zomer_droog" else 100}
                    for name in fields
                ],
                "points": locations,
                "groups": [],
            },
        )
    return drainage_input.read_input(target)
