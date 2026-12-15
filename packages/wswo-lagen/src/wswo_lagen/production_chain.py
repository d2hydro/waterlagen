"""Koppeling tussen WSWO-bronrollen en de bewezen in- en uitvoer van productiestappen."""

import re
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from pathlib import PurePosixPath

from waterlagen.software_provenance import SoftwareStep
from waterlagen.source_provenance import SourceFile

SourceGroups = Mapping[str, Mapping[str, SourceFile]]

_DEM_FIXED_OUTPUTS = {
    "tile_index": "tiles.gpkg",
    "mapping": "landgebruik_met_code.csv",
    "grid": "grid.gpkg",
}
_DEM_TILE_OUTPUTS = {
    "landuse": ("functioneel_landgebruik.tif", None, ".tif"),
    "sources": ("functioneel_landgebruik_bronnen.tif", "bronnen", ".tif"),
    "ids": ("gebouw_ids.tif", "gebouw_ids", ".tif"),
    "buildings": ("gebouwen.gpkg", "gebouwen", ".gpkg"),
}


def validate_landuse_output_roles(roles: Mapping[str, object]) -> None:
    """Controleer de indexen en vier vastgelegde bestanden per DEM-landgebruikstegel."""
    tile_count = sum(
        re.fullmatch(r"landuse_[0-9]+", role) is not None for role in roles
    )
    expected = set(_DEM_FIXED_OUTPUTS) | {
        f"{role}_{index}" for index in range(tile_count) for role in _DEM_TILE_OUTPUTS
    }
    if not tile_count or roles.keys() != expected:
        raise ValueError(
            "De gebruikte landgebruikstegels, indexen of rasterbijlagen zijn onvolledig."
        )


def _digest(groups: SourceGroups, group: str, role: str) -> str:
    record = groups.get(group, {}).get(role)
    if record is None or record.reference is None:
        raise ValueError(f"Vastgelegd bronbestand ontbreekt voor {group}/{role}.")
    return record.reference.sha256


def _verify_cache(
    software: SoftwareStep,
    role: str,
    expected_inputs: dict[str, str],
    expected_outputs: dict[str, str],
) -> None:
    step = software.dependencies.get(role)
    if (
        step is None
        or step.inputs != expected_inputs
        or step.outputs != expected_outputs
        or software.dependency_inputs.get(role) != expected_outputs
    ):
        raise ValueError(
            f"{role}: in- of tussenuitvoer wijkt af van de gebruikte bronbestanden."
        )


def _verify_cbs(software: SoftwareStep, groups: SourceGroups) -> None:
    _verify_cache(
        software,
        "vbo_buurt",
        {
            name: _digest(groups, "cbs_inputs", name)
            for name in ("bag", "buurtkaart", "cbs")
        },
        {
            f"{name}.gpkg": _digest(groups, "vbo_buurt", name)
            for name in ("bag_vbo", "cbs_buurt")
        },
    )


def _verify_landuse(software: SoftwareStep, groups: SourceGroups) -> None:
    bag = _digest(groups, "landuse_inputs", "bag_gpkg")
    _verify_cache(
        software,
        "bag_zoekindex",
        {"bag": bag},
        {f"{bag}.sqlite": _digest(groups, "bag_indexes", "pand_vbo")},
    )
    _verify_cache(
        software,
        "buitendijks_gpkg",
        {"raster": _digest(groups, "buitendijks_gpkg_original", "raster")},
        {
            "buitendijks_gebied_uit_liwo.gpkg": _digest(
                groups, "landuse_inputs", "buitendijks_gpkg"
            )
        },
    )
    if software.parameters.get("local_bgt") is True:
        _digest(groups, "landuse_inputs", "bgt_gpkg")
        if (
            groups["landuse_inputs"]["bgt_gpkg"].parents
            or "bgt_gpkg" in software.dependencies
        ):
            raise ValueError(
                "bgt_gpkg: de lokale BGT-invoer wijkt af van de omzettingsketen."
            )
    else:
        _verify_cache(
            software,
            "bgt_gpkg",
            {"archive": _digest(groups, "bgt_gpkg_original", "archive")},
            {"bgt.gpkg": _digest(groups, "landuse_inputs", "bgt_gpkg")},
        )


def _is_role_path(role: str, name: str) -> bool:
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or "\\" in name
        or ".." in path.parts
        or path.as_posix() != name
    ):
        return False
    if role in _DEM_FIXED_OUTPUTS:
        return name == _DEM_FIXED_OUTPUTS[role]
    match = re.fullmatch(r"(landuse|sources|ids|buildings)_[0-9]+", role)
    if not match:
        return False
    exact, folder, extension = _DEM_TILE_OUTPUTS[match[1]]
    parts = path.parts
    if not parts or parts[0] != "tiles" or path.suffix != extension:
        return False
    return (
        (len(parts) == 3 and path.name == exact)
        or (folder is None and len(parts) == 2)
        or (folder is not None and len(parts) == 3 and parts[1] == folder)
    )


def _verify_dem(
    software: SoftwareStep, groups: SourceGroups
) -> tuple[SoftwareStep, SourceGroups]:
    parent = software.dependencies.get("functioneel_landgebruik")
    if parent is None or parent.name != "functioneel_landgebruik":
        raise ValueError(
            "functioneel_landgebruik: de oorspronkelijke productiestap ontbreekt."
        )
    inherited: dict[str, dict[str, SourceFile]] = {}
    inherited_hashes = {}
    for key, file in groups.get("landuse_upstream", {}).items():
        group, separator, name = key.partition("/")
        if not (group and separator and name):
            raise ValueError("Ongeldige bronrol in de landgebruiksketen.")
        inherited.setdefault(group, {})[name] = file
        if file.reference:
            inherited_hashes[key] = file.reference.sha256
    if not inherited_hashes or parent.inputs != inherited_hashes:
        raise ValueError(
            "De bronbestanden wijken af van de oorspronkelijke landgebruikinvoer."
        )
    used = software.dependency_inputs["functioneel_landgebruik"]
    sources = groups.get("landuse_dependency", {})
    validate_landuse_output_roles(sources)
    remaining = set(used)
    by_digest = defaultdict(list)
    for name, digest in used.items():
        by_digest[digest].append(name)
    for role, source in sources.items():
        digest = _digest(groups, "landuse_dependency", role)
        pinned = source.details.get("upstream_output")
        reference = source.reference
        possible_names: Sequence[str]
        if isinstance(pinned, str):
            possible_names = (pinned,)
        elif reference and reference.datastore_key != "source_archive":
            parts = PurePosixPath(reference.relative_path).parts
            possible_names = tuple(
                "/".join(parts[index:]) for index in range(len(parts))
            )
        else:
            possible_names = by_digest[digest]
        candidates = [
            name
            for name in possible_names
            if name in remaining and used[name] == digest and _is_role_path(role, name)
        ]
        if len(candidates) != 1:
            raise ValueError(
                f"Landgebruiktussenproduct past niet bij de bestandsnaam of bronrol {role}."
            )
        remaining.remove(candidates[0])
    if remaining:
        raise ValueError(
            "Niet alle gebruikte landgebruiksbestanden hebben een vastgelegde bronrol."
        )
    return parent, inherited


def _acquisitions(file: SourceFile) -> Iterator[SourceFile]:
    if acquisition := file.parents.get("acquisition"):
        yield acquisition
    for name, parent in file.parents.items():
        if name != "acquisition":
            yield from _acquisitions(parent)


def _verify_acquisitions(software: SoftwareStep, groups: SourceGroups) -> None:
    receipts = {
        name: step
        for name, step in software.dependencies.items()
        if step is not None and re.search(r"/ontvangst-[1-9][0-9]*$", name)
    }
    signatures = {
        name: (tuple(sorted(step.inputs.items())), tuple(sorted(step.outputs.items())))
        for name, step in receipts.items()
    }
    known_signatures = set(signatures.values())
    known_steps = {step.model_dump_json() for step in receipts.values()}
    checked = set()
    for group, files in groups.items():
        for role, file in files.items():
            for number, acquisition in enumerate(_acquisitions(file), 1):
                if acquisition.reference is None:
                    raise ValueError("Vastgelegd ontvangstbestand ontbreekt.")
                original_inputs = tuple(
                    sorted(
                        (name, original.reference.sha256)
                        for name, original in acquisition.parents.items()
                        if original.reference is not None
                    )
                )
                signature = original_inputs, (("file", acquisition.reference.sha256),)
                name = f"{group}/{role}/ontvangst-{number}"
                if (
                    signature not in known_signatures
                    or (name in signatures and signatures[name] != signature)
                    or (
                        acquisition.software is not None
                        and acquisition.software.model_dump_json() not in known_steps
                    )
                ):
                    raise ValueError(
                        "Softwarebewijs van de ontvangst hoort niet bij het bronbestand."
                    )
                if name in signatures:
                    checked.add(name)
    if signatures.keys() != checked:
        raise ValueError(
            "Softwarebewijs van de ontvangst heeft geen gekoppeld bronbestand."
        )


def validate_production_links(software: SoftwareStep, groups: SourceGroups) -> None:
    """Controleer verbindingen tussen productiestappen en werkelijke bronrollen."""
    if software.name in {"inwoners", "autos"}:
        _verify_cbs(software, groups)
    elif software.name == "functioneel_landgebruik":
        _verify_landuse(software, groups)
    elif software.name == "dem":
        parent, inherited = _verify_dem(software, groups)
        validate_production_links(parent, inherited)
    _verify_acquisitions(software, groups)
