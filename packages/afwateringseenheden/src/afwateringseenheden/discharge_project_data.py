"""Prepare the scenario networks used by the QGIS overview action."""

import json
import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from contextlib import closing
from hashlib import sha256
from math import fsum
from pathlib import Path
from xml.etree import ElementTree

from afwateringseenheden.distribution_archive import (
    checksum,
    manifest_hash,
    raster_file_pairs,
)
from afwateringseenheden.model import (
    MODEL_FILENAME,
    SEGMENTS_LAYER,
    UNITS_LAYER,
    run_network_path,
)
from afwateringseenheden.upstream_network import CompletedRun

_SCENARIO_LABELS = {"zomer_hoogwater": "zomer", "winter_hoogwater": "winter"}


def _table(path: Path, table: str, columns: str, *, immutable: bool = False) -> list:
    if not path.is_file():
        return []
    uri = path.resolve().as_uri() + "?mode=ro"
    if immutable:
        uri += "&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE name = ?", (table,)
        ).fetchone()
        fields = {item[1] for item in db.execute(f'PRAGMA table_info("{table}")')}
        if exists is None or any(
            column.strip() not in fields for column in columns.split(",")
        ):
            return []
        return db.execute(f"SELECT {columns} FROM {table}").fetchall()


def stationary_raster_identity(path: Path) -> str:
    """Fingerprint a GeoTIFF and the sidecars that affect its map values or location."""
    return manifest_hash(
        {
            role: checksum(source)
            for role, (source, _) in raster_file_pairs(path, path).items()
        }
    )


def stationary_project_scenarios(
    paths: Sequence[Path], distribution: Path | None
) -> list[dict]:
    """Read the selected one-file results for the combined Runmaker project."""
    scenarios = []
    for path in paths:
        # Runmaker has published the result and holds the run lock while making the map.
        # Read the committed file without creating SQLite sidecars in the run.
        status = _table(
            path,
            "scenario",
            "scenario, status, afvoerraster, rasterpercentage",
            immutable=True,
        )
        if len(status) != 1 or status[0][1] != "compleet":
            raise ValueError(f"Geen voltooid scenario in {path.name}.")
        code, _, raster, percentage = status[0]
        raster_path = Path(raster).resolve(strict=True) if raster else None
        identity = None
        if raster_path is not None:
            identity = stationary_raster_identity(raster_path)
            saved = _table(path, "scenario", "afvoerraster_sha256", immutable=True)
            if saved and saved[0][0] and saved[0][0] != identity:
                raise ValueError(
                    f"Het berekende afvoerraster is gewijzigd: {raster_path.name}."
                )
        scenarios.append(
            {
                "code": code,
                "name": code,
                "input_code": code,
                "area": str(path),
                "single_file": True,
                "snapshot": str(distribution) if distribution else None,
                "raster": str(raster_path) if raster_path else None,
                "raster_percentage": percentage,
                "raster_identity": identity,
            }
        )
    return scenarios


def _goal_segments(run: CompletedRun) -> dict[str, list[int]]:
    goals: dict[str, set[int]] = defaultdict(set)
    network = run.network
    for connection in network.connections.itertuples():
        kind = str(getattr(connection, "objecttype", "")).casefold()
        identifier = getattr(connection, "kunstwerk_bron_id", None)
        if not isinstance(identifier, str):
            identifier = getattr(connection, "punt_bron_id", None)
        if kind not in {"stuw", "afsluitmiddel"} or not isinstance(identifier, str):
            continue
        key = goal_key(identifier.split(":", 1)[-1])
        xy = connection.geometry.x, connection.geometry.y
        for segment in (connection.van_segment, connection.naar_segment):
            goals[key].update(network.incoming_at_end.get((*xy, int(segment)), ()))
    return {key: sorted(starts) for key, starts in goals.items() if starts}


def overview_data(
    scenario_areas: Sequence[Path], *, basisrun: Path | None = None
) -> dict:
    """Read each archived scenario and reconstruct its directed passages."""
    if not scenario_areas:
        raise ValueError("Kies ten minste één afvoerkaart.")
    scenarios = []
    for area in scenario_areas:
        area = area.resolve(strict=True)
        record = area.with_name("scenario.json")
        metadata = (
            json.loads(record.read_text(encoding="utf-8-sig"))
            if record.is_file()
            else {}
        )
        if metadata.get("status", "compleet") != "compleet":
            raise ValueError(f"Scenario is nog niet compleet: {record.parent.name}.")
        edition = str(metadata.get("scenario") or area.parent.name)
        selection = metadata.get("beheerscenario") or {}
        code = str(selection.get("code") or edition)
        name = str(selection.get("naam") or _SCENARIO_LABELS.get(code, code))
        snapshot, _ = _saved_file(
            area.parent, metadata, "waterverdeling", "waterverdeling.gpkg"
        )
        raster, raster_sha, raster_identity = saved_raster(area.parent, metadata)
        if snapshot is not None and selection.get("code"):
            _verify_scenario(snapshot, code, selection.get("scenarioid"))
        saved_base = metadata.get("basisrun")
        base = (record.parent / saved_base).resolve() if saved_base else None
        if basisrun is not None:
            basisrun = basisrun.resolve(strict=True)
            if base is not None and base != basisrun:
                raise ValueError("Het scenario hoort bij een andere basisrun.")
            base = basisrun
        scenarios.append(
            {
                "code": code,
                "name": name,
                "input_code": selection.get("code", name),
                "id": selection.get("scenarioid"),
                "edition": edition,
                "execution": metadata.get("uitvoering"),
                "run_identity": metadata.get("bronrun"),
                "base_hash": metadata.get("basismanifest_sha256"),
                "raster": str(raster) if raster is not None else None,
                "raster_percentage": metadata.get("rasterpercentage"),
                "raster_sha": raster_sha,
                "raster_identity": raster_identity,
                "snapshot": str(snapshot) if snapshot is not None else None,
                "base": str(base) if base is not None else None,
                "area": str(area),
            }
        )
    bases = {item["base"] for item in scenarios}
    if len(bases) != 1:
        raise ValueError("Alle scenario’s moeten bij dezelfde basisrun horen.")
    if len({item["name"] for item in scenarios}) != len(scenarios):
        raise ValueError("De afvoerkaarten hebben dubbele scenarionamen.")
    base_value = bases.pop()
    if base_value is None:
        return {"scenarios": scenarios, "base": None}

    base = Path(base_value)
    run = CompletedRun(base)
    base_edges = {
        (int(source), int(destination))
        for destination, sources in run.network.parents.items()
        for source in sources
    }
    for scenario in scenarios:
        if scenario["run_identity"] and scenario["run_identity"] != run.identity:
            raise ValueError(
                f"{scenario['name']}: het opgeslagen scenario hoort bij een andere basisrun."
            )
        area = Path(scenario["area"])
        control = area.with_name("controle.gpkg")
        parents: dict[int, list[int]] = defaultdict(list)
        saved_edges = _active_edges(control)
        scenario["stored_routes"] = saved_edges is not None
        edges = sorted(
            saved_edges
            if saved_edges is not None
            else _effective_edges(control, base_edges)
        )
        scenario["network_hash"] = sha256(
            json.dumps(edges, separators=(",", ":")).encode("ascii")
        ).hexdigest()
        for source, destination in edges:
            parents[destination].append(source)
        scenario["parents"] = parents
        scenario["hectares"] = dict(
            _table(area, "debieten", "segment_id, oppervlak_ha")
        )
    return {"scenarios": scenarios, "base": str(base), "goals": _goal_segments(run)}


def _physical_geometry(path: Path, table: str) -> bytes:
    """Compare segment IDs, geometry and coordinate system across base runs."""
    digest = sha256()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        crs = db.execute(
            "SELECT org.organization, org.organization_coordsys_id, org.definition "
            "FROM gpkg_geometry_columns geo JOIN gpkg_spatial_ref_sys org USING (srs_id) "
            "WHERE geo.table_name = ? AND geo.column_name = 'geom'",
            (table,),
        ).fetchone()
        if crs is None:
            raise ValueError(
                f"Geen geometrie of coördinatenstelsel in {path.name}/{table}."
            )
        digest.update(json.dumps(crs).encode())
        for segment, geom in db.execute(
            f'SELECT segment_id, geom FROM "{table}" ORDER BY segment_id, geom'
        ):
            digest.update(int(segment).to_bytes(8, "big", signed=True))
            digest.update(len(geom).to_bytes(8, "big"))
            digest.update(geom)
    return digest.digest()


def comparison_data(scenario_areas: Sequence[Path], map_base: Path) -> dict:
    """Combine stored routes only when the base variants share their physical map."""
    map_base = map_base.resolve(strict=True)
    inputs = [overview_data([area]) for area in scenario_areas]
    reference = next((data for data in inputs if data["base"] == str(map_base)), None)
    if reference is None:
        raise ValueError("Kies als kaartbasis de basisrun van een van de scenario’s.")
    reference_scenario = reference["scenarios"][0]
    scenarios = [item["scenarios"][0] for item in inputs]
    if len({item["name"] for item in scenarios}) != len(scenarios):
        raise ValueError("De afvoerkaarten hebben dubbele scenarionamen.")
    if not all(item.get("stored_routes") for item in scenarios):
        raise ValueError(
            "Voor een vergelijking van basisvarianten zijn opgeslagen scenarioroutes nodig."
        )
    for data in inputs:
        if (
            data.get("goals") != reference.get("goals")
            or data["scenarios"][0]["hectares"] != reference_scenario["hectares"]
        ):
            raise ValueError(
                "Doelsegmenten of lokale oppervlakten verschillen tussen basisvarianten."
            )
    bases = [Path(data["base"]) for data in inputs]
    for table in (SEGMENTS_LAYER, UNITS_LAYER):
        paths = [
            run_network_path(base) if table == SEGMENTS_LAYER else base / MODEL_FILENAME
            for base in bases
        ]
        hashes = {_physical_geometry(path, table) for path in paths}
        if len(hashes) != 1:
            sources = ", ".join(sorted({f"{path.name}/{table}" for path in paths}))
            raise ValueError(f"De fysieke basis verschilt in {sources}.")
    return {
        **reference,
        "scenarios": scenarios,
        "reference_identity": reference_scenario["run_identity"],
    }


def goal_key(identifier: str) -> str:
    """Normalizeer NEN3610-doelsleutels en laat eigen doel-ID's herkenbaar."""
    return identifier.strip().casefold().removeprefix("nl.wbhcode.")


def _reference_roots(
    path: Path, run_identity: str
) -> dict[str, tuple[int, ...] | None]:
    rows = _table(
        path, "doelen", "doel_id, nen3610id, segment_id, heel_segment, bronrun"
    )
    if any(row[-1] != run_identity for row in rows):
        return {}
    starts_by_goal: dict[str, set[int]] = defaultdict(set)
    keys_by_goal: dict[str, set[str]] = defaultdict(set)
    partial = set()
    for identifier, nen_id, segment, whole, _ in rows:
        if identifier is None:
            continue
        key = f"doel:{identifier}"
        if nen_id:
            keys_by_goal[key].update((nen_id, goal_key(nen_id)))
        else:
            keys_by_goal[key].update((key, goal_key(key)))
        if segment is not None:
            starts_by_goal[key].add(int(segment))
        if not whole:
            partial.add(key)
    result: dict[str, tuple[int, ...] | None] = {}
    for identifier, aliases in keys_by_goal.items():
        roots = (
            None if identifier in partial else tuple(sorted(starts_by_goal[identifier]))
        )
        for alias in aliases:
            if alias in result and result[alias] != roots:
                # Een dubbel bronkenmerk mag twee afzonderlijke doelen niet samenvoegen.
                result[alias] = None
            else:
                result[alias] = roots
    return result


def native_selection(data: dict, reference: Path | None = None) -> dict:
    """Bereken gedeelde doelselecties, zonder kopie van segmentgeometrie."""
    goals: dict[str, tuple[int, ...] | None] = {
        key: tuple(sorted(set(starts))) for key, starts in data.get("goals", {}).items()
    }
    identities = {item.get("run_identity") for item in data["scenarios"]}
    run_identity = data.get("reference_identity")
    if run_identity is None and len(identities) == 1:
        run_identity = next(iter(identities))
    if reference is not None and run_identity:
        goals.update(_reference_roots(reference, run_identity))
    # Een alias of twee doelen met dezelfde startsegmenten delen alle afgeleide gegevens.
    root_sets = dict.fromkeys(goals.values())
    selections = {roots: number for number, roots in enumerate(root_sets, start=1)}
    return {
        "goals": {key: selections[roots] for key, roots in goals.items()},
        "scenarios": {
            item["name"]: _scenario_selection(item, selections)
            for item in data["scenarios"]
        },
    }


def _scenario_selection(
    scenario: dict, selections: dict[tuple[int, ...] | None, int]
) -> dict:
    membership: dict[int, list[str]] = defaultdict(list)
    stats: dict[int, dict[str, str | float | int | None]] = {}
    for roots, selection in selections.items():
        if roots is None or not scenario.get("stored_routes"):
            stats[selection] = {
                "status": "ontbreekt",
                "oppervlak_ha": None,
                "aantal_segmenten": None,
            }
            continue
        physical = _reachable_physical(roots, scenario["parents"], scenario["hectares"])
        if roots and not physical:
            stats[selection] = {
                "status": "ontbreekt",
                "oppervlak_ha": None,
                "aantal_segmenten": None,
            }
            continue
        stats[selection] = {
            "status": "berekend" if physical else "leeg",
            "oppervlak_ha": fsum(
                scenario["hectares"][segment] or 0.0 for segment in physical
            ),
            "aantal_segmenten": len(physical),
        }
        token = str(selection)
        for segment in physical:
            membership[segment].append(token)
    return {
        "membership": {
            segment: "," + ",".join(membership[segment]) + ","
            for segment in sorted(membership)
        },
        "stats": stats,
    }


def _reachable_physical(
    roots: tuple[int, ...], parents: dict[int, list[int]], hectares: dict[int, float]
) -> set[int]:
    if any(root not in hectares for root in roots):
        return set()
    pending = list(roots)
    seen = set(roots)
    while pending:
        for parent in parents.get(pending.pop(), ()):
            if parent not in seen:
                pending.append(parent)
                seen.add(parent)
    return seen.intersection(hectares)


def _saved_file(
    directory: Path, metadata: dict, role: str, legacy_name: str
) -> tuple[Path | None, str | None]:
    record = (metadata.get("bestanden") or {}).get(role) or {}
    path = directory / (record.get("naam") or legacy_name)
    if not path.is_file():
        if record:
            raise ValueError(f"Ontbrekende scenariobron: {path}.")
        return None, None
    expected = record.get("sha256")
    if expected and checksum(path) != expected:
        raise ValueError(f"De bewaarde scenariobron wijkt af van het manifest: {path}.")
    return path, expected


def _pam_identity(path: Path) -> str | None:
    """Negeer alleen de weergavestatistieken in de identiteit van een rasterlaag."""
    try:
        root = ElementTree.parse(path).getroot()
    except ElementTree.ParseError:
        return checksum(path)
    for band in root.findall("PAMRasterBand"):
        for group in band.findall("Metadata"):
            for item in group.findall("MDI"):
                if item.get("key", "").startswith("STATISTICS_"):
                    group.remove(item)
            if not len(group):
                band.remove(group)
        if not len(band):
            root.remove(band)
    if root.tag == "PAMDataset" and not len(root) and not root.attrib:
        return None
    content = ElementTree.canonicalize(ElementTree.tostring(root), strip_text=True)
    return sha256(content.encode("utf-8")).hexdigest()


def saved_raster(
    directory: Path, metadata: dict
) -> tuple[Path | None, str | None, str | None]:
    """Controleer het opgeslagen afvoerraster en bepaal de identiteit voor de kaart."""
    raster, digest = _saved_file(directory, metadata, "raster", "afvoerraster.tif")
    if raster is None:
        return None, None, None
    files = metadata.get("bestanden") or {}
    registered = {
        role.removeprefix("raster"): record
        for role, record in files.items()
        if role.startswith("raster.")
    }
    actual = raster_file_pairs(raster, raster)
    for suffix, record in registered.items():
        pair = actual.get(suffix)
        if not pair or pair[0] != directory / record["naam"]:
            raise ValueError(
                f"Ontbrekend rasterzijbestand uit het manifest: {record['naam']}."
            )
        _saved_file(directory, metadata, f"raster{suffix}", record["naam"])

    sidecars = {}
    for suffix, (path, _) in actual.items():
        if not suffix:
            continue
        if suffix == ".aux.xml":
            fingerprint = _pam_identity(path)
            if fingerprint is None:
                continue
        else:
            fingerprint = (registered.get(suffix) or {}).get("sha256")
        if suffix not in registered and (
            registered or metadata.get("rasterzijbestanden_vastgelegd")
        ):
            raise ValueError(
                f"Onverwacht rasterzijbestand naast het bewaarde scenario: {path.name}."
            )
        if digest:
            sidecars[suffix] = fingerprint or checksum(path)
    identity = (
        manifest_hash({"": digest, **sidecars}) if digest and sidecars else digest
    )
    return raster, digest, identity


def _verify_scenario(snapshot: Path, code: str, scenario_id: str | None) -> None:
    legacy = _table(snapshot, "scenario", "code, scenarioid")
    if legacy:
        if not any(
            name == code and (scenario_id is None or identifier == scenario_id)
            for name, identifier in legacy
        ):
            raise ValueError(
                f"Scenario {code} ontbreekt in het bewaarde beheerbestand."
            )
        return
    simple = dict(_table(snapshot, "scenario", "scenario, fid"))
    if code not in simple:
        raise ValueError(f"Scenario {code} ontbreekt in het bewaarde beheerbestand.")
    for payload, uri in _table(snapshot, "gpkg_metadata", "metadata, md_standard_uri"):
        if uri == "https://waterlagen.nl/geopackage/beheer-metadata":
            identifier = json.loads(payload).get("scenarios", {}).get(str(simple[code]))
            if identifier and scenario_id and identifier != scenario_id:
                raise ValueError(
                    f"Scenario-ID van {code} wijkt af van de bewaarde invoer."
                )


def _active_edges(control: Path) -> set[tuple[int, int]] | None:
    if control.is_file():
        with closing(
            sqlite3.connect(control.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'actieve_passages'"
            ).fetchone():
                return set(
                    db.execute("SELECT van_segment, naar_segment FROM actieve_passages")
                )
    return None


def _effective_edges(
    control: Path, base_edges: set[tuple[int, int]]
) -> set[tuple[int, int]]:
    # Before active passages were saved, reconstruct them from each edition's accounting.
    closed = set(_table(control, "geblokkeerde_passages", "van_segment, naar_segment"))
    relations = {
        (a, b)
        for a, b, boundary in _table(
            control, "verdeelrelaties", "van_segment, naar_segment, grensbestemming"
        )
        if a is not None and b is not None and not boundary
    }
    boundaries = {
        (a, b)
        for a, b, boundary in _table(
            control,
            "koppelingen_waterverdeling",
            "segment_id, naar_segment, grensbestemming",
        )
        if a is not None and b is not None and boundary
    }
    return (base_edges | relations) - closed - boundaries
