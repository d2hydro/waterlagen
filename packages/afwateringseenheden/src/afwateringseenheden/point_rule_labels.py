"""Vertaal de zichtbare puntregel naar de bestaande rekenfunctie en eenheid."""

RULE_LABELS = (
    "open",
    "%",
    "m³/s max",
    "m³/s gevraagd",
    "m³/s altijd",
    "m³/s erbij",
    "dicht",
)
_LABELS = {
    "aanvullen": "m³/s altijd",
    "begrenzen": "m³/s max",
    "externe aanvoer": "m³/s erbij",
    "rwzi": "m³/s erbij",
}


def rule_label(function: str, unit: str) -> str:
    """Geef de regel voor een punt met een numerieke opgave."""
    function = function.strip().casefold()
    if function in _LABELS:
        return _LABELS[function]
    if function not in {"inlaten", "verdelen", "overige", "rijkswaterinlaat", ""}:
        raise ValueError(f"Onbekende puntfunctie {function!r}.")
    if unit == "%":
        return "%"
    return "m³/s gevraagd" if unit else "open"


def rule_settings(label: str, kind: str, original: str = "") -> tuple[str, str]:
    """Behoud bij gelijke regelnamen de oorspronkelijke routing van het punt."""
    label = label.strip().casefold().replace("m3/s", "m³/s")
    if label not in RULE_LABELS:
        raise ValueError(
            f"Onbekende regel {label!r}. Kies uit {', '.join(RULE_LABELS)}."
        )
    for function in ("aanvullen", "begrenzen", "externe aanvoer"):
        if _LABELS[function] == label:
            return function, "m³/s"
    if kind.casefold() == "lozing":
        if label not in {"open", "dicht"}:
            raise ValueError("Kies bij een lozing m³/s erbij of dicht.")
        return "externe aanvoer", "m³/s"
    function = "inlaten" if kind.casefold() == "inlaat" else "verdelen"
    if original in {"verdelen", "inlaten", "rijkswaterinlaat"}:
        function = original
    if label == "open":
        return function, ""
    return function, "%" if label == "%" else "m³/s"
