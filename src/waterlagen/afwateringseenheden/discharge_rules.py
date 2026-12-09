"""Lees seizoensregels en koppel ze aan passages in de geopende basisrun."""

import json
from collections import defaultdict
from dataclasses import dataclass, field, replace
from math import fsum, isfinite
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5
from zipfile import ZipFile

import geopandas as gpd
import pandas as pd
import pyogrio
from shapely.geometry import Point

from waterlagen._geopandas import read_file

from .classificatiebron import normaliseer_klassen
from .specific_discharge import Flow, Passage, Rule, RuleKind
from .upstream_classes import assess
from .upstream_network import CompletedRun

SEASONS = {"zomer": "zomer", "droge-zomer": "zomer_droog", "winter": "winter"}
POINTS_LAYER = "verdeelpunten"
RULES_TABLE = "verdeelregels"
LABELS: dict[str, RuleKind] = {
    "debiet (m³/s)": "debiet",
    "maximumdebiet (m³/s)": "maximum",
    "percentage van de aanvoer (%)": "percentage",
    "debiet": "debiet",
    "maximum": "maximum",
    "percentage": "percentage",
}


@dataclass
class SourceRules:
    points: gpd.GeoDataFrame
    branches: pd.DataFrame = field(default_factory=pd.DataFrame)


@dataclass
class PreparedRules:
    points: list[dict] = field(default_factory=list)
    branches: list[dict] = field(default_factory=list)
    rules: dict[Passage, Rule] = field(default_factory=dict)
    uncertain: set[int] = field(default_factory=set)
    outlets: set[Passage] = field(default_factory=set)
    open_intakes: set[Passage] = field(default_factory=set)
    intake_passages: dict[str, Passage] = field(default_factory=dict)
    terminal_outlets: set[int] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Placement:
    edge: Passage | None
    status: str
    reason: str = ""
    mode: str = "bronlocatie"
    distance: float = 0.0
    alternative: int | None = None
    uncertain: int | None = None
    approach: tuple[int, ...] = ()


def _text(row: pd.Series, name: str) -> str:
    value = row.get(name)
    return "" if pd.isna(value) else str(value).strip()


def _normalized(points: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    fields = {
        "code_1": "code",
        "object": "objecttype",
        "type_kunstwerk": "objecttype",
        "droge_zomer": "zomer_droog",
    }
    names = {str(c).casefold().replace(" ", "_"): c for c in points}
    rename = {
        original: fields.get(name, name)
        for name, original in names.items()
        if fields.get(name, name) == name or fields[name] not in names
    }
    return points.rename(columns=rename)


def read_rule_source(path: Path) -> SourceRules:
    """Lees een Waterlagen-GeoPackage of de lokale Wateraanvoersysteem-levering."""
    if not path.exists():
        raise ValueError(f"Het bestand met verdeelpunten bestaat niet: {path}")
    if path.suffix.casefold() in {".zip", ".gdb"}:
        data = str(path)
        if path.suffix.casefold() == ".zip":
            with ZipFile(path) as archive:
                geodatabases = {
                    member[: member.casefold().index(".gdb/") + 4]
                    for member in archive.namelist()
                    if ".gdb/" in member.casefold()
                }
            if len(geodatabases) != 1:
                raise ValueError(
                    "Het archief moet precies één FileGDB met Wateraanvoersysteem bevatten."
                )
            data = f"/vsizip/{path.as_posix()}/{geodatabases.pop()}"
        layer = "Wateraanvoersysteem"
        branches = pd.DataFrame()
    elif path.suffix.casefold() == ".gpkg":
        layers = set(pyogrio.list_layers(path)[:, 0])
        layer = POINTS_LAYER
        if layer not in layers:
            if "Wateraanvoersysteem" in layers:
                layer = "Wateraanvoersysteem"
            else:
                raise ValueError(f"{path.name} vereist een puntenlaag {POINTS_LAYER}.")
        branches = (
            pyogrio.read_dataframe(path, layer=RULES_TABLE, read_geometry=False)
            if RULES_TABLE in layers
            else pd.DataFrame()
        )
    else:
        raise ValueError("Kies een GeoPackage, FileGDB of het lokale ZIP-bronarchief.")

    points = _normalized(
        read_file(
            data if path.suffix.casefold() != ".gpkg" else path,
            layer=layer,
            fid_as_index=True,
        )
    )
    if (
        points.crs is None
        or not (points.geom_type.eq("Point") & ~points.geometry.is_empty).all()
    ):
        raise ValueError(f"{layer} vereist punten met een geldig CRS.")

    # FUNCTIE uit de oorspronkelijke levering beschrijft de rol. RIBASIM
    # geeft de klasse die Waterlagen voor de richting van de passage gebruikt.
    if "ribasim" in points:
        points["bronfunctie"] = points["functie"]
        points["functie"] = points.pop("ribasim")
    if "bronbestand" not in points:
        points["bronbestand"] = str(path.resolve())
    if "bronlaag" not in points:
        points["bronlaag"] = layer
    if "bron_fid" not in points:
        points["bron_fid"] = points.index
    if "punt_id" not in points:
        ids = points.get("globalid", points.index.to_series())
        points["punt_id"] = [
            str(
                uuid5(
                    NAMESPACE_URL,
                    f"{path.resolve().as_uri()}#{layer}/{i if pd.isna(identifier) else identifier}",
                )
            )
            for i, identifier in zip(points.index, ids, strict=True)
        ]
    ids = points.punt_id.astype("string").str.strip()
    if ids.isna().any() or ids.eq("").any() or ids.duplicated().any():
        raise ValueError("Elk verdeelpunt vereist een unieke, gevulde punt_id.")
    points["punt_id"] = ids
    if not branches.empty:
        fields = {"punt_id", "in_waterloop", "uit_waterloop"}
        if not fields <= set(branches) or not branches.punt_id.isin(ids).all():
            raise ValueError(
                f"{RULES_TABLE} vereist punt_id, in_waterloop en uit_waterloop bij bestaande punten."
            )
    return SourceRules(points.reset_index(drop=True), branches)


def read_season_value(raw: str, kind_label: str = "") -> Rule | None:
    """Lees een seizoenswaarde, met behoud van het onderscheid tussen leeg en nul."""
    if not raw:
        return None
    raw = raw.strip()
    percent = raw.endswith("%")
    kind = (
        LABELS.get(kind_label.casefold())
        if kind_label
        else ("percentage" if percent else "debiet")
    )
    if kind is None or (percent and kind != "percentage"):
        raise ValueError("Soort waarde en eenheid komen niet overeen.")
    try:
        value = float(raw.removesuffix("%").strip().replace(",", "."))
    except ValueError as cause:
        raise ValueError("De bronwaarde is geen geldig getal.") from cause
    if not isfinite(value) or value < 0 or (kind == "percentage" and value > 100):
        raise ValueError(
            "Ongeldige bronwaarde. Gebruik een niet-negatief getal of een percentage van 0 tot 100."
        )
    return Rule(kind, value)


def _identity(row: pd.Series) -> tuple[str, str, str]:
    return (
        (_text(row, "kunstwerkcode") or _text(row, "code")).casefold(),
        (_text(row, "kunstwerktype") or _text(row, "objecttype")).casefold(),
        _text(row, "waterbeheercode"),
    )


def _merge_sources(
    run: CompletedRun, base: gpd.GeoDataFrame, overrides: SourceRules | None
) -> tuple[gpd.GeoDataFrame, dict[str, pd.DataFrame]]:
    if overrides is None:
        return base, {}
    points = overrides.points.to_crs(run.network.crs).copy()
    if "functie" not in points:
        raise ValueError(f"{POINTS_LAYER} vereist een kolom Functie.")
    for source, target in (("code", "kunstwerkcode"), ("objecttype", "kunstwerktype")):
        if source in points:
            points[target] = points[source]
    normaliseer_klassen(points, "functie")
    by_identity: dict[tuple[str, str], list[int]] = defaultdict(list)
    for index, row in base.iterrows():
        code, kind, _ = _identity(row)
        if code:
            by_identity[code, kind].append(index)

    replaced, matched, missing = set(), [], []
    for _, row in points.iterrows():
        code, kind, authority = _identity(row)
        candidates = [
            i
            for i in by_identity[code, kind]
            if (
                not authority
                or not _identity(base.loc[i])[2]
                or authority == _identity(base.loc[i])[2]
            )
            and row.geometry.distance(base.at[i, "geometry"]) <= run.tolerance
        ]
        if len(candidates) == 1:
            index = candidates[0]
            replaced.add(index)
            original = base.loc[index]
            for field in (
                "nen3610id",
                "koppelbron",
                "koppelstatus",
                "kandidaten",
                "passages",
                "beoordelingsreden",
            ):
                row[field] = original.get(field)
            row["basis_punt_id"] = original.get("punt_id")
            if not _text(row, "bronfunctie"):
                row["bronfunctie"] = original.get("bronfunctie")
            if _text(row, "classificatie") != _text(original, "classificatie"):
                row["koppelstatus"] = "te beoordelen"
                row["beoordelingsreden"] = (
                    "De scenarioregel wijkt af van de basisclassificatie. Kies zo nodig een eigen inlatenbestand."
                )
            matched.append(row)
        elif candidates:
            row["koppelstatus"] = "te beoordelen"
            row["beoordelingsreden"] = (
                "Meerdere opgeslagen kunstwerken passen bij de scenarioregel."
            )
            matched.append(row)
        else:
            missing.append(row)
    if missing:
        assessed, _ = assess(
            run, gpd.GeoDataFrame(missing, geometry="geometry", crs=run.network.crs)
        )
        matched.extend(row for _, row in assessed.iterrows())
    frame = gpd.GeoDataFrame(
        pd.concat(
            [base.drop(index=list(replaced)), pd.DataFrame(matched)], ignore_index=True
        ),
        geometry="geometry",
        crs=run.network.crs,
    )
    branches = (
        {
            str(identifier): group
            for identifier, group in overrides.branches.groupby("punt_id")
        }
        if not overrides.branches.empty
        else {}
    )
    return frame, branches


def _edge_rows(row: pd.Series, field: str) -> list[Passage]:
    return [tuple(edge) for edge in json.loads(_text(row, field) or "[]")]


def _splitting_point(
    run: CompletedRun,
    open_graph: dict[int, set[int]],
    parents: dict[int, set[int]],
    start: int,
    *,
    follow_tributaries: bool,
) -> Placement:
    # Stop on each upstream route at its first split. A tributary without a
    # split contributes water but cannot determine the percentage.
    next_segment: dict[int, int] = {}
    pending = [start]
    candidates: list[Passage] = []
    while pending:
        current = pending.pop()
        upstream = parents.get(current, set())
        if len(upstream) > 1 and not follow_tributaries:
            return Placement(
                None, "te beoordelen", "Op de aanloop ligt een samenkomst."
            )
        for source in upstream:
            if len(open_graph[source]) > 1:
                candidates.append((source, current))
            elif source == start or source in next_segment:
                return Placement(
                    None, "te beoordelen", "De aanloop loopt door een lus."
                )
            else:
                next_segment[source] = current
                pending.append(source)

    if not candidates:
        return Placement(
            None, "te beoordelen", "Stroomopwaarts is geen splitsing gevonden."
        )
    if len(candidates) > 1:
        sources = {source for source, _ in candidates}
        if len(sources) == 1:
            return Placement(
                None,
                "te beoordelen",
                "Meerdere takken van dezelfde splitsing bereiken het kunstwerk.",
                uncertain=sources.pop(),
            )
        return Placement(
            None,
            "te beoordelen",
            "Op verschillende aanvoertakken liggen mogelijke splitsingen.",
        )

    source, target = candidates[0]
    if source == start or source in next_segment:
        return Placement(None, "te beoordelen", "De aanloop loopt door een lus.")
    alternatives = open_graph[source] - {target}
    # A branch that rejoins the approach also delivers water to the structure.
    seen = set()
    pending = list(alternatives)
    while pending:
        other = pending.pop()
        if other in next_segment or other in (source, start):
            return Placement(
                None,
                "te beoordelen",
                "Meerdere routes bereiken de splitsing of het kunstwerk.",
                uncertain=source,
            )
        if other not in seen:
            seen.add(other)
            pending.extend(open_graph[other] - seen)

    approach = [target]
    while approach[-1] != start:
        approach.append(next_segment[approach[-1]])
    distance = fsum(run.network.segments.at[i, "geometry"].length for i in approach)
    return Placement(
        (source, target),
        "afgeleid",
        "Eerste eenduidige splitsing stroomopwaarts langs de verbonden aanloop.",
        "splitsing",
        distance,
        next(iter(alternatives)) if len(alternatives) == 1 else None,
        approach=tuple(approach),
    )


def _automatic(
    run: CompletedRun,
    row: pd.Series,
    role: str,
    open_graph: dict[int, set[int]],
    parents: dict[int, set[int]],
    passages: list[Passage],
    *,
    direct_intake: bool,
    follow_tributaries: bool,
) -> Placement:
    linked = _text(row, "koppelstatus") == "gekoppeld"
    category = _text(row, "classificatie")
    if category == "Inlaat" and role != "verdelen" and not direct_intake:
        return Placement(
            None,
            "inlaatinformatie",
            "De externe inname telt niet mee in de afvoerkaart.",
        )
    if not linked or not passages:
        return Placement(
            None,
            "te beoordelen",
            _text(row, "beoordelingsreden") or "Geen gekoppelde passage.",
        )
    if role == "verdelen":
        if len(passages) != 1:
            return Placement(
                None, "te beoordelen", "Meerdere gekoppelde passages bij het kunstwerk."
            )
        upstream = _splitting_point(run, open_graph, parents, passages[0][0], follow_tributaries=follow_tributaries)
        if upstream.edge is None and direct_intake:
            return Placement(
                passages[0], "toegepast",
                f"Seizoensdebiet op de kunstwerkpassage toegepast. {upstream.reason}",
                "kunstwerk",
            )
        return upstream
    if len(passages) != 1:
        return Placement(
            None, "te beoordelen", "Meerdere gekoppelde passages bij het kunstwerk."
        )
    edge = passages[0]
    if direct_intake:
        return Placement(edge, "toegepast", "Seizoensdebiet op de kunstwerkpassage toegepast.", "kunstwerk")
    if edge[1] not in open_graph[edge[0]]:
        return Placement(None, "te beoordelen", "De gekoppelde passage is gesloten.")
    return Placement(
        edge, "gekoppeld", "Opgeslagen passage van het kunstwerk.", "kunstwerk"
    )


def _manual_placement(
    run: CompletedRun,
    row: pd.Series,
    record: pd.Series,
    graph: dict[int, set[int]],
    blocked: set[Passage],
) -> Placement:
    incoming = _text(record, "in_waterloop")
    outgoing = _text(record, "uit_waterloop")
    candidates: set[Passage] = set()
    links = run.network.connections
    nearby = links.iloc[
        links.sindex.query(row.geometry, predicate="dwithin", distance=run.tolerance)
    ]
    for link in nearby.itertuples():
        candidates.update(
            run.network.passages_at_end.get(
                (link.geometry.x, link.geometry.y, link.van_segment), ()
            )
        )
    segments = run.network.segments.bron_id
    matched = sorted(
        (source, target)
        for source, target in candidates
        if target in graph[source]
        and str(segments[source]) == incoming
        and str(segments[target]) == outgoing
    )
    if len(matched) != 1:
        sources = {source for source, _ in matched}
        return Placement(
            None,
            "te beoordelen",
            "De opgegeven bronwaterlopen koppelen niet aan precies één passage.",
            uncertain=next(iter(sources)) if len(sources) == 1 else None,
        )
    if matched[0] in blocked:
        return Placement(None, "te beoordelen", "De opgegeven passage is gesloten.")
    return Placement(
        matched[0], "gekoppeld", "Expliciet ingevoerde waterlooptakken.", "splitsing"
    )


def prepare_rules(
    run: CompletedRun,
    base: gpd.GeoDataFrame,
    overrides: SourceRules | None,
    season: str | None,
    graph: dict[int, set[int]],
    blocked: set[Passage],
    *,
    local_flows: dict[int, Flow] | None = None,
    closed_bypasses: set[Passage] | None = None,
) -> PreparedRules:
    """Koppel seizoensregels aan de splitsingen en bijbehorende kunstwerkpassages."""
    base = _normalized(base)
    if "functie" in base:
        base["bronfunctie"] = base["functie"]
    points, manual = _merge_sources(run, base, overrides)
    if season is None and (set(SEASONS.values()) & set(points) or manual):
        raise ValueError(
            "Kies --seizoen (zomer, droge-zomer of winter) bij seizoensregels."
        )
    open_graph = {
        source: {target for target in targets if (source, target) not in blocked}
        for source, targets in graph.items()
    }
    parents: dict[int, set[int]] = defaultdict(set)
    for source, targets in open_graph.items():
        for target in targets:
            parents[target].add(source)

    result = PreparedRules()
    intake_links: list[tuple[str, Passage, Passage, Rule, Rule]] = []
    proposals: dict[Passage, list[tuple[Rule, dict, dict | None]]] = defaultdict(list)
    for _, row in points.iterrows():
        point_id = _text(row, "punt_id")
        category = _text(row, "classificatie")
        role = _text(row, "bronfunctie").casefold()
        code = _text(row, "kunstwerkcode") or _text(row, "code") or point_id
        seasonal_field = SEASONS[season] if season else ""
        raw = _text(row, seasonal_field)
        # Oudere classificaties zonder bronfunctie, of het expliciete sjabloon,
        # gebruiken Inlaat als aanduiding voor daadwerkelijke waterinname.
        winter_intake = (
            category == "Inlaat"
            and season == "winter"
            and role in {"", "inlaten", "inlaat"}
        )
        if point_id in manual:
            records = [r for _, r in manual[point_id].iterrows()]
        else:
            records = [row]

        point_record = {
            "punt_id": point_id,
            "kunstwerkcode": code,
            "kunstwerktype": _text(row, "kunstwerktype"),
            "waterbeheercode": _text(row, "waterbeheercode"),
            "hydamo_id": _text(row, "nen3610id"),
            "bron_id": _text(row, "globalid") or _text(row, "bron_fid"),
            "bronbestand": _text(row, "bronbestand"),
            "bronlaag": _text(row, "bronlaag"),
            "bronklasse": _text(row, "bronklasse"),
            "bronfunctie": _text(row, "bronfunctie"),
            "bronopmerking": _text(row, "opmerking"),
            "classificatie": category,
            "seizoen": season,
            "bronwaarde": raw or None,
            "bronwaarde_eenheid": None,
            "soort_waarde": None,
            "winterinname_m3s": None,
            "inname_herkomst": None,
            "bronlocatie_wkt": row.geometry.wkt,
            "geometry": row.geometry,
        }
        placements = []
        passages = _edge_rows(row, "passages")
        for record in records:
            manual_rule = point_id in manual
            value = _text(record, seasonal_field) if manual_rule else raw
            value_kind = _text(record, "soort_waarde") or _text(row, "soort_waarde")
            try:
                rule = read_season_value(value, value_kind)
                invalid = ""
            except ValueError as error:
                rule = None
                invalid = str(error)
            direct_intake = (
                not manual_rule
                and category == "Inlaat"
                and role in {"inlaten", "inlaat", "verdelen"}
                and rule is not None
                and rule.kind in {"debiet", "maximum"}
            )
            placement = (
                _manual_placement(run, row, record, graph, blocked)
                if manual_rule
                else _automatic(run, row, role, open_graph, parents, passages, direct_intake=direct_intake,
                                follow_tributaries=rule is not None and rule.kind == "percentage")
            )
            if (
                category == "Inlaat"
                and (role == "verdelen" or direct_intake)
                and not manual_rule
                and rule is not None
                and placement.edge is not None
            ):
                intake = passages[0]
                if intake in (closed_bypasses or set()) and rule.value > 0:
                    invalid = "De opgegeven afvoer loopt door een expliciet afgesloten omweg."
                elif placement.mode == "kunstwerk":
                    intake_links.append((point_id, intake, intake, rule, rule))
                else:
                    unit = "%" if rule.kind == "percentage" else "m³/s"
                    placement = replace(
                        placement, status="toegepast",
                        reason=f"Bronregel {rule.value:g} {unit} bij de bovenstroomse splitsing toegepast.",
                    )
                    # Lokale toevoer op de aanloop bereikt het kunstwerk ook.
                    supply = fsum(
                        (local_flows or {}).get(i, Flow()).known for i in placement.approach
                    )
                    demand = rule if rule.kind == "percentage" else replace(rule, value=max(0.0, rule.value - supply))
                    intake_links.append((point_id, placement.edge, intake, rule, demand))
            if invalid:
                if placement.edge is not None:
                    result.uncertain.add(placement.edge[0])
                placement = Placement(
                    None, "te beoordelen", invalid, uncertain=placement.uncertain
                )
            if rule is not None:
                unit = "%" if rule.kind == "percentage" else "m³/s"
                if not manual_rule:
                    point_record["soort_waarde"] = rule.kind
                    point_record["bronwaarde_eenheid"] = unit
            if winter_intake:
                if not raw and not invalid:
                    point_record.update(
                        winterinname_m3s=0.0, inname_herkomst="standaard"
                    )
                elif rule is not None and rule.kind == "debiet":
                    point_record.update(
                        winterinname_m3s=rule.value, inname_herkomst="bron"
                    )
            if category == "Uitlaat" and placement.edge:
                result.outlets.add(placement.edge)
            elif category == "Uitlaat" and placement.edge is None:
                # Een expliciet opgegeven, handmatig gekozen terminale uitlaat
                # mag aan precies één geometrisch passend netwerkeinde liggen.
                segments = run.network.segments
                near = segments.iloc[
                    segments.sindex.query(
                        row.geometry, predicate="dwithin", distance=run.tolerance
                    )
                ]
                ends = [
                    int(segment.segment_id)
                    for segment in near.itertuples()
                    if not graph[segment.segment_id]
                    and Point(segment.geometry.coords[-1]).distance(row.geometry)
                    <= run.tolerance
                    and (
                        not _text(row, "kunstwerkcode")
                        or _text(row, "koppelstatus") == "gekoppeld"
                    )
                ]
                if len(ends) == 1:
                    result.terminal_outlets.add(ends[0])
                    placement = Placement(
                        None,
                        "gekoppeld",
                        "Expliciete uitlaat op netwerkeinde.",
                        uncertain=None,
                    )
            elif (
                rule is not None
                and placement.edge
                and placement.status != "te beoordelen"
                and (
                    category == "Doorlaat"
                    or direct_intake
                    or role == "verdelen"
                    or manual_rule
                    and category != "Inlaat"
                )
            ):
                source, target = placement.edge
                branch = {
                    "punt_id": point_id,
                    "kunstwerkcode": code,
                    "van_segment": source,
                    "naar_segment": target,
                    "soort_waarde": rule.kind,
                    "bronwaarde": value,
                    "eenheid": "%" if rule.kind == "percentage" else "m³/s",
                    "aandeel_pct": rule.value if rule.kind == "percentage" else None,
                    "herkomst": "bronpercentage"
                    if rule.kind == "percentage"
                    else "bronwaarde",
                    "label": f"{rule.value:g} %"
                    if rule.kind == "percentage"
                    else f"{rule.value:g} m³/s ({rule.kind})",
                    "geometry": run.network.segments.at[target, "geometry"],
                }
                proposals[placement.edge].append((rule, branch, point_record))
                if placement.alternative is not None and rule.kind == "percentage":
                    other = placement.alternative
                    share = 100 - rule.value
                    remainder = branch | {
                        "naar_segment": other,
                        "aandeel_pct": share,
                        "bronwaarde": None,
                        "herkomst": "berekend restant",
                        "label": f"{share:g} %",
                        "geometry": run.network.segments.at[other, "geometry"],
                    }
                    # Het restant volgt na beoordeling van alle bronregels.
                    proposals[source, other].append(
                        (Rule("percentage", share), remainder, point_record)
                    )
            elif placement.uncertain is not None and (rule is not None or invalid):
                result.uncertain.add(placement.uncertain)

            placements.append(placement)
            if (
                invalid
                or (value and placement.status in {"te beoordelen", "afgeleid"})
                or category == "Uitlaat"
                and placement.status == "te beoordelen"
            ):
                prefix = f"{code} ({season or 'zonder seizoen'}, bronwaarde {value or 'leeg'})."
                distribution = ""
                if (
                    placement.edge is not None
                    and placement.alternative is not None
                    and rule is not None
                    and rule.kind == "percentage"
                ):
                    distribution = f" {rule.value:g}% naar {placement.edge[1]} en {100 - rule.value:g}% naar {placement.alternative}."
                result.warnings.append(f"{prefix} {placement.reason}{distribution}")
        first = placements[0]
        if any(placement.status == "te beoordelen" for placement in placements):
            first = next(
                placement
                for placement in placements
                if placement.status == "te beoordelen"
            )
        point_source, point_target = first.edge or (None, None)
        geometry = row.geometry
        if first.mode == "splitsing" and point_target is not None:
            geometry = Point(
                run.network.segments.at[point_target, "geometry"].coords[0]
            )
        point_record.update(
            van_segment=point_source,
            naar_segment=point_target,
            afstand_m=first.distance,
            puntlocatie=first.mode,
            koppelstatus=first.status,
            reden=first.reason,
            melding=" | ".join(
                placement.reason
                for placement in placements
                if placement.status in {"afgeleid", "te beoordelen"}
                and placement.reason
            ),
            geometry=geometry,
        )
        result.points.append(point_record)

    for edge, candidates in proposals.items():
        explicit = [
            item for item in candidates if item[1]["herkomst"] != "berekend restant"
        ]
        active = explicit or candidates
        values = {item[0] for item in active}
        if len(values) > 1:
            result.uncertain.add(edge[0])
            reason = f"Tegenstrijdige regels op passage {edge[0]} → {edge[1]}."
            result.warnings.append(reason)
            for _, _, point in candidates:
                if point is not None:
                    point.update(
                        koppelstatus="te beoordelen", melding=reason, reden=reason
                    )
        else:
            result.rules[edge] = active[0][0]
            result.branches.extend(item[1] for item in active)
    for point_id, split, intake, rule, demand in intake_links:
        if split[0] in result.uncertain:
            continue
        result.intake_passages[point_id] = intake
        result.rules[split] = demand
        if rule.value > 0:
            result.open_intakes.add(intake)
            if rule.kind != "percentage":
                result.rules[intake] = rule
    result.branches = [
        branch
        for branch in result.branches
        if branch["van_segment"] not in result.uncertain
    ]
    return result
