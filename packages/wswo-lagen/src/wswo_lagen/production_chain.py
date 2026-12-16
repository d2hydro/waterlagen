"""Koppeling tussen WSWO-bronrollen en de bewezen in- en uitvoer van productiestappen."""

import re
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from math import isfinite
from pathlib import Path, PurePosixPath

from rasterio.crs import CRS
from rasterio.errors import CRSError

from waterlagen._download_conversion import (
    AHN_TIFF_CONVERSION,
    CBS_STATLINE_CONVERSION,
    GEOPACKAGE_CRS_CONVERSION,
    GEOPACKAGE_ZIP_CONVERSION,
    GEOPACKAGE_ZIP_CRS_CONVERSION,
    OSM_DRINKING_WATER_CONVERSION,
    incomplete_conversion_parameter,
)
from waterlagen.ahn._source_roles import (
    AHN_NORMALIZATION_STEP,
    AHN_RASTER_ROLES,
    ahn_role_prefix,
    is_ahn_tiff_role,
)
from waterlagen.liwo import SELECTED_CLASSES
from waterlagen.software_provenance import SoftwareStep
from waterlagen.source_provenance import (
    ACQUISITION_MODE,
    ReceiptOperation,
    SourceFile,
    has_source_receipt,
    public_receipt_identity,
)
from wswo_lagen.functioneel_landgebruik.paths import building_paths, source_path
from wswo_lagen.production_parameters import (
    require_matching_crs,
    validate_ahn_encoding,
    validate_bgt_parameters,
    validate_dem_landuse_parameters,
    validate_run_parameters,
)

SourceGroups = Mapping[str, Mapping[str, SourceFile]]

CBS_CACHE_ROLE = "vbo_buurt"
CBS_CACHE_STEP = "BAG-woonverblijfsobjecten aan CBS-buurten koppelen"
BAG_INDEX_ROLE = "bag_zoekindex"
BAG_INDEX_STEP = "BAG pand-VBO-index"
BAG_INDEX_LAYER = "verblijfsobject"
BGT_CACHE_STEP = "BGT-vlakken voorbereiden"
LIWO_CACHE_STEP = "LIWO-klassen polygoniseren"

CONVERTED_SOURCE_ROLES = {
    "cbs_inputs": ("bag", "buurtkaart", "cbs"),
    "area_selection": ("boundary",),
    "dem_boundaries": ("area", "land"),
    "landuse_selection": ("area_boundary", "land_boundary"),
    "landuse_inputs": (
        "bag_gpkg",
        "brp_gpkg",
        "rwzi_gpkg",
        "drinking_water_gpkg",
        "gemalen_gpkg",
    ),
}
DIRECT_DOWNLOAD_ROLES = {
    "bgt_gpkg_original": ("archive",),
    "buitendijks_gpkg_original": ("raster",),
    "landuse_inputs": ("top10nl_gpkg",),
}
_LOCAL_SOURCE_ALTERNATIVES = {
    ("cbs_inputs", "bag"),
    ("area_selection", "boundary"),
    ("dem_boundaries", "area"),
    ("landuse_selection", "area_boundary"),
    ("landuse_inputs", "bag_gpkg"),
    ("landuse_inputs", "brp_gpkg"),
    ("landuse_inputs", "top10nl_gpkg"),
}
_REQUIRED_LANDUSE_FILES = {
    "landuse_selection": ("classification", "land_boundary"),
    "landuse_inputs": (
        "bag_gpkg",
        "bgt_gpkg",
        "brp_gpkg",
        "top10nl_gpkg",
        "buitendijks_gpkg",
    ),
    "bag_indexes": ("pand_vbo", "building_ids"),
}
_DECLARED_LANDUSE_INPUTS = ("rwzi_gpkg", "drinking_water_gpkg", "gemalen_gpkg")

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


def _file(groups: SourceGroups, group: str, role: str) -> SourceFile:
    record = groups.get(group, {}).get(role)
    if record is None or record.reference is None:
        raise ValueError(
            f"Vereist bronbestand ontbreekt voor {group}/{role}. Maak een nieuwe run."
        )
    return record


def _digest(groups: SourceGroups, group: str, role: str) -> str:
    record = _file(groups, group, role)
    assert record.reference is not None
    return record.reference.sha256


def _require_record(groups: SourceGroups, group: str, role: str) -> None:
    if role not in groups.get(group, {}):
        raise ValueError(
            f"Vastgelegde bronrol ontbreekt voor {group}/{role}. Maak een nieuwe run."
        )


def landuse_cell_area(software: SoftwareStep) -> float:
    """Bereken de oppervlakte per cel uit resolutie en CRS van de landgebruikrun."""
    resolution = software.parameters.get("resolution_m")
    crs_value = software.parameters.get("crs")
    if (
        isinstance(resolution, bool)
        or not isinstance(resolution, (int, float))
        or isinstance(crs_value, bool)
        or not isinstance(crs_value, (str, int))
    ):
        raise ValueError(
            "Resolutie of CRS van de landgebruikrun ontbreekt of is ongeldig."
        )
    try:
        crs = CRS.from_user_input(crs_value)
        _, to_metres = crs.linear_units_factor
        size = float(resolution) * to_metres
        area = size * size
    except (CRSError, ValueError, OverflowError) as error:
        raise ValueError(
            "Resolutie of CRS van de landgebruikrun is ongeldig."
        ) from error
    if not crs.is_projected or size <= 0 or area <= 0 or not isfinite(area):
        raise ValueError("Resolutie of CRS van de landgebruikrun is ongeldig.")
    return area


def _require_packages(step: SoftwareStep, role: str, *, wswo: bool) -> None:
    packages = {"waterlagen", "wswo-lagen"} if wswo else {"waterlagen"}
    if step.software.packages.keys() != packages:
        raise ValueError(
            f"{role}: pakketbewijs voor {' en '.join(sorted(packages))} vereist. "
            "Bereken deze stap opnieuw met de officiële software."
        )


def _dependency(software: SoftwareStep, role: str, name: str) -> SoftwareStep:
    step = software.dependencies.get(role)
    if step is None:
        raise ValueError(
            f"{software.name}: softwarebewijs ontbreekt voor {role}. Bereken deze stap opnieuw."
        )
    if step.name != name:
        raise ValueError(
            f"{role}: softwarebewijs hoort bij een andere tussenstap. Bereken deze stap opnieuw."
        )
    return step


def _verify_cache(
    software: SoftwareStep,
    role: str,
    name: str,
    expected_inputs: dict[str, str],
    expected_outputs: dict[str, str],
    *,
    wswo: bool = False,
) -> SoftwareStep:
    step = _dependency(software, role, name)
    _require_packages(step, role, wswo=wswo)
    if (
        step.inputs != expected_inputs
        or step.outputs != expected_outputs
        or software.dependency_inputs.get(role) != expected_outputs
    ):
        raise ValueError(
            f"{role}: in- of tussenuitvoer wijkt af van de gebruikte bronbestanden. "
            "Bereken deze stap opnieuw."
        )
    return step


def _verify_conversion(
    file: SourceFile, expected_parents: Mapping[str, SourceFile], role: str
) -> None:
    if file.operation != "conversion" or file.parents != expected_parents:
        raise ValueError(
            f"{role}: bronouders van de omzetting ontbreken of wijken af. "
            "Bereken deze stap opnieuw."
        )


def _verify_cbs(software: SoftwareStep, groups: SourceGroups, crs: str | int) -> None:
    _require_record(groups, "area_selection", "boundary")
    inputs = CONVERTED_SOURCE_ROLES["cbs_inputs"]
    outputs = ("bag_vbo", "cbs_buurt")
    cache = _verify_cache(
        software,
        CBS_CACHE_ROLE,
        CBS_CACHE_STEP,
        {name: _digest(groups, "cbs_inputs", name) for name in inputs},
        {f"{name}.gpkg": _digest(groups, CBS_CACHE_ROLE, name) for name in outputs},
        wswo=True,
    )
    year = software.parameters.get("cbs_year")
    cache_year = cache.parameters.get("cbs_year")
    if type(year) is not int or not 1 <= year <= 9999 or type(cache_year) is not int:
        raise ValueError(
            "CBS-verslagjaar ontbreekt of is ongeldig bij de productie of BAG/CBS-cache. "
            "Bereken de stap opnieuw met vastgelegd verslagjaar."
        )
    if cache_year != year:
        raise ValueError(
            "CBS-verslagjaar van de BAG/CBS-cache wijkt af van dat van de hoofdproductie. "
            "Bereken de BAG/CBS-cache opnieuw met dezelfde verslagjaargang."
        )
    require_matching_crs(cache.parameters.get("crs"), crs, CBS_CACHE_ROLE)
    parents = {name: _file(groups, "cbs_inputs", name) for name in inputs}
    for role in outputs:
        _verify_conversion(
            _file(groups, CBS_CACHE_ROLE, role), parents, f"{CBS_CACHE_ROLE}/{role}"
        )


def _verify_landuse_conversion(
    software: SoftwareStep,
    groups: SourceGroups,
    role: str,
    name: str,
    source_role: str,
    filename: str,
) -> SoftwareStep:
    source_group = f"{role}_original"
    original = _file(groups, source_group, source_role)
    output = _file(groups, "landuse_inputs", role)
    cache = _verify_cache(
        software,
        role,
        name,
        {source_role: _digest(groups, source_group, source_role)},
        {filename: _digest(groups, "landuse_inputs", role)},
    )
    conversion = output.parents.get("conversion")
    if (
        output.parents.keys() != {"conversion"}
        or conversion is None
        or conversion.reference
    ):
        raise ValueError(
            f"{role}: omzettingsbewijs voor dit bestand ontbreekt. Bereken deze stap opnieuw."
        )
    _verify_conversion(conversion, {source_role: original}, role)
    return cache


def _verify_landuse(
    software: SoftwareStep, groups: SourceGroups, crs: str | int
) -> None:
    for group, roles in _REQUIRED_LANDUSE_FILES.items():
        for role in roles:
            _file(groups, group, role)
    _require_record(groups, "landuse_selection", "area_boundary")
    for role in _DECLARED_LANDUSE_INPUTS:
        _require_record(groups, "landuse_inputs", role)
    classification = _digest(groups, "landuse_selection", "classification")
    if (
        software.parameters.get("csv_sha256") != classification
        or software.outputs.get("landgebruik_met_code.csv") != classification
    ):
        raise ValueError(
            "landuse_selection/classification: codetabel wijkt af van parameter of uitvoer. "
            "Maak een nieuwe landgebruikrun."
        )
    landuse_cell_area(software)
    bag = _digest(groups, "landuse_inputs", "bag_gpkg")
    index = _verify_cache(
        software,
        BAG_INDEX_ROLE,
        BAG_INDEX_STEP,
        {"bag": bag},
        {f"{bag}.sqlite": _digest(groups, "bag_indexes", "pand_vbo")},
        wswo=True,
    )
    if index.parameters.get("layer") != BAG_INDEX_LAYER:
        raise ValueError(
            f"{BAG_INDEX_ROLE}: vastgelegde BAG-laag ontbreekt of wijkt af. Bereken deze stap opnieuw."
        )
    parents = {"bag": _file(groups, "landuse_inputs", "bag_gpkg")}
    indexes = groups["bag_indexes"]
    _verify_conversion(indexes["pand_vbo"], parents, "bag_indexes/pand_vbo")
    _verify_conversion(indexes["building_ids"], parents, "bag_indexes/building_ids")
    liwo = _verify_landuse_conversion(
        software,
        groups,
        "buitendijks_gpkg",
        LIWO_CACHE_STEP,
        "raster",
        "buitendijks_gebied_uit_liwo.gpkg",
    )
    classes = liwo.parameters.get("classes")
    if (
        not isinstance(classes, list)
        or any(type(value) is not int for value in classes)
        or sorted(classes) != sorted(SELECTED_CLASSES)
    ):
        raise ValueError(
            "buitendijks_gpkg: de geselecteerde LIWO-klassen wijken af. Bereken deze stap opnieuw."
        )
    try:
        require_matching_crs(liwo.parameters.get("crs"), crs, "buitendijks_gpkg")
    except ValueError as error:
        raise ValueError(
            "buitendijks_gpkg: het LIWO-CRS wijkt af van de landgebruikrun. Bereken deze stap opnieuw."
        ) from error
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
        bgt = _verify_landuse_conversion(
            software,
            groups,
            "bgt_gpkg",
            BGT_CACHE_STEP,
            "archive",
            "bgt.gpkg",
        )
        validate_bgt_parameters(bgt, crs)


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
    _file(groups, "ahn_mosaic", "mosaic")
    _file(groups, "dem_boundaries", "land")
    _require_record(groups, "dem_boundaries", "area")
    _require_record(groups, "dem_boundaries", "accepted_coverage")
    parent = _dependency(software, "functioneel_landgebruik", "functioneel_landgebruik")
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
    used = software.dependency_inputs.get("functioneel_landgebruik", {})
    sources = groups.get("landuse_dependency", {})
    validate_landuse_output_roles(sources)
    remaining = set(used)
    chosen = {}
    by_digest = defaultdict(list)
    for name, digest in used.items():
        by_digest[digest].append(name)
    for role, source in sources.items():
        digest = _digest(groups, "landuse_dependency", role)
        pinned = source.details.get("upstream_output")
        reference = source.reference
        possible_names: Sequence[str]
        if isinstance(pinned, str):
            if source.details.get("upstream_group") != "landuse_upstream":
                raise ValueError(
                    f"Ongeldige herkomstgroep voor bronrol {role}. Maak een nieuwe DEM-run."
                )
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
                f"Landgebruiktussenproduct past niet bij de bestandsnaam of bronrol {role}. "
                "De tussenuitvoer wijkt af. Maak een nieuwe DEM-run."
            )
        chosen[role] = candidates[0]
        remaining.remove(chosen[role])
    if remaining:
        raise ValueError(
            "Niet alle gebruikte landgebruiksbestanden hebben een vastgelegde bronrol."
        )
    for role, name in chosen.items():
        if not role.startswith("landuse_"):
            continue
        index = role.removeprefix("landuse_")
        tile = Path(name)
        if parent.parameters.get("tile_layout_version") == 2 and (
            len(tile.parts) != 3 or tile.name != "functioneel_landgebruik.tif"
        ):
            raise ValueError(
                f"Landgebruikstegel {role} wijkt af van de vastgelegde tegelindeling. Maak een nieuwe DEM-run."
            )
        ids, buildings = building_paths(tile)
        for companion, path in zip(
            ("sources", "ids", "buildings"),
            (source_path(tile), ids, buildings),
            strict=True,
        ):
            if chosen[f"{companion}_{index}"] != path.as_posix():
                raise ValueError(
                    f"Landgebruikstegel {role} en bronrol {companion}_{index} horen "
                    "bij verschillende tegels. Maak een nieuwe DEM-run."
                )
    if _digest(groups, "landuse_dependency", "mapping") != parent.parameters.get(
        "csv_sha256"
    ):
        raise ValueError(
            "landuse_dependency/mapping: de gebruikte codetabel wijkt af van de landgebruikrun. "
            "Maak een nieuwe DEM-run."
        )
    return parent, inherited


def _verify_ahn(software: SoftwareStep, groups: SourceGroups, crs: str | int) -> None:
    selected = groups.get("ahn_selection", {})
    normalized = groups.get("ahn_normalization", {})
    original_tiles = {name for name in selected if is_ahn_tiff_role(name)}
    normalized_tiles = {name for name in normalized if is_ahn_tiff_role(name)}
    mosaic = groups["ahn_mosaic"]["mosaic"]
    versions = software.parameters.get("ahn_versions")
    if (
        "ahn_versions" in software.parameters
        or selected
        or mosaic.details.get("upstream_group") == "ahn_selection"
    ):
        if (
            not isinstance(versions, list)
            or not versions
            or any(
                type(version) is not int or version not in (4, 5, 6)
                for version in versions
            )
            or len(set(versions)) != len(versions)
            or (
                len(versions) > 1
                and software.parameters.get("ahn_sheet_layout") != "kilometer"
            )
        ):
            raise ValueError(
                "AHN-mozaïek: vastgelegde generaties of bladindeling wijken af. Maak een nieuwe DEM-run."
            )
        if (
            mosaic.details.get("upstream_group") != "ahn_selection"
            or not original_tiles
            or mosaic.details.get("selected_sheets") != " ".join(sorted(original_tiles))
            or mosaic.details.get("normalized_sheets")
            != " ".join(sorted(normalized_tiles))
        ):
            raise ValueError(
                "AHN-mozaïek: de gebruikte bronbladen of normalisaties zijn onvolledig. "
                "Maak een nieuwe DEM-run."
            )
    expected_roles = {
        role.removesuffix("tif") + part
        for role in original_tiles
        for part in AHN_RASTER_ROLES
    }
    if selected.keys() != expected_roles:
        raise ValueError(
            "AHN-selectie: origineel bronblad of bijlagen ontbreken. Maak een nieuwe DEM-run."
        )
    expected_roles = {
        role.removesuffix("tif") + part
        for role in normalized_tiles
        for part in AHN_RASTER_ROLES
    }
    if normalized.keys() != expected_roles or not normalized_tiles <= original_tiles:
        raise ValueError(
            "AHN-normalisatie: bronblad of bijlagen ontbreken. Maak een nieuwe DEM-run."
        )
    expected_steps = {
        role.removesuffix("tif") + "normalisatie" for role in normalized_tiles
    }
    if any(
        name.endswith("_normalisatie") and name not in expected_steps
        for name in software.dependencies
    ):
        raise ValueError(
            "AHN-normalisatie: softwarebewijs heeft geen gekoppeld bronblad. Maak een nieuwe DEM-run."
        )
    mosaic_encoding = None
    for role in original_tiles:
        tile = _file(groups, "ahn_selection", role)
        prefix = role.removesuffix("tif")
        generation = tile.details.get("generation")
        published_name = tile.details.get("published_name")
        if (
            not isinstance(generation, int)
            or not isinstance(published_name, str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]+", published_name)
            or prefix != ahn_role_prefix(generation, published_name)
        ):
            raise ValueError(
                f"AHN-selectie: bronblad {role} heeft een afwijkende naam. Maak een nieuwe DEM-run."
            )
        if not isinstance(versions, list) or generation not in versions:
            raise ValueError(
                f"AHN-selectie: generatie van bronblad {role} wijkt af. Maak een nieuwe DEM-run."
            )
        if role not in normalized_tiles:
            continue
        parents = {prefix + part: selected[prefix + part] for part in AHN_RASTER_ROLES}
        step = _verify_cache(
            software,
            prefix + "normalisatie",
            AHN_NORMALIZATION_STEP,
            {
                name: source.reference.sha256
                for part, name in AHN_RASTER_ROLES.items()
                if (source := parents[prefix + part]).reference is not None
            },
            {published_name + ".tif": _digest(groups, "ahn_normalization", role)},
        )
        encoding = validate_ahn_encoding(step, prefix + "normalisatie", generation, crs)
        if mosaic_encoding is not None and encoding != mosaic_encoding:
            raise ValueError(
                "AHN-normalisatie: doelcoderingen wijken af binnen het mozaïek. Maak een nieuwe DEM-run."
            )
        mosaic_encoding = encoding
        for part in AHN_RASTER_ROLES:
            name = prefix + part
            file = normalized[name]
            if file.reference is not None:
                _verify_conversion(file, parents, f"ahn_normalization/{name}")
            elif file.parents:
                raise ValueError(
                    f"ahn_normalization/{name}: omzettingsbewijs zonder bestand. Bereken deze stap opnieuw."
                )


def _acquisitions(
    file: SourceFile, path: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], SourceFile, SourceFile]]:
    if acquisition := file.parents.get("acquisition"):
        yield (*path, "acquisition"), file, acquisition
    for name, parent in file.parents.items():
        if name != "acquisition":
            yield from _acquisitions(parent, (*path, name))


def _verify_acquisition_mode(group: str, role: str, file: SourceFile) -> None:
    if file.reference is None:
        return
    expected: ReceiptOperation | None = None
    if role in DIRECT_DOWNLOAD_ROLES.get(group, ()):
        expected = "download"
    elif role in CONVERTED_SOURCE_ROLES.get(group, ()) or (
        group == "ahn_selection" and is_ahn_tiff_role(role)
    ):
        expected = "conversion"
    mode = file.details.get(ACQUISITION_MODE)
    receipt = file.parents.get("acquisition")
    label = f"{group}/{role}"
    if mode == "local":
        if receipt is not None or (
            expected is not None and (group, role) not in _LOCAL_SOURCE_ALTERNATIVES
        ):
            raise ValueError(
                f"{label}: eigen invoer past niet bij deze bronrol. Maak een nieuwe run."
            )
        return
    if expected == "conversion" or (expected is None and mode == "conversion"):
        if mode not in {None, "conversion"} or not has_source_receipt(
            receipt, "conversion"
        ):
            raise ValueError(
                f"{label}: originele download ontbreekt in het ontvangst- of omzettingsbewijs. "
                "Haal de bron opnieuw op en maak een nieuwe run."
            )
    elif (expected == "download" or mode is not None) and (
        mode not in {None, "download"} or not has_source_receipt(receipt, "download")
    ):
        raise ValueError(
            f"{label}: onbewerkte download ontbreekt in het ontvangstbewijs. Haal de bron opnieuw op."
        )


def _verify_acquisitions(
    software: SoftwareStep,
    groups: SourceGroups,
    *,
    internal_receipts: bool,
    validated_conversions: dict[tuple[str, ...], str] | None = None,
) -> None:
    receipts = {
        name: step
        for name, step in software.dependencies.items()
        if step is not None and re.search(r"/ontvangst-[1-9][0-9]*$", name)
    }
    # Hergebruik verwijst naar dezelfde ontvangst, ook als zij onder meer rollen voorkomt.
    by_receipt: defaultdict[str, list[SoftwareStep]] = defaultdict(list)
    for role, step in receipts.items():
        _require_packages(step, role, wswo=False)
        if (
            step.outputs.keys() != {"file"}
            or software.dependency_inputs.get(role) != step.outputs
            or not step.name.startswith("Ontvangst ")
            or "conversion" not in step.parameters
        ):
            raise ValueError(
                f"{role}: ongeldig ontvangstbewijs. Haal de bron opnieuw op."
            )
    acquisitions = {}
    for group, files in groups.items():
        for role, file in files.items():
            _verify_acquisition_mode(group, role, file)
            for number, (path, used, acquisition) in enumerate(_acquisitions(file), 1):
                name = f"{group}/{role}/ontvangst-{number}"
                identity = public_receipt_identity(acquisition)
                acquisitions[name] = (group, role, path, used, acquisition, identity)
                if name in receipts:
                    by_receipt[identity].append(receipts[name])
    for name, (group, role, path, used, acquisition, identity) in acquisitions.items():
        original_inputs = {
            role: parent.reference.sha256
            for role, parent in acquisition.parents.items()
            if parent.reference is not None
        }
        if (
            used.reference is None
            or acquisition.reference is None
            or used.reference.sha256 != acquisition.reference.sha256
            or acquisition.parents.keys() != original_inputs.keys()
            or acquisition.operation not in {"download", "conversion"}
        ):
            raise ValueError(
                f"{name}: de ontvangst hoort niet bij het bronbestand. Haal de bron opnieuw op."
            )
        conversion = acquisition.details.get("conversion")
        if acquisition.operation == "conversion" and (
            not conversion or not has_source_receipt(acquisition, "conversion")
        ):
            raise ValueError(
                f"{name}: originele download ontbreekt in het omzettingsbewijs. Haal de bron opnieuw op."
            )
        if acquisition.operation == "download" and conversion is not None:
            raise ValueError(
                f"{name}: omzetting is vastgelegd als onbewerkte download. Haal de bron opnieuw op."
            )
        candidates = [receipts[name]] if name in receipts else by_receipt[identity]
        matches = [
            step
            for step in candidates
            if step.inputs == original_inputs
            and step.outputs == {"file": acquisition.reference.sha256}
            and step.parameters.get("conversion") == conversion
            and (not internal_receipts or step == acquisition.software)
        ]
        if len(matches) != 1:
            raise ValueError(
                f"{name}: verwacht eenduidig softwarebewijs van de ontvangst. Haal de bron opnieuw op."
            )
        _verify_conversion_parameters(
            name, group, role, acquisition, matches[0], software
        )
        if (
            validated_conversions is not None
            and internal_receipts
            and isinstance(conversion, str)
        ):
            validated_conversions[group, role, *path] = conversion
    if receipts.keys() - acquisitions.keys():
        raise ValueError(
            "Softwarebewijs van de ontvangst heeft geen gekoppeld bronbestand. "
            "Haal de bron opnieuw op."
        )


def _verify_conversion_parameters(
    name: str,
    group: str,
    role: str,
    acquisition: SourceFile,
    step: SoftwareStep,
    run: SoftwareStep,
) -> None:
    if acquisition.operation != "conversion":
        return
    expected = None
    if group == "ahn_selection" and is_ahn_tiff_role(role):
        expected = AHN_TIFF_CONVERSION
    elif group == "cbs_inputs" and role == "cbs":
        expected = CBS_STATLINE_CONVERSION
    elif (group, role) in {
        ("cbs_inputs", "buurtkaart"),
        ("landuse_inputs", "gemalen_gpkg"),
    }:
        expected = GEOPACKAGE_ZIP_CRS_CONVERSION
    elif group == "landuse_inputs" and role == "drinking_water_gpkg":
        expected = OSM_DRINKING_WATER_CONVERSION
        review = acquisition.parents.get("input_1")
        if review is None or review.operation != "use":
            raise ValueError(
                f"{name}: beoordelingsbestand voor drinkwaterlocaties ontbreekt. Haal de bron opnieuw op."
            )
    elif role in CONVERTED_SOURCE_ROLES.get(group, ()):
        expected = GEOPACKAGE_CRS_CONVERSION

    conversion = step.parameters["conversion"]
    invalid = incomplete_conversion_parameter(step.parameters)
    if expected is not None and conversion != expected:
        invalid = "conversion"
    elif invalid is None:
        if conversion == CBS_STATLINE_CONVERSION and run.name in {"autos", "inwoners"}:
            if step.parameters["report_year"] != run.parameters["cbs_year"]:
                invalid = "report_year"
        if (
            conversion in (GEOPACKAGE_ZIP_CONVERSION, GEOPACKAGE_ZIP_CRS_CONVERSION)
            and PurePosixPath(str(step.parameters["member"])).name
            != acquisition.origin.original_filename
        ):
            invalid = "member"
    if invalid is not None:
        raise ValueError(
            f"{name}: ontbrekende of ongeldige omzettingsinstelling {invalid}. Haal de bron opnieuw op."
        )


def validate_production_links(
    software: SoftwareStep,
    groups: SourceGroups,
    *,
    scope: str | None = None,
    internal_receipts: bool = False,
    validated_conversions: dict[tuple[str, ...], str] | None = None,
) -> None:
    """Controleer de bronketen en bewaar desgewenst paden van intern bewezen omzettingen."""
    _require_packages(software, software.name, wswo=True)
    crs = validate_run_parameters(software, scope)
    if software.name in {"inwoners", "autos"}:
        _verify_cbs(software, groups, crs)
    elif software.name == "functioneel_landgebruik":
        _verify_landuse(software, groups, crs)
    elif software.name == "dem":
        parent, inherited = _verify_dem(software, groups)
        validate_production_links(
            parent, inherited, internal_receipts=internal_receipts
        )
        validate_dem_landuse_parameters(software, parent, crs)
        _verify_ahn(software, groups, crs)
    _verify_acquisitions(
        software,
        groups,
        internal_receipts=internal_receipts,
        validated_conversions=validated_conversions,
    )
