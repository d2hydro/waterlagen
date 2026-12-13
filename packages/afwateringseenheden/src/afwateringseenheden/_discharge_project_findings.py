"""Explain unresolved point rules using evidence saved for the selected run."""

import json
import re
from collections import defaultdict

from qgis.core import QgsGeometry


def audit_for_scenario(report, scenario):
    """Match original review records to the archived scenario ID."""
    previous = [
        row["code"]
        for row in report.get("historische_scenarios", ())
        if row.get("scenarioid") == scenario.get("id")
        and report.get("scenarios", {}).get(row["code"]) == scenario["input_code"]
    ]
    if len(previous) != 1 or not scenario.get("id"):
        return {}
    decisions = {
        (row["code"], row["bronpuntid"]): row
        for row in report.get("afsprakencontrole", ())
        if row.get("scenario") == previous[0] and row.get("status") == "te beoordelen"
    }
    external = {
        r["code"]: r.get("reden") for r in report.get("externe_broncontrole", ())
    }
    result = defaultdict(list)
    for row in report.get("broncontrole_chris", ()):
        if row.get("scenario") not in {previous[0], scenario["input_code"]}:
            continue
        key = row["code"], row.get("verdeelpuntid")
        decision = decisions.get(key, {})
        if not decision and row.get("status") != "te beoordelen":
            continue
        result[key[0]].append((row, decision, external.get(key[0])))
    return result


def same_location(left, right):
    """Match a physical point within one centimetre in the stored layer CRS."""
    return not left.isEmpty() and not right.isEmpty() and left.distance(right) <= 0.01


def historical_reason(entries, row, geometry):
    """Use a historical decision only when its point, unit and value still match."""
    matched = set()
    for source, decision, external in entries:
        point = QgsGeometry.fromWkt(source.get("brongeometrie_wkt") or "")
        if not same_location(point, geometry):
            continue
        reason = decision.get("reden") or source.get("reden") or ""
        if decision:
            unit = {"percentage": "%", "debiet": "m³/s"}.get(decision.get("soort"))
            try:
                value = float(str(decision.get("waarde")).replace(",", "."))
            except ValueError:
                continue
            if value != row["waarde"] or unit != row["eenheid"]:
                continue
            if reason.startswith("Basisstatus "):
                reason = external or ""
            elif (
                "beschikbare levering" in reason.casefold()
                and external
                and not external.startswith("Regionale voeding of meerdere")
            ):
                reason += " " + external
        elif row["waarde"] is not None or not reason.startswith("Ongeldige bronwaarde"):
            continue
        else:
            reason = f"De bron geeft {source['bronwaarde']} op in de kolom {row['bronkolom']}. {reason}"
        if (
            reason
            == "Meerdere bevestigde passages; gezamenlijke positieve vraag vergt een verdeelafspraak."
        ):
            reason = "Er zijn meerdere verbindingen bij dit punt. De bron geeft één debiet op, zonder verdeling over die verbindingen."
        elif reason == "Geen eenduidige ontvangende regionale aansluiting aangetoond.":
            reason = "Het is niet vastgelegd op welke regionale waterloop het water binnenkomt."
        elif (
            reason.startswith("Twee Chris-punten voor ")
            and "onderscheid tussen lozingsroutes" in reason
        ):
            location = reason.partition(" voor ")[2].partition(";")[0]
            reason = f"De bron noemt twee punten voor {location}. Het is onbekend of dit twee afzonderlijke lozingsroutes zijn."
        if reason and not reason.startswith("Bevestig de gerichte"):
            matched.add(reason)
    return matched.pop() if len(matched) == 1 else ""


def unresolved_reason(row, geometry, finding, classifications, audit):
    """Explain an old unresolved link using its archived classification and decision."""
    reason = str(finding or "")
    old_notice = "bevestig de gerichte waterloop bij " in reason.casefold()
    status_only = "staat in het beheerbestand op ‘te beoordelen’." in reason
    if reason and not old_notice and not status_only:
        return reason
    matches = [
        record for record, point in classifications if same_location(geometry, point)
    ]
    assessment = historical_reason(audit, row, geometry)
    details = [assessment] if assessment else []
    if len(matches) == 1:
        record = matches[0]
        specific = record.get("beoordelingsreden") or record.get("bronmelding")
        if specific and specific not in details:
            details.append(specific)
        if not row.get("passages"):
            pairs = json.loads(record.get("passages") or "[]")
            if pairs:
                row["passages"] = " · ".join(f"{a} → {b}" for a, b in pairs)
    if not details and status_only:
        specific = reason.partition("staat in het beheerbestand op ‘te beoordelen’.")[
            2
        ].strip()
        if specific and specific != "Een nadere reden is niet vastgelegd.":
            details.append(specific)
    if any("geen kunstwerk binnen" in detail.casefold() for detail in details):
        generic = (
            "Het is niet vastgelegd op welke regionale waterloop het water binnenkomt."
        )
        details = [detail for detail in details if detail != generic]
    if not details:
        details.append(
            "De opgeslagen beoordeling vermeldt geen oorzaak voor de ontbrekende koppeling."
        )
    return " ".join(sentence.rstrip(". ") + "." for sentence in details)


def source_message(reason, kind):
    """Geef de vastgelegde oorzaak in één zin."""
    sentences = re.split(r"(?<=[.!?])\s+", reason.strip())
    if kind == "Verdeling" and "zonder verdeling" in reason:
        return "De opgave geldt voor meerdere verbindingen zonder verdeling per tak."
    if kind == "Mogelijke dubbeltelling" and "twee punten voor " in reason:
        name = reason.partition("twee punten voor ")[2].partition(".")[0]
        return f"De twee punten voor {name} kunnen dezelfde lozing meetellen."
    if kind == "Ongeldige opgave" and sentences[0].startswith("De bron geeft "):
        return (
            sentences[0].rstrip(".") + ", terwijl een niet-negatieve waarde nodig is."
        )
    if kind == "Stroomrichting" and "waterscheiding" in reason.casefold():
        return "De waterlopen stromen bij deze waterscheiding uit elkaar."
    for sentence in sentences:
        if "buiten de dekking" in sentence or "zit al in" in sentence:
            return sentence
    return sentences[0]


def source_check(reason, row):
    """Choose a field check that addresses the recorded cause."""
    words = reason.casefold()
    if "waterscheiding" in words or "uit elkaar" in words:
        return (
            "Stroomrichting",
            "Controleer de stroompijlen bij de stuw. Uit welke tak komt het water en naar welke tak gaat het?",
        )
    if (
        "lozingsroutes" in words
        or "dubbel" in words
        or "twee chris-punten" in words
        or "bronstapeling" in words
        or "zit al in" in words
    ):
        return (
            "Mogelijke dubbeltelling",
            "Controleer bij de beheerder of dit een afzonderlijke aanvoer is of dat hetzelfde water al op een ander punt meetelt.",
        )
    if "ongeldige bronwaarde" in words or "negatie" in words:
        return (
            "Ongeldige opgave",
            "Controleer de opgegeven stroomrichting en voer de hoeveelheid voor die richting als een niet-negatieve waarde in.",
        )
    if "blijft vrij" in words and (
        "strijdige regels" in words or "samen niet uitvoerbaar" in words
    ):
        return (
            "Verdeling",
            "Controleer de inlaatregels voor de uitgaande takken van deze splitsing.",
        )
    if "meerdere" in words or "verdeelafspraak" in words:
        return (
            "Verdeling",
            "Controleer op welke takken de opgave betrekking heeft en welk deel via elke tak moet gaan.",
        )
    if any(
        w in words
        for w in (
            "geen kunstwerk binnen",
            "geen hydamo-kunstwerk",
            "geen bgt-kunstwerk",
        )
    ):
        return (
            "Ligging",
            "Controleer de locatie van het bronpunt en de ligging van het kunstwerk.",
        )
    if any(
        w in words
        for w in (
            "beschikbare levering",
            "herkomst",
            "grens",
            "buiten de dekking",
            "ontvangende",
            "binnenkomt",
            "buiten de regionale",
        )
    ) or row.get("functie") in {"externe aanvoer", "rijkswaterinlaat"}:
        return (
            "Externe aanvoer",
            "Controleer uit welke bron het water komt, bij welk segment het binnenkomt en hoeveel daar beschikbaar is.",
        )
    if "geen knooppunt" in words or "geen hydamo" in words:
        return (
            "Ligging",
            "Vergelijk het bronpunt met de ligging van het kunstwerk en de aansluiting van de waterlopen in het netwerk.",
        )
    if row.get("passages"):
        return (
            "Aansluiting",
            "Controleer welke van de vermelde verbindingen bij deze opgave hoort.",
        )
    return (
        "Aansluiting",
        "Zoek de kunstwerkcode in het beheerregister en leg vast welke waterlopen het punt verbindt.",
    )
