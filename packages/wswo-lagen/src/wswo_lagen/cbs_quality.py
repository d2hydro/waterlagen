"""Controleer de verdeelde eindwaarden tegen de oorspronkelijke CBS-buurttotalen."""

import json
from pathlib import Path
from typing import Literal

import geopandas as gpd
import numpy as np
import pandas as pd

from waterlagen._crs import same_crs
from waterlagen._geopandas import read_file
from waterlagen._geopackage import write_geopackage_layer
from waterlagen.administratieve_gebieden import CBS_BUURTCODE_COLUMN, CBS_BUURTEN_LAYER
from waterlagen.areas import ProductionArea
from waterlagen.cbs import CBS_KERNCIJFERS_2025_TABLE, read_buurtgegevens
from wswo_lagen.autos import AUTOS_LAYER, PERSONENAUTOS_COLUMN
from wswo_lagen.autos.build import PERSONENAUTOS_TOTAAL_COLUMN
from wswo_lagen.inwoners import (
    INWONERS_LAYER,
    INWONERS_OBV_HUISHOUDENS_COLUMN,
    INWONERS_OBV_WOONVBO_COLUMN,
)
from wswo_lagen.inwoners.build import AANTAL_HUISHOUDENS_COLUMN, AANTAL_INWONERS_COLUMN
from wswo_lagen.quality import CBSQuality, MethodQuality, QualityFinding
from wswo_lagen.vbo_buurt.build import BAG_VBO_LAYER, VBO_ID_COLUMN

BUURTCODE = CBS_BUURTCODE_COLUMN
CBS_YEAR = 2025
RELATIVE_TOLERANCE = 1e-9
ABSOLUTE_TOLERANCE = 1e-9
CONTROL_LAYER = "cbs_buurtcontrole"
_EXPLANATIONS = {
    "gelijk": "Uitkomst en CBS-referentie zijn gelijk.",
    "afronding": "Het verschil valt binnen de numerieke tolerantie.",
    "huishoudensmethode": "De CBS-inwoners zijn gedeeld door huishoudens en opgeteld over woon-VBO's.",
    "zonder_woonvbo": "Er zijn geen woon-VBO's om het positieve buurttotaal over te verdelen.",
    "onbekend_cbs": "Het oorspronkelijke CBS-cijfer ontbreekt.",
    "zonder_huishoudennoemer": "De CBS-huishoudensnoemer ontbreekt of is nul.",
    "onverklaard": "De uitkomst of de set woon-VBO's wijkt af van de verwachte verdeling.",
}


def select_whole_neighbourhoods(
    neighbourhoods: gpd.GeoDataFrame,
    area: ProductionArea,
) -> gpd.GeoDataFrame:
    """Selecteer complete CBS-buurten met oppervlakte binnen het gekozen gebied."""
    if not same_crs(neighbourhoods.crs, area.crs):
        raise ValueError("CBS-buurt-CRS verschilt van gebieds-CRS")
    if area.value != "nederland":
        neighbourhoods = neighbourhoods.loc[
            neighbourhoods.intersects(area.geometry)
            & ~neighbourhoods.touches(area.geometry)
        ]
    if neighbourhoods.empty:
        raise ValueError(f"Geen CBS-buurten in {area.value}")
    return neighbourhoods


def _known_counts(values: pd.Series) -> pd.Series:
    numbers = pd.to_numeric(values, errors="raise").astype("float64")
    if (numbers < 0).any() or np.isinf(numbers).any():
        raise ValueError("CBS-controle bevat een negatief of oneindig aantal")
    return numbers


def _output_totals(output: pd.DataFrame, methods: tuple[str, ...]) -> pd.DataFrame:
    for method in methods:
        output[method] = _known_counts(output[method])
    groups = output.dropna(subset=[BUURTCODE]).groupby(BUURTCODE)
    return (
        groups[list(methods)]
        .sum(min_count=1)
        .join(groups[list(methods)].count().add_suffix("_beschikbaar"))
        .join(groups.size().rename("uitgevoerde_woonvbos"))
    )


def measure_cbs_quality(
    dataset: Literal["autos", "inwoners"],
    output: Path,
    source_json: Path,
    source_map: Path,
    selected_bag: Path,
    area: ProductionArea,
    control: Path,
    *,
    parquet: Path | None = None,
) -> tuple[CBSQuality, list[QualityFinding]]:
    """Vergelijk beide uitvoerformaten met de volledige oorspronkelijke buurtselectie."""
    methods: tuple[str, ...]
    if dataset == "autos":
        layer = AUTOS_LAYER
        reference = PERSONENAUTOS_TOTAAL_COLUMN
        methods = (PERSONENAUTOS_COLUMN,)
    else:
        layer = INWONERS_LAYER
        reference = AANTAL_INWONERS_COLUMN
        methods = (INWONERS_OBV_WOONVBO_COLUMN, INWONERS_OBV_HUISHOUDENS_COLUMN)
    fields = [BUURTCODE, VBO_ID_COLUMN, *methods]
    original = read_buurtgegevens(
        source_json, columns=(reference, AANTAL_HUISHOUDENS_COLUMN)
    )
    for name in (reference, AANTAL_HUISHOUDENS_COLUMN):
        original[name] = _known_counts(original[name])
    properties = json.loads(source_json.read_bytes()).get("metadata", {})
    findings = []
    if not isinstance(properties, dict) or (
        properties.get("report_year"),
        properties.get("table_identifier"),
    ) != (CBS_YEAR, CBS_KERNCIJFERS_2025_TABLE):
        findings.append(
            QualityFinding(
                severity="block",
                code="cbs_jaar_onbewezen",
                message=f"Het oorspronkelijke StatLine-bestand bewijst niet dat de buurttotalen uit {CBS_YEAR} komen.",
            )
        )
    geometries = select_whole_neighbourhoods(
        read_file(source_map, layer=CBS_BUURTEN_LAYER, columns=[BUURTCODE]), area
    )
    if (
        geometries[BUURTCODE].isna().any()
        or geometries[BUURTCODE].duplicated().any()
        or geometries.geometry.isna().any()
        or geometries.geometry.is_empty.any()
        or not geometries.geom_type.isin(["Polygon", "MultiPolygon"]).all()
    ):
        raise ValueError(
            "CBS-buurtcontrole vereist unieke codes en volledige buurtvlakken"
        )
    codes = set(geometries[BUURTCODE])
    if area.value == "nederland" and not set(original[BUURTCODE]) <= codes:
        findings.append(
            QualityFinding(
                severity="block",
                code="cbs_buurtgeometrie_ontbreekt",
                message="Een of meer landelijke StatLine-buurten ontbreken in de volledige buurtkaart.",
            )
        )
    bag = read_file(
        selected_bag,
        layer=BAG_VBO_LAYER,
        columns=[BUURTCODE, VBO_ID_COLUMN],
        ignore_geometry=True,
    )
    measured = read_file(output, layer=layer, columns=fields, ignore_geometry=True)
    bad_ids = _check_building_ids(bag, measured, codes)
    if measured.loc[measured[BUURTCODE].isna(), list(methods)].notna().any().any():
        findings.append(
            QualityFinding(
                severity="block",
                code="cbs_waarde_zonder_buurt",
                message="Er zijn verdeelde waarden voor woon-VBO's zonder buurtcode.",
            )
        )
    aggregates = _output_totals(measured, methods)
    if parquet is not None:
        alternative = pd.read_parquet(parquet, columns=fields)
        _check_building_ids(bag, alternative, codes)
        try:
            pd.testing.assert_frame_equal(
                measured.sort_values(VBO_ID_COLUMN).reset_index(drop=True),
                alternative.sort_values(VBO_ID_COLUMN).reset_index(drop=True),
                check_dtype=False,
                check_exact=True,
                check_like=True,
            )
        except AssertionError:
            findings.append(
                QualityFinding(
                    severity="block",
                    code="cbs_uitvoerformaten_verschillen",
                    message="GeoParquet en GeoPackage bevatten verschillende buurten, woon-VBO's of verdeelde waarden.",
                )
            )
    data = geometries.merge(original, on=BUURTCODE, how="left", validate="one_to_one")
    data = data.join(bag.groupby(BUURTCODE).size().rename("woonvbos"), on=BUURTCODE)
    data = data.join(aggregates, on=BUURTCODE)
    for name in (
        "woonvbos",
        "uitgevoerde_woonvbos",
        *(method + "_beschikbaar" for method in methods),
    ):
        data[name] = data[name].fillna(0).astype("int64")
    data["afwijkende_identificaties"] = data[BUURTCODE].isin(bad_ids)
    results = [_check_method(data, reference, method) for method in methods]
    paired = gpd.GeoDataFrame(pd.concat(results, ignore_index=True), crs=geometries.crs)
    write_geopackage_layer(paired, control, layer_name=CONTROL_LAYER, mode="w")
    for reason in (
        "onbekend_cbs",
        "zonder_woonvbo",
        "zonder_huishoudennoemer",
        "onverklaard",
    ):
        count = int(paired.loc[paired["reden"].eq(reason), BUURTCODE].nunique())
        if count:
            findings.append(
                QualityFinding(
                    severity="block" if reason == "onverklaard" else "warning",
                    code=reason,
                    message=f"{count} CBS-buurten: {_EXPLANATIONS[reason]}",
                )
            )
    return CBSQuality(
        year=CBS_YEAR,
        neighbourhoods=len(geometries),
        absolute_tolerance=ABSOLUTE_TOLERANCE,
        relative_tolerance=RELATIVE_TOLERANCE,
        methods={
            method: summarize_method(frame)
            for method, frame in zip(methods, results, strict=True)
        },
    ), findings


def _check_building_ids(
    bag: pd.DataFrame, output: pd.DataFrame, codes: set[str]
) -> set[str]:
    for frame in (bag, output):
        if (
            frame[VBO_ID_COLUMN].isna().any()
            or frame[VBO_ID_COLUMN].duplicated().any()
            or not set(frame[BUURTCODE].dropna()) <= codes
        ):
            raise ValueError(
                "CBS-controle bevat ongeldige woon-VBO-identificaties of onbekende buurtcodes"
            )
    expected = bag.set_index(VBO_ID_COLUMN)[BUURTCODE]
    actual = output.set_index(VBO_ID_COLUMN)[BUURTCODE]
    actual, expected = actual.align(expected)
    changed = ~actual.fillna("").eq(expected.fillna(""))
    return set(actual.loc[changed].dropna()) | set(expected.loc[changed].dropna())


def _close(left: pd.Series, right: pd.Series) -> np.ndarray:
    return np.isclose(left, right, rtol=RELATIVE_TOLERANCE, atol=ABSOLUTE_TOLERANCE)


def _check_method(
    data: gpd.GeoDataFrame, reference: str, method: str
) -> gpd.GeoDataFrame:
    original = data[reference]
    observed = data[method].mask(
        data["uitgevoerde_woonvbos"].eq(0) & data["woonvbos"].eq(0), 0.0
    )
    expected = original.copy()
    household = method == INWONERS_OBV_HUISHOUDENS_COLUMN
    no_households = pd.Series(False, index=data.index)
    if household:
        households = data[AANTAL_HUISHOUDENS_COLUMN]
        no_households = households.isna() | households.le(0)
        expected = original * data["woonvbos"] / households.mask(no_households)
    has_vbos = data["woonvbos"].gt(0)
    unknown = original.isna()
    undefined = has_vbos & (unknown | no_households)
    no_vbos = ~has_vbos
    expected = expected.mask(no_vbos & original.notna(), 0.0)
    wrong = (
        data["afwijkende_identificaties"]
        | ~data["woonvbos"].eq(data["uitgevoerde_woonvbos"])
        | (undefined & data[method + "_beschikbaar"].gt(0))
        | (~undefined & original.notna() & ~_close(observed, expected))
        | (~undefined & has_vbos & data[method + "_beschikbaar"].ne(data["woonvbos"]))
    )
    difference = observed - original
    reason = np.select(
        [
            wrong,
            unknown,
            no_vbos & original.gt(0),
            has_vbos & no_households,
            ~_close(observed, original),
            difference.ne(0),
        ],
        [
            "onverklaard",
            "onbekend_cbs",
            "zonder_woonvbo",
            "zonder_huishoudennoemer",
            "huishoudensmethode",
            "afronding",
        ],
        default="gelijk",
    )
    return gpd.GeoDataFrame(
        {
            BUURTCODE: data[BUURTCODE],
            "methode": method,
            "referentie": original,
            "berekende_som": observed,
            "verwachte_som": expected,
            "verschil": difference,
            "verschil_pct": 100 * difference / original.where(original.gt(0)),
            "woonvbos": data["woonvbos"],
            "uitgevoerde_woonvbos": data["uitgevoerde_woonvbos"],
            "reden": reason,
            "verklaring": pd.Series(reason, index=data.index).map(_EXPLANATIONS),
        },
        geometry=data.geometry,
        crs=data.crs,
    )


def _sum(values: pd.Series) -> float | None:
    total = values.sum(min_count=1)
    return None if pd.isna(total) else float(total)


def summarize_method(data: pd.DataFrame) -> MethodQuality:
    """Vat afwijkingen samen zonder tekorten en overschotten tegen elkaar weg te strepen."""
    difference = data["verschil"]
    denominator = _sum(data.loc[difference.notna(), "referentie"])
    shortage = _sum(-difference.clip(upper=0))
    excess = _sum(difference.clip(lower=0))
    net = _sum(difference)

    def percentage(value: float | None) -> float | None:
        return 100 * value / denominator if value is not None and denominator else None

    return MethodQuality(
        reference=_sum(data["referentie"]),
        result=_sum(data["berekende_som"]),
        comparable_reference=denominator,
        shortage=shortage,
        excess=excess,
        difference=net,
        shortage_percentage=percentage(shortage),
        excess_percentage=percentage(excess),
        difference_percentage=percentage(net),
        different_neighbourhoods=int(
            (
                difference.notna() & ~_close(data["berekende_som"], data["referentie"])
            ).sum()
        ),
        unknown_reference_neighbourhoods=int(data["referentie"].isna().sum()),
        unusable_neighbourhoods=int(difference.isna().sum()),
    )
