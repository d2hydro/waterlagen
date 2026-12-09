"""Read the regional BGT and HyDAMO evidence used for bypass decisions."""

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import geopandas as gpd
import pandas as pd
import pyogrio
from shapely.geometry.base import BaseGeometry

from waterlagen._geopandas import read_file
from waterlagen.datastore import DataStore
from waterlagen.logger import get_logger

from .objects import _normaliseer_waterbeheercode, waterbeheercode_from_nen3610id
from .omwegen import Route
from .own_hydamo import use_own_hydamo_ids
from .upstream_source_check import _reference_layer

if TYPE_CHECKING:
    from .upstream_network import CompletedRun

logger = get_logger(__name__)
_VISFUNCTIE = "vispasseerbaarheid ondersteunen"
_BGT_DISTANCE = 25.0


def _bgt(run: "CompletedRun") -> gpd.GeoDataFrame | None:
    inputs = run.metadata.get("inputs", {})
    recorded = run.metadata.get("omweg_bronnen", {}).get("bgt_kunstwerkdeel")
    recorded_path = (recorded or inputs.get("bgt_kunstwerkdeel") or {}).get("path")
    culverts = inputs.get("bgt_duikers", {}).get("path")
    store = DataStore()
    root = store.source_folder("bgt")
    code = str(run.metadata["parameters"].get("waterbeheercode") or "")
    files = [
        Path(recorded_path) if recorded_path else None,
        Path(culverts).with_name("bgt_kunstwerkdeel.gpkg") if culverts else None,
        root / run.metadata.get("scope", "") / "bgt_kunstwerkdeel.gpkg",
        root / f"waterschap_{code}" / "bgt_kunstwerkdeel.gpkg" if code else None,
    ]
    extent = gpd.GeoSeries(
        [run.coverage.envelope.buffer(_BGT_DISTANCE)], crs=run.network.crs
    )
    for path in dict.fromkeys(f for f in files if f is not None):
        if not path.is_file():
            continue
        try:
            if "bgt_kunstwerkdeel" not in pyogrio.list_layers(path)[:, 0]:
                continue
            if (
                "plus-type"
                not in pyogrio.read_info(path, layer="bgt_kunstwerkdeel")["fields"]
            ):
                continue
            data = _reference_layer(
                path, "bgt_kunstwerkdeel", extent, "BGT", "kunstwerkdeel"
            )
            return data.loc[data["type"].eq("vispassage")]
        except (OSError, RuntimeError, ValueError) as error:
            logger.warning("BGT-vispassages niet beschikbaar in %s: %s", path, error)
    return None


def _stuwen(run: "CompletedRun", name: str | None, authority: str | None = None):
    if not name or not (path := Path(name)).is_file():
        return None
    try:
        if "stuw" not in pyogrio.list_layers(path)[:, 0]:
            return None
        info = pyogrio.read_info(path, layer="stuw")
        cols = {"code", "globalid", "nen3610id", "nevenfunctiestuw", "waterbeheercode"}
        extent = gpd.GeoSeries([run.coverage.envelope], crs=run.network.crs)
        rows = read_file(
            path,
            layer="stuw",
            columns=sorted(cols.intersection(info["fields"])),
            bbox=tuple(extent.to_crs(info["crs"]).total_bounds),
            fid_as_index=True,
        ).to_crs(run.network.crs)
        if authority:
            use_own_hydamo_ids(rows, path, "stuw", authority)
        return rows
    except (OSError, RuntimeError, ValueError) as error:
        logger.warning("HyDAMO-nevenfuncties niet beschikbaar in %s: %s", path, error)
        return None


def _visstuwen(run: "CompletedRun") -> tuple[dict[str, str], bool]:
    own_name = run.metadata["parameters"].get("eigen_hydamo")
    gkw_name = run.metadata.get("inputs", {}).get("hydamo", {}).get("path")
    authority = str(run.metadata["parameters"].get("waterbeheercode") or "")
    active = _stuwen(run, own_name or gkw_name, authority if own_name else None)
    if active is None or "nen3610id" not in active:
        return {}, False
    known = "nevenfunctiestuw" in active
    evidence = {}
    if known:
        for row in active.loc[
            active.nevenfunctiestuw.astype(str)
            .str.strip()
            .str.casefold()
            .eq(_VISFUNCTIE)
        ].itertuples():
            if pd.notna(row.nen3610id):
                evidence["stuw:" + str(row.nen3610id).removeprefix("NL.WBHCODE.")] = (
                    f"HyDAMO-stuw {getattr(row, 'code', row.nen3610id)}: {_VISFUNCTIE}."
                )
    if not own_name or known:
        return evidence, known
    gkw = _stuwen(run, gkw_name)
    if gkw is None or "nevenfunctiestuw" not in gkw:
        return evidence, False
    # The substitute national record must describe the very same local structure.
    gkw_ids = gkw.get("nen3610id", pd.Series(None, index=gkw.index, dtype="string"))
    managers = gkw_ids.map(waterbeheercode_from_nen3610id)
    if "waterbeheercode" in gkw:
        explicit = gkw.waterbeheercode.map(_normaliseer_waterbeheercode)
        managers = explicit.fillna(managers)
    if "nen3610id" not in gkw and ("code" not in gkw or not managers.notna().any()):
        return evidence, False
    for row in active.itertuples():
        if pd.isna(row.nen3610id):
            continue
        same = gkw.loc[gkw_ids.eq(row.nen3610id)]
        code = getattr(row, "code", None)
        if len(same) != 1 and "code" in gkw and pd.notna(code):
            manager = waterbeheercode_from_nen3610id(row.nen3610id) or authority
            nearby = gkw.loc[managers.eq(manager) & gkw.code.astype(str).eq(str(code))]
            same = nearby.loc[nearby.geometry.distance(row.geometry).le(run.tolerance)]
            globalid = getattr(row, "globalid", None)
            if len(same) > 1 and pd.notna(globalid) and globalid and "globalid" in same:
                same = same.loc[same.globalid.eq(globalid)]
        if len(same) != 1:
            continue
        ref = same.iloc[0]
        if (
            str(ref.nevenfunctiestuw).strip().casefold() == _VISFUNCTIE
            and ref.geometry.distance(row.geometry) <= run.tolerance
        ):
            evidence["stuw:" + str(row.nen3610id).removeprefix("NL.WBHCODE.")] = (
                f"GKW-stuw {code if pd.notna(code) else row.nen3610id}: {_VISFUNCTIE}."
            )
    return evidence, True


@dataclass
class OmwegBronnen:
    """Evidence from available sources with separate availability information."""

    bgt: gpd.GeoDataFrame | None
    visstuwen: dict[str, str]
    hydamo_available: bool

    @classmethod
    def from_run(cls, run: "CompletedRun") -> "OmwegBronnen":
        stuwen, available = _visstuwen(run)
        return cls(_bgt(run), stuwen, available)

    def evidence(
        self, run: "CompletedRun", route: Route, geometry: BaseGeometry
    ) -> tuple[str, str]:
        edges = route.passages
        for key, reason in self.visstuwen.items():
            if edges & run.omweg_netwerk.structures.get(key, set()):
                return "HyDAMO/GKW", reason
        if self.bgt is not None:
            nearby = self.bgt.iloc[
                self.bgt.sindex.query(
                    geometry, predicate="dwithin", distance=_BGT_DISTANCE
                )
            ]
            network = run.network.segments
            for row in nearby.itertuples():
                dist = row.geometry.distance(geometry)
                alternatives = network.iloc[
                    network.sindex.query(
                        row.geometry, predicate="dwithin", distance=dist + 1e-6
                    )
                ]
                if not set(alternatives.segment_id) - set(route.segments):
                    return (
                        "BGT",
                        f"Vispassage {row.id or ''} op {dist:.2f} m van deze omweg.",
                    )
        unavailable = []
        if self.bgt is None:
            unavailable.append("BGT-vispassages")
        if not self.hydamo_available:
            unavailable.append("HyDAMO-nevenfuncties")
        reason = "Open parallelle route. Geen eenduidig bewijs voor afsluiting."
        if unavailable:
            reason += " Bron niet beschikbaar: " + ", ".join(unavailable) + "."
        return "", reason
