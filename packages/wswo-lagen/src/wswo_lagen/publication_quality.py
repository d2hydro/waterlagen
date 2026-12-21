"""Hermeet de openbare kwaliteitsbewijzen tegen de pakketbestanden."""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from math import isclose, isfinite
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pyogrio
import rasterio
from osgeo import gdal
from pyproj import CRS
from rasterio.enums import MergeAlg
from rasterio.features import rasterize
from shapely import get_coordinates
from shapely.geometry import box

from waterlagen._crs import horizontal_crs, same_crs
from waterlagen._geopandas import read_file
from waterlagen._geoparquet import _validate_geoparquet
from waterlagen.raster.hoogtestijl import (
    ElevationStyle,
    _qml_content,
    build_elevation_rat,
)
from waterlagen.raster.legenda import build_palette_rat, palette_qml_content
from waterlagen.raster.vrt import _run_cog_validator, validate_raster_attribute_table
from wswo_lagen._publication_formats import _gdal_file, pam_record
from wswo_lagen.cbs_quality import (
    BUURTCODE,
    CONTROL_LAYER,
    VBO_ID_COLUMN,
    _output_totals,
)
from wswo_lagen.dem.exports import (
    _validate_dem_metadata,
    elevation_bounds_m,
    validate_float_dem,
)
from wswo_lagen.dem.herkomst import LABELS, PALETTE
from wswo_lagen.functioneel_landgebruik.landgebruikstabel import load_landuse_table
from wswo_lagen.functioneel_landgebruik.legenda import (
    _SOURCE_PALETTE,
    build_landuse_palette,
    build_landuse_source_rat,
)
from wswo_lagen.quality import (
    CBSQuality,
    QualityReport,
    RasterQuality,
    _layer_counts,
    _verify_measurement,
)
from wswo_lagen.raster_quality import _LAYER, _missing

PUBLICATION_READ_OPTIONS = {
    "GDAL_PAM_ENABLED": "NO",
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
}


def _pam_container(element: ET.Element, attributes: dict[str, str]) -> bool:
    return (
        element.attrib == attributes
        and not (element.text or "").strip()
        and all(not (child.tail or "").strip() for child in element)
    )


def _pam_enum_attributes(
    element: ET.Element, attribute: str, prefix: str, number: int
) -> bool:
    if not element.attrib:
        return True
    return set(element.attrib) == {attribute} and (
        getattr(gdal, prefix + element.attrib[attribute], None) == number
    )


def _validate_pam(sidecar: Path, rat: gdal.RasterAttributeTable) -> None:
    # Sta alleen de RAT en één WSWO-record toe. PAM mag het raster niet wijzigen.
    root = ET.parse(sidecar).getroot()
    if root.tag != "PAMDataset" or not _pam_container(root, {}):
        raise ValueError(f"PAM-structuur wijkt af: {sidecar.name}")
    if pam_record(root) is not None:
        root.remove(root.findall("Metadata")[0])
    if len(root) != 1:
        raise ValueError(f"PAM-structuur wijkt af: {sidecar.name}")
    band = root[0]
    if (
        band.tag != "PAMRasterBand"
        or len(band) != 1
        or not _pam_container(band, {"band": "1"})
    ):
        raise ValueError(f"PAM-band wijkt af: {sidecar.name}")
    table = band[0]
    expected_type = (
        "athematic" if rat.GetTableType() == gdal.GRTT_ATHEMATIC else "thematic"
    )
    columns = rat.GetColumnCount()
    if (
        table.tag != "GDALRasterAttributeTable"
        or not _pam_container(table, {"tableType": expected_type})
        or [child.tag for child in table]
        != ["FieldDefn"] * columns + ["Row"] * rat.GetRowCount()
    ):
        raise ValueError(f"PAM-rasterattribuuttabel wijkt af: {sidecar.name}")
    for column, field in enumerate(table[:columns]):
        if (
            not _pam_container(field, {"index": str(column)})
            or [child.tag for child in field] != ["Name", "Type", "Usage"]
            or any(len(child) for child in field)
        ):
            raise ValueError(f"PAM-kolommen wijken af: {sidecar.name}")
        name, field_type, usage = field
        type_number, usage_number = rat.GetTypeOfCol(column), rat.GetUsageOfCol(column)
        if (
            name.attrib
            or name.text != rat.GetNameOfCol(column)
            or field_type.text != str(type_number)
            or usage.text != str(usage_number)
            or not _pam_enum_attributes(field_type, "typeAsString", "GFT_", type_number)
            or not _pam_enum_attributes(usage, "usageAsString", "GFU_", usage_number)
        ):
            raise ValueError(f"PAM-kolommen wijken af: {sidecar.name}")
    for row_index, row in enumerate(table[columns:]):
        if (
            not _pam_container(row, {"index": str(row_index)})
            or len(row) != columns
            or any(cell.tag != "F" or cell.attrib or len(cell) for cell in row)
        ):
            raise ValueError(f"PAM-cellen wijken af: {sidecar.name}")
        for column, cell in enumerate(row):
            value = cell.text or ""
            if rat.GetTypeOfCol(column) == gdal.GFT_Real:
                equal = isclose(
                    float(value), rat.GetValueAsDouble(row_index, column), abs_tol=1e-12
                )
            else:
                equal = value == rat.GetValueAsString(row_index, column)
            if not equal:
                raise ValueError(f"PAM-waarden wijken af: {sidecar.name}")


def _categorical_style_rat(path: Path, style_path: Path) -> gdal.RasterAttributeTable:
    if path.name == "functioneel_landgebruik.tif":
        table = load_landuse_table(path.with_name("landgebruik_met_code.csv"))
        palette = tuple(build_landuse_palette(table))
    elif path.name == "functioneel_landgebruik_bronnen.tif":
        palette = _SOURCE_PALETTE
    elif path.name == "dem_bron.tif":
        palette = PALETTE
    else:
        raise ValueError(f"Geen categorische QGIS-stijldefinitie voor {path.name}")
    style = style_path.read_text(encoding="utf-8")
    if ET.canonicalize(style, strip_text=True) != ET.canonicalize(
        palette_qml_content(palette), strip_text=True
    ):
        raise ValueError(f"Categorische QGIS-stijl wijkt af: {style_path.name}")
    if path.name == "functioneel_landgebruik_bronnen.tif":
        return build_landuse_source_rat()
    return build_palette_rat(palette)


def verify_raster_presentation(path: Path) -> None:
    """Controleer COG, interne attribuuttabel, PAM en bijbehorende QGIS-stijl."""
    style_path = path.with_suffix(".qml")
    with _gdal_file(path) as dataset:
        if dataset.RasterCount != 1 or dataset.GetRasterBand(1).GetOverviewCount() == 0:
            raise ValueError(f"Enkelbands raster met overviews vereist: {path.name}")
        _run_cog_validator(path)
        if path.name in {"dem.tif", "dem_float.tif"}:
            style = style_path.read_text(encoding="utf-8")
            renderer = ET.fromstring(style).find(".//rasterrenderer")
            if renderer is None:
                raise ValueError(f"QGIS-hoogterenderer ontbreekt: {style_path.name}")
            elevation = ElevationStyle(
                float(renderer.attrib["classificationMin"]),
                float(renderer.attrib["classificationMax"]),
            )
            if ET.canonicalize(style, strip_text=True) != ET.canonicalize(
                _qml_content(elevation), strip_text=True
            ) or not (
                isfinite(elevation.minimum_m)
                and isfinite(elevation.maximum_m)
                and elevation.minimum_m < elevation.maximum_m
            ):
                raise ValueError(f"QGIS-hoogtestijl wijkt af: {style_path.name}")
            dem = path.with_name("dem.tif")
            rat = build_elevation_rat(elevation, elevation_bounds_m(dem))
            _validate_dem_metadata(path)
        else:
            rat = _categorical_style_rat(path, style_path)
        validate_raster_attribute_table(path, rat, embedded=True)
        _validate_pam(path.with_name(path.name + ".aux.xml"), rat)


def _verify_raster_gaps(
    directory: Path, report: QualityReport, measurement: RasterQuality
) -> None:
    name = "dem.tif" if report.dataset == "dem" else "functioneel_landgebruik.tif"
    control = read_file(directory / "controle.gpkg", layer=_LAYER)
    with rasterio.open(directory / name, driver="GTiff") as grid:
        if grid.crs is None or not grid.crs.is_projected:
            raise ValueError("Het raster heeft geen geprojecteerd CRS.")
        _, to_metres = grid.crs.linear_units_factor
        area = abs(grid.transform.a * grid.transform.e) * to_metres**2
        if not (
            grid.transform.b == grid.transform.d == 0
            and grid.transform.a > 0
            and grid.transform.e < 0
            and same_crs(control.crs, horizontal_crs(grid.crs.to_wkt()))
            and isclose(measurement.cell_area_m2, area)
            and measurement.total.cells == grid.width * grid.height
            and control.geom_type.eq("Polygon").all()
            and control.geometry.is_valid.all()
            and (~control.geometry.is_empty).all()
            and box(*grid.bounds).covers(control.geometry).all()
            and np.allclose(
                control.geometry.area * to_metres**2, control["cellen"] * area
            )
            and np.allclose(control["oppervlakte_m2"], control["cellen"] * area)
        ):
            raise ValueError("Grid of geometrieën van de NoData-controle wijken af.")
        x, y = get_coordinates(control.geometry).T
        columns = (x - grid.transform.c) / grid.transform.a
        rows = (y - grid.transform.f) / grid.transform.e
        if not (
            np.allclose(columns, np.rint(columns), rtol=0, atol=1e-7)
            and np.allclose(rows, np.rint(rows), rtol=0, atol=1e-7)
        ):
            raise ValueError("NoData-geometrieën volgen de rastercelgrenzen niet.")
        for _, window in grid.block_windows(1):
            missing = _missing(grid, window)
            geometry_ids = control.sindex.query(
                box(*rasterio.windows.bounds(window, grid.transform))
            )
            if len(geometry_ids):
                counts = rasterize(
                    control.geometry.iloc[geometry_ids],
                    out_shape=missing.shape,
                    transform=grid.window_transform(window),
                    merge_alg=MergeAlg.add,
                    dtype="uint32",
                )
                if np.array_equal(counts, missing):
                    continue
            elif not missing.any():
                continue
            raise ValueError(
                "NoData-geometrieën komen niet overeen met het eindraster."
            )
    if report.dataset == "dem":
        validate_float_dem(directory / "dem.tif", directory / "dem_float.tif")
        _verify_dem_sources(directory)


def _verify_dem_sources(directory: Path) -> None:
    with (
        rasterio.open(directory / "dem.tif", driver="GTiff") as dem,
        rasterio.open(directory / "dem_bron.tif", driver="GTiff") as sources,
    ):
        if (
            sources.crs is None
            or dem.crs is None
            or not same_crs(sources.crs, horizontal_crs(dem.crs.to_wkt()))
            or (sources.shape, sources.transform) != (dem.shape, dem.transform)
            or sources.dtypes != ("uint8",)
            or sources.nodata != 0
        ):
            raise ValueError(
                "Grid of codering wijkt af tussen HydroDEM en herkomstraster."
            )
        for _, window in dem.block_windows(1):
            codes = sources.read(1, window=window, masked=True)
            missing = _missing(dem, window)
            if (
                not np.isin(codes.data, tuple(LABELS)).all()
                or not np.array_equal(codes.data == 0, missing)
                or not np.array_equal(np.ma.getmaskarray(codes), missing)
            ):
                raise ValueError(
                    "Herkomstcodes of NoData wijken af tussen HydroDEM en herkomstraster."
                )


def _cbs_aggregates(
    directory: Path, dataset: str, methods: tuple[str, ...]
) -> pd.DataFrame:
    gpkg = directory / f"{dataset}.gpkg"
    parquet = directory / f"{dataset}.parquet"
    chunks = []
    with pq.ParquetFile(parquet) as file:
        _validate_geoparquet(parquet, expected_feature_count=file.metadata.num_rows)
        geo = json.loads(file.metadata.metadata[b"geo"])
        geometry = geo["primary_column"]
        fields = pyogrio.read_info(gpkg, layer=dataset)["fields"].tolist()
        covering = geo["columns"][geometry]["covering"]["bbox"]
        bbox_fields = {path[0] for path in covering.values()}
        if (
            set(file.schema_arrow.names) != {*fields, geometry, *bbox_fields}
            or not {VBO_ID_COLUMN, BUURTCODE, *methods} <= set(fields)
            or set(fields) & bbox_fields
        ):
            raise ValueError(
                "GeoPackage en GeoParquet hebben verschillende CBS-velden."
            )
        with pyogrio.open_arrow(
            gpkg, layer=dataset, columns=fields, use_pyarrow=True
        ) as (info, features):
            crs = geo["columns"][geometry].get("crs")
            if crs is None or not same_crs(info["crs"], CRS.from_json_dict(crs)):
                raise ValueError("GeoPackage en GeoParquet hebben verschillend CRS.")
            geo_column = info["geometry_name"] or "wkb_geometry"
            for package, archive in _paired_batches(
                features, file.iter_batches(columns=[*fields, geometry])
            ):
                if not package.column(geo_column).equals(
                    archive.column(geometry)
                ) or any(
                    not _equal_column(package.column(name), archive.column(name))
                    for name in fields
                ):
                    raise ValueError(
                        "GeoPackage en GeoParquet bevatten verschillende CBS-objecten."
                    )
                rows = package.select([VBO_ID_COLUMN, BUURTCODE, *methods]).to_pandas()
                if (
                    rows[VBO_ID_COLUMN].isna().any()
                    or rows.loc[rows[BUURTCODE].isna(), list(methods)]
                    .notna()
                    .any()
                    .any()
                ):
                    raise ValueError(
                        "CBS-object heeft geen identificatie of een waarde zonder buurt."
                    )
                chunks.append(_output_totals(rows, methods))
    if not chunks:
        raise ValueError("De CBS-eindbestanden bevatten geen woonverblijfsobjecten.")
    return pd.concat(chunks).groupby(level=0).sum(min_count=1)


def _equal_column(left: pa.Array, right: pa.Array) -> bool:
    if left.type == right.type:
        return left.equals(right)
    if all(
        pa.types.is_string(kind) or pa.types.is_large_string(kind)
        for kind in (left.type, right.type)
    ):
        target_type = pa.large_string()
    elif all(pa.types.is_integer(kind) for kind in (left.type, right.type)):
        target_type = pa.decimal128(20, 0)
    else:
        return False
    return left.cast(target_type).equals(right.cast(target_type))


def _paired_batches(
    left: Iterator[pa.RecordBatch], right: Iterator[pa.RecordBatch]
) -> Iterator[tuple[pa.RecordBatch, pa.RecordBatch]]:
    first, second = next(left, None), next(right, None)
    while first is not None and second is not None:
        take = min(len(first), len(second))
        if take:
            yield first.slice(0, take), second.slice(0, take)
        first = next(left, None) if len(first) == take else first.slice(take)
        second = next(right, None) if len(second) == take else second.slice(take)
    if first is not None or second is not None:
        raise ValueError(
            "GeoPackage en GeoParquet hebben een ander aantal CBS-objecten."
        )


def _verify_cbs_values(directory: Path, dataset: str, measurement: CBSQuality) -> None:
    control = read_file(directory / "controle.gpkg", layer=CONTROL_LAYER)
    methods = tuple(measurement.methods)
    aggregates = _cbs_aggregates(directory, dataset, methods)
    if (
        not control.geom_type.isin({"Polygon", "MultiPolygon"}).all()
        or control.crs is None
        or not same_crs(
            control.crs,
            pyogrio.read_info(directory / f"{dataset}.gpkg", layer=dataset)["crs"],
        )
        or not control.geometry.is_valid.all()
        or control.geometry.is_empty.any()
        or not set(aggregates.index) <= set(control[BUURTCODE])
        or len(control) != measurement.neighbourhoods * len(methods)
        or control[BUURTCODE].isna().any()
    ):
        raise ValueError("Buurten of methodes ontbreken in de CBS-controlekaart.")
    first_geometry = None
    for method in methods:
        rows = (
            control.loc[control["methode"] == method].set_index(BUURTCODE).sort_index()
        )
        if first_geometry is None:
            first_geometry = rows.geometry
        elif not first_geometry.equals(rows.geometry):
            raise ValueError(
                "De methodes gebruiken verschillende CBS-buurtgeometrieën."
            )
        rows = rows.join(aggregates, rsuffix="_werkelijk")
        observed_vbos = rows["uitgevoerde_woonvbos_werkelijk"]
        actual = rows[method].mask(rows["woonvbos"].eq(0) & observed_vbos.isna(), 0)
        allocated = observed_vbos.fillna(0)
        expected = rows["verwachte_som"]
        count = rows["woonvbos"]

        # A nullable sum differs from a zero: zero is only assigned for an empty buurt.
        def close(left: pd.Series, right: pd.Series) -> np.ndarray:
            return np.isclose(
                left,
                right,
                rtol=measurement.relative_tolerance,
                atol=measurement.absolute_tolerance,
                equal_nan=True,
            )

        observed_counts = rows[method + "_beschikbaar"].fillna(0)
        if (
            not count.eq(allocated).all()
            or not rows["uitgevoerde_woonvbos"].eq(allocated).all()
            or not close(rows["berekende_som"], actual).all()
            or not close(
                rows["verschil_pct"],
                100
                * (actual - rows["referentie"])
                / rows["referentie"].where(rows["referentie"].gt(0)),
            ).all()
            or not close(actual.where(count.ne(0)), expected.where(count.ne(0))).all()
            or not observed_counts.eq(count.where(expected.notna(), 0)).all()
        ):
            raise ValueError(
                f"Feitelijke buurtwaarden wijken af van de CBS-controle voor {method}."
            )


def verify_package_quality(directory: Path, report: QualityReport) -> None:
    """Vergelijk eindwaarden, kwaliteitsmeting en ruimtelijke controlekaart."""
    # Een pyogrio-wheel kan een aparte GDAL-runtime gebruiken. De rasterio- en
    # osgeo-leescontext van de aanroeper bereikt die runtime dan niet.
    if pyogrio.get_gdal_config_option("GDAL_PAM_ENABLED") not in ("NO", False):
        _verify_quality_in_subprocess(directory, report)
    else:
        _verify_package_quality(directory, report)


def _verify_package_quality(directory: Path, report: QualityReport) -> None:
    control = directory / "controle.gpkg"
    if _layer_counts(control) != report.layers:
        raise ValueError("De lagen in de controlekaart wijken af.")
    _verify_measurement(report, control, cbs_year=None)
    if any(item.severity == "block" for item in report.findings):
        raise ValueError("Kwaliteitscontrole bevat een blokkade.")
    if isinstance(report.measurement, RasterQuality):
        _verify_raster_gaps(directory, report, report.measurement)
    else:
        _verify_cbs_values(directory, report.dataset, report.measurement)


def _verify_quality_in_subprocess(directory: Path, report: QualityReport) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "wswo_lagen.publication_quality", str(directory)],
        input=report.model_dump_json(),
        encoding="utf-8",
        stdout=subprocess.PIPE,
        env=os.environ
        | PUBLICATION_READ_OPTIONS
        | {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
        check=False,
    )
    if result.returncode == 0:
        return
    try:
        failure = json.loads(result.stdout)
        message = failure["message"]
        missing = failure["missing"]
    except (ValueError, KeyError, TypeError) as error:
        raise RuntimeError(
            f"Kwaliteitscontrole gestopt (exitcode {result.returncode})."
        ) from error
    if missing:
        raise FileNotFoundError(message)
    raise ValueError(message)


def _quality_worker(directory: Path) -> int:
    try:
        report = QualityReport.model_validate_json(sys.stdin.read())
        # Zet de opties expliciet in iedere runtime, uitsluitend in dit kindproces.
        pyogrio.set_gdal_config_options(PUBLICATION_READ_OPTIONS)
        with (
            rasterio.Env(**PUBLICATION_READ_OPTIONS),
            gdal.config_options(PUBLICATION_READ_OPTIONS),
        ):
            _verify_package_quality(directory, report)
    except Exception as error:  # noqa: BLE001 - forward validation failures to report_check
        print(
            json.dumps(
                {"message": str(error), "missing": isinstance(error, FileNotFoundError)}
            )
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_quality_worker(Path(sys.argv[1])))
