"""Select source networks independently of drainage-target participation."""

import re
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
from shapely.geometry.base import BaseGeometry
from waterlagen._production import _file_identity
from waterlagen.areas import parse_authority_codes
from waterlagen.logger import get_logger
from waterlagen.settings import settings

from .objects import (
    CATEGORIE_OPPERVLAKTEWATER_COLUMN,
    read_duikersifonhevel,
    read_hydroobjecten,
    read_puntobjecten,
)
from .own_hydamo import qualify_local_ids

logger = get_logger(__name__)
SOURCE_POLICY = "hydamo_optional_sluices_v5"
CONNECTION_POLICY = "all_selected_full_lines_components_v1"


@dataclass(frozen=True)
class WatersysteemSources:
    """Full burn context and separate drainage-target selections.

    Attributes
    ----------
    primary, secondary : geopandas.GeoDataFrame
        Full selected primary and secondary lines across all authorities.
        Secondary connectivity is classified jointly when writing the network.
    targets : geopandas.GeoDataFrame
        Primary lines of participating authorities, before segmentation.
    points_context : geopandas.GeoDataFrame, optional
        Point context before target-authority filtering, for parallel routes.
    points : geopandas.GeoDataFrame
        Pump, weir and available sluice points of participating authorities.
    missing_category : geopandas.GeoDataFrame, optional
        GKW lines without a category, excluded from burning and targets and
        retained with provenance for inspection.
    culverts : geopandas.GeoDataFrame, optional
        Full selected culvert geometries, independent of target participation.
        GKW code 80 is excluded; only the optional RWS layer supplies RWS culverts.
    rws_culverts_present : bool
        Whether the RWS source includes the optional culvert layer, even if empty.
    tertiary : geopandas.GeoDataFrame, optional
        Selected tertiary lines, used only by the joint raster water network.
    """

    primary: gpd.GeoDataFrame
    secondary: gpd.GeoDataFrame
    targets: gpd.GeoDataFrame
    points: gpd.GeoDataFrame
    missing_category: gpd.GeoDataFrame | None = None
    culverts: gpd.GeoDataFrame | None = None
    rws_culverts_present: bool = False
    tertiary: gpd.GeoDataFrame | None = None
    points_context: gpd.GeoDataFrame | None = None


def validate_authority_options(
    waterbeheercode: str | None,
    overige_waterschappen: bool,
    eigen_hydamo: Path | None,
    met_rijkswateren: bool = False,
) -> None:
    """Reject authority-specific options without an authority selection."""
    if waterbeheercode is None and met_rijkswateren:
        raise ValueError("--met-rijkswateren vereist een waterschapselectie")
    if waterbeheercode is None and (overige_waterschappen or eigen_hydamo is not None):
        raise ValueError(
            "overige_waterschappen en eigen_hydamo vereisen een waterbeheercode"
        )
    if waterbeheercode is not None and "80" in parse_authority_codes(waterbeheercode):
        raise ValueError(
            "Code 80 is Rijkswaterstaat; kies een gebied zonder waterschapscode"
        )


def _check_identifiers(
    features: gpd.GeoDataFrame, label: str, code: str | None = None
) -> None:
    identifiers = features.get("nen3610id")
    if identifiers is None:
        if features.empty:
            return
        raise ValueError(f"{label}: missing nen3610id")
    codes = identifiers.astype("string").str.extract(
        r"^NL\.WBHCODE\.([0-9]+)\..+$", expand=False
    )
    invalid = codes.isna()
    if code is not None:
        invalid = invalid | ~codes.isin(parse_authority_codes(code))
    if invalid.any():
        fids = (
            features["bron_fid"]
            if "bron_fid" in features
            else features.index.to_series()
        )
        raise ValueError(
            f"{label}: missing, invalid or unexpected nen3610id at FIDs {list(fids[invalid])}"
        )


def _validate_own_source(path: Path, code: str) -> None:
    """Check the entire delivery, including objects outside the selected context."""
    logger.info("Validating own HyDAMO delivery %s for authority %s", path, code)
    authority_codes = parse_authority_codes(code)
    available = set(pyogrio.list_layers(path)[:, 0])
    missing = {"hydroobject", "gemaal", "stuw", "duikersifonhevel"} - available
    if missing:
        raise ValueError(
            f"{path}: missing required layers: {', '.join(sorted(missing))}"
        )
    for layer in sorted(
        {"hydroobject", "gemaal", "stuw", "duikersifonhevel"} | (available & {"sluis"})
    ):
        info = pyogrio.read_info(path, layer=layer)
        if not info["crs"]:
            raise ValueError(f"{path} / {layer}: missing CRS")
        fields = {"nen3610id", "code", "bron_fid"}
        if layer == "hydroobject":
            fields.update(
                (CATEGORIE_OPPERVLAKTEWATER_COLUMN, "categorieoppervlaktewater")
            )
        # Identificaties moeten ook buiten het gebied uniek en geldig blijven.
        features = pyogrio.read_dataframe(
            path,
            layer=layer,
            columns=sorted(fields),
            read_geometry=False,
            fid_as_index=True,
        )
        if len(authority_codes) == 1 and "nen3610id" in features:
            features["nen3610id"] = qualify_local_ids(
                features, layer, authority_codes[0]
            )
        _check_identifiers(features, f"{path} / {layer}", code)
        if layer == "hydroobject":
            _normalize_categories(features, str(path))


def _normalize_categories(
    features: gpd.GeoDataFrame, label: str, *, allow_missing: bool = False
) -> gpd.GeoDataFrame:
    """Normalize explicit source column aliases; never infer unknown categories."""
    result = features.copy()
    canonical = CATEGORIE_OPPERVLAKTEWATER_COLUMN
    alias = "categorieoppervlaktewater"
    if canonical not in result and alias not in result:
        raise ValueError(f"{label}: missing surface-water category")
    if canonical in result and alias in result:
        conflict = (
            result[canonical].notna()
            & result[alias].notna()
            & result[canonical].ne(result[alias])
        )
        if conflict.any():
            raise ValueError(f"{label}: conflicting category columns")
        result[canonical] = result[canonical].fillna(result[alias])
    elif canonical not in result:
        result[canonical] = result[alias]
    accepted = result[canonical].isin(["primair", "secundair", "tertiair", "overig"])
    if allow_missing:
        accepted = accepted | result[canonical].isna()
    if not accepted.all():
        raise ValueError(f"{label}: unknown or missing surface-water category")
    return result


def _source_ids(features: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Identify objects by layer and NEN ID, independently of path and FID."""
    result = features.copy()
    if result.empty:
        return result
    result["oorspronkelijk_bron_id"] = result["bron_id"]
    identifiers = []
    for row in result.itertuples():
        nen_id = str(row.nen3610id).removeprefix("NL.WBHCODE.")
        identifier = f"{row.bronlaag}:{nen_id}"
        # Exploded MultiLineStrings already carry a part suffix on the source ID.
        original_id = str(row.bron_fid)
        for column in ("globalid", "code"):
            value = getattr(row, column, None)
            if value is not None and not pd.isna(value) and str(value).strip():
                original_id = str(value)
                break
        part = re.fullmatch(re.escape(original_id) + r":([0-9]{4,})", str(row.bron_id))
        if part is not None:
            identifier = f"{identifier}:deel{part.group(1)}"
        identifiers.append(identifier)
    result["bron_id"] = identifiers
    duplicate = result.bron_id.duplicated(keep=False)
    if duplicate.any():
        raise ValueError(
            "Duplicate source identifiers (layer/NEN ID/part): "
            f"{result.loc[duplicate, 'bron_id'].unique().tolist()}"
        )
    return result


def read_watersysteem_sources(
    hydamo_path: Path,
    rijkswateren_path: Path,
    *,
    spatial_selection: BaseGeometry,
    waterbeheercode: str | None = None,
    overige_waterschappen: bool = False,
    met_rijkswateren: bool = False,
    eigen_hydamo: Path | None = None,
) -> WatersysteemSources:
    """Read full source geometries and select participating drainage targets.

    Parameters
    ----------
    hydamo_path, rijkswateren_path : pathlib.Path
        Local GKW and published RWS sources. GKW code 80 lines are excluded.
    spatial_selection : shapely.geometry.base.BaseGeometry
        Complete calculation grids and buffers in ``settings.crs``; no clipping.
    waterbeheercode : str, optional
        One or more comma-separated authority codes. Without a code, all
        authorities including RWS supply primary targets. With selected codes,
        RWS supplies burn context by default.
    overige_waterschappen : bool, optional
        Include other water authorities as targets, default False. Requires a code.
    met_rijkswateren : bool, optional
        Include primary RWS waterways as drainage targets for the selected authority area.
    eigen_hydamo : pathlib.Path, optional
        Completely replaces the selected authorities' hydroobject, gemaal, stuw
        and required duikersifonhevel
        layers. All identifiers are checked before spatial selection; no fallback.

    Returns
    -------
    WatersysteemSources
        Primary and secondary burn context, primary targets and participating
        points, with original identifiers and file/layer/FID provenance.
        GKW lines without a category are warned about and retained separately;
        ``overig`` supplies neither burning nor targets. Tertiary lines are
        returned separately for shallow burning, without drainage targets.

    Raises
    ------
    ValueError
        Invalid identifiers, categories, missing CRS or own-source layers.
    """
    validate_authority_options(
        waterbeheercode, overige_waterschappen, eigen_hydamo, met_rijkswateren
    )
    codes = (
        parse_authority_codes(waterbeheercode) if waterbeheercode is not None else ()
    )
    # validate_authority_options requires a code together with eigen_hydamo.
    if eigen_hydamo is not None and waterbeheercode is not None:
        _validate_own_source(eigen_hydamo, waterbeheercode)
    hydro = read_hydroobjecten(hydamo_path, spatial_selection=spatial_selection)
    points = read_puntobjecten(hydamo_path, spatial_selection=spatial_selection)
    culverts = read_duikersifonhevel(hydamo_path, spatial_selection=spatial_selection)
    culverts = culverts.loc[culverts.waterbeheercode.ne("80")].copy()
    hydro = hydro.loc[hydro.waterbeheercode.ne("80")].copy()
    if eigen_hydamo is not None:
        hydro = hydro.loc[~hydro.waterbeheercode.isin(codes)].copy()
        points = points.loc[~points.waterbeheercode.isin(codes)].copy()
        culverts = culverts.loc[~culverts.waterbeheercode.isin(codes)].copy()
        own_authority = codes[0] if len(codes) == 1 else None
        own_culverts = read_duikersifonhevel(
            eigen_hydamo,
            spatial_selection=spatial_selection,
            own_authority=own_authority,
        )
        culverts = pd.concat([culverts, own_culverts], ignore_index=True)
        own_hydro = read_hydroobjecten(
            eigen_hydamo,
            spatial_selection=spatial_selection,
            own_authority=own_authority,
        )
        own_points = read_puntobjecten(
            eigen_hydamo,
            spatial_selection=spatial_selection,
            own_authority=own_authority,
        )
        hydro = pd.concat([hydro, own_hydro], ignore_index=True)
        points = pd.concat([points, own_points], ignore_index=True)
    hydro = _normalize_categories(hydro, str(hydamo_path), allow_missing=True)
    rws = read_hydroobjecten(rijkswateren_path, spatial_selection=spatial_selection)
    _check_identifiers(rws, str(rijkswateren_path), "80")
    rws = _normalize_categories(rws, str(rijkswateren_path))
    rws_culverts_present = "duikersifonhevel" in set(
        pyogrio.list_layers(rijkswateren_path)[:, 0]
    )
    logger.info("RWS duikersifonhevel layer present: %s", rws_culverts_present)
    if rws_culverts_present:
        identifiers = pyogrio.read_dataframe(
            rijkswateren_path,
            layer="duikersifonhevel",
            columns=["nen3610id"],
            read_geometry=False,
            fid_as_index=True,
        )
        _check_identifiers(identifiers, f"{rijkswateren_path} / duikersifonhevel", "80")
        rws_culverts = read_duikersifonhevel(
            rijkswateren_path, spatial_selection=spatial_selection
        )
        culverts = pd.concat([culverts, rws_culverts], ignore_index=True)
    _check_identifiers(culverts, "Selected duikersifonhevel")
    culverts = _source_ids(gpd.GeoDataFrame(culverts, crs=settings.crs))
    source_paths = [Path(hydamo_path), Path(rijkswateren_path)]
    if eigen_hydamo is not None:
        source_paths.append(Path(eigen_hydamo))
    culverts.attrs["source_identity"] = {
        "policy": SOURCE_POLICY,
        "rws_culverts_present": rws_culverts_present,
        "files": [_file_identity(path) for path in source_paths],
        "wal": [_file_identity(Path(str(path) + "-wal")) for path in source_paths],
    }
    hydro = gpd.GeoDataFrame(
        pd.concat([hydro, rws], ignore_index=True), crs=settings.crs
    )
    _check_identifiers(hydro, "Selected hydroobjecten")
    _check_identifiers(points, "Selected point objects")
    hydro = _source_ids(hydro)
    points = _source_ids(points)
    missing_category = hydro.loc[hydro[CATEGORIE_OPPERVLAKTEWATER_COLUMN].isna()].copy()
    missing_category["uitsluitreden"] = "categorie ontbreekt"
    if not missing_category.empty:
        logger.warning(
            "Excluded %s GKW hydroobjects without a category from burning and targets; "
            "retained in hydroobject_zonder_categorie with file/layer/FID provenance",
            len(missing_category),
        )
    primary = hydro.loc[hydro[CATEGORIE_OPPERVLAKTEWATER_COLUMN].eq("primair")].copy()
    secondary = hydro.loc[
        hydro[CATEGORIE_OPPERVLAKTEWATER_COLUMN].eq("secundair")
    ].copy()
    primary["brandcategorie"] = "primair"
    secondary["brandcategorie"] = "secundair"
    points_context = points.copy()
    targets = primary.copy()
    if waterbeheercode is not None:
        if overige_waterschappen:
            if not met_rijkswateren:
                targets = targets.loc[targets.waterbeheercode.ne("80")].copy()
            points = points.loc[points.waterbeheercode.ne("80")].copy()
        else:
            target_codes = (*codes, "80") if met_rijkswateren else codes
            targets = targets.loc[targets.waterbeheercode.isin(target_codes)].copy()
            points = points.loc[points.waterbeheercode.isin(codes)].copy()
    logger.info(
        "Selected %s primary burn lines, %s secondary lines, %s targets and %s points",
        len(primary),
        len(secondary),
        len(targets),
        len(points),
    )
    return WatersysteemSources(
        primary,
        secondary,
        targets,
        points,
        missing_category,
        culverts,
        rws_culverts_present,
        hydro.loc[hydro[CATEGORIE_OPPERVLAKTEWATER_COLUMN].eq("tertiair")].copy(),
        points_context,
    )
