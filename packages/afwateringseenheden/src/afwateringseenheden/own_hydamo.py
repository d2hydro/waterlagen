"""Normalize local object codes from a single authority's own HyDAMO export."""

from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio


def qualify_local_ids(rows: pd.DataFrame, layer: str, authority: str) -> pd.Series:
    """Keep canonical IDs and qualify exact matches between an ID and local code."""
    ids = rows["nen3610id"].astype("string")
    if "code" not in rows:
        return ids
    codes = rows["code"].astype("string")
    local = ids.eq(codes) & ids.str.strip().ne("") & ~ids.str.startswith("NL.WBHCODE.")
    candidates = f"NL.WBHCODE.{authority}.{layer.capitalize()}." + ids.loc[local]
    reserved = ids.loc[~local.fillna(False)]
    ambiguous = candidates.duplicated(keep=False) | candidates.isin(reserved)
    candidates.loc[ambiguous] += ".FID" + candidates.index[ambiguous].astype(str)
    if candidates.duplicated().any() or candidates.isin(reserved).any():
        raise ValueError(
            f"{layer}: afgeleide HyDAMO-ID’s botsen met bestaande nen3610id’s."
        )
    ids.loc[local] = candidates
    return ids


def use_own_hydamo_ids(
    frame: gpd.GeoDataFrame, path: Path, layer: str, authority: str | None
) -> None:
    """Apply IDs derived from the entire layer using the original GeoPackage FIDs."""
    if authority is None or frame.empty or not {"nen3610id", "code"} <= set(frame):
        return
    ids = frame["nen3610id"].astype("string")
    local = ids.eq(frame["code"].astype("string")) & ~ids.str.startswith("NL.WBHCODE.")
    if not local.any():
        return
    # FIDs distinguish repeated codes consistently, even across disjoint selections.
    source = pyogrio.read_dataframe(
        path,
        layer=layer,
        columns=["nen3610id", "code"],
        read_geometry=False,
        fid_as_index=True,
    )
    frame["nen3610id"] = qualify_local_ids(source, layer, authority).reindex(
        frame.index
    )
