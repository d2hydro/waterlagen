"""Lees de gekozen puntlaag en afvoerklasse uit een GeoPackage."""

from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import geopandas as gpd
import pandas as pd
import pyogrio
from waterlagen._geopandas import read_file

KLASSEN = {naam.casefold(): naam for naam in ("Inlaat", "Doorlaat", "Uitlaat")}
CLASS_LAYER = "kunstwerkclassificaties"
MANAGEMENT_POINTS_LAYER = "inlaten_doorlaten"
BASIS_BESTAND = "inlaten-en-doorlaten.gpkg"


def _laaginfo(path: Path, layer: str | int) -> dict:
    if not path.is_file():
        raise ValueError(f"Het GeoPackage bestaat niet: {path}")
    try:
        info = pyogrio.read_info(path, layer=layer)
    except (OSError, RuntimeError) as error:
        raise ValueError(f"Kan laag {layer} in {path.name} niet openen.") from error
    if info["driver"] != "GPKG":
        raise ValueError(f"{path.name} is geen GeoPackage.")
    return info


def puntlagen(path: Path) -> list[dict]:
    """Geef kandidaat-puntlagen en hun attributen. Generieke lagen worden bij import gevalideerd."""
    if not path.is_file():
        raise ValueError(f"Het GeoPackage bestaat niet: {path}")
    layers = []
    try:
        contents = pyogrio.list_layers(path)
    except (OSError, RuntimeError) as error:
        raise ValueError(f"Kan het GeoPackage {path.name} niet openen.") from error
    for name, kind in contents:
        if kind and kind.split(" ", 1)[0] in {"Point", "Unknown"}:
            fields = _laaginfo(path, name)["fields"].tolist()
            layers.append({"name": name, "fields": fields})
    if not layers:
        raise ValueError(f"{path.name} bevat geen puntenlagen.")
    return layers


def normaliseer_klassen(rows: gpd.GeoDataFrame, field: str) -> None:
    """Behoud de bronklasse en geef elk overgeslagen punt een concrete reden."""
    raw = rows[field].astype("string").fillna("").str.strip()
    classes = raw.str.casefold().map(KLASSEN).fillna("")
    if "bronklasse" not in rows or field != "classificatie":
        rows["bronklasse"] = classes.where(classes.ne(""), raw)
    notes = pd.Series("", index=rows.index, dtype="string")
    missing = raw.eq("")
    notes.loc[missing] = "Klasse ontbreekt."
    unknown = ~missing & classes.eq("")
    notes.loc[unknown] = "Onbekende klasse: " + raw[unknown] + "."
    if field == "classificatie" and "klasse_opmerking" in rows:
        previous = rows.klasse_opmerking.astype("string").fillna("")
        notes = notes.mask(missing & previous.ne(""), previous)
    rows["klasse_opmerking"] = notes
    rows["classificatie"] = classes


def lees_classificaties(
    path: Path, layer: str, field: str, *, require_recognized: bool = True
) -> gpd.GeoDataFrame:
    """Lees een puntenbestand met de gekozen klasse en een stabiele sleutel per punt."""
    info = _laaginfo(path, layer)
    rows = read_file(path, layer=layer, fid_as_index=True)
    if (
        rows.crs is None
        or not (rows.geom_type.eq("Point") & ~rows.geometry.is_empty).all()
    ):
        raise ValueError(f"{layer} vereist punten met een geldig CRS.")
    # Eén spelling voor velden die Waterlagen ook zelf schrijft. SQLite
    # behandelt bijvoorbeeld PUNT_ID en punt_id als dezelfde kolom.
    managed = {
        "classificatie",
        "bronklasse",
        "punt_id",
        "klasse_opmerking",
        "bronbestand",
        "bron_fid",
        "bronlaag",
        "kunstwerktype",
        "kunstwerkcode",
        "koppelstatus",
        "beoordelingsreden",
        "bronrun",
        "bronmelding",
        "kandidaten",
        "passages",
        "nen3610id",
        "koppelbron",
        "bron_type",
        "bron_kunstwerkcode",
        "bgt_id",
        "waterbeheercode",
    }
    rows = rows.rename(
        columns={key: key.casefold() for key in rows if key.casefold() in managed}
    )
    columns = {name.casefold(): name for name in rows if name != rows.geometry.name}
    selected = columns.get(field.casefold())
    if selected is None:
        raise ValueError(f"Het attribuut {field} ontbreekt in laag {layer}.")
    normaliseer_klassen(rows, selected)
    if require_recognized and not rows.classificatie.ne("").any():
        raise ValueError(
            f"Het attribuut {field} bevat geen geldige klasse (Inlaat, Doorlaat of Uitlaat). "
            "Kies een ander attribuut."
        )
    for source, target in (("object", "kunstwerktype"), ("code_1", "kunstwerkcode")):
        if source in columns and target not in rows:
            rows[target] = rows[columns[source]]
            if target == "kunstwerktype":
                rows[target] = rows[target].astype("string").str.strip().str.lower()
    if (
        layer == MANAGEMENT_POINTS_LAYER
        and "code" in rows
        and "kunstwerkcode" not in rows
    ):
        rows["kunstwerkcode"] = rows["code"]
    if "bronbestand" not in rows:
        rows["bronbestand"] = str(path.resolve())
        rows["bronlaag"] = info["layer_name"]
    if "bron_fid" not in rows:
        rows["bron_fid"] = rows.index
    if layer == MANAGEMENT_POINTS_LAYER and "code" in rows and "punt_id" not in rows:
        rows["punt_id"] = [
            uuid5(NAMESPACE_URL, f"waterlagen:inlaten_doorlaten:{code.casefold()}").hex
            for code in rows["code"].astype("string").fillna("").str.strip()
        ]
    if "punt_id" not in rows:
        prefix = f"{path.resolve().as_uri()}#{layer}/"
        rows["punt_id"] = [
            uuid5(NAMESPACE_URL, prefix + str(fid)).hex for fid in rows.index
        ]
    ids = rows.punt_id.astype("string").str.strip()
    if ids.fillna("").eq("").any() or ids.duplicated().any():
        raise ValueError("De puntenlaag vereist unieke ingevulde punt-ID’s.")
    rows["punt_id"] = ids
    return rows.reset_index(drop=True)
