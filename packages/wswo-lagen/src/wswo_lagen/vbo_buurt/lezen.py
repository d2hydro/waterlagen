"""Read BAG VBO inputs and cached outputs shared by inwoners and personenauto's."""

from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio

from waterlagen._geopandas import read_file
from waterlagen.administratieve_gebieden import CBS_BUURTCODE_COLUMN
from wswo_lagen.vbo_buurt.build import PAND_ID_COLUMN, VBO_ID_COLUMN
from wswo_lagen.vbo_buurt.hilbert import HILBERT_COLUMN


def require_columns(data: pd.DataFrame, columns: tuple[str, ...]) -> None:
    """Raise when one of the required columns is missing."""
    missing = [column for column in columns if column not in data.columns]
    if missing:
        names = ", ".join(missing)
        raise ValueError(f"Data contain no required column(s): {names}")


def read_bag_vbo(path: Path, *, layer: str) -> gpd.GeoDataFrame:
    """Read the BAG VBO fields and point geometry in Hilbert order."""
    info = pyogrio.read_info(path, layer=layer)
    available_columns = {str(column) for column in info["fields"]}
    required_columns = {VBO_ID_COLUMN, CBS_BUURTCODE_COLUMN, HILBERT_COLUMN}
    missing_columns = required_columns - available_columns
    if missing_columns:
        names = ", ".join(sorted(missing_columns))
        raise ValueError(f"BAG VBO layer {layer} has no required column(s): {names}")
    columns = [VBO_ID_COLUMN, CBS_BUURTCODE_COLUMN, HILBERT_COLUMN]
    if PAND_ID_COLUMN in available_columns:
        columns.append(PAND_ID_COLUMN)
    features = read_file(path, layer=layer, columns=columns)
    # Spatial filtering can change row order in a regional GeoPackage.
    if not features[HILBERT_COLUMN].is_monotonic_increasing:
        features = features.sort_values(
            HILBERT_COLUMN, kind="stable", ignore_index=True
        )
    return features


def read_output_counts(path: Path, *, layer: str) -> tuple[int, int]:
    """Read cached output counts without loading VBO geometries."""
    output = read_file(
        path,
        layer=layer,
        columns=[VBO_ID_COLUMN, CBS_BUURTCODE_COLUMN],
        ignore_geometry=True,
    )
    return len(output), int(output[CBS_BUURTCODE_COLUMN].nunique())
