"""Lees historisch invoerformaat voor seizoensregels."""

from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import geopandas as gpd
import pandas as pd
import pyogrio
from waterlagen._geopandas import read_file

from afwateringseenheden.import_water_supply_source import (
    SOURCE_LAYER,
    water_supply_dataset,
)

from .specific_discharge import Rule, RuleKind

SEASONS = {"zomer": "zomer", "droge-zomer": "zomer_droog", "winter": "winter"}
POINTS_LAYER = "verdeelpunten"
RULES_TABLE = "verdeelregels"
LABELS: dict[str, RuleKind] = {
    "debiet (m³/s)": "debiet",
    "maximumdebiet (m³/s)": "maximum",
    "percentage van de aanvoer (%)": "percentage",
    "debiet": "debiet",
    "maximum": "maximum",
    "percentage": "percentage",
}


@dataclass
class SourceRules:
    points: gpd.GeoDataFrame
    branches: pd.DataFrame = field(default_factory=pd.DataFrame)


def _normalized(points: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    fields = {
        "code_1": "code",
        "object": "objecttype",
        "type_kunstwerk": "objecttype",
        "droge_zomer": "zomer_droog",
    }
    names = {str(c).casefold().replace(" ", "_"): c for c in points}
    rename = {
        original: fields.get(name, name)
        for name, original in names.items()
        if fields.get(name, name) == name or fields[name] not in names
    }
    return points.rename(columns=rename)


def read_rule_source(path: Path) -> SourceRules:
    """Lees invoer voor het historische aanroeppad van de afvoerkaart."""
    if not path.exists():
        raise ValueError(f"Het bestand met verdeelpunten bestaat niet: {path}")
    if path.suffix.casefold() in {".zip", ".gdb"}:
        data = water_supply_dataset(path)
        layer = SOURCE_LAYER
        branches = pd.DataFrame()
    elif path.suffix.casefold() == ".gpkg":
        layers = set(pyogrio.list_layers(path)[:, 0])
        layer = POINTS_LAYER
        if layer not in layers:
            if SOURCE_LAYER in layers:
                layer = SOURCE_LAYER
            else:
                raise ValueError(f"{path.name} vereist een puntenlaag {POINTS_LAYER}.")
        branches = (
            pyogrio.read_dataframe(path, layer=RULES_TABLE, read_geometry=False)
            if RULES_TABLE in layers
            else pd.DataFrame()
        )
    else:
        raise ValueError("Kies een GeoPackage, FileGDB of het lokale ZIP-bronarchief.")

    points = _normalized(
        read_file(
            data if path.suffix.casefold() != ".gpkg" else path,
            layer=layer,
            fid_as_index=True,
        )
    )
    if (
        points.crs is None
        or not (points.geom_type.eq("Point") & ~points.geometry.is_empty).all()
    ):
        raise ValueError(f"{layer} vereist punten met een geldig CRS.")

    # FUNCTIE uit de oorspronkelijke levering beschrijft de rol. RIBASIM
    # geeft de klasse die Waterlagen voor de richting van de passage gebruikt.
    if "ribasim" in points:
        points["bronfunctie"] = points["functie"]
        points["functie"] = points.pop("ribasim")
    if "bronbestand" not in points:
        points["bronbestand"] = str(path.resolve())
    if "bronlaag" not in points:
        points["bronlaag"] = layer
    if "bron_fid" not in points:
        points["bron_fid"] = points.index
    if "punt_id" not in points:
        ids = points.get("globalid", points.index.to_series())
        points["punt_id"] = [
            str(
                uuid5(
                    NAMESPACE_URL,
                    f"{path.resolve().as_uri()}#{layer}/{i if pd.isna(identifier) else identifier}",
                )
            )
            for i, identifier in zip(points.index, ids, strict=True)
        ]
    ids = points.punt_id.astype("string").str.strip()
    if ids.isna().any() or ids.eq("").any() or ids.duplicated().any():
        raise ValueError("Elk verdeelpunt vereist een unieke, gevulde punt_id.")
    points["punt_id"] = ids
    if not branches.empty:
        fields = {"punt_id", "in_waterloop", "uit_waterloop"}
        if not fields <= set(branches) or not branches.punt_id.isin(ids).all():
            raise ValueError(
                f"{RULES_TABLE} vereist punt_id, in_waterloop en uit_waterloop bij bestaande punten."
            )
    return SourceRules(points.reset_index(drop=True), branches)


def read_season_value(raw: str, kind_label: str = "") -> Rule | None:
    """Lees een seizoenswaarde, met behoud van het onderscheid tussen leeg en nul."""
    if not raw:
        return None
    raw = raw.strip()
    percent = raw.endswith("%")
    kind = (
        LABELS.get(kind_label.casefold())
        if kind_label
        else ("percentage" if percent else "debiet")
    )
    if kind is None or (percent and kind != "percentage"):
        raise ValueError("Soort waarde en eenheid komen niet overeen.")
    try:
        value = float(raw.removesuffix("%").strip().replace(",", "."))
    except ValueError as cause:
        raise ValueError("De bronwaarde is geen geldig getal.") from cause
    if not isfinite(value) or value < 0 or (kind == "percentage" and value > 100):
        raise ValueError(
            "Ongeldige bronwaarde. Gebruik een niet-negatief getal of een percentage van 0 tot 100."
        )
    return Rule(kind, value)
