"""Check the selected fixed AHN product before saving a DEM script."""

import json
from dataclasses import dataclass
from pathlib import Path
from secrets import token_urlsafe

from waterlagen._sources import SourcePreparation
from waterlagen.ahn import dekking
from waterlagen.ahn.dekkingsrapport import CoverageReport, read_report, required_digest
from waterlagen.areas import (
    ProductionArea,
    area_from_bounds,
    area_from_file,
    resolve_area,
)
from waterlagen.datastore import DataStore

from .waterlagen import RunSettings, _scope


@dataclass(frozen=True)
class CoverageContext:
    area: ProductionArea
    cache: Path
    run: Path
    parameters: dict[str, object]
    product: dekking.Product
    offline: bool

    @property
    def key(self) -> str:
        return json.dumps(
            [
                str(self.cache),
                str(self.run),
                self.parameters,
                self.product,
                self.offline,
            ],
            sort_keys=True,
        )

    def required(self) -> tuple[dict[str, str], bool]:
        """Use the measured search area of a matching failed run, when known."""
        from wswo_lagen.dem.workflow import pending_coverage

        pending = pending_coverage(self.run, self.parameters)
        if pending and pending["observed"]["product"] == self.product:
            return pending["required"], True
        return dekking.sheets_for_area(
            self.area.geometry, self.area.crs, self.product
        ), False


def _context(options: RunSettings, version: dekking.AHNVersion) -> CoverageContext:
    from wswo_lagen.dem import DemConfig
    from wswo_lagen.dem.workflow import dem_parameters

    store = DataStore()
    flag, *values = options.area_arguments
    if flag == "--bounds":
        area = area_from_bounds(values)
    elif flag == "--area-file":
        area = area_from_file(Path(values[0]), layer=values[2])
    else:
        area = resolve_area(values[0], store, SourcePreparation(offline=True))
    extras = {
        item.flag: item.value
        for item in options.extra_options
        if item.layer == "dem" and item.value not in (None, "")
    }
    config = DemConfig(
        **{
            name: float(extras[name.replace("_", "-")])
            for name in DemConfig.__dataclass_fields__
            if name.replace("_", "-") in extras
        }
    )
    landuse = Path(str(extras["landuse-run"])) if "landuse-run" in extras else None
    return CoverageContext(
        area,
        store.ahn_cache().resolve(),
        (
            options.results_directory
            / "dem"
            / _scope(options.area_arguments)
            / options.run_id
        ).resolve(),
        dem_parameters(area, config, landuse, None, version),
        dekking.FIXED[version],
        options.offline,
    )


def summary(report: CoverageReport) -> dict:
    """Show the publication date, counts and named holes alongside the check."""
    state = "none"
    if report.available:
        state = "partial" if report.missing else "complete"
    return {
        "state": state,
        "checked": report.checked,
        "available": report.available,
        "total": report.total,
        "missing": sorted(report.missing.values()),
        "product": report.product,
        "complete_area": report.required_sha256 is not None,
    }


class CoveragePreview:
    """Bind the displayed result to the exact choices used to check coverage."""

    def __init__(self) -> None:
        self.results: dict[str, tuple[str, CoverageReport]] = {}

    def check(self, options: RunSettings, version: dekking.AHNVersion) -> dict:
        try:
            context = _context(options, version)
            needed, complete_area = context.required()
            error = ""
            try:
                observed = dekking.coverage(
                    context.cache,
                    context.product,
                    needed,
                    offline=context.offline,
                    force=not context.offline,
                )
            except (OSError, ValueError) as refresh_error:
                error = str(refresh_error)
                observed = dekking.SheetCoverage(
                    needed,
                    dekking.publication(context.cache, context.product),
                )
            report = CoverageReport.from_coverage(
                observed, context.area.identity, complete_area=complete_area
            )
        except (OSError, ValueError) as error:
            return {"state": "unknown", "error": str(error)}

        result_id = token_urlsafe(18)
        self.results[result_id] = context.key, report
        return {**summary(report), "error": error, "result_id": result_id}

    def selected(
        self,
        options: RunSettings,
        version: dekking.AHNVersion,
        result_id: str | None,
    ) -> CoverageReport | None:
        """Validate the displayed result or the report already linked to the script."""
        context = _context(options, version)
        from wswo_lagen.dem.workflow import has_source_mosaic

        if has_source_mosaic(context.run):
            if result_id:
                raise ValueError(
                    "Gebruik het oorspronkelijke AHN-dekkingsrapport bij dit vastgelegde mozaïek."
                )
            if options.ahn_coverage_report is None:
                return None  # Runfiles created before coverage reports were introduced.
        if result_id:
            previous = self.results.get(result_id)
            if previous is None or previous[0] != context.key:
                raise ValueError(
                    "De gebieds- of bronkeuze is veranderd. Controleer dekking opnieuw."
                )
            report = previous[1]
            needed, complete_area = context.required()
            if report.required_sha256 != (
                required_digest(needed) if complete_area else None
            ):
                raise ValueError(
                    "De benodigde bladen zijn veranderd. Controleer dekking opnieuw."
                )
        elif options.ahn_coverage_report is not None:
            report = read_report(options.ahn_coverage_report)
            if (
                report.product != context.product
                or report.area != context.area.identity
            ):
                raise ValueError(
                    "Het AHN-dekkingsrapport hoort bij een ander gebied of product."
                )
        else:
            raise ValueError("Controleer dekking voor de gekozen vaste AHN-versie.")
        if not report.available:
            raise ValueError("Er zijn geen gepubliceerde bladen voor deze AHN-keuze.")
        return report
