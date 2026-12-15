"""Gedeelde vergelijkingen voor de bron- en productiereferenties."""

import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import rasterio
from pandas.testing import assert_frame_equal
from rasterio.windows import from_bounds

from waterlagen._geopandas import read_file

FIXTURES = Path(__file__).parent / "fixtures" / "productiereferenties"
DRAINAGE_AREA = (111698, 515100, 111785, 515179)
DRAINAGE_INTERIOR = (111706, 515108, 111784, 515176)
DRAINAGE_COVERAGE = (111090, 514900, 111900, 515725)
DRAINAGE_TILE = "111600_515000_111800_515200"


def unpack_reference(work: Path) -> tuple[Path, Path]:
    """Pak de vaste bronnen en referentie-uitvoer uit na integriteitscontrole."""
    checksums = json.loads((FIXTURES / "sha256.json").read_text(encoding="utf-8"))
    for filename in ("brondata.zip", "referentie.zip"):
        archive = FIXTURES / filename
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == checksums[filename]
        with ZipFile(archive) as fixtures:
            fixtures.extractall(work / archive.stem)
    return work / "brondata", work / "referentie"


def assert_raster(
    actual: Path,
    expected: Path,
    bounds: tuple[int, int, int, int] | None = None,
    *,
    expected_codes: tuple[int, ...] | None = None,
) -> None:
    with rasterio.open(actual) as result, rasterio.open(expected) as reference:
        assert result.crs == reference.crs
        assert result.count == reference.count == 1
        assert result.dtypes == reference.dtypes
        np.testing.assert_equal(result.nodata, reference.nodata)
        assert result.scales == reference.scales
        assert result.offsets == reference.offsets
        if bounds is None:
            assert result.shape == reference.shape
            assert result.transform == reference.transform
            if reference.colorinterp == (rasterio.enums.ColorInterp.palette,):
                assert result.colormap(1) == reference.colormap(1)
            actual_window = expected_window = None
        else:
            actual_window = from_bounds(*bounds, result.transform)
            expected_window = from_bounds(*bounds, reference.transform)
            assert result.window_transform(actual_window) == reference.window_transform(
                expected_window
            )
        masks = result.read_masks(1, window=actual_window)
        np.testing.assert_array_equal(
            masks, reference.read_masks(1, window=expected_window)
        )
        values = result.read(1, window=actual_window)[masks != 0]
        expected_values = reference.read(1, window=expected_window)[masks != 0]
        if expected_codes is not None:
            expected_values = np.take(expected_codes, expected_values)
        if np.issubdtype(values.dtype, np.floating):
            np.testing.assert_allclose(values, expected_values, rtol=0, atol=1e-5)
        else:
            np.testing.assert_array_equal(values, expected_values)


def assert_dem_run_rasters(
    run: Path,
    expected: Path,
    wider_run: Path | None = None,
    interior: tuple[int, int, int, int] | None = None,
) -> None:
    """Compare heights and final provenance with the historic external-DTM fixture."""
    for name in ("dem.tif", "dem_float.tif", "dem_bron.tif"):
        # The fixed reference predates AHN-05 and uses a custom terrain raster.
        old_codes = (0, 50, 30, 20) if name == "dem_bron.tif" else None
        assert_raster(run / name, expected / name, expected_codes=old_codes)
        if wider_run is not None:
            assert_raster(run / name, wider_run / name, interior)
    assert (run / "dem_bron.tif.aux.xml").is_file()
    assert not list(run.glob("ahn_bron.*"))
    assert not list(run.glob("ahn_versie.*"))


def assert_layer(
    actual: Path,
    expected: Path,
    layer: str,
    keys: list[str],
    *,
    pair: str | None = None,
    added_attributes: dict[str, str] | None = None,
) -> None:
    result = read_file(actual, layer=layer).sort_values(keys).reset_index(drop=True)
    reference = (
        read_file(expected, layer=layer).sort_values(keys).reset_index(drop=True)
    )
    if added_attributes is not None:
        assert not reference.columns.intersection(added_attributes).size
        reference = reference.assign(**added_attributes)
    assert result.crs == reference.crs
    attribute_columns_to_drop = ["geometry"]
    if pair is not None:
        assert pair and result["output_pair"].eq(pair).all()
        assert result["output_pair"].dtype == reference["output_pair"].dtype
        attribute_columns_to_drop.append("output_pair")
    for frame in (result, reference):
        if "bronbestand" in frame:
            frame["bronbestand"] = (
                frame["bronbestand"]
                .str.replace("\\", "/", regex=False)
                .str.rsplit("/", n=1)
                .str[-1]
            )
    assert_frame_equal(
        result.drop(columns=attribute_columns_to_drop),
        reference.drop(columns=attribute_columns_to_drop),
        atol=1e-8,
        rtol=0,
    )
    assert result.geometry.geom_type.equals(reference.geometry.geom_type)
    assert (
        result.geometry.normalize()
        .geom_equals_exact(reference.geometry.normalize(), tolerance=1e-7)
        .all()
    )


def assert_drainage_run(
    run: Path, expected: Path, wider_run: Path | None = None
) -> None:
    """Vergelijk een productierun met de vaste afwateringsreferentie."""
    tile = run / "berekening" / "tegels" / DRAINAGE_TILE
    for filename in (
        "dem_2m.tif",
        "hydroobject_segment.tif",
        "brandbron.tif",
        "subcatchments.tif",
    ):
        assert_raster(tile / filename, expected / "afwatering" / filename)
        if wider_run is not None:
            wider_tile = wider_run / "berekening" / "tegels" / DRAINAGE_TILE
            assert_raster(tile / filename, wider_tile / filename, DRAINAGE_INTERIOR)
    for filename, reference, layer, keys in (
        (
            "afwateringseenheden.gpkg",
            "watersysteem.gpkg",
            "hydroobject_segment",
            ["segment_id"],
        ),
        ("controle.gpkg", "controle.gpkg", "duikers_waternet", ["bron_id"]),
        (
            "afwateringseenheden.gpkg",
            "afwateringseenheden.gpkg",
            "afvoergebiedaanvoergebied",
            ["segment_id"],
        ),
    ):
        assert_layer(run / filename, expected / "afwatering" / reference, layer, keys)
    # All nine historical connection points coincide with the source segment's
    # end and receiving segment's start, including the pumping station.
    assert_layer(
        run / "afwateringseenheden.gpkg",
        expected / "afwatering" / "watersysteem.gpkg",
        "hydroobject_verbinding",
        ["van_segment", "naar_segment", "objecttype", "kunstwerk_bron_id"],
        added_attributes={"van_eindzijde": "eind", "naar_eindzijde": "begin"},
    )
    bgt = "bgt_duikers.gpkg"
    assert_layer(
        run / "berekening" / "signaalkaart" / bgt,
        expected / "afwatering" / bgt,
        "bgt_duiker",
        ["gml_id"],
    )
    culverts = read_file(run / "controle.gpkg", layer="duikers_waternet")
    inspected = culverts.set_index("bron_id")["behandeling"]
    assert (
        inspected["duikersifonhevel:12.Duikersifonhevel.100017487"] == "primair_primair"
    )
    burning = json.loads((tile / "duiker_inbranding.json").read_text(encoding="utf-8"))
    assert (
        burning["objects"]["duikersifonhevel:12.Duikersifonhevel.100007450"][
            "toegepast"
        ]
        == 14
    )
