"""Vaste uitgiftetoelichting voor een WSWO-laag."""

import re
from html import escape

from wswo_lagen.publication_config import Dataset
from wswo_lagen.publication_editorial import render_transfer_document
from wswo_lagen.publication_provenance import PublicationInputs
from wswo_lagen.quality import CBSQuality

# Functionele samenvattingen van de vier pagina's achter documentation_uri.
# Ze zitten in de wheel zodat een uitgifte geen checkout of website hoeft te lezen.
_DESCRIPTION: dict[Dataset, str] = {
    "functioneel_landgebruik": (
        "Gebouwen, terreinen, wegen en water zijn gecombineerd in één "
        "landgebruikraster. Iedere klasse heeft een aparte code voor buitendijkse "
        "ligging. Het herkomstraster vermeldt de bron per cel."
    ),
    "dem": (
        "Voor berekeningen van overstroming op het maaiveld combineert HydroDEM "
        "een terreinmodel, standaard AHN, met één geschat vloerpeil per pand. "
        "De hoogten zijn uitgedrukt in meters ten opzichte van NAP."
    ),
    "inwoners": (
        "De kaart schat het aantal inwoners per woonverblijfsobject (woon-VBO) "
        "op basis van het CBS-buurttotaal. De laag bevat een schatting op basis "
        "van woon-VBO’s en een op basis van huishoudens."
    ),
    "autos": (
        "De kaart schat het aantal personenauto’s per woonverblijfsobject "
        "(woon-VBO) op basis van het CBS-buurttotaal."
    ),
}


def _text(value: str) -> str:
    return re.sub(r"([\\`*{}\[\]_#|!])", r"\\\1", escape(value, quote=False))


def _quantity(value: float | None) -> str:
    if value is None:
        return "onbekend"
    return f"{value:,.2f}".translate(str.maketrans(",.", ".,")).rstrip("0").rstrip(",")


def render_publication_readme(inputs: PublicationInputs) -> str:
    """Render de gecontroleerde Nederlandstalige toelichting voor het pakket."""
    if inputs.editorial is not None:
        return render_transfer_document(inputs, "README.md")
    rights = inputs.rights
    trial = inputs.production.trial is not None
    version_date = "Proefdatum" if trial else "Uitgegeven op"
    publisher = "Proefprofiel" if trial else "Uitgever"
    license_label = "Proefvoorwaarden" if trial else "Licentie"
    authors = [
        f"- {_text(credit.name)} ({', '.join(map(_text, credit.roles))})"
        for credit in rights.credits
    ]
    measurement = inputs.quality.measurement
    if isinstance(measurement, CBSQuality):
        labels = {
            "inwoners_obv_woonvbo": "Inwoners op basis van woonverblijfsobjecten",
            "inwoners_obv_huishoudens": "Inwoners op basis van huishoudens",
            "personenautos": "Personenauto’s",
        }
        neighbourhoods = _quantity(measurement.neighbourhoods)
        neighbourhood = "buurt" if measurement.neighbourhoods == 1 else "buurten"
        quality = [
            f"Gecontroleerd tegen de CBS-referentie voor {neighbourhoods} {neighbourhood} ({measurement.year}).",
            "",
            *(
                f"- {labels[name]} · referentie {_quantity(value.reference)}, uitkomst "
                f"{_quantity(value.result)}, tekort {_quantity(value.shortage)}, "
                f"overschot {_quantity(value.excess)}."
                for name, value in sorted(measurement.methods.items())
            ),
        ]
        if "inwoners_obv_huishoudens" in measurement.methods:
            quality.extend(
                [
                    "",
                    "De huishoudensmethode deelt per buurt het CBS-inwonertal door "
                    "het aantal huishoudens en kent die schatting aan ieder woon-VBO toe. "
                    "Zijn er meer woon-VBO’s dan huishoudens, dan ontstaat een "
                    "overschot. Zijn er minder, dan ontstaat een tekort.",
                ]
            )
    else:
        inside, outside = measurement.inside_landgebied, measurement.outside_landgebied
        quality = [
            f"Binnen het landgebied missen {_quantity(inside.nodata_cells)} van {_quantity(inside.cells)} "
            f"cellen een geldige eindwaarde. Buiten het landgebied missen "
            f"{_quantity(outside.nodata_cells)} van {_quantity(outside.cells)} cellen een geldige eindwaarde.",
        ]
        if measurement.open_water is not None and measurement.other_land is not None:
            quality.append(
                f"Binnen het landgebied liggen {measurement.open_water.nodata_cells} gaten "
                f"in open water en {measurement.other_land.nodata_cells} op overig land."
            )
    return "\n".join(
        [
            f"# {_text(rights.title)}",
            "",
            f"Versie {rights.version} · {version_date} {rights.issued:%d-%m-%Y}",
            "",
            _text(inputs.version_notes),
            "",
            _DESCRIPTION[rights.dataset],
            "",
            f"{publisher}: {_text(rights.publisher.name)} ({_text(rights.publisher.abbreviation)}).",
            *authors,
            "",
            f"{license_label}: [{_text(rights.license.identifier)}](<{rights.license.uri}>). "
            f"Zie de [rechtenverklaring](<{rights.version_uri}RIGHTS.txt>).",
            "",
            "## Kwaliteit",
            "",
            *quality,
            "",
            *[f"- {_text(finding.message)}" for finding in inputs.quality.findings],
            "De onderliggende locaties en verklaringen staan in "
            f"de [controlekaart](<{rights.version_uri}controle.gpkg>).",
            "",
            "## Citatie",
            "",
            f"Kort: ({_text(rights.publisher.abbreviation)}, {rights.issued.year}).",
            "",
            _text(rights.citation.removesuffix(rights.version_uri))
            + f"<{rights.version_uri}>",
            "",
            f"[Functionele documentatie](<{inputs.documentation_uri}>) · "
            f"[Metadata](<{rights.version_uri}METADATA.jsonld>) · "
            f"[Herkomst](<{rights.version_uri}PROVENANCE.json>)",
            "",
        ]
    )
