"""Publicatiemetadata in geobestanden en TIFF-bijlagen."""

import os
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import BaseModel, ConfigDict

from wswo_lagen._publication_formats import read_record, write_record
from wswo_lagen.publication_config import (
    Credit,
    Dataset,
    Text,
    WebAddress,
)
from wswo_lagen.publication_inventory import publication_inventory
from wswo_lagen.publication_rights import (
    PublicationVersion,
    PublicPublisher,
    ResolvedPublicationRights,
)


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _Source(_Record):
    source: Text
    supplier: Text
    version: Text | None
    reference_date: Text | None


class EmbeddedPublicationMetadata(_Record):
    """Gemeenschappelijke velden voor de identificatie en citatie van een uitgifte."""

    schema_version: Literal[1] = 1
    dataset: Dataset
    filename: Text
    title: Text
    description: Text
    version: PublicationVersion
    issued: date
    creator: PublicPublisher
    publisher: PublicPublisher
    credits: tuple[Credit, ...]
    license_uri: WebAddress
    sources: tuple[_Source, ...]
    metadata_url: WebAddress
    rights_url: WebAddress
    provenance_url: WebAddress
    citation: Text


def _expected(
    name: str, rights: ResolvedPublicationRights
) -> EmbeddedPublicationMetadata:
    if not any(
        file.name == name and file.embeds_metadata
        for file in publication_inventory(rights.dataset)
    ):
        raise ValueError(f"{name} hoort niet bij de geobestanden van {rights.dataset}.")
    sources = {
        (source.source, source.supplier, source.version, source.reference_date)
        for source in rights.sources
    }
    return EmbeddedPublicationMetadata(
        dataset=rights.dataset,
        filename=name,
        title=rights.title,
        description=rights.description,
        version=rights.version,
        issued=rights.issued,
        creator=rights.publisher,
        publisher=rights.publisher,
        credits=rights.credits,
        license_uri=rights.license.uri,
        sources=tuple(
            _Source(source=name, supplier=supplier, version=version, reference_date=ref)
            for name, supplier, version, ref in sorted(
                sources, key=lambda source: tuple(value or "" for value in source)
            )
        ),
        metadata_url=f"{rights.version_uri}METADATA.jsonld",
        rights_url=f"{rights.version_uri}RIGHTS.txt",
        provenance_url=f"{rights.version_uri}PROVENANCE.json",
        citation=rights.citation,
    )


def read_embedded_metadata(path: Path) -> EmbeddedPublicationMetadata:
    """Lees de WSWO-publicatievelden uit het geobestand of de TIFF-bijlage.

    Parameters
    ----------
    path : pathlib.Path
        Geobestand in GeoTIFF-, GeoPackage- of GeoParquet-formaat.

    Returns
    -------
    EmbeddedPublicationMetadata
        Het ingebedde record.

    Raises
    ------
    ValueError
        Het record ontbreekt, is ongeldig of is anders geserialiseerd.
    """
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"Geen regulier publicatiebestand: {path}")
    raw = read_record(path)
    if raw is None:
        raise ValueError(f"Ingebedde WSWO-publicatiemetadata ontbreekt in {path.name}.")
    record = EmbeddedPublicationMetadata.model_validate_json(raw)
    if raw != record.model_dump_json():
        raise ValueError(f"Ongeldig ingebed WSWO-record in {path.name}.")
    return record


def validate_embedded_metadata(path: Path, rights: ResolvedPublicationRights) -> None:
    """Vergelijk bestandsmetadata met de publieke gegevens van de laagversie.

    Parameters
    ----------
    path : pathlib.Path
        Geobestand met de naam uit de publicatie-inventaris.
    rights : ResolvedPublicationRights
        Dezelfde rechten en versiegegevens als in het pakketmanifest.
    """
    if read_embedded_metadata(path) != _expected(path.name, rights):
        raise ValueError(f"Ingebedde publicatiemetadata wijkt af in {path.name}.")


def _file_identity(path: Path) -> tuple[int, int, int, int]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def embed_publication_file(
    source: Path, target: Path, rights: ResolvedPublicationRights
) -> Path:
    """Publiceer TIFF met eigen PAM-bijlage en vectoren met ingebedde metadata.

    Parameters
    ----------
    source, target : pathlib.Path
        Productiebestand en nieuw doelbestand met dezelfde inventarisnaam.
    rights : ResolvedPublicationRights
        Publieke bron-, versie- en rechtengegevens voor dezelfde laag.

    Returns
    -------
    pathlib.Path
        Gevalideerde publicatiekopie, gereed voor de definitieve checksum.
    """
    record = _expected(source.name, rights)
    if source.name != target.name:
        raise ValueError(
            "Gebruik dezelfde inventarisnaam voor bron en publicatiekopie."
        )
    if not source.is_file() or source.is_symlink():
        raise ValueError(f"Geen regulier productiebestand: {source}")
    if os.path.lexists(target):
        raise FileExistsError(target)
    original = _file_identity(source)
    if read_record(source) is not None:
        raise ValueError(f"Productiebestand bevat al WSWO-publicatiemetadata: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.suffix == ".tif":
        write_record(source, target, record.model_dump_json())
        try:
            validate_embedded_metadata(target, rights)
            if _file_identity(source) != original:
                raise ValueError(f"Productiebestand gewijzigd: {source}")
        except BaseException:
            target.unlink()
            target.with_suffix(".tif.aux.xml").unlink()
            raise
        return target
    with TemporaryDirectory(prefix=".embed-", dir=target.parent) as directory:
        staged = Path(directory) / target.name
        write_record(source, staged, record.model_dump_json())
        validate_embedded_metadata(staged, rights)
        if _file_identity(source) != original:
            raise ValueError(
                f"Productiebestand is tijdens de export gewijzigd: {source}"
            )
        if os.name == "nt":
            # Windows rename fails if the destination already exists.
            staged.rename(target)
        else:
            # Publish the private copy atomically with no replacement on POSIX.
            os.link(staged, target)
    return target
