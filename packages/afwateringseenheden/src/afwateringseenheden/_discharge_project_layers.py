"""Read and prepare map details from completed discharge output."""

import json
import re
import sqlite3
from base64 import b64encode
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from _discharge_project_findings import (
    audit_for_scenario,
    same_location,
    source_check,
    source_message,
    unresolved_reason,
)
from _discharge_project_styles import (
    discharge_expression,
    discharge_number,
    responsive_size,
    style_attention_points,
    style_control_point,
    style_feature_details,
    style_group_label,
    style_issue_points,
    style_point,
)
from point_rule_labels import rule_label, rule_settings
from qgis.core import (
    Qgis,
    QgsExpression,
    QgsFeature,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsLineSymbol,
    QgsMarkerLineSymbolLayer,
    QgsMarkerSymbol,
    QgsPalLayerSettings,
    QgsProperty,
    QgsRuleBasedRenderer,
    QgsSingleSymbolRenderer,
    QgsSymbolLayer,
    QgsSvgMarkerSymbolLayer,
    QgsTextBackgroundSettings,
    QgsVariantUtils,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtCore import QMetaType, QSizeF
from qgis.PyQt.QtGui import QColor


def load(path, table, title=None, *, read_only=True):
    """Read an optional GeoPackage layer, including attribute tables."""
    if path is None or not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        exists = db.execute(
            "SELECT 1 FROM gpkg_contents WHERE table_name = ?", (table,)
        ).fetchone()
    if exists is None:
        return None
    options = QgsVectorLayer.LayerOptions()
    options.forceReadOnly = read_only
    layer = QgsVectorLayer(
        f"{path.resolve().as_posix()}|layername={table}", title or table, "ogr", options
    )
    if not layer.isValid():
        raise ValueError(f"Kan laag {table} niet openen in {path.name}.")
    return layer


def values(feature):
    return {
        field.name(): None if QgsVariantUtils.isNull(value) else value
        for field, value in zip(feature.fields(), feature.attributes(), strict=True)
    }


def records(layer):
    if layer is not None:
        for feature in layer.getFeatures():
            yield values(feature), feature.geometry()


def _to_point(geometry):
    if geometry.isEmpty():
        return geometry
    if geometry.type() == Qgis.GeometryType.Point:
        return QgsGeometry.fromPointXY(geometry.asPoint())
    return geometry.pointOnSurface()


def write_layer(project, path, table, title, crs, features, shape, fields):
    """Store generated map features in the given GeoPackage."""
    columns = QgsFields()
    for name in fields:
        datatype = fields[name] if isinstance(fields, dict) else QMetaType.Type.QString
        columns.append(QgsField(name, datatype))
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.driverName = "GPKG"
    opts.layerName = table
    if path.is_file() and path.stat().st_size:
        opts.actionOnExistingFile = QgsVectorFileWriter.CreateOrOverwriteLayer
    writer = QgsVectorFileWriter.create(
        str(path), columns, shape, crs, project.transformContext(), opts
    )
    try:
        if writer.hasError() != QgsVectorFileWriter.NoError:
            raise OSError(writer.errorMessage())
        for data, geometry in features:
            feature = QgsFeature(columns)
            if shape == Qgis.WkbType.Point:
                geometry = _to_point(geometry)
            feature.setGeometry(geometry)
            feature.setAttributes([data.get(name) for name in fields])
            if not writer.addFeature(feature):
                raise OSError(writer.lastError())
    finally:
        del writer
    layer = load(path, table, title)
    layer.setReadOnly(True)
    return layer


def _source_value(text):
    text = "" if text is None else str(text).strip()
    match = re.fullmatch(r"(?i)(max\.?\s*)?([-+]?\d+(?:[,.]\d+)?)\s*(%|m[³3]/s)?", text)
    if not match:
        return None, None, "ontbreekt" if not text else "onbekend"
    maximum, number, unit = match.groups()
    return (
        float(number.replace(",", ".")),
        "%" if unit == "%" else "m³/s",
        ("maximum" if maximum else "opgegeven"),
    )


def _scenario_controls(scenario):
    path = Path(scenario["area"])
    return path if scenario.get("single_file") else path.with_name("controle.gpkg")


def _latest_snapshot(scenario):
    source = scenario.get("snapshot")
    return (
        Path(source)
        if source
        else Path(scenario["area"]).with_name("waterverdeling.gpkg")
    )


def _management_metadata(path):
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'gpkg_metadata'"
        ).fetchone():
            return {}
        record = db.execute(
            "SELECT metadata FROM gpkg_metadata WHERE md_standard_uri = ?",
            ("https://waterlagen.nl/geopackage/beheer-metadata",),
        ).fetchone()
    return json.loads(record[0]) if record else {}


def _legacy_rules(scenario):
    codes = {scenario["code"], scenario["input_code"], scenario["name"]}
    package = _latest_snapshot(scenario)
    ids = {
        row["scenarioid"]
        for row, _ in records(load(package, "scenario"))
        if row.get("code") in codes and row.get("scenarioid")
    }
    by_point = {}
    for row, _ in records(load(package, "verdeelregel")):
        point = row.get("verdeelpuntid")
        if point and row.get("scenarioid") in ids:
            by_point[point] = row
    return by_point


def _labelled_settings(row, key, details):
    roles = details.get("rekenrollen", {})
    label = row.get(f"{key}_regel") or row.get("regel") or "open"
    role, unit = rule_settings(
        label, row.get("classificatie") or "", roles.get(key, roles.get("", ""))
    )
    return label, role, unit


def _external_codes(scenario):
    package = _latest_snapshot(scenario)
    rules = _legacy_rules(scenario)
    disabled = {
        str(row.get("code"))
        for row, _ in records(load(package, "verdeelpunt"))
        if row.get("bronrol") == "externe bron"
        and rules.get(row.get("verdeelpuntid"), {}).get("toestand") == "dicht"
    }
    bit = scenario["input_code"]
    metadata = _management_metadata(package)
    for row, _ in records(load(package, "inlaten_doorlaten")):
        details = metadata.get("punten", {}).get(row.get("code"), {})
        override = details.get("overrides", {}).get(bit, {})
        role = str(
            override.get("functie")
            or row.get(f"{bit}_functie")
            or row.get("functie")
            or ""
        ).casefold()
        state = str(override.get("status") or row.get(f"{bit}_status") or "").casefold()
        if "regel" in row:
            label, role, _ = _labelled_settings(row, bit, details)
            if row.get(bit) == 0 or label == "dicht":
                state = "dicht"
        if role in {"externe aanvoer", "externe bron"} and state in {
            "dicht",
            "uitgeschakeld",
        }:
            disabled.add(str(row["code"]))
    return disabled


def disabled_codes(scenarios):
    """Omit external sources explicitly disabled in every displayed scenario."""
    return set.intersection(*(_external_codes(scenario) for scenario in scenarios))


def _source_rows(scenario):
    archive = _latest_snapshot(scenario)
    simple = load(archive, "inlaten_doorlaten")
    key = scenario["input_code"]
    if simple is not None:
        metadata = _management_metadata(archive)
        used_by_group = {
            detail.get("code")
            for group in metadata.get("aansluitingen", {}).values()
            for detail in group.values()
            if detail.get("code")
        }
        for row, geometry in records(simple):
            if key not in row:
                continue
            code = row.get("code")
            if code in used_by_group and row[key] is None:
                continue
            details = metadata.get("punten", {}).get(code, {})
            override = details.get("overrides", {}).get(key, {})
            if override.get("waarde") != row[key]:
                override = {}
            unit = (
                override.get("eenheid")
                or row.get(f"{key}_eenheid")
                or row.get("eenheid")
            )
            role = (
                override.get("functie")
                or row.get(f"{key}_functie")
                or row.get("functie")
            )
            unit = "m³/s" if unit in {"m3/s", "m³/s"} else unit
            state = (
                row.get(f"{key}_status")
                or override.get("status")
                or ("ontbreekt" if row[key] is None else "opgegeven")
            )
            if "regel" in row:
                label, role, unit = _labelled_settings(row, key, details)
                if row[key] == 0 or label == "dicht" or state == "dicht":
                    state = "dicht"
                    label = "dicht"
                elif row[key] is None:
                    label = "open"
            elif scenario.get("single_file"):
                if row[key] == 0 or state == "dicht":
                    label = "dicht"
                elif row[key] is None:
                    label = "open"
                else:
                    label = rule_label(role or "", unit or "")
            if row.get("uitgeschakeld") == "ja" or state == "uitgeschakeld":
                label = None
            detail = row.get("opmerkingen")
            yield (
                {
                    "code": row.get("code"),
                    "kunstwerktype": row.get("kunstwerktype"),
                    "waterloop": row.get("waterloop"),
                    **(
                        {"regel": label}
                        if "regel" in row or scenario.get("single_file")
                        else {}
                    ),
                    "functie": role,
                    "waarde": row[key],
                    "eenheid": unit,
                    "bronstatus": state,
                    "stand": state,
                    "toelichting": detail,
                    "controleopmerking": details.get("controleopmerking"),
                    "bronkolom": key,
                },
                geometry,
                None,
                None,  # Source notes are not calculation warnings.
            )
        return

    rules = _legacy_rules(scenario)
    code_set = {scenario["name"], key, scenario["code"]}
    agreement = {
        (row.get("bronpuntid"), row.get("code")): row
        for row, _ in records(load(archive, "afsprakencontrole"))
        if row.get("scenario") in code_set
    }
    point_meta = {
        row["verdeelpuntid"]: row
        for row, _ in records(load(archive, "verdeelpunt"))
        if row.get("verdeelpuntid")
    }
    for source, _ in records(load(archive, "broncontrole_chris")):
        if source.get("scenario") not in code_set:
            continue
        attributes = json.loads(source.get("bronattributen") or "{}")
        value, unit, state = _source_value(source.get("bronwaarde"))
        if source.get("status") == "leeg":
            continue
        point = source.get("verdeelpuntid")
        meta = point_meta.get(point, {})
        rule = rules.get(point, {})
        linked = agreement.get((point, source.get("code")), {})
        if linked.get("status") == "gekoppeld":
            # Use the season column as provenance even when the effective rule differs.
            changed = rule.get("percentage") if unit == "%" else rule.get("debiet")
        else:
            changed = None
        if changed != value and changed is not None:
            effective = f"Rekeninvoer wijkt af: {changed:g} {unit}".replace(".", ",")
        else:
            effective = None
        notes = [
            attributes.get("OPMERKING"),
            meta.get("toelichting"),
            effective,
            linked.get("reden") or source.get("reden"),
        ]
        role = meta.get("bronrol") or attributes.get("FUNCTIE")
        if rule.get("toestand") == "dicht":
            state = "dicht"
        elif linked.get("status") == "vervangen":
            state = "niet gebruikt"
        yield (
            {
                "code": source.get("code"),
                "kunstwerktype": attributes.get("KUNSTWERKTYPE"),
                "waterloop": attributes.get("WATERLOOP"),
                "functie": role,
                "waarde": value,
                "eenheid": unit,
                "bronstatus": linked.get("status") or source.get("status"),
                "stand": state,
                "passages": linked.get("passages"),
                "bronkolom": linked.get("bronkolom") or attributes.get("bronkolom"),
                "toelichting": " · ".join(
                    dict.fromkeys(str(note) for note in notes if note)
                ),
            },
            QgsGeometry.fromWkt(source.get("brongeometrie_wkt") or ""),
            point,
            (
                linked.get("reden")
                if linked.get("status") == "te beoordelen"
                else source.get("reden")
            ),
        )


def _merge_issues(features):
    """Remove identical findings while preserving separate issues at a shared location."""
    groups = defaultdict(list)
    for feature, geometry in features:
        if not geometry.isEmpty():
            point = _to_point(geometry)
            groups[bytes(point.asWkb()), feature["soort"], feature["reden"]].append(
                (feature, point)
            )
    merged = []
    for records_at_point in groups.values():
        first, geometry = records_at_point[0]
        rows = [
            dict(values)
            for values in dict.fromkeys(
                tuple(sorted(record.items())) for record, _ in records_at_point
            )
        ]
        if len(rows) == 1:
            merged.append((first, geometry))
            continue
        row = dict(first)
        for field in ("code", "hoeveelheid", "passages", "bronkolom", "controlevraag"):
            row[field] = (
                " / ".join(dict.fromkeys(str(r[field]) for r in rows if r.get(field)))
                or None
            )
        row["bronmelding"] = " | ".join(
            " · ".join(
                str(v)
                for v in (
                    r.get("code"),
                    r.get("hoeveelheid"),
                    r.get("bronmelding") or r["reden"],
                )
                if v
            )
            for r in rows
        )
        merged.append((row, geometry))
    return merged


def _row_links(control):
    points = defaultdict(list)
    codes = defaultdict(list)
    for row, point in records(load(control, "koppelingen_waterverdeling")):
        row["_location"] = point
        points[row.get("verdeelpuntid")].append(row)
        codes[row.get("code")].append(row)
    return points, codes


def _number(value, digits=3):
    return format(value, f",.{digits}f").translate(str.maketrans(",.", ".,"))


_POINT_VALUE = discharge_expression('"q_berekend_m3s"')
_POINT_TRANSFER = discharge_expression('"q_doorvoer_m3s"')
_POINT_EXTERNAL = discharge_expression('"q_uitwisseling_m3s"')
_POINT_REQUEST = (
    "if(trim(\"eenheid\") = '%', format_number(\"waarde\", 3, 'nl'), "
    + discharge_expression('"waarde"')
    + ")"
)
_POINT_TOTAL = f"""
    CASE WHEN "q_berekend_m3s" IS NULL THEN 'onbekend'
    ELSE concat(if("debietstatus" = 'Ondergrens', 'minstens ', ''),
        ({_POINT_VALUE}), ' m³/s') END
"""
_POINT_LABEL = f""""code" || ' · ' || ({_POINT_TOTAL})"""

_SUPPLY_TIP = f"""
<b>[% "code" %]</b> · [% "scenario" %]
<br><b>Totale afvoer</b> [% {_POINT_TOTAL} %]
<br>Waterloop [% coalesce(nullif("waterloop", ''), 'onbekend') %]
<br>Opgave [% CASE WHEN "waarde" IS NULL THEN 'niet opgegeven'
    ELSE concat({_POINT_REQUEST}, ' ', "eenheid") END %]
    [% if("stand" IN ('ontbreekt', 'opgegeven'), '', ' · ' || "stand") %]
[% if("q_doorvoer_m3s" IS NULL OR "q_doorvoer_m3s" = "q_berekend_m3s", '',
    '<br>Doorvoer ' || ({_POINT_TRANSFER}) || ' m³/s') %]
[% if("q_uitwisseling_m3s" IS NULL, '',
    '<br>Externe aanvoer ' || ({_POINT_EXTERNAL}) || ' m³/s') %]
[% '<br>' || "debietreden" %]
[% '<br>Herkomst ' || "debietbron" %]
<br>Koppeling [% "koppelstatus" %][% ' · ' || "passages" %]
[% '<br>' || nullif("toelichting", '') %]
"""


def supply_layers(
    project, attached, prefix, scenario, crs, excluded, report=None, *, compact=False
):
    """Prepare a shared point layer for the scenario input and results."""
    control = _scenario_controls(scenario)
    linked, by_code = _row_links(control)
    loops = {
        row["segment_id"]: row["lusgroep"]
        for row, _ in records(load(control, "lussen"))
    }
    group_points = {
        relation.get(field)
        for relation, _ in records(load(control, "verdeelrelaties"))
        if relation.get("verdeelgroepid")
        for field in ("vanverdeelpuntid", "naarverdeelpuntid")
        if relation.get(field)
    }
    fields = {
        "code": QMetaType.Type.QString,
        "q_berekend_m3s": QMetaType.Type.Double,
        "q_uitwisseling_m3s": QMetaType.Type.Double,
        "q_doorvoer_m3s": QMetaType.Type.Double,
        "waarde": QMetaType.Type.Double,
        **dict.fromkeys(
            (
                "waterloop",
                "scenario",
                "functie",
                "eenheid",
                "stand",
                "koppelstatus",
                "passages",
                "bronkolom",
                "toelichting",
                "kunstwerktype",
                "soort_debiet",
                "debietstatus",
                "debietreden",
                "debietbron",
            ),
            QMetaType.Type.QString,
        ),
    }
    saved = defaultdict(list)
    for result, _ in records(load(control, "verdeelpunten")):
        saved[result.get("kunstwerkcode")].append(result)
    branches = defaultdict(list)
    for result, _ in records(load(control, "verdeeltakken")):
        branches[result.get("kunstwerkcode")].append(result)

    archived = audit_for_scenario(report or {}, scenario)
    classifications = defaultdict(list)
    for record, point_geom in records(load(control, "kunstwerkclassificaties")):
        classifications[record.get("kunstwerkcode")].append((record, point_geom))
    source_rows = list(_source_rows(scenario))
    counts = defaultdict(int)
    for source, geometry, _, _ in source_rows:
        if not geometry.isEmpty():
            counts[source["code"]] += 1
    sources, issues = [], []
    for source, geometry, point, finding in source_rows:
        code = source["code"]
        if geometry.isEmpty() or code in excluded:
            continue
        candidates = linked.get(point, ()) if point else by_code.get(code, ())
        if not point and counts[code] > 1:
            candidates = [
                link
                for link in candidates
                if same_location(geometry, link["_location"])
            ]
        connections = [
            link for link in candidates if link.get("aansluiting") != "te beoordelen"
        ]
        has_review = any(
            link.get("aansluiting") == "te beoordelen" and link.get("reden")
            for link in candidates
        )
        if (
            source["waarde"] is None
            and candidates
            and all(link.get("verdeelpuntid") in group_points for link in candidates)
        ):
            continue
        row = dict(source)
        if not (row.get("kunstwerktype") or "").strip():
            types = {
                record.get("kunstwerktype") or record.get("bron_type")
                for record, location in classifications[code]
                if same_location(location, geometry)
            } - {None, ""}
            if len(types) == 1:
                row["kunstwerktype"] = types.pop()
        row["scenario"] = scenario["name"]
        if candidates:
            reasons = [link["reden"] for link in candidates if link.get("reden")]
            if reasons:
                finding = " · ".join(dict.fromkeys(reasons))
            matched = [
                f"{link['segment_id']} → {link['naar_segment']}"
                for link in connections
                if link.get("segment_id") is not None
                and link.get("naar_segment") is not None
            ]
            if not matched:
                matched = [
                    f"Begin van segment {link['segment_id']}"
                    for link in connections
                    if link.get("aansluiting") == "begin"
                    and link.get("segment_id") is not None
                ]
            if matched:
                row["passages"] = " · ".join(dict.fromkeys(matched))
            row["koppelstatus"] = next(
                (
                    link["koppelstatus"]
                    for link in connections
                    if link.get("koppelstatus")
                ),
                "gekoppeld" if matched else "te beoordelen",
            )
        else:
            row["koppelstatus"] = (
                row["bronstatus"]
                if row["bronstatus"] in {"gekoppeld", "te beoordelen"}
                else "geen regel"
                if row["stand"] == "ontbreekt"
                else "niet gekoppeld"
            )
        unique_code = bool(code) and counts[code] == 1
        through, external, origin = (
            _point_delivery(
                connections,
                saved.get(code, ()) if unique_code else (),
                branches.get(code, ()) if unique_code else (),
            )
            if (point or unique_code) and (connections or not candidates)
            else (None, None, None)
        )
        _set_point_delivery(row, through, external, origin, connections, loops)
        if (
            len(connections) == 1
            and external is not None
            and connections[0].get("bronaanname")
        ):
            row["debietbron"] = connections[0]["bronaanname"]

        needs_check = (
            has_review
            or row["koppelstatus"] in {"te beoordelen", "onbekend"}
            or row["bronstatus"] in {"te beoordelen", "onbekend"}
            or (row["koppelstatus"] == "niet gekoppeld" and row["waarde"] is not None)
        )
        advisory = source.get("controleopmerking")
        if needs_check or advisory:
            finding = (
                unresolved_reason(
                    row,
                    geometry,
                    finding,
                    classifications[code],
                    archived.get(code, ()),
                )
                if needs_check
                else advisory
            )
            kind, question = source_check(finding, row)
            reason = source_message(finding, kind)
            if (
                not any(link.get("segment_id") is not None for link in candidates)
                and row["debietstatus"] == "Onbekend"
            ):
                row["debietreden"] = reason
            amount = None
            if row["waarde"] is not None and row["eenheid"]:
                value, unit = row["waarde"], row["eenheid"]
                number = _number(value) if unit == "%" else discharge_number(value)
                amount = f"{number} {unit}"
            issues.append(
                (
                    {
                        "code": row["code"],
                        "soort": kind,
                        "reden": reason,
                        "bronmelding": finding,
                        "controlevraag": question,
                        "hoeveelheid": amount,
                        "passages": row.get("passages"),
                        "bronkolom": row.get("bronkolom"),
                    },
                    geometry,
                )
            )
        sources.append((row, geometry))

    if not sources:
        return [], _merge_issues(issues)
    labelled = "regel" in sources[0][0]
    if labelled:
        fields["regel"] = QMetaType.Type.QString
    table = f"{prefix}_kunstwerkdebieten"
    discharge_layer = write_layer(
        project,
        attached,
        table,
        "Aanvoer en doorvoer bij opgegeven punten (m³/s)",
        crs,
        sources,
        Qgis.WkbType.Point,
        fields,
    )
    source_layer = discharge_layer.clone()
    source_layer.setName("Opgegeven debieten en percentages")
    external_layer = None
    layers = []
    run_rules = labelled and scenario.get("single_file")
    if any(row.get("q_uitwisseling_m3s") is not None for row, _ in sources):
        external_layer = discharge_layer.clone()
        external_layer.setName("Externe aanvoer (m³/s)")
        if not external_layer.setSubsetString('"q_uitwisseling_m3s" IS NOT NULL'):
            raise ValueError("De laag Externe aanvoer kan niet worden gefilterd.")
        layers.append(("externe-aanvoer", external_layer))
    _style_supply_points(discharge_layer, source_layer, external_layer, compact=compact)
    if run_rules:
        # Koppel de kaart aan het werkelijke puntenbestand. Gebruik de regels
        # van deze uitvoering, inclusief uitzonderingen en groepslidmaatschap.
        source_layer = load(
            _latest_snapshot(scenario), "inlaten_doorlaten", "Verdeelregels"
        )
        by_rule = defaultdict(list)
        for row, _ in sources:
            if row["regel"] and row["code"]:
                by_rule[row["regel"]].append(QgsExpression.quotedString(row["code"]))
        cases = " ".join(
            f"""WHEN "code" IN ({", ".join(codes)}) THEN {QgsExpression.quotedString(label)}"""
            for label, codes in by_rule.items()
        )
        style_point_rules(
            source_layer, f"CASE {cases} END" if cases else "NULL", set(by_rule)
        )
        source_layer.setDisplayExpression('"code"')
    elif labelled:
        source_layer.setName("Verdeelregels")
        style_point_rules(source_layer, '"regel"', {row["regel"] for row, _ in sources})
    layers.append(("kunstwerkdebieten", discharge_layer))
    if run_rules:
        layers.insert(0, ("opgaven", source_layer))
    else:
        layers.append(("opgaven", source_layer))
    return layers, _merge_issues(issues)


def _set_point_delivery(row, through, external, origin, links, loops):
    if row["stand"] == "niet gebruikt":
        row["debietstatus"] = "Niet van toepassing"
        row["debietreden"] = "De opgave is in dit scenario niet gebruikt."
        return
    link = links[0] if len(links) == 1 else {}
    uncertain = link.get("q_totaal_onzeker")
    if uncertain is None:
        total = through if through is not None else external
        uncertain = (
            through is None
            and external is not None
            and link.get("aansluiting") == "bron"
        )
        if uncertain and total == 0:
            total = None
    else:
        total = link.get("q_totaal_m3s")
    if through is not None or external is not None or total is not None:
        row["q_doorvoer_m3s"] = through
        row["q_uitwisseling_m3s"] = external
        row["q_berekend_m3s"] = total
        row["soort_debiet"] = "Doorvoer" if through is not None else "Externe aanvoer"
        row["debietstatus"] = (
            "Onbekend" if total is None else "Ondergrens" if uncertain else "Berekend"
        )
        if uncertain:
            row["debietreden"] = (
                "De regionale doorvoer is geheel of gedeeltelijk onbekend."
            )
        row["debietbron"] = origin
        return
    if row["waarde"] is None and row["stand"] == "ontbreekt" and not links:
        row["debietstatus"] = "Geen opgave"
        row["debietreden"] = "Voor dit scenario is geen debiet of percentage opgegeven."
        return
    row["debietstatus"] = "Onbekend"
    if len(links) > 1:
        row["debietreden"] = (
            f"Dit punt heeft {len(links)} koppelingen. Er is geen totaal debiet voor het punt opgeslagen."
        )
    elif row["koppelstatus"] in {"gekoppeld", "gelijke verdeling aangenomen"}:
        if len(links) == 1:
            source, target = links[0].get("segment_id"), links[0].get("naar_segment")
            group = loops.get(source)
            if group is not None and group == loops.get(target):
                row["debietreden"] = (
                    f"De verbinding {source} → {target} ligt binnen lus {group}. "
                    "De berekening geeft geen eenduidige doorvoer voor deze tak."
                )
                return
        location = row.get("passages") or "het waternetwerk"
        row["debietreden"] = (
            f"{row['code']} is gekoppeld aan {location}. "
            "In deze run ontbreekt een afzonderlijke debietwaarde voor dit punt."
        )
    else:
        row["debietreden"] = "De berekening bevat geen resultaat bij deze koppeling."


def _point_delivery(links, saved, branches):
    """Return stored throughflow, external supply and their source."""
    if len(links) > 1:
        return None, None, None
    if links:
        link = links[0]
        through = link.get("q_kunstwerk_m3s")
        external = link.get("q_aanvoer_extern_m3s")
        if through is not None or external is not None:
            return through, external, "Koppelingen waterverdeling"
        passage = link.get("segment_id"), link.get("naar_segment")
        if link.get("aansluiting") == "passage" and None not in passage:
            matched = [
                branch.get("q_berekend_m3s")
                for branch in branches
                if (branch.get("van_segment"), branch.get("naar_segment")) == passage
            ]
            if len(matched) == 1 and matched[0] is not None:
                return matched[0], None, "Berekende verdeeltak"
            saved = [
                row
                for row in saved
                if (row.get("van_segment"), row.get("naar_segment")) == passage
            ]
        elif saved:
            saved = [
                row for row in saved if row.get("punt_id") == link.get("verdeelpuntid")
            ]
    if len(saved) == 1 and saved[0].get("q_kunstwerk_m3s") is not None:
        result = saved[0]
        flow = result["q_kunstwerk_m3s"]
        reason = str(result.get("reden") or "").casefold()
        if reason.startswith(
            (
                "bron van buiten het netwerk",
                "inname uit rijkswater",
                "inlaat uit rijkswater",
            )
        ):
            return None, flow, "Berekend verdeelpunt"
        return flow, None, "Berekend verdeelpunt"
    return None, None, None


# Shape identifies the physical structure. Colour identifies the result layer.
def style_point_rules(layer, expression, present):
    """Toon per scenario alleen de aanwezige regels, elk met een eigen teken."""
    blue = "#1257a7"
    yellow = "#ffea00"
    shapes = {
        "open": ("#707e8a", ""),
        "%": (blue, "M8 16L16 8 M8 8h.2 M16 16h.2"),
        "m³/s max": (blue, "M16 6L7 10L16 14 M7 18H16"),
        "m³/s gevraagd": ("#1f6fb2", "M6 6L7.5 19H16.5L18 6"),
        "m³/s altijd": (yellow, "M8 6L17 10L8 14 M8 18H17"),
        "m³/s erbij": (yellow, "M6 12H18 M12 6V18"),
        "dicht": ("#bc302d", "M8 8L16 16 M8 16L16 8"),
    }
    renderer = QgsRuleBasedRenderer(QgsRuleBasedRenderer.Rule(None))
    for label, (color, path) in shapes.items():
        if label not in present:
            continue
        tip = ""
        ink = "white"
        if color == yellow:
            ink = "#20232a"
            tip = '<path d="M1 1L11 1L6 8Z" fill="#ed3735" stroke="white" stroke-width="1.2"/>'
        edge = ink if color == yellow else "white"
        face = f'<circle cx="12" cy="12" r="10.6" fill="{color}" stroke="{edge}" stroke-width="1.5"/>'
        if path:
            width = 2.2 if label == "m³/s gevraagd" else 2.3
            face += f'<path d="{path}" fill="none" stroke="{ink}" stroke-width="{width}" stroke-linecap="round" stroke-linejoin="round"/>'
        else:
            face += '<circle cx="12" cy="12" r="7.5" fill="white"/>'
        svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">{face}{tip}</svg>'
        marker = QgsMarkerSymbol(
            [QgsSvgMarkerSymbolLayer("base64:" + b64encode(svg.encode()).decode(), 4.4)]
        )
        marker.setDataDefinedSize(
            QgsProperty.fromExpression("scale_linear(@map_scale,26000,250000,5.9,3.8)")
        )
        condition = f"({expression}) = {QgsExpression.quotedString(label)}"
        renderer.rootRule().appendChild(
            QgsRuleBasedRenderer.Rule(marker, filterExp=condition, label=label)
        )
    layer.setRenderer(renderer)


def _supply_glyph(external=False):
    ink = "#ffffff" if external else "#075653"
    fill = "#6525a5" if external else "#b8e3dc"
    frame = f'fill="{fill}" stroke="{ink}" stroke-width="1.8"'
    disc = f'<circle cx="12" cy="12" r="9" {frame}/>'
    square = f'<rect x="3" y="3" width="18" height="18" rx="3" {frame}/>'

    def lines(path):
        return f'<path d="{path}" fill="none" stroke="{ink}" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>'

    rotor = lines("M12 12Q8 10 11 6")
    icons = {
        "stuw": square + lines("M7 7V17 M17 7V17 M7 12H17"),
        "gemaal": disc
        + rotor
        + f'<g transform="rotate(120 12 12)">{rotor}</g><g transform="rotate(240 12 12)">{rotor}</g>',
        "regelmiddel": square + lines("M6 12H18 M13 7L18 12L13 17"),
        "sluis": square + lines("M6 6L10 12L6 18 M14 6L18 12L14 18"),
        "duiker": disc + lines("M6 9H18 M6 15H18"),
        "overig": '<circle cx="12" cy="12" r="5.6" fill="#43555b" stroke="white" stroke-width="1.7"/>',
    }
    paths = {}
    for kind, body in icons.items():
        svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">{body}</svg>'
        paths[kind] = "base64:" + b64encode(svg.encode()).decode()
    kind = """lower(trim(coalesce("kunstwerktype", '')))"""
    cases = {
        "stuw": f"{kind} = 'stuw'",
        "gemaal": f"{kind} IN ('gemaal', 'gemaal beheerregister', 'pomp')",
        "regelmiddel": f"{kind} IN ('regelmiddel', 'afsluitmiddel')",
        "sluis": f"{kind} IN ('sluis', 'schutsluis')",
        "duiker": f"{kind} IN ('duiker', 'duiker/sifon/hevel', 'duikersifonhevel')",
    }
    glyph = QgsSvgMarkerSymbolLayer(paths["stuw"], 5.2)
    expression = (
        "CASE "
        + " ".join(
            f"WHEN {condition} THEN '{paths[key]}'" for key, condition in cases.items()
        )
        + f" ELSE '{paths['overig']}' END"
    )
    glyph.setDataDefinedProperty(
        QgsSymbolLayer.PropertyName, QgsProperty.fromExpression(expression)
    )
    return glyph, "(" + " OR ".join(cases.values()) + ")"


def _style_run_debit(layer, *, external=False):
    """Toon het berekende debiet rechts naast de verdeelregel."""
    marker = QgsMarkerSymbol.createSimple(
        {"name": "circle", "color": "#102f54", "outline_style": "no", "size": "1.2"}
    )
    layer.setRenderer(QgsSingleSymbolRenderer(marker))
    label = f"'→ ' || ({_POINT_EXTERNAL}) || ' m³/s'" if external else _POINT_TOTAL
    style_feature_details(layer, label, _SUPPLY_TIP, through_scale=100000)
    settings = layer.labeling().settings()
    settings.placement = Qgis.LabelPlacement.OrderedPositionsAroundPoint
    settings.dist = 4.2
    settings.priority = 8 if external else 5
    position = Qgis.LabelPredefinedPointPosition
    point = settings.pointSettings()
    point.setPredefinedPositionOrder(
        [position.MiddleRight, position.TopRight, position.BottomRight]
    )
    settings.setPointSettings(point)
    text = settings.format()
    text.setSize(8)
    text.setColor(QColor("#102f54"))
    buffer = text.buffer()
    buffer.setEnabled(False)
    text.setBuffer(buffer)
    background = QgsTextBackgroundSettings()
    background.setEnabled(True)
    background.setFillColor(QColor("white"))
    background.setStrokeColor(QColor("#2d81b1"))
    background.setStrokeWidth(0.18)
    background.setSize(QSizeF(0.8, 0.45))
    background.setRadii(QSizeF(0.75, 0.75))
    text.setBackground(background)
    settings.setFormat(text)
    layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))


def _style_supply_symbols(discharge, external):
    glyph, known_type = _supply_glyph()
    draw = '("q_berekend_m3s" IS NOT NULL OR "q_uitwisseling_m3s" IS NOT NULL)'
    if external is not None:
        draw += f""" AND ("q_uitwisseling_m3s" IS NULL OR NOT coalesce(is_layer_visible('{external.id()}'), false))"""
    glyph.setDataDefinedProperty(
        QgsSymbolLayer.PropertyLayerEnabled,
        QgsProperty.fromExpression(draw),
    )
    symbol = QgsMarkerSymbol([glyph])
    symbol.setDataDefinedSize(
        responsive_size("scale_linear(@map_scale, 26000, 250000, 6.1, 3.45)")
    )
    discharge.setRenderer(QgsSingleSymbolRenderer(symbol))
    style_feature_details(
        discharge,
        f"""if("q_uitwisseling_m3s" IS NULL AND "q_berekend_m3s" IS NOT NULL,
            ({_POINT_LABEL}), NULL)""",
        _SUPPLY_TIP,
        symbol_clearance=True,
    )
    if external is not None:
        marker = QgsMarkerSymbol.createSimple(
            {
                "name": "circle",
                "color": "#6525a5",
                "outline_color": "white",
                "outline_width": "0.35",
                "size": "4.6",
            }
        )
        arrow = QgsMarkerSymbol.createSimple(
            {
                "name": "filled_arrowhead",
                "angle": "90",
                "color": "#ef3934",
                "outline_color": "white",
                "outline_width": "0.28",
                "size": "3.5",
            }
        )
        # Keep the external badge and add the structure icon underneath its arrow.
        external_glyph, _ = _supply_glyph(external=True)
        external_glyph.setSize(4.6)
        external_glyph.setDataDefinedProperty(
            QgsSymbolLayer.PropertyLayerEnabled, QgsProperty.fromExpression(known_type)
        )
        size = responsive_size("scale_linear(@map_scale, 26000, 250000, 4.8, 3.45)")
        ratio = f"(({size.expressionString()}) / 4.6)"
        arrow_layer = arrow.symbolLayer(0).clone()
        arrow_layer.setDataDefinedProperty(
            QgsSymbolLayer.PropertyOffset,
            QgsProperty.fromExpression(
                f"if({known_type}, array({ratio}, -1.3 * {ratio}), array(0, 0))"
            ),
        )
        marker.appendSymbolLayer(arrow_layer)
        marker.insertSymbolLayer(1, external_glyph)
        marker.setDataDefinedSize(size)
        external.setRenderer(QgsSingleSymbolRenderer(marker))
        style_feature_details(
            external,
            _POINT_LABEL,
            _SUPPLY_TIP,
            through_scale=85000,
            symbol_clearance=True,
        )


def _style_supply_points(discharge, source, external, *, compact):
    if compact:
        if not discharge.setSubsetString('"q_uitwisseling_m3s" IS NULL'):
            raise ValueError("De laag Berekend debiet kan niet worden gefilterd.")
        _style_run_debit(discharge)
        if external is not None:
            _style_run_debit(external, external=True)
    else:
        _style_supply_symbols(discharge, external)
    diamond = QgsMarkerSymbol.createSimple(
        {
            "name": "diamond",
            "color": "#703388",
            "outline_color": "white",
            "outline_width": "0.55",
            "size": "3.8",
        }
    )
    # Hide the input symbol only when the corresponding result is visible.
    visible = f"coalesce(is_layer_visible('{discharge.id()}'), false)"
    if external is not None:
        visible = (
            f"""{visible} OR ("q_uitwisseling_m3s" IS NOT NULL AND """
            f"coalesce(is_layer_visible('{external.id()}'), false))"
        )
    show_source = f"""("q_berekend_m3s" IS NULL AND "q_uitwisseling_m3s" IS NULL) OR NOT ({visible})"""
    for prop, color in (
        (QgsSymbolLayer.PropertyFillColor, "112,51,136,255"),
        (QgsSymbolLayer.PropertyStrokeColor, "255,255,255,255"),
    ):
        diamond.symbolLayer(0).setDataDefinedProperty(
            prop,
            QgsProperty.fromExpression(
                f"""if(({show_source}), '{color}', '0,0,0,0')"""
            ),
        )
    diamond.setDataDefinedSize(responsive_size("3.8"))
    source.setRenderer(QgsSingleSymbolRenderer(diamond))
    style_feature_details(
        source,
        f"""if(({show_source}) AND "waarde" IS NOT NULL,
            concat("code" || ' · ', {_POINT_REQUEST}, ' ', "eenheid"),
            NULL)""",
        _SUPPLY_TIP,
    )
    for layer in (discharge, source, external):
        if layer is None:
            continue
        layer.setDisplayExpression('"code"')
        for field, alias in (
            ("kunstwerktype", "Type kunstwerk"),
            ("waarde", "Opgegeven debiet of percentage"),
            ("koppelstatus", "Koppelstatus"),
            ("q_doorvoer_m3s", "Doorvoer (m³/s)"),
            ("q_uitwisseling_m3s", "Externe aanvoer (m³/s)"),
            ("q_berekend_m3s", "Totale afvoer (m³/s)"),
            ("debietstatus", "Resultaatstatus"),
            ("debietreden", "Toelichting op resultaatstatus"),
            ("debietbron", "Herkomst berekend debiet"),
        ):
            layer.setFieldAlias(layer.fields().indexFromName(field), alias)


_ISSUE_FIELDS = (
    "code",
    "soort",
    "reden",
    "controlevraag",
    "hoeveelheid",
    "passages",
    "bronkolom",
    "bronmelding",
)


def _control_amount(value, *, uncertain=False):
    if value is None or (value == 0 and uncertain):
        return "debiet onbekend"
    return f"{'minstens ' if uncertain else ''}{discharge_number(value)} m³/s"


def _notice_targets(notice):
    match = re.match(
        r"Segment -?\d+ → ([-\d, ]+), aanvoer ", str(notice.get("melding") or "")
    )
    return match.group(1) if match else None


def _managed_outlet_passages(relations, point_links, classifications):
    """Koppel de geregelde groepsuitgangen aan hun fysieke passages in dit scenario."""
    outlets = {
        row["naarverdeelpuntid"]
        for row, _ in relations
        if row.get("verdeelgroepid")
        and row.get("naarverdeelpuntid")
        and row.get("verdeelregelid")
        and row.get("toestand") in {"open", "begrensd", "dicht"}
    }
    receiving_segments = defaultdict(set)
    for link, _ in point_links:
        if (
            link.get("verdeelpuntid") in outlets
            and link.get("aansluiting") == "begin"
            and link.get("code")
            and link.get("segment_id") is not None
        ):
            receiving_segments[link["code"]].add(link["segment_id"])

    managed = defaultdict(set)
    for row, _ in classifications:
        code = row.get("kunstwerkcode")
        if code in receiving_segments and row.get("koppelstatus") == "gekoppeld":
            for start, end in json.loads(row.get("passages") or "[]"):
                if end in receiving_segments[code]:
                    managed[code, start].add(end)
    return managed


def _inlets_without_setting(rows, scenario, blocked, base_blocked):
    """Vind gekoppelde inlaten zonder opgave waarvan alle passages nog dicht zijn."""
    if not rows or "input_code" not in scenario:
        return {}
    settings = defaultdict(list)
    for source, _, _, _ in _source_rows(scenario):
        settings[source["code"]].append(source)
    inlets = {}
    for row, _ in rows:
        code = row.get("kunstwerkcode")
        sources = settings.get(code, [])
        if (
            row.get("classificatie") != "Inlaat"
            or row.get("koppelstatus") != "gekoppeld"
            or len(sources) != 1
            or sources[0]["stand"] != "ontbreekt"
        ):
            continue
        passages = json.loads(row.get("passages") or "[]")
        if passages and all(
            end in blocked.get(start, ()) and end in base_blocked.get(start, ())
            for start, end in passages
        ):
            structure = str(row.get("kunstwerktype") or "").casefold()
            label = "dit gemaal" if structure.startswith("gemaal") else "dit kunstwerk"
            for start, _ in passages:
                inlets[code, start] = label
    return inlets


def _result_issue(
    row, status, *, blocked=(), base_blocked=(), inlet=None, link=None, notice=None
):
    reason = str(row.get("reden") or "")
    lower = reason.casefold()
    segment = row.get("segment_id")
    if status == "bestemming_onbekend":
        return (
            "Bestemming onbekend",
            f"Bij eindsegment {segment} ontbreekt een uitlaat.",
            "Controleer op de kaart welke waterloop het water ontvangt. "
            "Leg de ontbrekende aansluiting of de bevestigde uitlaat vast.",
        )
    if status == "lusverdeling_onzeker":
        notice = notice or {}
        targets = _notice_targets(notice)
        if "enige uitgang" in str(notice.get("reden") or ""):
            outlet = f" naar segment {targets}" if targets else ""
            return (
                "Afvoer uit lus onzeker",
                f"De doorvoer van lus {segment} via de enige open uitgang{outlet} is onzeker.",
                "Controleer de verdeelregel in de lus en hoeveel water de uitgang kan bereiken.",
            )
        exits = f" naar segmenten {targets}" if targets else ""
        return (
            "Afvoer uit lus onzeker",
            f"De verdeling van de afvoer uit lus {segment}{exits} is onbekend.",
            "Controleer welke uitgang water afvoert en hoeveel van de nettoaanvoer daarheen gaat.",
        )
    if "rijkswater" in lower:
        return (
            "Bij rijkswater",
            reason,
            "Controleer de verbinding met het rijkswater en leg de bestemming vast als de aansluiting is bevestigd.",
        )
    if "alle uitgaande passages gesloten" in lower or "alle uitgangen" in lower:
        if inlet and blocked and set(blocked) == set(base_blocked):
            exits = (
                "beide uitgaande waterlopen"
                if len(blocked) == 2
                else "alle uitgaande verbindingen"
            )
            explanation = (
                f"De basisrun sluit {exits} bij {inlet} omdat het als inlaat is ingesteld "
                "en voor dit scenario geen debiet is opgegeven."
            )
        elif len(blocked) == 1:
            (target,) = blocked
            explanation = f"Op segment {segment} blijft afvoer achter omdat de verbinding naar segment {target} dicht is."
        elif blocked:
            targets = ", ".join(map(str, sorted(blocked)))
            explanation = f"Op segment {segment} blijft afvoer achter omdat de verbindingen naar segmenten {targets} dicht zijn."
        else:
            explanation = f"Voor de resterende afvoer op segment {segment} is geen open verbinding vastgelegd."
        return (
            "Onverdeelde afvoer op segment",
            explanation,
            f"Controleer langs welke route de resterende afvoer van segment {segment} kan wegstromen.",
        )
    if "lus zonder open uitgang" in lower:
        return (
            "Lus zonder open uitgang",
            f"Het water kan lus {segment} via geen enkele uitgang verlaten.",
            "Controleer de stroomrichtingen en de stand van de kunstwerken aan de rand van de lus.",
        )
    if lower.startswith("lokale afvoer tussen splitsing en inlaat"):
        return (
            "Lokale afvoer vóór inlaat",
            f"Op segment {segment} blijft lokale afvoer van na de splitsing over.",
            "Volg de waterloop tussen de splitsing en de inlaat. Controleer waar het lokale overschot heen kan.",
        )
    if "vaste inlaatvraag" in lower or "inlaatvraag bereikt" in lower:
        return (
            "Onverdeelde afvoer na begrensde inlaat",
            f"De aanvoer bij segment {segment} is groter dan de opgegeven doorvoer.",
            "Controleer de inlaatvraag voor dit scenario en volg de route van het overschot bij de inlaat.",
        )
    if "inlaat dicht of begrensd" in lower:
        return (
            "Inlaat dicht of begrensd",
            f"Er is bij segment {segment} geen open zijtak gevonden voor het water dat de inlaat niet doorlaat.",
            "Controleer de opgegeven doorvoer en waar het overschot kan afwateren.",
        )
    if "restant na toepassing" in lower:
        return (
            "Niet alles verdeeld",
            f"De ingestelde debietregels wijzen een deel van de aanvoer bij segment {segment} "
            "aan geen enkele uitgang toe.",
            "Controleer het ingestelde debiet of maximum van elke uitgang en bepaal welke waterloop het restant hoort te ontvangen.",
        )
    return (
        "Niet alles verdeeld",
        reason.split(". ", 1)[0].rstrip(".") + "."
        if reason
        else f"Bij segment {segment} blijft een deel van de aanvoer onverdeeld.",
        "Volg de uitgaande passages en controleer de verdeelregels voor dit scenario.",
    )


def _upstream_loops(area, control, loop_notices, uncertain_parents):
    """Trace recorded uncertain loop exits through downstream lower-bound results."""
    origins = defaultdict(set)
    if not loop_notices or not uncertain_parents:
        return origins
    debieten = load(area, "debieten")
    active = load(control, "actieve_passages")
    if debieten is None or active is None or "status" not in debieten.fields().names():
        return origins
    debieten.setSubsetString("\"status\" = 'ondergrens'")
    partial = {feature["segment_id"] for feature in debieten.getFeatures()}
    downstream = defaultdict(list)
    for edge in active.getFeatures():
        source, target = edge["van_segment"], edge["naar_segment"]
        if source in partial and target in partial:
            if target not in uncertain_parents or source in uncertain_parents[target]:
                downstream[source].append(target)
    for loop, notice in loop_notices.items():
        targets = _notice_targets(notice)
        if not targets:
            continue
        for outlet in map(int, targets.split(",")):
            pending = [outlet] if outlet in partial else []
            origin = (loop, outlet)
            while pending:
                segment = pending.pop()
                if origin not in origins[segment]:
                    origins[segment].add(origin)
                    pending.extend(downstream[segment])
    return origins


def _flow_issues(scenario, notices):
    area = Path(scenario["area"])
    control = _scenario_controls(scenario)
    unallocated = list(records(load(control, "onverdeelde_afvoer")))
    destinations = list(records(load(control, "balansposten")))
    missing_ids = {
        row["segment_id"]
        for row, _ in destinations
        if row.get("segment_id")
        and row.get("bestemming") in {"bestemming_onbekend", "lusverdeling_onzeker"}
    }
    endpoints = {}
    if missing_ids:
        debieten = load(area, "debieten")
        identifiers = ",".join(str(int(segment)) for segment in sorted(missing_ids))
        debieten.setSubsetString(f'"segment_id" IN ({identifiers})')
        endpoints = {
            row["segment_id"]: QgsGeometry.fromPointXY(geometry.asPolyline()[-1])
            for row, geometry in records(debieten)
            if geometry.asPolyline()
        }

    blocked = defaultdict(set)
    base_blocked = defaultdict(set)
    for passage, _ in records(load(control, "geblokkeerde_passages")):
        blocked[passage.get("van_segment")].add(passage["naar_segment"])
        if passage.get("in_basis"):
            base_blocked[passage["van_segment"]].add(passage["naar_segment"])
    classifications = list(records(load(control, "kunstwerkclassificaties")))
    point_links = list(records(load(control, "koppelingen_waterverdeling")))
    inlets = _inlets_without_setting(classifications, scenario, blocked, base_blocked)
    managed_outlets = _managed_outlet_passages(
        records(load(control, "verdeelrelaties")), point_links, classifications
    )
    links = defaultdict(list)
    for link, _ in point_links:
        links[link.get("segment_id"), link.get("code")].append(link)
    loop_notices = {
        row["segment_id"]: row
        for row, _ in notices
        if row.get("reden")
        in {
            "Lus met meerdere open uitgangen.",
            "Interne regel of beschikbare afvoer maakt de doorvoer naar de enige uitgang onzeker.",
        }
    }
    uncertain_remainders = {
        (row["segment_id"], row.get("q_bekend_m3s"))
        for row, _ in destinations
        if row.get("bestemming") in {"onverdeeld", "restant_inlaat"}
        and row.get("q_onzeker")
    }
    issue_points = [
        (
            {
                "code": str(row["segment_id"]),
                "soort": "Lustak zonder bekende bestemming",
                "reden": row["verdeling"],
                "passages": row.get("kandidaattakken"),
                "controlevraag": "Is dit een uitlaat of ontbreekt een aansluiting op de volgende waterloop?",
            },
            geometry,
        )
        for row, geometry in notices
        if row.get("reden") == "Lustak eindigt zonder bekende bestemming."
    ]
    for row, geometry in unallocated + destinations:
        state = row.get("bestemming")
        if state is not None:
            geometry = endpoints.get(row.get("segment_id"))
            if geometry is None or state not in {
                "bestemming_onbekend",
                "lusverdeling_onzeker",
            }:
                continue
        if not row.get("reden") and state is None:
            continue
        segment = row.get("segment_id")
        candidates = links.get((segment, row.get("kunstwerkcode")), ())
        category, reason, question = _result_issue(
            row,
            state,
            blocked=blocked[segment],
            base_blocked=base_blocked[segment],
            inlet=inlets.get((row.get("kunstwerkcode"), segment)),
            link=candidates[0] if len(candidates) == 1 else None,
            notice=loop_notices.get(segment),
        )
        # Een sluiting in het basisnet is geen kaartwaarschuwing over een geregelde groepsuitgang.
        if (
            state is None
            and category == "Onverdeelde afvoer op segment"
            and blocked[segment]
            and blocked[segment]
            <= managed_outlets.get((row.get("kunstwerkcode"), segment), set())
        ):
            continue
        quantity = row.get("q_onverdeeld_m3s", row.get("q_bekend_m3s"))
        if category == "Onverdeelde afvoer na begrensde inlaat" and not (
            quantity is not None and quantity > 0
        ):
            continue
        uncertain = bool(row.get("q_onzeker")) or (
            state is None and (segment, quantity) in uncertain_remainders
        )
        amount = _control_amount(quantity, uncertain=uncertain)
        issue_points.append(
            (
                {
                    "code": row.get("kunstwerkcode") or str(row.get("segment_id", "")),
                    "soort": category,
                    "reden": reason,
                    "hoeveelheid": amount,
                    "passages": row.get("kandidaattakken")
                    or (
                        ", ".join(
                            f"{segment} → {target}"
                            for target in sorted(blocked[segment])
                        )
                        if category == "Onverdeelde afvoer op segment"
                        else None
                    ),
                    "controlevraag": question,
                },
                geometry,
            )
        )

    return issue_points, loop_notices


def _uncertain_loops(control):
    loops = load(control, "lusafvoer", "Lussen met onzekere stroomroute")
    if loops is not None:
        subset = "koppelstatus = 'te beoordelen'"
        if {"q_hoofdtak_m3s", "q_retourtak_m3s", "reden"} <= set(
            loops.fields().names()
        ):
            subset += (
                " AND (q_hoofdtak_m3s IS NULL OR q_retourtak_m3s IS NULL"
                " OR COALESCE(reden, '') != 'De opgegeven verdeelregel op de keuzeknoop gaat voor de lusaanname.')"
            )
        loops.setSubsetString(subset)
    return loops


def control_layers(project, attached, prefix, scenario, crs, source_issues):
    """Use spatial findings and budget destinations saved by the calculation."""
    area = Path(scenario["area"])
    control = _scenario_controls(scenario)
    items = []
    notices = list(records(load(control, "meldingen")))
    issue_points, loop_notices = _flow_issues(scenario, notices)
    for role, name, features in (
        (
            "controle-bron",
            "Inlaten en lozingen controleren",
            source_issues,
        ),
        (
            "controle-afvoer",
            "Onverdeelde afvoer en onbekende bestemming",
            _merge_issues(issue_points),
        ),
    ):
        if features:
            layer = write_layer(
                project,
                attached,
                f"{prefix}_{role.replace('-', '_')}",
                name,
                crs,
                features,
                Qgis.WkbType.Point,
                _ISSUE_FIELDS,
            )
            style_issue_points(layer)
            items.append((role, layer))

    loops = _uncertain_loops(control)
    if loops is not None and loops.featureCount():
        style_control_point(
            loops,
            "Lussen met onzekere stroomroute",
            """concat('Lus ', "lusgroep", if("kunstwerkcode" IS NOT NULL AND to_string("kunstwerkcode") <> to_string("lusgroep"), ' · ' || "kunstwerkcode", ''))""",
            """<b>Lus [% "lusgroep" %]</b><br>[% "reden" %]""",
        )
        items.append(("controle-lus", loops))
    uncertain_parents = {}
    for row, _ in notices:
        if str(row.get("reden") or "").startswith(
            "Gedeeltelijk bekende aanvoer bij samenkomst"
        ):
            match = re.search(
                r"Onzekere aanvoer via ([-\d, ]+)\.", str(row.get("melding") or "")
            )
            if match:
                uncertain_parents[row["segment_id"]] = tuple(
                    int(s) for s in match[1].split(",")
                )
    upstream_loops = _upstream_loops(area, control, loop_notices, uncertain_parents)
    junctions = []
    for row, geometry in notices:
        if not str(row.get("reden")).startswith(
            "Gedeeltelijk bekende aanvoer bij samenkomst"
        ):
            continue
        known = row.get("q_in_m3s")
        parents = uncertain_parents.get(row["segment_id"], ())
        if parents:
            routes = ", ".join(map(str, parents))
            segments = "segment" if len(parents) == 1 else "segmenten"
            reason = f"De aanvoer via {segments} {routes} is onzeker"
            sources = sorted(
                {
                    origin
                    for parent in parents
                    for origin in upstream_loops.get(parent, ())
                }
            )
            details = ", ".join(
                f"lus {loop} (uitgang {outlet})" for loop, outlet in sources
            )
            if details:
                reason += f" door {details}"
            reason += "."
            action = f"Volg de aanvoer via {routes} bovenstrooms en controleer hoeveel water de samenkomst bereikt."
        else:
            reason = row.get("melding") or row["reden"]
            action = "Volg de inkomende waterlopen bovenstrooms en controleer waar de aanvoer onzeker wordt."
        junctions.append(
            (
                {
                    "code": str(row["segment_id"]),
                    "soort": "Aanvoer deels onbekend",
                    "reden": reason,
                    "hoeveelheid": _control_amount(known, uncertain=True),
                    "controlevraag": action,
                },
                geometry,
            )
        )
    if junctions:
        layer = write_layer(
            project,
            attached,
            f"{prefix}_controle_samenkomst",
            "Samenkomende waterlopen met onbekende aanvoer",
            crs,
            _merge_issues(junctions),
            Qgis.WkbType.Point,
            _ISSUE_FIELDS,
        )
        style_control_point(
            layer,
            "Aanvoer deels onbekend",
            '"hoeveelheid"',
            '<b>[% "code" %]</b><br>[% "reden" %]',
        )
        items.append(("controle-samenkomst", layer))
    return items, notices


def _equal_assumptions(scenario, notices):
    """Show the actual per-branch assumption from the archived calculation."""
    equal = []
    by_junction = {}
    for row, geometry in notices:
        reason = str(row.get("reden") or "")
        is_loop = reason.startswith("Lus zonder verdeelregel")
        if is_loop:
            ratio = re.search(
                r"1/(\d+) per uitgaande waterloop", str(row.get("verdeling") or "")
            )
        elif "Gelijke verdeling aangenomen" in reason:
            ratio = re.search(r"1/(\d+) per tak", reason)
        else:
            continue
        if ratio:
            count = int(ratio.group(1))
        elif "(50/50)" in reason:
            count = 2
        else:
            continue
        if count <= 1:
            continue
        kind = "per lusuitgang" if is_loop else "per tak"
        share = "⅓" if count == 3 else f"{100 / count:g}%".replace(".", ",")
        targets = _notice_targets(row)
        segment = str(row.get("segment_id", ""))
        amount = row.get("q_in_m3s")
        member = f"{'Lus' if is_loop else 'Segment'} {segment}"
        contribution = (
            f"{member} levert {_control_amount(amount)}."
            if amount is not None
            else f"De totale aanvoer uit {member.lower()} is onbekend."
        )
        if amount is None and row.get("verdeling"):
            contribution += " " + row["verdeling"]
        # Several incoming segments can share the same physical split and rule.
        # Each loop is a separate flow balance, even at a coincident point.
        key = None
        if targets and not is_loop and not geometry.isEmpty():
            key = (
                bytes(geometry.asWkb()),
                tuple(sorted(map(int, targets.split(",")))),
                count,
            )
            if key in by_junction:
                prior = by_junction[key]
                prior["code"] += ", " + segment
                prior["aanvoer"] += " " + contribution
                prior["bronmelding"] += "\n" + str(row.get("melding") or reason)
                continue
        explanation = (
            f"De nettoaanvoer uit de lus is gelijk verdeeld over {count} open uitgangen."
            if is_loop
            else f"Zonder verdeelregel krijgt elke uitgaande tak {share} van de aanvoer."
        )
        feature = {
            "code": segment,
            "soort": kind,
            "aandeel_pct": 100 / count,
            "label": f"{share} {kind}",
            "reden": explanation,
            "aanvoer": contribution,
            "bronmelding": row.get("melding") or reason,
            "controlevraag": "Vergelijk de verdeling over deze uitgangen met de werkelijke afvoer. "
            "Leg een verdeelregel vast als de aandelen verschillen.",
        }
        equal.append((feature, geometry))
        if key is not None:
            by_junction[key] = feature
    control = _scenario_controls(scenario)
    for row, geometry in records(load(control, "verdeeltakken")):
        share = row.get("aandeel_pct")
        if row.get("herkomst") != "gelijke inlaatvraag" or share is None:
            continue
        label = f"{share:.4g}% van de inlaatvraag per aanvoerarm".replace(".", ",")
        arm = (
            f"{row.get('van_segment')} → {row.get('naar_segment')}"
            if (
                row.get("van_segment") is not None
                and row.get("naar_segment") is not None
            )
            else None
        )
        detail = " ".join(
            f"{name} {_control_amount(row[field])}."
            for field, name in (
                ("q_doel_arm_m3s", "Doel bij de inlaat"),
                ("q_lokaal_aanloop_m3s", "Lokale afvoer onderweg"),
                ("q_deelvraag_m3s", "Gevraagd bij de splitsing"),
                ("q_ingelaten_m3s", "Via deze arm ingelaten"),
            )
            if row.get(field) is not None
        )
        equal.append(
            (
                {
                    "code": row.get("kunstwerkcode"),
                    "soort": "Aanvoerarm",
                    "aandeel_pct": share,
                    "label": label,
                    "reden": f"De inlaatvraag bij {row.get('kunstwerkcode') or 'dit kunstwerk'} "
                    "is gelijk verdeeld over de aanvoerarmen. De lokale afvoer onderweg telt mee."
                    + (f" Deze arm begint bij passage {arm}." if arm else ""),
                    "aanvoer": detail,
                    "controlevraag": "Controleer welk deel van de inlaatvraag via deze aanvoerarm moet worden geleverd.",
                },
                geometry,
            )
        )
    return equal


def equal_assumption_layer(project, attached, prefix, scenario, crs, notices):
    equal = _equal_assumptions(scenario, notices)
    if not equal:
        return None
    fields = dict.fromkeys(
        ("code", "soort", "label", "reden", "aanvoer", "controlevraag", "bronmelding"),
        QMetaType.Type.QString,
    )
    fields["aandeel_pct"] = QMetaType.Type.Double
    layer = write_layer(
        project,
        attached,
        f"{prefix}_gelijke_verdeling",
        "Automatisch gelijk verdeelde afvoer",
        crs,
        equal,
        Qgis.WkbType.Point,
        fields,
    )
    style_control_point(
        layer,
        "Automatisch gelijk verdeelde afvoer",
        '"label"',
        """<b>[% "label" %]</b><br>[% "reden" %]""",
        through_scale=10000,
    )
    return layer


def attention_layer(project, attached, prefix, scenario, crs):
    """Combineer de vier soorten aandachtspunten voor één afvoerkaart."""
    control = _scenario_controls(scenario)
    notices = list(records(load(control, "meldingen")))
    issues, _ = _flow_issues(scenario, notices)
    features = [
        (row, geometry)
        for row, geometry in _merge_issues(issues)
        if row["soort"] in {"Bestemming onbekend", "Lustak zonder bekende bestemming"}
    ]
    for row, geometry in records(_uncertain_loops(control)):
        features.append(
            (
                {
                    "code": str(row["lusgroep"]),
                    "soort": "Lus met onzekere stroomroute",
                    "reden": row.get("reden"),
                    "kunstwerkcode": row.get("kunstwerkcode"),
                    "hoofdtak_segment_id": row.get("hoofdtak_segment_id"),
                    "retour_segment_id": row.get("retour_segment_id"),
                },
                geometry,
            )
        )
    for row, geometry in _equal_assumptions(scenario, notices):
        features.append(
            (
                {
                    **row,
                    "verdeling": row["soort"],
                    "soort": "Gelijke verdeling aangenomen",
                },
                geometry,
            )
        )
    features = [(row, geom) for row, geom in features if not geom.isEmpty()]
    if not features:
        return None
    fields = dict.fromkeys(
        (
            "code",
            "soort",
            "reden",
            "controlevraag",
            "hoeveelheid",
            "passages",
            "kunstwerkcode",
            "verdeling",
            "label",
            "aanvoer",
            "bronmelding",
        ),
        QMetaType.Type.QString,
    )
    fields["aandeel_pct"] = QMetaType.Type.Double
    fields["hoofdtak_segment_id"] = QMetaType.Type.LongLong
    fields["retour_segment_id"] = QMetaType.Type.LongLong
    layer = write_layer(
        project,
        attached,
        f"{prefix}_aandachtspunten",
        "Aandachtspunten",
        crs,
        features,
        Qgis.WkbType.Point,
        fields,
    )
    style_attention_points(layer, Counter(row["soort"] for row, _ in features))
    return layer


def group_layers(project, attached, prefix, scenario, crs):
    """Return one group with observed inlets and outlets for each computed division."""
    archive = _latest_snapshot(scenario)
    control = _scenario_controls(scenario)
    definitions = {
        row["verdeelgroepid"]: row
        for row, _ in records(load(archive, "verdeelgroep"))
        if row.get("verdeelgroepid")
    }
    points = {
        row["verdeelpuntid"]: (row, geometry)
        for row, geometry in records(load(archive, "verdeelpunt"))
        if row.get("verdeelpuntid")
    }
    for row, geometry in records(load(control, "koppelingen_waterverdeling")):
        if row.get("verdeelpuntid"):
            points.setdefault(row["verdeelpuntid"], (row, geometry))

    source_groups = {
        row["groep"].casefold().replace(" ", "_"): row["groep"]
        for row, _ in records(load(archive, "verdeelgroepen"))
        if row.get("groep")
    }
    metadata = _management_metadata(archive)
    friendly_names = {
        code: name
        for group in metadata.get("aansluitingen", {}).values()
        for name, details in group.items()
        if (code := details.get("code"))
    }
    relations = defaultdict(list)
    for row, geometry in records(load(control, "verdeelrelaties")):
        relations[row.get("verdeelgroepid")].append((row, geometry))
    layers = []
    for index, (group, location) in enumerate(records(load(control, "verdeelgroepen"))):
        identifier = group["verdeelgroepid"]
        code = group.get("code") or identifier
        name = definitions.get(identifier, {}).get("naam") or source_groups.get(
            str(code).casefold()
        )
        if not name:
            name = str(code).replace("_", " ")
            if name.isupper():
                name = name.capitalize()
        members = {"In": [], "Uit": []}
        diagram = []
        point_legend = {"In": [], "Uit": []}
        scheme_legend = {"In": [], "Uit": []}
        for key, (relation, line) in enumerate(relations[identifier]):
            source = relation.get("vanverdeelpuntid")
            destination = relation.get("naarverdeelpuntid")
            boundary = relation.get("grensbestemming")
            direction, point = (
                ("In", source) if source is not None else ("Uit", destination)
            )
            value = relation.get("q_m3s")
            known = relation.get("q_bekend_m3s")
            amount = _discharge_text(value, known)
            if boundary:
                label = f"{relation.get('code') or str(boundary).upper()} · {amount}"
                point_legend[direction].append((label, None))
                scheme_legend[direction].append((label, None))
                continue
            details, geometry = points.get(point, ({}, QgsGeometry()))
            label = (
                friendly_names.get(details.get("code"))
                or details.get("naam")
                or relation.get("code")
                or details.get("code")
                or direction
            )
            summary = f"{label} · {amount}"
            row = {
                "code": details.get("code"),
                "aansluiting": label,
                "richting": direction,
                "relatie": key,
                "toestand": relation.get("toestand"),
                "label": summary,
                "q_m3s": value,
                "q_bekend_m3s": known,
                "q_onzeker": relation.get("q_onzeker"),
                "vraag_m3s": relation.get("vraag_m3s"),
                "maximum_m3s": relation.get("maximum_m3s"),
                "reden": relation.get("reden"),
            }
            point_key = None
            if not geometry.isEmpty():
                members[direction].append((row, geometry))
                point_key = key
            point_legend[direction].append((summary, point_key))

            line_key = None
            if not line.isEmpty() and line.length() > 0:
                diagram.append((row, line))
                line_key = key
            scheme_legend[direction].append((summary, line_key))

        slug = f"{prefix}_verdeelgroep_{index}"
        fields = dict.fromkeys(
            ("code", "aansluiting", "richting", "toestand", "label", "reden"),
            QMetaType.Type.QString,
        )
        fields.update(
            q_m3s=QMetaType.Type.Double,
            q_bekend_m3s=QMetaType.Type.Double,
            q_onzeker=QMetaType.Type.Bool,
            vraag_m3s=QMetaType.Type.Double,
            maximum_m3s=QMetaType.Type.Double,
            relatie=QMetaType.Type.Int,
        )
        incoming = _discharge_text(group.get("q_in_m3s"), group.get("q_in_bekend_m3s"))
        known_delivered = group.get("q_uit_bekend_m3s")
        uncertain = any(row.get("q_m3s") is None for row, _ in relations[identifier])
        delivered = _discharge_text(
            None if uncertain else known_delivered, known_delivered
        )
        totals = {"In": f"Aanvoer · {incoming}", "Uit": f"Afvoer · {delivered}"}
        layers_by_direction = []
        tip = """<b>[% "aansluiting" %]</b> · [% "richting" %]<br>[% "label" %] · [% "toestand" %]<br>[% "reden" %]"""
        direction_colors = {"In": "#176fbc", "Uit": "#ab4400"}
        for direction, title, symbol in (
            ("In", f"Aanvoer naar {name}", "triangle"),
            ("Uit", f"Afvoer vanuit {name}", "square"),
        ):
            layer = write_layer(
                project,
                attached,
                f"{slug}_{direction.lower()}",
                title,
                crs,
                members[direction],
                Qgis.WkbType.Point,
                fields,
            )
            prefix_label = "Aanvoer" if direction == "In" else "Afvoer"
            style_point(
                layer,
                symbol,
                direction_colors[direction],
                4.0,
                f"'{prefix_label} · ' || \"label\"",
                tip,
                through_scale=65000,
                important=True,
                separate_directions=direction,
            )
            if direction == "In":
                layer.renderer().symbol().symbolLayer(0).setStrokeColor(
                    QColor("#00406c")
                )
            sizes = "4.1, 3.45" if direction == "In" else "3.8, 3.45"
            layer.renderer().symbol().setDataDefinedSize(
                responsive_size(f"scale_linear(@map_scale, 26000, 250000, {sizes})")
            )
            root = QgsRuleBasedRenderer.Rule(None)
            _add_direction_legend(
                root,
                totals[direction],
                point_legend[direction],
                layer.renderer().symbol(),
            )
            layer.setRenderer(QgsRuleBasedRenderer(root))
            layers_by_direction.append(layer)
        scheme = write_layer(
            project,
            attached,
            f"{slug}_schema",
            "Waterverdeling (m³/s)",
            crs,
            diagram,
            Qgis.WkbType.LineString,
            fields,
        )
        root = QgsRuleBasedRenderer.Rule(None)
        for direction, color in direction_colors.items():
            symbol = QgsLineSymbol.createSimple(
                {"line_color": "white", "line_width": "1.25"}
            )
            route = QgsLineSymbol.createSimple(
                {"line_color": color, "line_width": "0.8", "line_style": "dash"}
            )
            symbol.appendSymbolLayer(route.symbolLayer(0).clone())
            arrow = QgsMarkerLineSymbolLayer(True)
            # Keep arrow positions stable when the edge of the map clips a route.
            symbol.setClipFeaturesToExtent(False)
            arrow.setPlacements(Qgis.MarkerLinePlacement.Interval)
            arrow.setIntervalUnit(Qgis.RenderUnit.MapUnits)
            arrow.setOffsetAlongLineUnit(Qgis.RenderUnit.MapUnits)
            length = "length($geometry)"
            long_route = f"{length} > 3500"
            if direction == "In":
                interval = f"2 * {length}"
                offset = f"{length} * if({long_route}, 0.52, 0.68)"
            else:
                spacing = (
                    "scale_linear(@map_scale, 26000, 250000, 19, 6.8) "
                    "* @map_scale / 1000"
                )
                interval = f"{length} / max(1, floor({length} / ({spacing})))"
                offset = f"({interval}) / 2"
            arrow.setDataDefinedProperty(
                QgsSymbolLayer.PropertyInterval, QgsProperty.fromExpression(interval)
            )
            arrow.setDataDefinedProperty(
                QgsSymbolLayer.PropertyOffsetAlongLine,
                QgsProperty.fromExpression(offset),
            )
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="30" height="15" viewBox="0 0 30 15">'
                f'<path d="M1 5.5 H13 L10.5 1 L29 7.5 L10.5 14 L13 9.5 H1 Z" fill="{color}" '
                'stroke="white" stroke-width="1.25" stroke-linejoin="round"/></svg>'
            )
            glyph = QgsSvgMarkerSymbolLayer(
                "base64:" + b64encode(svg.encode()).decode(), 5.0
            )
            head = QgsMarkerSymbol([glyph])
            head.setDataDefinedSize(
                QgsProperty.fromExpression(
                    "scale_linear(@map_scale, 26000, 250000, 6.4, 4.8)"
                )
            )
            arrow.setSubSymbol(head)
            symbol.appendSymbolLayer(arrow)
            if direction == "In":
                second_arrow = arrow.clone()
                second_arrow.setDataDefinedProperty(
                    QgsSymbolLayer.PropertyOffsetAlongLine,
                    QgsProperty.fromExpression(f"0.83 * {length}"),
                )
                second_arrow.setDataDefinedProperty(
                    QgsSymbolLayer.Property.LayerEnabled,
                    QgsProperty.fromExpression(long_route),
                )
                symbol.appendSymbolLayer(second_arrow)
            _add_direction_legend(
                root, totals[direction], scheme_legend[direction], symbol
            )
        unallocated = group.get("q_onverdeeld_m3s")
        if unallocated is not None and unallocated > 1e-12:
            remainder = QgsRuleBasedRenderer.Rule(None)
            remainder.setLabel(f"Onverdeeld · {_discharge_text(unallocated)}")
            remainder.setFilterExpression("FALSE")
            root.appendChild(remainder)
        scheme.setRenderer(QgsRuleBasedRenderer(root))
        style_feature_details(scheme, '"label"', tip, through_scale=65000)
        center = None
        if not location.isEmpty():
            center = load(control, "verdeelgroepen", f"Locatie {name}")
            group_filter = QgsExpression.createFieldEqualityExpression(
                "verdeelgroepid", identifier
            )
            if not center.setSubsetString(group_filter):
                raise ValueError(
                    f"Kan de locatie van verdeelgroep {name} niet selecteren."
                )
            caption = QgsExpression.quotedString(name)
            if "naam" not in center.fields().names():
                center.addExpressionField(
                    caption, QgsField("naam", QMetaType.Type.QString)
                )
            center.setReadOnly(True)
            style_point(
                center,
                "diamond",
                "#00a846",
                5.0,
                caption,
                "[% " + caption + " %]",
                through_scale=None,
                important=True,
            )
            symbol = center.renderer().symbol()
            symbol.symbolLayer(0).setStrokeColor(QColor("#155331"))
            symbol.setDataDefinedSize(
                responsive_size("scale_linear(@map_scale, 26000, 250000, 4.4, 3.65)")
            )
            settings = center.labeling().settings()
            settings.placement = Qgis.LabelPlacement.OverPoint
            settings.quadOffset = QgsPalLayerSettings.QuadrantRight
            settings.zIndex = 100
            properties = settings.dataDefinedProperties()
            properties.setProperty(
                QgsPalLayerSettings.Size,
                QgsProperty.fromExpression(
                    "scale_linear(@map_scale, 26000, 250000, 10.5, 8.5)"
                ),
            )
            properties.setProperty(
                QgsPalLayerSettings.OffsetXY,
                QgsProperty.fromExpression(
                    "array(scale_linear(@map_scale, 26000, 250000, 3.2, 3), 0)"
                ),
            )
            settings.setDataDefinedProperties(properties)
            style_group_label(settings)
            center.labeling().setSettings(settings)
        layers.append((identifier, name, center, *layers_by_direction, scheme))
    return layers


def _add_direction_legend(root, total, entries, symbol):
    heading = QgsRuleBasedRenderer.Rule(None)
    heading.setLabel(total)
    for label, relation_key in entries:
        item = QgsRuleBasedRenderer.Rule(
            symbol.clone() if relation_key is not None else None
        )
        item.setLabel(label)
        if relation_key is None:
            # Keep connections without geometry visible in the legend only.
            item.setFilterExpression("FALSE")
        else:
            expression = QgsExpression.createFieldEqualityExpression(
                "relatie", relation_key
            )
            item.setFilterExpression(expression)
        heading.appendChild(item)
    root.appendChild(heading)


def _discharge_text(value, known=None):
    if value is not None:
        return f"{discharge_number(value)} m³/s"
    if known is not None and known > 0:
        return f"minstens {discharge_number(known)} m³/s"
    return "debiet onbekend"
