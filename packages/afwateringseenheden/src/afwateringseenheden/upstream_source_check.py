"""Look up nearby structures in the local sources of a completed run."""

from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry

from waterlagen._geopandas import read_file
from waterlagen.logger import get_logger

from .own_hydamo import use_own_hydamo_ids
from .signalen import BGT_SOURCE

logger = get_logger(__name__)


def _reference_layer(path, layer, extent, source, kind, own_authority=None):
    info = pyogrio.read_info(path, layer=layer)
    fields = {
        "nen3610id",
        "code",
        "namespace",
        "lokaalID",
        "gml_id",
        "plus-type",
        "bgt-type",
        "bgt-status",
        "eindRegistratie",
        "objectEindTijd",
    }
    frame = read_file(
        path,
        layer=layer,
        fid_as_index=True,
        columns=sorted(fields.intersection(info["fields"])),
        bbox=tuple(extent.to_crs(info["crs"]).total_bounds),
    ).to_crs(extent.crs)
    if source == "BGT":
        if "bgt-status" in frame:
            frame = frame.loc[frame["bgt-status"].eq("bestaand")].copy()
        for field in ("eindRegistratie", "objectEindTijd"):
            if field in frame:
                frame = frame.loc[frame[field].isna()].copy()
        if "lokaalID" in frame:
            namespace = frame.get("namespace", pd.Series("", index=frame.index)).fillna(
                ""
            )
            frame["id"] = (
                namespace.where(namespace.eq(""), namespace + ".") + frame.lokaalID
            )
        else:
            frame["id"] = None
        if "gml_id" in frame:
            frame["id"] = frame.id.fillna(frame.gml_id)
    else:
        use_own_hydamo_ids(frame, path, layer, own_authority)
        frame["id"] = frame.get("nen3610id")
    frame["type"] = kind
    if layer == "bgt_kunstwerkdeel":
        for field in ("bgt-type", "plus-type"):
            if field in frame:
                valid = frame[field].notna() & ~frame[field].isin(
                    ["niet-bgt", "niet-van-toepassing", ""]
                )
                frame.loc[valid, "type"] = frame.loc[valid, field]
    frame["code"] = frame.get("code") if source == "HyDAMO" else frame.get("lokaalID")
    return frame[["geometry", "id", "type", "code"]]


def load_structure_references(run):
    """Read the available reference layers once, limited to the run extent."""
    inputs = run.metadata.get("inputs", {})
    params = run.metadata["parameters"]
    sources = {"HyDAMO": [], "BGT": []}
    extent = gpd.GeoSeries(
        [box(*run.coverage.bounds).buffer(run.tolerance)], crs=run.network.crs
    )
    own = params.get("eigen_hydamo")
    codes = [
        item.strip()
        for item in str(params.get("waterbeheercode") or "").split(",")
        if item.strip()
    ]
    hydamo = [own]
    if not own or params.get("overige_waterschappen"):
        hydamo.append(inputs.get("hydamo", {}).get("path"))
    for path in filter(None, hydamo):
        sources["HyDAMO"].append(
            (
                Path(path),
                {
                    "duikersifonhevel": "duiker/sifon/hevel",
                    "sluis": "sluis",
                    "afsluitmiddel": "afsluitmiddel",
                },
            )
        )
    bgt_paths = [
        inputs.get("bgt_kunstwerkdeel", {}).get("path"),
        run.path / BGT_SOURCE,
        inputs.get("bgt_duikers", {}).get("path"),
    ]
    for path in filter(None, bgt_paths):
        if Path(path).is_file():
            sources["BGT"].append(
                (
                    Path(path),
                    {"bgt_kunstwerkdeel": "kunstwerkdeel", "bgt_duiker": "duiker"},
                )
            )
            # The run snapshot supersedes the external copy of the duiker layer.
            if Path(path) == run.path / BGT_SOURCE:
                break

    layers = {}
    unavailable = []
    for source, files in sources.items():
        frames = []
        checked = False
        for path, names in files:
            try:
                available = {name for name, _ in pyogrio.list_layers(path)}
                for layer, kind in names.items():
                    if layer in available:
                        frames.append(
                            _reference_layer(
                                path,
                                layer,
                                extent,
                                source,
                                kind,
                                codes[0]
                                if source == "HyDAMO"
                                and own
                                and path == Path(own)
                                and len(codes) == 1
                                else None,
                            )
                        )
                        checked = True
                if source == "HyDAMO" and {"stuw", "gemaal"} & available:
                    checked = True
            except (OSError, RuntimeError, ValueError) as error:
                logger.warning(
                    "Kan kunstwerken in %s niet controleren: %s", path, error
                )
                unavailable.append(source)
        if not checked and source not in unavailable:
            unavailable.append(source)
        if frames:
            layers[source] = pd.concat(frames, ignore_index=True)
    return layers, list(dict.fromkeys(unavailable))


@dataclass(frozen=True)
class StructureReference:
    kind: str
    identifier: str | None
    code: str | None
    geometry: BaseGeometry
    distance: float
    ambiguous: bool = False


def closest_structures(
    records: gpd.GeoDataFrame, point: BaseGeometry
) -> gpd.GeoDataFrame:
    """Return all structures at the minimum distance, within coordinate precision."""
    distances = records.distance(point)
    return records.loc[distances.le(distances.min() + 1e-8)]


def nearest_reference(
    run,
    point,
    local_objects,
    preferred_source="",
    preferred_id="",
    source_code="",
    hydamo_kind="",
):
    """Find the nearest recorded structure of each source inside the search radius."""
    layers, unavailable = run.structure_references
    nearby = {}
    if not local_objects.empty:
        nearby["HyDAMO"] = local_objects.rename(
            columns={
                "nen3610id": "id",
                "kunstwerktype": "type",
                "kunstwerkcode": "code",
            }
        )[["id", "type", "code", "geometry"]]
    for source, layer in layers.items():
        indices = layer.sindex.query(point, predicate="dwithin", distance=run.tolerance)
        if len(indices):
            records = layer.iloc[indices]
            if source in nearby:
                records = pd.concat([nearby[source], records], ignore_index=True)
            nearby[source] = records

    matches = {}
    for source, records in nearby.items():
        if preferred_id and source == preferred_source:
            preferred = records.loc[records.id.eq(preferred_id)]
            if not preferred.empty:
                records = preferred
        if hydamo_kind and source == "HyDAMO":
            same_kind = records.loc[records["type"].eq(hydamo_kind)]
            if not same_kind.empty:
                records = same_kind
        closest = closest_structures(records, point)
        if source_code and source == "HyDAMO" and len(closest) > 1:
            same_code = closest.loc[
                closest.code.astype("string").str.casefold().eq(source_code.casefold())
            ]
            if not same_code.empty:
                closest = same_code
        record = closest.iloc[0]
        ambiguous = len(closest) > 1 and (
            closest.id.isna().any() or closest.id.nunique() > 1
        )
        matches[source] = StructureReference(
            record["type"],
            record.id,
            record.code,
            record.geometry,
            record.geometry.distance(point),
            ambiguous,
        )
    return matches, unavailable
