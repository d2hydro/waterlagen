"""Bewerk puntwaarden in een nieuwe kopie van het beheerbestand."""

from pathlib import Path
from tempfile import TemporaryDirectory

import geopandas as gpd
import pandas as pd
from afwateringseenheden.distribution_archive import snapshot_package
from afwateringseenheden.management_input import (
    OVERRIDES,
    POINTS,
    ManagementInput,
    create_management_input,
    managed_input,
    text,
)
from osgeo import ogr
from shapely.geometry import Point


def point_file(path: Path) -> dict:
    """Lees de locatie, eenheid en scenariowaarden van de verdeelpunten."""
    data = managed_input(path)
    if not isinstance(data, ManagementInput):
        raise ValueError("Kies een beheerbestand met de laag inlaten_doorlaten.")
    groups = {(r.code, r.scenario): r.group for r in data.group_rules if r.code}
    scenarios = list(data.scenarios.code)
    locations = data.points.to_crs(4326)
    points = []
    for code, row in data.points.iterrows():
        values = {}
        for scenario in scenarios:
            group = groups.get((code, scenario))
            special = any(text(row.get(f"{scenario}_{key}")) for key in OVERRIDES)
            values[scenario] = {
                "value": None if pd.isna(row[scenario]) else float(row[scenario]),
                "unit": text(row.get(f"{scenario}_eenheid")) or text(row.eenheid),
                "lock": f"Verdeelgroep {group}"
                if group
                else "Afwijkende scenarioregel"
                if special
                else "",
            }
        geom = locations.at[code, "geometry"]
        points.append(
            {
                "code": code,
                "kind": text(row.classificatie),
                "function": text(row.functie),
                "unit": text(row.eenheid),
                "xy": [geom.x, geom.y],
                "values": values,
            }
        )
    return {"path": str(path), "scenarios": scenarios, "points": points}


def save_points(source: Path | None, target: Path, changes: list[dict]) -> dict:
    """Bewaar de wijzigingen met alle overige beheerlagen in een nieuw GeoPackage."""
    if target.suffix.casefold() != ".gpkg" or target.exists():
        raise ValueError("Kies een nieuwe bestandsnaam met de extensie .gpkg.")
    with TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / "waterverdeling.gpkg"
        if source is None:
            create_management_input(staged)
        else:
            snapshot_package(source, staged)
        original = point_file(staged)
        known = {p["code"]: p for p in original["points"]}
        with ogr.Open(str(staged), update=1) as db:
            layer = db.GetLayerByName(POINTS)
            ids = {text(f.GetField("code")): f.GetFID() for f in layer}
            for change in changes:
                code = change["code"].strip()
                if not code:
                    raise ValueError("Geef het verdeelpunt een code.")
                new = change["new"]
                if new:
                    if code.casefold() in {c.casefold() for c in ids}:
                        raise ValueError(f"Code {code} bestaat al.")
                    feature = ogr.Feature(layer.GetLayerDefn())
                    feature.SetField("code", code)
                    kind = change["kind"]
                    if kind not in {"Inlaat", "Doorlaat", "Uitlaat", "Lozing"}:
                        raise ValueError("Kies inlaat, doorlaat, uitlaat of lozing.")
                    feature.SetField("classificatie", kind)
                    feature.SetField("functie", change["function"])
                    if change["function"] not in {
                        "inlaten",
                        "verdelen",
                        "begrenzen",
                        "externe aanvoer",
                        "aanvullen",
                        "rijkswaterinlaat",
                    }:
                        raise ValueError("Kies een geldige functie.")
                    if change["unit"] not in {"%", "m³/s"}:
                        raise ValueError("Kies % of m³/s.")
                    feature.SetField("eenheid", change["unit"])
                    lon, lat = change["xy"]
                    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                        raise ValueError("Klik de locatie op de kaart.")
                    geom = (
                        gpd.GeoSeries([Point(lon, lat)], crs=4326)
                        .to_crs(layer.GetSpatialRef().ExportToWkt())
                        .iloc[0]
                    )
                    feature.SetGeometry(ogr.CreateGeometryFromWkb(geom.wkb))
                else:
                    if code not in known:
                        raise ValueError(
                            f"Punt {code} is gewijzigd. Open de invoer opnieuw."
                        )
                    feature = layer.GetFeature(ids[code])
                for scenario, edit in change["edits"].items():
                    if scenario not in original["scenarios"]:
                        raise ValueError(
                            "Het scenario is gewijzigd. Open de invoer opnieuw."
                        )
                    if not new and known[code]["values"][scenario] != edit["original"]:
                        raise ValueError(
                            f"{code}, {scenario} is gewijzigd. Open de invoer opnieuw."
                        )
                    if not new and known[code]["values"][scenario]["lock"]:
                        raise ValueError(
                            f"{code}, {scenario} heeft een afzonderlijke regeling."
                        )
                    value = edit["value"]
                    if value is None:
                        feature.SetFieldNull(scenario)
                    else:
                        feature.SetField(scenario, float(value))
                error = (
                    layer.CreateFeature(feature) if new else layer.SetFeature(feature)
                )
                if error:
                    raise ValueError(f"Kan {code} niet bewaren.")
                ids[code] = feature.GetFID()
                feature = None
            layer = None
        result = point_file(staged)
        target.hardlink_to(staged)
    return result | {"path": str(target)}
