"""Metadata for the original AHN sheets, independent of the mosaic format."""

from datetime import UTC, datetime
from pathlib import Path
import re
from typing import Literal
from xml.etree import ElementTree

import pyogrio
from pydantic import BaseModel

from waterlagen._production import ProductionRun, _file_identity
from waterlagen.ahn import dekking
from waterlagen.ahn.gti import (
    LAYER,
    check_snapshot_sources,
    raster_files,
    read_snapshot,
)
from waterlagen.datastore import DataStore
from waterlagen.source_provenance import SourceFile, derived_origin

AHN_RASTER_ROLES = {"tif": "bron", "msk": "masker", "pam": "pam", "ovr": "overzicht"}
AHN_NORMALIZATION_STEP = "AHN-tegel normaliseren"


def ahn_role_prefix(generation: int, published_name: str) -> str:
    """Geef het voorvoegsel van de bronrollen van één AHN-blad."""
    return f"ahn{generation}_{published_name}_"


def is_ahn_tiff_role(role: str) -> bool:
    """Herken een AHN-hoofdbestand waarvan de omzettingsontvangst verplicht is."""
    return role.endswith("_tif")


class AHNSheet(BaseModel):
    """One selected published sheet and its local source identity."""

    location: str
    name: str
    catalog_download_url: str | None
    path: Path
    file_identity: dict[str, object]
    mask_identity: dict[str, object]
    pam_identity: dict[str, object] | None = None
    overview_identity: dict[str, object] | None = None

    @classmethod
    def from_file(
        cls, path: Path, *, location: str, name: str, download_url: str | None
    ) -> "AHNSheet":
        """Capture the actual local file before any normalization."""
        path = path.resolve()
        _, mask, pam, overview = raster_files(path)
        return cls(
            location=location,
            name=name,
            catalog_download_url=download_url,
            path=path,
            file_identity=_file_identity(path),
            mask_identity=_file_identity(mask),
            pam_identity=_file_identity(pam),
            overview_identity=_file_identity(overview),
        )

    def source_identities(self) -> dict[str, dict[str, object]]:
        """Return the TIFF and sidecars whose presence or absence was recorded."""
        identities = (
            self.file_identity,
            self.mask_identity,
            self.pam_identity,
            self.overview_identity,
        )
        return {
            str(path): identity
            for path, identity in zip(raster_files(self.path), identities, strict=True)
            if identity is not None
        }

    def check_file(self) -> None:
        """Verify the original TIFF and recorded raster sidecars."""
        if self.file_identity.get("exists") is False:
            raise ValueError(
                f"AHN-bronbestand ontbreekt: {self.path}. Kies een nieuwe --run-id."
            )
        check_snapshot_sources(self.source_identities())


class AHNPublicationSelection(BaseModel):
    """The sheets selected from one generation and publication index."""

    generation: dekking.AHNVersion
    product: dekking.Product
    catalog_url: str
    catalog_checked: str | None
    catalog_etag: str | None
    license: str | None
    attribution: str
    sheets: list[AHNSheet]

    @classmethod
    def from_index(
        cls,
        generation: dekking.AHNVersion,
        sheets: list[AHNSheet],
        publication: dekking.Publication | None = None,
    ) -> "AHNPublicationSelection":
        """Capture the checked catalog, or the PDOK index without a timestamp."""
        product = publication.product if publication else dekking.Product.AHN4_TOP
        return cls(
            generation=generation,
            product=product,
            catalog_url=product.url,
            catalog_checked=(
                datetime.fromtimestamp(publication.checked, UTC).isoformat()
                if publication
                else None
            ),
            catalog_etag=publication.etag or None if publication else None,
            license={4: "CC0-1.0", 5: "CC-BY", 6: "CC-BY-4.0"}[generation],
            attribution=f"Actueel Hoogtebestand Nederland (AHN{generation})",
            sheets=sheets,
        )


class AHNSelection(BaseModel):
    """Persist the realized selection for re-use by production and publication."""

    kind: Literal["ahn_selection"] = "ahn_selection"
    source_owner: str = "Stuurgroep AHN"
    publications: list[AHNPublicationSelection]

    def source_identities(self) -> dict[str, dict[str, object]]:
        """Return the source identities recorded for the entire selection."""
        return {
            path: identity
            for publication in self.publications
            for sheet in publication.sheets
            for path, identity in sheet.source_identities().items()
        }

    def has_unrecorded_sidecars(self) -> bool:
        """Detect older metadata that captured only the TIFF and mask."""
        return any(
            sheet.pam_identity is None or sheet.overview_identity is None
            for publication in self.publications
            for sheet in publication.sheets
        )

    def check_source_files(self) -> None:
        """Require the same original sources when reusing the selection."""
        for publication in self.publications:
            for sheet in publication.sheets:
                sheet.check_file()

    def register(self, run: ProductionRun, store: DataStore) -> dict[str, SourceFile]:
        """Leg de gerealiseerde selectie en de aan- of afwezige rasterbijlagen vast."""
        paths: dict[str, Path | None] = {}
        details: dict[str, dict[str, str | int]] = {}
        for publication in self.publications:
            for sheet in publication.sheets:
                # De publicatienaam omvat bij AHN5 TOP en AHN6 KM het opnamejaar.
                year = re.match(r"(?:AHN6_)?(\d{4})_M_", sheet.name)
                for path, part in zip(
                    raster_files(sheet.path), AHN_RASTER_ROLES, strict=True
                ):
                    name = ahn_role_prefix(publication.generation, sheet.name) + part
                    paths[name] = path
                    details[name] = {
                        "generation": publication.generation,
                        "sheet": sheet.location,
                        "published_name": sheet.name,
                        "catalog_revision": publication.catalog_etag or "",
                        "product": publication.product.value,
                        **({"survey_year": year.group(1)} if year else {}),
                    }
        return run.record_source_files(
            store,
            "ahn_selection",
            paths,
            details=details,
            operation="selection",
            download_conversions={name for name in paths if is_ahn_tiff_role(name)},
        )


def register_ahn_mosaic(
    run: ProductionRun,
    store: DataStore,
    mosaic: Path,
    *,
    local: Path | None = None,
) -> None:
    """Leg de gebruikte GTI, VRT, rasters en rasterbijlagen vóór de berekening vast."""
    if "source_files" not in run.metadata:
        return
    mosaic = mosaic.resolve()
    tracked = run.metadata["source_files"]
    reviewed = "ahn_selection" in tracked
    if reviewed:
        # Lees de gebruikte bladen uit de GTI zelf, ook bij hervatten.
        sheets = pyogrio.read_dataframe(
            mosaic,
            layer=LAYER,
            columns=["generation", "name", "source_path"],
            read_geometry=False,
        )
        original_paths = run.metadata["source_file_paths"]["ahn_selection"]
        selected = []
        normalized = []
        for generation, name, path in zip(
            sheets["generation"], sheets["name"], sheets["source_path"], strict=True
        ):
            role = ahn_role_prefix(generation, name) + "tif"
            selected.append(role)
            if role in original_paths and Path(path).resolve() != Path(
                original_paths[role]
            ):
                normalized.append(role)
        groups = [
            tracked[name]
            for name in ("ahn_selection", "ahn_normalization")
            if name in tracked
        ]
        origins = [
            SourceFile.model_validate(file)
            for group in groups
            for file in group.values()
        ]
        run.record_source_files(
            store,
            "ahn_mosaic",
            {"mosaic": mosaic},
            operation="selection",
            origins={"mosaic": derived_origin(origins)},
            details={
                "mosaic": {
                    "upstream_group": "ahn_selection",
                    "selected_sheets": " ".join(sorted(selected)),
                    "normalized_sheets": " ".join(sorted(normalized)),
                }
            },
        )
        return
    files = _raster_dependencies(local or mosaic)
    if snapshot := read_snapshot(mosaic):
        files.update(Path(name) for name in snapshot["sources"])
    paths = {
        f"raster_{index}": path for index, path in enumerate(sorted(files - {mosaic}))
    }
    if local is not None and mosaic != local.resolve():
        sources = run.record_source_files(
            store, "local_ahn", paths, local_sources=paths.keys()
        )
        run.record_source_files(
            store,
            "ahn_mosaic",
            {"mosaic": mosaic},
            operation="conversion",
            origins={"mosaic": derived_origin(sources.values())},
            details={
                "mosaic": {
                    "upstream_group": "local_ahn",
                    "conversion": "Eigen VRT naar AHN-GTI omzetten",
                }
            },
        )
        return
    paths["mosaic"] = mosaic
    run.record_source_files(
        store,
        "ahn_mosaic",
        paths,
        local_sources=paths.keys() if local else (),
        operation="use",
        unknown_conversions={"mosaic"} if local is None else (),
    )


def _raster_dependencies(path: Path, visited: set[Path] | None = None) -> set[Path]:
    visited = visited if visited is not None else set()
    path = path.resolve()
    if path in visited or not path.is_file():
        return visited
    visited.update(raster_files(path))
    if path.suffix.lower() == ".vrt":
        for element in ElementTree.parse(path).iter("SourceFilename"):
            child = Path(element.text or "")
            if element.get("relativeToVRT") == "1":
                child = path.parent / child
            _raster_dependencies(child, visited)
    elif path.name.endswith(".gti.gpkg") and read_snapshot(path) is None:
        sheets = pyogrio.read_dataframe(
            path, layer=LAYER, columns=["source_path"], read_geometry=False
        )
        for location in sheets["source_path"]:
            _raster_dependencies(path.parent / location, visited)
    return visited
