"""DQV-weergave van de vastgelegde raster- en CBS-metingen."""

from collections.abc import Iterator
from typing import Literal

from wswo_lagen.quality import CBSQuality, QualityReport, RasterQuality

Unit = Literal[
    "cellen", "m2", "procent", "inwoners", "personenautos", "buurten", "fractie"
]
_UNITS: dict[Unit, str] = {
    "cellen": "cellen",
    "m2": "vierkante meter",
    "procent": "procent",
    "inwoners": "inwoners",
    "personenautos": "personenauto’s",
    "buurten": "buurten",
    "fractie": "fractie",
}
_METHODS = {
    "inwoners_obv_woonvbo": "Verdeel het oorspronkelijke CBS-inwonertal over woonverblijfsobjecten.",
    "inwoners_obv_huishoudens": (
        "De verwachting gebruikt CBS-inwoners maal woonverblijfsobjecten gedeeld door "
        "CBS-huishoudens. Het verschil vergelijkt met het oorspronkelijke CBS-inwonertal."
    ),
    "personenautos": "Verdeel het oorspronkelijke CBS-autototaal over woonverblijfsobjecten.",
}
_RASTER_FIELDS: tuple[tuple[str, str, Unit], ...] = (
    ("cells", "Aantal cellen", "cellen"),
    ("nodata_cells", "Aantal NoData-cellen", "cellen"),
    ("nodata_denominator_cells", "Noemer van het NoData-percentage", "cellen"),
    ("nodata_percentage", "NoData-percentage", "procent"),
    ("area_m2", "Oppervlakte", "m2"),
    ("nodata_area_m2", "NoData-oppervlakte", "m2"),
)


def _literal(value: float | int | bool) -> dict[str, object]:
    if isinstance(value, bool):
        return {"@value": value, "@type": "xsd:boolean"}
    if isinstance(value, int):
        return {"@value": str(value), "@type": "xsd:integer"}
    return {"@value": repr(value), "@type": "xsd:double"}


def quality_measurements(
    report: QualityReport, version_uri: str
) -> list[dict[str, object]]:
    """Geef DQV-metingen met eenheden, verklaringen en ruimtelijke onderbouwing."""
    layer = (
        "raster_nodata"
        if isinstance(report.measurement, RasterQuality)
        else "cbs_buurtcontrole"
    )

    def measurement(
        name: str,
        label: str,
        value: int | float | bool | None,
        unit: Unit | None,
        explanation: str,
        *,
        inapplicable: bool = False,
        reference: float | int | None = None,
        reference_unit: Unit | None = None,
        method: str | None = None,
    ) -> dict[str, object]:
        metric: dict[str, object] = {
            "@id": f"wswo:metriek-{name}",
            "@type": "dqv:Metric",
            "skos:prefLabel": {"@value": label, "@language": "nl"},
        }
        if unit is not None:
            metric["sdmx-attribute:unitMeasure"] = _unit(unit)
        document: dict[str, object] = {
            "@id": f"{version_uri}#meting-{name}",
            "@type": "dqv:QualityMeasurement",
            "dqv:computedOn": {"@id": version_uri},
            "dqv:isMeasurementOf": metric,
            "prov:wasDerivedFrom": {"@id": version_uri + "controle.gpkg"},
            "wswo:controlLayer": layer,
            "wswo:explanation": {"@value": explanation, "@language": "nl"},
            "wswo:status": "niet-van-toepassing"
            if inapplicable
            else "onbekend"
            if value is None
            else "gemeten",
        }
        if value is not None:
            document["dqv:value"] = _literal(value)
        if reference is not None:
            document["wswo:referenceValue"] = _literal(reference)
        if reference_unit is not None:
            document["wswo:referenceUnit"] = _unit(reference_unit)
        if method:
            document["wswo:method"] = method
        return document

    data = report.measurement
    result = []
    if isinstance(data, RasterQuality):
        for zone, label in (
            ("total", "hele grid"),
            ("inside_landgebied", "binnen landgebied"),
            ("outside_landgebied", "buiten landgebied"),
            ("open_water", "open water binnen landgebied"),
            ("other_land", "overig land binnen landgebied"),
        ):
            counts = getattr(data, zone)
            for name, description, unit in _RASTER_FIELDS:
                percentage = name == "nodata_percentage"
                denominator = (
                    counts.nodata_denominator_cells if counts and percentage else None
                )
                result.append(
                    measurement(
                        f"{zone}-{name}",
                        f"{description}, {label}",
                        getattr(counts, name) if counts else None,
                        unit,
                        "Telling op het definitieve rastergrid. Open water en overig land zijn apart gemeten voor HydroDEM.",
                        inapplicable=counts is None or denominator == 0,
                        reference=denominator,
                        reference_unit="cellen" if percentage else None,
                    )
                )
        result.append(
            measurement(
                "dem-maskers-gelijk",
                "Gelijke dekking van beide hoogteformaten",
                data.same_dem_coverage,
                None,
                "De integer- en Float32-uitvoer van HydroDEM hebben hetzelfde geldigheidsmasker.",
                inapplicable=report.dataset != "dem",
            )
        )
        return result

    for method, name, label, value, unit, reference, reference_unit in _cbs_values(
        data
    ):
        percentage = unit == "procent"
        result.append(
            measurement(
                f"{method}-{name}",
                label,
                value,
                unit,
                _METHODS[method],
                inapplicable=percentage and reference == 0,
                reference=reference,
                reference_unit=reference_unit,
                method=method,
            )
        )
    return result


def _unit(unit: Unit) -> dict[str, object]:
    return {
        "@id": f"wswo:eenheid-{unit}",
        "@type": "skos:Concept",
        "skos:prefLabel": {"@value": _UNITS[unit], "@language": "nl"},
    }


def _cbs_values(
    quality: CBSQuality,
) -> Iterator[
    tuple[str, str, str, float | int | None, Unit, float | None, Unit | None]
]:
    for method, numbers in sorted(quality.methods.items()):
        count_unit: Unit = "personenautos" if method == "personenautos" else "inwoners"
        for name, label, unit in (
            ("reference", "Oorspronkelijk CBS-totaal", count_unit),
            ("result", "Berekend totaal", count_unit),
            ("comparable_reference", "Vergelijkbare CBS-referentie", count_unit),
            ("shortage", "Tekort", count_unit),
            ("excess", "Overschot", count_unit),
            ("difference", "Netto verschil", count_unit),
            ("shortage_percentage", "Tekortpercentage", "procent"),
            ("excess_percentage", "Overschotpercentage", "procent"),
            ("difference_percentage", "Netto verschilpercentage", "procent"),
            ("different_neighbourhoods", "Buurten met een afwijking", "buurten"),
            (
                "unknown_reference_neighbourhoods",
                "Buurten zonder CBS-referentie",
                "buurten",
            ),
            ("unusable_neighbourhoods", "Onvergelijkbare buurten", "buurten"),
        ):
            comparable = name in {
                "result",
                "shortage",
                "excess",
                "difference",
                "shortage_percentage",
                "excess_percentage",
                "difference_percentage",
            }
            yield (
                method,
                name,
                label,
                getattr(numbers, name),
                unit,
                numbers.comparable_reference if comparable else None,
                count_unit if comparable else None,
            )
