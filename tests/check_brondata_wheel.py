"""Controleer de geïnstalleerde waterlagen-wheel met een vaste AHN-uitsnede."""

import hashlib
import importlib
import importlib.util
import json
import os
import sys
import tempfile
from contextlib import chdir
from importlib.metadata import distribution
from importlib.resources import files as package_files
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

REPOSITORY = Path(__file__).resolve().parents[1]
FIXTURES = REPOSITORY / "tests" / "fixtures" / "productiereferenties"
PRODUCT_MODULES = (
    "_cbs_production",
    "_environment",
    "afwateringseenheden",
    "autos",
    "dem",
    "functioneel_landgebruik",
    "inwoners",
    "vbo_buurt",
)


def check_installation() -> None:
    """Controleer de inhoud en imports vanuit de geïnstalleerde distributie."""
    for entry in sys.path:
        path = Path(entry).resolve()
        if path.is_relative_to(REPOSITORY):
            assert path.is_relative_to(Path(sys.prefix).resolve()), entry

    installed = distribution("waterlagen")
    direct_url = json.loads(installed.read_text("direct_url.json") or "{}")
    assert direct_url["url"].endswith(".whl")
    assert "archive_info" in direct_url
    for name in ("afwateringseenheden", "wswo_lagen", "pcraster"):
        assert importlib.util.find_spec(name) is None, name
    for name in PRODUCT_MODULES:
        assert importlib.util.find_spec(f"waterlagen.{name}") is None, name
    for requirement in installed.requires or ():
        dependency = canonicalize_name(Requirement(requirement).name)
        assert dependency not in {"afwateringseenheden", "wswo-lagen", "pcraster"}

    import waterlagen_paths
    import waterlagen_run_script

    assert Path(waterlagen_paths.__file__).is_relative_to(Path(sys.prefix).resolve())
    assert Path(waterlagen_run_script.__file__).is_relative_to(
        Path(sys.prefix).resolve()
    )
    assert waterlagen_run_script.read_commands("pixi run dem --help") == [
        ["pixi", "run", "dem", "--help"]
    ]
    assert installed.files is not None
    files = set(installed.files)
    licenses = [entry for entry in files if entry.name == "LICENSE"]
    assert len(licenses) == 1
    license_text = installed.locate_file(licenses[0]).read_text("utf-8")
    assert "MIT License" in license_text
    assert "Permission is hereby granted" in license_text
    styles = {entry.name for entry in files if entry.suffix == ".qml"}
    assert styles == {
        "hwh_waterschapsgrenzenimso_geopackage_IMWA — waterschap.qml",
        "tiles.qml",
    }
    reviews = (
        package_files("waterlagen.osm_drinkwater") / "drinkwater_beoordelingen.json"
    )
    assert reviews.is_file()
    for entry in sorted(files):
        if entry.suffix == ".py" and entry.parts[0] == "waterlagen":
            parts = entry.with_suffix("").parts
            module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
            imported = importlib.import_module(module)
            assert Path(imported.__file__).samefile(installed.locate_file(entry))


def check_ahn(work: Path) -> None:
    """Maak offline een GTI van AHN4 uit een bestaande bronmap."""
    import numpy as np
    import rasterio
    from shapely import box

    from waterlagen import datastore
    from waterlagen._sources import SourcePreparation
    from waterlagen.ahn import dekking
    from waterlagen.ahn.productie import prepare_ahn
    from waterlagen.datastore import DataStore

    source = work / "bestaande-brondata"
    archive = FIXTURES / "brondata.zip"
    checksums = json.loads((FIXTURES / "sha256.json").read_text(encoding="utf-8"))
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == checksums[archive.name]
    with ZipFile(archive) as fixtures:
        for member in ("ahn/ahn_dtm_05_index.gpkg", "ahn/dtm_05/M_19BZ1.tif"):
            fixtures.extract(member, source)

    assert datastore.source_data_dir == source
    assert datastore.processed_data_dir == work / "afgeleide-data"
    terrain = datastore.ahn_tiles(4) / "M_19BZ1.tif"
    assert terrain == source / "ahn" / "dtm_05" / "M_19BZ1.tif"
    original = hashlib.sha256(terrain.read_bytes()).hexdigest()
    geometry = box(111706, 515108, 111784, 515176)
    assert len(dekking.required(geometry, dekking.Product.AHN4_KM)) == 1
    target = datastore.processed_data_dir / "meting.vrt"
    preparation = SourcePreparation(offline=True)
    with patch("socket.socket.connect", side_effect=AssertionError("Netwerkverzoek")):
        index = prepare_ahn(datastore, geometry, target, preparation)
        assert index == target.with_suffix(".gti.gpkg")
        assert prepare_ahn(DataStore(), geometry, target, preparation) == index

    with rasterio.open(terrain) as reference, rasterio.open(index) as result:
        assert result.crs == reference.crs
        assert result.transform == reference.transform
        assert result.nodata == reference.nodata
        np.testing.assert_array_equal(result.read(1), reference.read(1))
        np.testing.assert_array_equal(result.read_masks(1), reference.read_masks(1))
    assert hashlib.sha256(terrain.read_bytes()).hexdigest() == original


def main() -> None:
    """Voer de controle uit buiten de checkout met een bestaand profiel."""
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary).resolve()
        profile = work / ".datastore"
        profile.write_text(
            "DATA_DIR=bestaand-data\n"
            "SOURCE_DATA_DIR=bestaande-brondata\n"
            "PROCESSED_DATA_DIR=afgeleide-data\n",
            encoding="utf-8",
        )
        with (
            chdir(work),
            patch.dict(os.environ, {"WATERLAGEN_DATASTORE": str(profile)}),
        ):
            check_installation()
            check_ahn(work)
    print("Brondata-wheel en offline AHN4-uitsnede gecontroleerd")


if __name__ == "__main__":
    main()
