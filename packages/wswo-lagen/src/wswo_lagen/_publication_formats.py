"""Formaatspecifieke opslag en controle van metadata op publicatiekopieën."""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from shutil import copyfile
from typing import Iterator
from xml.etree import ElementTree

import pyarrow.parquet as pq
from osgeo import gdal

from waterlagen._downloads import validate_geopackage
from waterlagen._geoparquet import _validate_geoparquet
from waterlagen.raster.vrt import (
    COG_CREATION_OPTIONS,
    _validate_cog_file,
    validate_raster_attribute_table,
)

METADATA_KEY = "WSWO_PUBLICATION"
_PARQUET_KEY = METADATA_KEY.encode("ascii")
_GDAL_DRIVERS = {".tif": "GTiff", ".gpkg": "GPKG"}


@contextmanager
def _gdal_file(path: Path, *, update: bool = False) -> Iterator[gdal.Dataset]:
    driver = _GDAL_DRIVERS[path.suffix]
    flags = gdal.OF_RASTER if driver == "GTiff" else gdal.OF_VECTOR
    with gdal.config_options(
        {"GDAL_PAM_ENABLED": "NO", "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR"}
    ):
        dataset = gdal.OpenEx(
            str(path),
            flags | (gdal.OF_UPDATE if update else gdal.OF_READONLY),
            allowed_drivers=[driver],
        )
        if dataset is None:
            raise ValueError(f"Ongeldig {driver}-bestand: {path}")
        try:
            yield dataset
        finally:
            dataset.Close()


def read_record(path: Path) -> str | None:
    """Lees één record uit het bestand zelf, zonder GIS-nevenbestanden."""
    if path.suffix == ".parquet":
        value = (pq.read_metadata(path).metadata or {}).get(_PARQUET_KEY)
        return value.decode("utf-8") if value is not None else None
    if path.suffix in _GDAL_DRIVERS:
        if path.suffix == ".gpkg":
            _require_closed_geopackage(path)
        with _gdal_file(path) as dataset:
            value = dataset.GetMetadataItem(METADATA_KEY)
        if value is not None and path.suffix == ".gpkg":
            with closing(_sqlite_readonly(path)) as database:
                _gpkg_marker_id(database)
        return value
    raise ValueError(f"Geen ondersteund geobestand: {path}")


def _compare_pixels(source: gdal.Band, target: gdal.Band, path: Path) -> None:
    if (source.XSize, source.YSize, source.DataType) != (
        target.XSize,
        target.YSize,
        target.DataType,
    ):
        raise ValueError(f"Rasterafmetingen of datatype gewijzigd: {path}")
    width, height = source.GetBlockSize()
    for y in range(0, source.YSize, height):
        for x in range(0, source.XSize, width):
            window = (x, y, min(width, source.XSize - x), min(height, source.YSize - y))
            if source.ReadRaster(*window) != target.ReadRaster(*window):
                raise ValueError(
                    f"Rasterwaarden of maskers gewijzigd: {path}, {window}"
                )


def _color_table(band: gdal.Band) -> tuple | None:
    colors = band.GetRasterColorTable()
    if colors is None:
        return None
    return (
        colors.GetPaletteInterpretation(),
        tuple(colors.GetColorEntry(index) for index in range(colors.GetCount())),
    )


def _compare_rasters(original: gdal.Dataset, target: Path) -> None:
    _validate_cog_file(target, original)
    with _gdal_file(target) as copy:
        if original.RasterCount != copy.RasterCount:
            raise ValueError(f"Bandenaantal gewijzigd: {target}")
        metadata = copy.GetMetadata()
        metadata.pop(METADATA_KEY, None)
        original_layout = original.GetMetadata("IMAGE_STRUCTURE")
        copy_layout = copy.GetMetadata("IMAGE_STRUCTURE")
        # GDAL omits the resampling operation label when it copies overviews.
        original_layout.pop("OVERVIEW_RESAMPLING", None)
        copy_layout.pop("OVERVIEW_RESAMPLING", None)
        if original.GetMetadata() != metadata or original_layout != copy_layout:
            raise ValueError(f"Rastermetadata of compressie gewijzigd: {target}")
        for index in range(1, original.RasterCount + 1):
            source_band = original.GetRasterBand(index)
            target_band = copy.GetRasterBand(index)
            if (
                source_band.GetOverviewCount() != target_band.GetOverviewCount()
                or source_band.GetMaskFlags() != target_band.GetMaskFlags()
                or source_band.GetColorInterpretation()
                != target_band.GetColorInterpretation()
                or source_band.GetMetadata() != target_band.GetMetadata()
                or _color_table(source_band) != _color_table(target_band)
            ):
                raise ValueError(f"Rasterband of weergave gewijzigd: {target}")
            _compare_pixels(source_band, target_band, target)
            _compare_pixels(
                source_band.GetMaskBand(), target_band.GetMaskBand(), target
            )
            for level in range(source_band.GetOverviewCount()):
                source_overview = source_band.GetOverview(level)
                target_overview = target_band.GetOverview(level)
                _compare_pixels(source_overview, target_overview, target)
                _compare_pixels(
                    source_overview.GetMaskBand(), target_overview.GetMaskBand(), target
                )
            rat = source_band.GetDefaultRAT()
            if rat is None:
                raise ValueError(f"Ingebedde rasterattribuuttabel ontbreekt: {target}")
            validate_raster_attribute_table(target, rat, embedded=True)


def _write_tiff(source: Path, target: Path, payload: str) -> None:
    if any(
        source.with_name(source.name + suffix).exists() for suffix in (".msk", ".ovr")
    ):
        raise ValueError(f"COG heeft een extern masker of externe overviews: {source}")
    with _gdal_file(source) as dataset:
        if (
            dataset.RasterCount != 1
            or dataset.GetMetadataItem("LAYOUT", "IMAGE_STRUCTURE") != "COG"
        ):
            raise ValueError(f"Verwacht een COG met één band: {source}")
        options = [*COG_CREATION_OPTIONS, "OVERVIEWS=FORCE_USE_EXISTING"]
        if dataset.GetMetadataItem("PREDICTOR", "IMAGE_STRUCTURE") == "3":
            options.extend(
                ("PREDICTOR=FLOATING_POINT", "OVERVIEW_PREDICTOR=FLOATING_POINT")
            )
        with gdal.config_option("GTIFF_WRITE_RAT_TO_PAM", "NO"):
            result = gdal.Translate(
                str(target),
                dataset,
                format="COG",
                creationOptions=options,
                metadataOptions=[f"{METADATA_KEY}={payload}"],
            )
            result.Close()
        _compare_rasters(dataset, target)


def _require_closed_geopackage(path: Path) -> None:
    if any(
        path.with_name(path.name + suffix).exists()
        for suffix in ("-wal", "-shm", "-journal")
    ):
        raise ValueError(
            f"Sluit de GeoPackage voordat het bestand wordt gebruikt: {path}"
        )


def _sqlite_readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


def _data_schema(database: sqlite3.Connection) -> list[tuple]:
    return database.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master "
        "WHERE tbl_name NOT IN ('gpkg_metadata', 'gpkg_metadata_reference', 'gpkg_extensions') "
        "ORDER BY type, name"
    ).fetchall()


def _gpkg_rows(database: sqlite3.Connection, table: str) -> list[tuple]:
    if not database.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone():
        return []
    return database.execute(f"SELECT * FROM {table}").fetchall()


def _gpkg_marker_id(database: sqlite3.Connection) -> int:
    rows = database.execute(
        "SELECT m.id FROM gpkg_metadata m JOIN gpkg_metadata_reference r "
        "ON r.md_file_id = m.id WHERE r.reference_scope = 'geopackage' "
        "AND r.table_name IS NULL AND m.md_standard_uri = 'http://gdal.org' "
        "AND m.mime_type = 'text/xml' AND instr(m.metadata, ?) > 0",
        (f'key="{METADATA_KEY}"',),
    ).fetchall()
    if len(rows) != 1:
        raise ValueError("Geen eenduidige GeoPackage-datasetmetadata.")
    return rows[0][0]


def _restore_gpkg_reference_timestamps(source: Path, target: Path) -> None:
    # GDAL can refresh timestamps of existing dataset and layer references when
    # adding the marker. Restore only timestamps on the same reference rows.
    with closing(_sqlite_readonly(source)) as original:
        if not _gpkg_rows(original, "gpkg_metadata_reference"):
            return
        references = original.execute(
            "SELECT timestamp, rowid, reference_scope, table_name, column_name, "
            "row_id_value, md_file_id, md_parent_id FROM gpkg_metadata_reference"
        ).fetchall()
    with closing(sqlite3.connect(target)) as copy, copy:
        copy.executemany(
            "UPDATE gpkg_metadata_reference SET timestamp = ? "
            "WHERE rowid = ? AND reference_scope IS ? AND table_name IS ? "
            "AND column_name IS ? AND row_id_value IS ? AND md_file_id IS ? "
            "AND md_parent_id IS ? AND timestamp IS NOT ?1",
            references,
        )


def _existing_gpkg_metadata(
    database: sqlite3.Connection, marker_id: int
) -> tuple[list[tuple], ...]:
    extensions = [
        row
        for row in _gpkg_rows(database, "gpkg_extensions")
        if row[2] != "gpkg_metadata"
    ]
    records = _gpkg_rows(database, "gpkg_metadata")
    references = _gpkg_rows(database, "gpkg_metadata_reference")
    kept_records = []
    for record_id, scope, standard, mime, content in records:
        if standard == "http://gdal.org" and mime == "text/xml":
            xml = ElementTree.fromstring(content)
            if record_id == marker_id:
                for domain in xml.findall("Metadata"):
                    node = domain.find(f"MDI[@key='{METADATA_KEY}']")
                    if node is not None and not domain.get("domain"):
                        domain.remove(node)
                        if len(domain) == 0:
                            xml.remove(domain)
                if len(xml) == 0:
                    continue
            content = ElementTree.canonicalize(
                ElementTree.tostring(xml, encoding="unicode"), strip_text=True
            )
        kept_records.append((record_id, scope, standard, mime, content))
    kept_ids = {row[0] for row in kept_records}
    kept_references = [row for row in references if row[5] in kept_ids]
    return extensions, kept_records, kept_references


def _compare_geopackages(source: Path, target: Path) -> None:
    with (
        closing(_sqlite_readonly(source)) as original,
        closing(_sqlite_readonly(target)) as copy,
    ):
        schema = _data_schema(original)
        if schema != _data_schema(copy):
            raise ValueError(f"GeoPackage-schema gewijzigd: {target}")
        for kind, name, _, _ in schema:
            if kind != "table":
                continue
            quoted_name = '"' + name.replace('"', '""') + '"'
            query = f"SELECT * FROM {quoted_name}"
            first = original.execute(query)
            second = copy.execute(query)
            while rows := first.fetchmany(1024):
                if rows != second.fetchmany(1024):
                    raise ValueError(f"GeoPackage-inhoud gewijzigd in {name}: {target}")
            if second.fetchone() is not None:
                raise ValueError(f"GeoPackage-inhoud toegevoegd in {name}: {target}")
        marker_id = _gpkg_marker_id(copy)
        if _existing_gpkg_metadata(original, marker_id) != _existing_gpkg_metadata(
            copy, marker_id
        ):
            raise ValueError(f"Bestaande GeoPackage-metadata gewijzigd: {target}")


def _write_gpkg(source: Path, target: Path, payload: str) -> None:
    _require_closed_geopackage(source)
    copyfile(source, target)
    with _gdal_file(target, update=True) as copy:
        if copy.SetMetadataItem(METADATA_KEY, payload) != gdal.CE_None:
            raise ValueError(f"Opslaan van GeoPackage-metadata mislukt: {target}")
    _restore_gpkg_reference_timestamps(source, target)
    _require_closed_geopackage(target)
    validate_geopackage(target)
    _compare_geopackages(source, target)


def _write_parquet(source: Path, target: Path, payload: str) -> None:
    with pq.ParquetFile(source) as original:
        _validate_geoparquet(source, expected_feature_count=original.metadata.num_rows)
        schema = original.schema_arrow
        metadata = dict(original.metadata.metadata or {})
        metadata.pop(b"ARROW:schema", None)
        metadata[_PARQUET_KEY] = payload.encode("utf-8")
        with pq.ParquetWriter(
            target,
            schema.with_metadata(metadata),
            compression="zstd",
            write_statistics=True,
        ) as writer:
            for index in range(original.num_row_groups):
                rows = original.read_row_group(index)
                writer.write_table(rows, row_group_size=max(rows.num_rows, 1))
        _validate_geoparquet(target, expected_feature_count=original.metadata.num_rows)
        _compare_parquet(original, target, metadata)


def _compare_parquet(
    original: pq.ParquetFile, target: Path, metadata: dict[bytes, bytes]
) -> None:
    with pq.ParquetFile(target) as copy:
        if not original.schema_arrow.equals(copy.schema_arrow, check_metadata=False):
            raise ValueError(f"GeoParquet-schema gewijzigd: {target}")
        actual = dict(copy.metadata.metadata or {})
        actual.pop(b"ARROW:schema", None)
        if actual != metadata:
            raise ValueError(f"GeoParquet-metadata gewijzigd: {target}")
        for index in range(original.num_row_groups):
            source_group = original.metadata.row_group(index)
            target_group = copy.metadata.row_group(index)
            if source_group.num_rows != target_group.num_rows:
                raise ValueError(f"GeoParquet-rijgroep gewijzigd: {target}")
            for column in range(source_group.num_columns):
                before = source_group.column(column)
                after = target_group.column(column)
                if (
                    before.compression != after.compression
                    or before.statistics != after.statistics
                ):
                    raise ValueError(
                        f"GeoParquet-compressie of statistieken gewijzigd: {target}"
                    )
            before_rows = original.iter_batches(row_groups=[index])
            after_rows = copy.iter_batches(row_groups=[index])
            for before_batch, after_batch in zip(before_rows, after_rows, strict=True):
                # Arrow's logical equality considers NaN unequal to itself.
                if not before_batch.serialize().equals(after_batch.serialize()):
                    raise ValueError(
                        f"GeoParquet-geometrie of attributen gewijzigd: {target}"
                    )


def write_record(source: Path, target: Path, payload: str) -> None:
    """Maak een geobestand met één extra metadatarecord en controleer de inhoud."""
    if source.suffix == ".tif":
        _write_tiff(source, target, payload)
    elif source.suffix == ".gpkg":
        _write_gpkg(source, target, payload)
    elif source.suffix == ".parquet":
        _write_parquet(source, target, payload)
    else:
        raise ValueError(f"Geen ondersteund geobestand: {source}")
