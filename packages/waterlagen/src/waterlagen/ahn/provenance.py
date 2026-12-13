"""Metadata for the original AHN sheets, independent of the mosaic format."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from waterlagen._production import _file_identity
from waterlagen.ahn import dekking


class AHNSheet(BaseModel):
    """One selected published sheet and its local source identity."""

    location: str
    name: str
    catalog_download_url: str | None
    path: Path
    file_identity: dict[str, object]
    mask_identity: dict[str, object]

    @classmethod
    def from_file(
        cls, path: Path, *, location: str, name: str, download_url: str | None
    ) -> "AHNSheet":
        """Capture the actual local file before any normalization."""
        path = path.resolve()
        return cls(
            location=location,
            name=name,
            catalog_download_url=download_url,
            path=path,
            file_identity=_file_identity(path),
            mask_identity=_file_identity(path.with_suffix(path.suffix + ".msk")),
        )

    def check_file(self) -> None:
        """Check the original local TIFF and its external mask."""
        current = _file_identity(self.path)
        if current.get("exists") is False:
            raise ValueError(
                f"AHN-bronbestand ontbreekt: {self.path}. Kies een nieuwe --run-id."
            )
        if self.file_identity != current or self.mask_identity != _file_identity(
            self.path.with_suffix(self.path.suffix + ".msk")
        ):
            raise ValueError(
                f"AHN-bronbestand gewijzigd: {self.path}. Kies een nieuwe --run-id."
            )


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

    def check_source_files(self) -> None:
        """Require the same original sources when reusing the selection."""
        for publication in self.publications:
            for sheet in publication.sheets:
                sheet.check_file()
