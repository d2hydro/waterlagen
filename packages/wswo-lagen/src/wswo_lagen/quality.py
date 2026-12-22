"""Vastgelegde kwaliteitsmetingen en de controle vóór vrijgave."""

import json
from collections.abc import Callable, Mapping
from fractions import Fraction
from math import ceil, isfinite, ulp
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

import pyogrio
from pydantic import BaseModel, Field

from waterlagen._downloads import validate_geopackage
from waterlagen._filesystem import replace_file, sha256_file, write_json
from waterlagen._geopandas import read_file
from waterlagen.administratieve_gebieden import CBS_BUURTCODE_COLUMN
from waterlagen._production import ProductionRun
from waterlagen._run_lock import production_lock
from waterlagen._run_logging import run_log
from waterlagen.logger import get_logger
from waterlagen.official_releases import Sha256

logger = get_logger(__name__)

ABSOLUTE_TOLERANCE = 1e-9
RELATIVE_TOLERANCE = 1e-9


class QualityFinding(BaseModel):
    severity: Literal["warning", "block"]
    code: str
    message: str


class CellCounts(BaseModel):
    cells: int = Field(ge=0)
    nodata_cells: int = Field(ge=0)
    nodata_denominator_cells: int = Field(ge=0)
    nodata_percentage: float | None
    area_m2: float = Field(ge=0)
    nodata_area_m2: float = Field(ge=0)


class RasterQuality(BaseModel):
    kind: Literal["raster"] = "raster"
    cell_area_m2: float = Field(gt=0)
    total: CellCounts
    inside_landgebied: CellCounts
    outside_landgebied: CellCounts
    open_water: CellCounts | None = None
    other_land: CellCounts | None = None
    same_dem_coverage: bool | None = None


class MethodQuality(BaseModel):
    reference: float | None
    result: float | None
    comparable_reference: float | None
    shortage: float | None
    excess: float | None
    difference: float | None
    shortage_percentage: float | None
    excess_percentage: float | None
    difference_percentage: float | None
    different_neighbourhoods: int = Field(ge=0)
    unknown_reference_neighbourhoods: int = Field(ge=0)
    unusable_neighbourhoods: int = Field(ge=0)


class CBSQuality(BaseModel):
    kind: Literal["cbs"] = "cbs"
    year: int = Field(ge=1, le=9999, strict=True)
    neighbourhoods: int = Field(gt=0)
    absolute_tolerance: float = Field(gt=0)
    relative_tolerance: float = Field(gt=0)
    methods: dict[str, MethodQuality]


Measurement = Annotated[RasterQuality | CBSQuality, Field(discriminator="kind")]


class QualityReport(BaseModel):
    schema_version: Literal[1] = 1
    dataset: Literal["functioneel_landgebruik", "dem", "inwoners", "autos"]
    scope: str
    run_id: str
    products: dict[str, Sha256]
    inputs: dict[str, Sha256]
    control_sha256: Sha256
    layers: dict[str, int]
    measurement: Measurement
    findings: list[QualityFinding]


def _required_products(report: QualityReport) -> set[str]:
    if report.dataset == "dem":
        return {"dem.tif", "dem_float.tif"}
    extension = "tif" if report.dataset == "functioneel_landgebruik" else "gpkg"
    return {f"{report.dataset}.{extension}"}


def _layer_counts(path: Path) -> dict[str, int]:
    validate_geopackage(path)
    return {
        layer: int(
            pyogrio.read_info(path, layer=layer, force_feature_count=True)["features"]
        )
        for layer, geometry in pyogrio.list_layers(path)
        if geometry is not None
    }


def save_quality_control(
    run: ProductionRun,
    products: Mapping[str, Path],
    inputs: Mapping[str, Path],
    measure: Callable[[Path], tuple[Measurement, list[QualityFinding]]],
) -> None:
    """Meet de uitvoer en schrijf het kwaliteitsrapport pas na de kaartcontrole."""
    with production_lock(run.path), run_log(run.path):
        on_disk = json.loads((run.path / "run.json").read_bytes())
        if on_disk.get("status") != "complete" or on_disk.get(
            "updated"
        ) != run.metadata.get("updated"):
            logger.warning(
                "Run is sinds de productie gewijzigd. Kwaliteitscontrole overgeslagen: %s",
                run.path,
            )
            return
        _measure_completed_run(run, products, inputs, measure)


def _measure_completed_run(
    run: ProductionRun,
    products: Mapping[str, Path],
    inputs: Mapping[str, Path],
    measure: Callable[[Path], tuple[Measurement, list[QualityFinding]]],
) -> None:
    meta = run.metadata
    meta["quality_control"] = {"status": "running"}
    run._save()
    try:
        product_hashes = {name: sha256_file(path) for name, path in products.items()}
        input_hashes = {name: sha256_file(path) for name, path in inputs.items()}
        for name, checksum in product_hashes.items():
            pinned = meta.get("output_hashes", {}).get(name)
            if pinned is not None and checksum != pinned:
                raise ValueError(f"Vastgelegd eindbestand wijkt af: {name}")
        source_hashes = {
            Path(path).resolve(): meta["source_files"][group][name]["reference"][
                "sha256"
            ]
            for group, records in meta.get("source_file_paths", {}).items()
            for name, path in records.items()
            if meta["source_files"][group][name]["reference"] is not None
        }
        for name, path in inputs.items():
            pinned = source_hashes.get(path.resolve())
            if pinned is not None and input_hashes[name] != pinned:
                raise ValueError(
                    f"Vastgelegde invoer voor kwaliteitscontrole wijkt af: {name}"
                )
        with TemporaryDirectory(dir=run.path, prefix=".qc-") as directory:
            control = Path(directory) / "controle.gpkg"
            measurement, findings = measure(control)
            report = QualityReport.model_validate(
                dict(
                    dataset=meta["dataset"],
                    scope=meta["scope"],
                    run_id=meta["run_id"],
                    products=product_hashes,
                    inputs=input_hashes,
                    control_sha256=sha256_file(control),
                    layers=_layer_counts(control),
                    measurement=measurement,
                    findings=findings,
                )
            )
            _verify_measurement(
                report, control, cbs_year=meta.get("parameters", {}).get("cbs_year")
            )
            report_path = control.with_name("kwaliteit.json")
            write_json(report_path, report.model_dump(mode="json"))
            if any(
                sha256_file(path) != digests[name]
                for paths, digests in (
                    (products, product_hashes),
                    (inputs, input_hashes),
                )
                for name, path in paths.items()
            ):
                raise ValueError(
                    "Invoer of uitvoer is tijdens de kwaliteitscontrole gewijzigd"
                )
            replace_file(control, run.path / control.name)
            replace_file(report_path, run.path / report_path.name)
        meta["quality_control"] = {
            "status": "complete",
            "report_sha256": sha256_file(run.path / "kwaliteit.json"),
        }
        for finding in findings:
            log = logger.warning if finding.severity == "warning" else logger.error
            log("%s: %s", finding.code, finding.message)
    except Exception as error:  # noqa: BLE001 - bevindingen mogen een voltooide productie niet ongeldig maken
        meta["quality_control"] = {"status": "failed", "error": str(error)}
        logger.exception("Kwaliteitscontrole niet voltooid voor %s", run.path)
    run._save()


def verify_quality_for_publication(run_directory: Path) -> QualityReport:
    """Lees een geldig kwaliteitsrapport bij precies de gecontroleerde eindbestanden."""
    try:
        report_path = run_directory / "kwaliteit.json"
        report = QualityReport.model_validate_json(report_path.read_bytes())
        meta = json.loads((run_directory / "run.json").read_bytes())
        control = run_directory / "controle.gpkg"
        if any(
            getattr(report, key) != meta.get(key)
            for key in ("run_id", "dataset", "scope")
        ):
            raise ValueError("Kwaliteitsrapport hoort bij een andere productie")
        quality_status = meta.get("quality_control", {})
        if quality_status.get("status") != "complete":
            raise ValueError("Kwaliteitscontrole was niet voltooid")
        if quality_status.get("report_sha256") != sha256_file(report_path):
            raise ValueError("Kwaliteitsrapport wijkt af van het vastgelegde rapport")
        required = _required_products(report)
        if meta.get("parameters", {}).get("write_geoparquet"):
            required.add(report.dataset + ".parquet")
        if missing := required - report.products.keys():
            raise ValueError(
                "Gecontroleerde eindbestanden ontbreken: " + ", ".join(sorted(missing))
            )
        for name, checksum in report.products.items():
            if Path(name).name != name:
                raise ValueError(
                    f"Ongeldige naam van gecontroleerd eindbestand: {name}"
                )
            actual = sha256_file(run_directory / name)
            if actual != checksum:
                raise ValueError(
                    f"Gecontroleerde eindbestanden wijken af voor {name}. "
                    f"SHA-256 verwacht {checksum}, gemeten {actual}."
                )
        if report.control_sha256 != sha256_file(
            control
        ) or report.layers != _layer_counts(control):
            raise ValueError("Ruimtelijke controle wijkt af")
        _verify_measurement(
            report, control, cbs_year=meta.get("parameters", {}).get("cbs_year")
        )
        if blockers := [
            item.message for item in report.findings if item.severity == "block"
        ]:
            raise ValueError("; ".join(blockers))
    except (FileNotFoundError, OSError, ValueError) as error:
        raise ValueError(f"Kwaliteitscontrole blokkeert publicatie: {error}") from error
    return report


def cbs_percentage(value: float | None, reference: float | None) -> float | None:
    """Geef het percentage als waarde en noemer beschikbaar zijn."""
    return 100 * value / reference if value is not None and reference else None


_CBS_METHODS = {
    "inwoners": {"inwoners_obv_woonvbo", "inwoners_obv_huishoudens"},
    "autos": {"personenautos"},
}


def _sum_rounding(count: int, *values: float) -> Fraction:
    # De foutmarge groeit mee met de diepte van paarsgewijs sommeren en laat
    # ruimte voor de rekenstappen vóór en na het sommeren.
    operations = min(count, 8 * count.bit_length())
    return Fraction(max(ulp(value) for value in values)) * operations


def _validate_cbs_totals(report: QualityReport, measurement: CBSQuality) -> None:
    methods = _CBS_METHODS.get(report.dataset)
    if (
        methods is None
        or measurement.methods.keys() != methods
        or report.layers.get("cbs_buurtcontrole")
        != measurement.neighbourhoods * len(methods)
    ):
        raise ValueError("Volledige CBS-buurtcontrole ontbreekt")
    references = {
        (method.reference, method.unknown_reference_neighbourhoods)
        for method in measurement.methods.values()
    }
    if len(references) != 1:
        raise ValueError(
            "De methodes gebruiken verschillende oorspronkelijke CBS-referenties"
        )
    for name, method in measurement.methods.items():
        comparable_count = measurement.neighbourhoods - method.unusable_neighbourhoods
        if (
            method.unknown_reference_neighbourhoods > method.unusable_neighbourhoods
            or method.different_neighbourhoods > comparable_count
        ):
            raise ValueError(f"{name}: aantallen CBS-buurten wijken af.")
        if (method.reference is None) != (
            method.unknown_reference_neighbourhoods == measurement.neighbourhoods
        ) or any(
            value is not None and (not isfinite(value) or value < 0)
            for value in (method.reference, method.result)
        ):
            raise ValueError(
                f"{name}: het CBS-referentietotaal of berekende totaal is ongeldig."
            )
        reference = method.comparable_reference
        shortage, excess, difference = method.shortage, method.excess, method.difference
        if comparable_count == 0:
            if any(
                value is not None for value in (reference, shortage, excess, difference)
            ):
                raise ValueError(
                    f"{name}: verschilcijfers vereisen minstens één vergelijkbare CBS-buurt."
                )
        else:
            if (
                reference is None
                or shortage is None
                or excess is None
                or difference is None
                or method.reference is None
                or method.result is None
                or not all(
                    isfinite(value)
                    for value in (shortage, excess, difference, reference)
                )
                or reference < 0
                or shortage < 0
                or excess < 0
            ):
                raise ValueError(
                    f"{name}: verschilcijfers ontbreken of zijn ongeldig voor vergelijkbare CBS-buurten."
                )
            rounding = _sum_rounding(comparable_count, difference, shortage, excess)
            net = Fraction(excess) - Fraction(shortage)
            if abs(Fraction(difference) - net) > rounding:
                raise ValueError(
                    f"{name}: CBS-tekort, overschot en netto verschil wijken af."
                )
            total_rounding = max(
                rounding,
                _sum_rounding(
                    measurement.neighbourhoods,
                    method.reference,
                    method.result,
                    reference,
                ),
            )
            original_reference = Fraction(method.reference)
            original_result = Fraction(method.result)
            comparable_reference = Fraction(reference)
            comparable_result = comparable_reference + Fraction(difference)
            reference_rounding = _sum_rounding(
                measurement.neighbourhoods, method.reference, reference
            )
            shortage_rounding = _sum_rounding(comparable_count, shortage, reference)
            excess_rounding = _sum_rounding(
                measurement.neighbourhoods, excess, method.result
            )
            if (
                (method.reference == 0 and reference > 0)
                or comparable_reference - original_reference > reference_rounding
                or (reference == 0 and shortage > 0)
                or Fraction(shortage) - comparable_reference > shortage_rounding
                or (method.result == 0 and excess > 0)
                or Fraction(excess) - original_result > excess_rounding
                or (
                    method.unusable_neighbourhoods
                    == method.unknown_reference_neighbourhoods
                    and original_reference - comparable_reference > reference_rounding
                )
                or comparable_result - original_result > total_rounding
                or (
                    comparable_count == measurement.neighbourhoods
                    and abs(comparable_result - original_result) > total_rounding
                )
            ):
                raise ValueError(
                    f"{name}: vergelijkbare waarden wijken af van de CBS-totalen."
                )
            if not _valid_cbs_deviation_count(
                comparable_count,
                method.different_neighbourhoods,
                reference,
                shortage,
                excess,
                difference,
            ):
                raise ValueError(f"{name}: aantal afwijkende CBS-buurten wijkt af.")
        if (
            method.shortage_percentage != cbs_percentage(shortage, reference)
            or method.excess_percentage != cbs_percentage(excess, reference)
            or method.difference_percentage != cbs_percentage(difference, reference)
        ):
            raise ValueError(
                f"{name}: CBS-percentages wijken af van de vergelijkbare referentie."
            )
    if (
        measurement.absolute_tolerance != ABSOLUTE_TOLERANCE
        or measurement.relative_tolerance != RELATIVE_TOLERANCE
    ):
        raise ValueError("De toleranties van de CBS-kwaliteitscontrole wijken af")


def _valid_cbs_deviation_count(
    comparable_count: int,
    different_count: int,
    reference: float,
    shortage: float,
    excess: float,
    difference: float,
) -> bool:
    if comparable_count == 1:
        tolerance = ABSOLUTE_TOLERANCE + RELATIVE_TOLERANCE * reference
        return (
            shortage == max(0, -difference)
            and excess == max(0, difference)
            and different_count == int(abs(difference) > tolerance)
        )

    if shortage == excess == 0:
        return different_count == 0

    absolute = Fraction(ABSOLUTE_TOLERANCE)
    relative = Fraction(RELATIVE_TOLERANCE)
    zero = Fraction(0)
    # Een tekort s vereist een referentie van minstens s. Trek s van die
    # referentie af en verlaag het te toetsen tekort met s × relatieve tolerantie.
    # De resterende relatieve tolerantie is één gezamenlijk budget voor beide tekens.
    shortage_weight = (1 - relative) * Fraction(shortage)
    excess_weight = Fraction(excess)
    relative_budget = relative * max(zero, Fraction(reference) - Fraction(shortage))
    shortage_rounding = _sum_rounding(comparable_count, shortage)
    excess_rounding = _sum_rounding(comparable_count, excess)
    reference_rounding = _sum_rounding(comparable_count, reference)
    budget_rounding = relative * (shortage_rounding + 2 * reference_rounding)
    shortage_lower = max(zero, shortage_weight - shortage_rounding)
    excess_lower = max(zero, excess_weight - excess_rounding)
    shortage_upper = shortage_weight + shortage_rounding
    excess_upper = excess_weight + excess_rounding

    if different_count == 0:
        # Rond het breekpunt waar tekortbuurten genoeg absolute tolerantie
        # krijgen, is het ontbrekende relatieve budget het kleinst.
        minimum_shortage = int(shortage > 0)
        maximum_shortage = comparable_count - int(excess > 0)
        breakpoint = shortage_lower // absolute
        for candidate in (breakpoint, breakpoint + 1):
            count = max(minimum_shortage, min(maximum_shortage, candidate))
            needed = max(zero, shortage_lower - count * absolute) + max(
                zero, excess_lower - (comparable_count - count) * absolute
            )
            if needed <= relative_budget + budget_rounding:
                return True
        return False

    quiet_count = comparable_count - different_count
    if not quiet_count and (
        shortage_upper + excess_upper
        <= different_count * absolute + max(zero, relative_budget - budget_rounding)
    ):
        return False

    # Als maar één teken afwijkingen heeft, moet het andere teken passen in
    # de resterende buurten. Zijn die er niet, dan moet het andere teken nul zijn.
    quiet_capacity = quiet_count * absolute + relative_budget + budget_rounding
    for gross, upper, other_gross, other_lower in (
        (shortage, shortage_upper, excess, excess_lower),
        (excess, excess_upper, shortage, shortage_lower),
    ):
        if (
            gross > ABSOLUTE_TOLERANCE
            and upper > different_count * absolute
            and (other_lower <= quiet_capacity if quiet_count else other_gross == 0)
        ):
            return True

    # Beide tekens hebben ten minste één afwijking. Elk teken kan maar zoveel
    # buurten hebben als er strikt binnen zijn budget voor absolute tolerantie passen.
    if different_count < 2 or min(shortage, excess) <= ABSOLUTE_TOLERANCE:
        return False
    max_shortage = ceil(shortage_upper / absolute) - 1
    max_excess = ceil(excess_upper / absolute) - 1
    return (
        min(max_shortage, max_excess) > 0
        and max_shortage + max_excess >= different_count
    )


def validate_quality_totals(report: QualityReport) -> None:
    """Controleer de samenhang van tellingen, oppervlakten en percentages zonder GIS-bestanden."""
    measurement = report.measurement
    if isinstance(measurement, RasterQuality):
        if (
            report.dataset not in ("functioneel_landgebruik", "dem")
            or "raster_nodata" not in report.layers
        ):
            raise ValueError("Ruimtelijke rastercontrole ontbreekt")
        zones: tuple[CellCounts, ...] = (
            measurement.inside_landgebied,
            measurement.outside_landgebied,
        )
        if report.dataset == "dem":
            if (
                measurement.open_water is None
                or measurement.other_land is None
                or not measurement.same_dem_coverage
            ):
                raise ValueError(
                    "Uitsplitsing van HydroDEM-dekking ontbreekt of wijkt af"
                )
            inside = (measurement.open_water, measurement.other_land)
            if any(
                sum(getattr(zone, key) for zone in inside)
                != getattr(measurement.inside_landgebied, key)
                for key in ("cells", "nodata_cells")
            ):
                raise ValueError("Watertelling komt niet overeen met het landgebied")
            zones = (*zones, *inside)
        elif any(
            value is not None
            for value in (
                measurement.open_water,
                measurement.other_land,
                measurement.same_dem_coverage,
            )
        ):
            raise ValueError(
                "Uitsplitsing van HydroDEM-dekking hoort bij een HydroDEM-productie"
            )
        if any(
            sum(getattr(zone, key) for zone in zones[:2])
            != getattr(measurement.total, key)
            for key in ("cells", "nodata_cells")
        ):
            raise ValueError("Cel- of NoData-totalen wijken af")
        gap_count = report.layers["raster_nodata"]
        if (
            measurement.total.cells == 0
            or gap_count < 0
            or bool(measurement.total.nodata_cells) != bool(gap_count)
        ):
            raise ValueError("NoData-locaties ontbreken of wijken af")
        for zone in (*zones, measurement.total):
            if zone != cell_counts(
                zone.cells, zone.nodata_cells, measurement.cell_area_m2
            ):
                raise ValueError("Celnoemer, percentages of oppervlakten wijken af")
        warned = any(
            item.code == "nodata_binnen_landgebied" for item in report.findings
        )
        if warned != bool(measurement.inside_landgebied.nodata_cells):
            raise ValueError("Waarschuwing voor NoData binnen landgebied wijkt af")
    else:
        _validate_cbs_totals(report, measurement)


def _verify_measurement(
    report: QualityReport, control: Path, *, cbs_year: int | None
) -> None:
    validate_quality_totals(report)
    measurement = report.measurement
    if isinstance(measurement, RasterQuality):
        polygons = read_file(
            control,
            layer="raster_nodata",
            columns=["zone", "cellen"],
            ignore_geometry=True,
        )
        counts = polygons.groupby("zone")["cellen"].sum().to_dict()
        expected = {"buiten_landgebied": measurement.outside_landgebied.nodata_cells}
        if measurement.open_water is not None and measurement.other_land is not None:
            expected.update(
                open_water=measurement.open_water.nodata_cells,
                overig_land=measurement.other_land.nodata_cells,
            )
        else:
            expected["binnen_landgebied"] = measurement.inside_landgebied.nodata_cells
        if (
            counts != {zone: count for zone, count in expected.items() if count}
            or not polygons["cellen"].gt(0).all()
        ):
            raise ValueError(
                "Ruimtelijke rastercontrole telt andere NoData-cellen dan het rapport"
            )
    else:
        from wswo_lagen.cbs_quality import (
            CBS_YEAR,
            summarize_method,
        )

        table = read_file(control, layer="cbs_buurtcontrole", ignore_geometry=True)
        if (
            table.duplicated([CBS_BUURTCODE_COLUMN, "methode"]).any()
            or table[CBS_BUURTCODE_COLUMN].nunique() != measurement.neighbourhoods
            or set(table["methode"]) != measurement.methods.keys()
            or (cbs_year is not None and type(cbs_year) is not int)
            or measurement.year != (CBS_YEAR if cbs_year is None else cbs_year)
        ):
            raise ValueError(
                "De CBS-buurtcodes, methodes of referentiejaargang wijken af"
            )
        for method, rows in table.groupby("methode"):
            expected = rows["berekende_som"] - rows["referentie"]
            observed = rows["verschil"]
            if not (observed.eq(expected) | (observed.isna() & expected.isna())).all():
                raise ValueError(f"Verschillen per CBS-buurt wijken af voor {method}")
            if summarize_method(rows) != measurement.methods[method]:
                raise ValueError(
                    f"Ruimtelijke controle telt andere CBS-waarden voor {method}"
                )
        if table["reden"].eq("onverklaard").any() and not any(
            item.severity == "block" and item.code == "onverklaard"
            for item in report.findings
        ):
            raise ValueError("Onverklaarde CBS-afwijkingen ontbreken in de bevindingen")


def cell_counts(cells: int, nodata: int, cell_area_m2: float) -> CellCounts:
    """Bereken de dekkingsmeting met het aantal cellen in deze zone als noemer."""
    if not 0 <= nodata <= cells:
        raise ValueError("NoData-telling wijkt af van het aantal rastercellen")
    return CellCounts(
        cells=cells,
        nodata_cells=nodata,
        nodata_denominator_cells=cells,
        nodata_percentage=100 * nodata / cells if cells else None,
        area_m2=cells * cell_area_m2,
        nodata_area_m2=nodata * cell_area_m2,
    )
