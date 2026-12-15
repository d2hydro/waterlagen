"""Relocatable GTI tile mosaics and their COG export (#175, criteria 01-A to 01-D)."""

import shutil
from pathlib import Path

import numpy as np
import pyogrio
import pytest
import rasterio
from osgeo import gdal
from rasterio.enums import Resampling
from rasterio.transform import from_origin

import waterlagen.raster.gti as gti
from waterlagen.raster import MosaicTile, create_cog_file, create_gti_file
from waterlagen.raster.legenda import PaletteEntry, build_palette_rat
from waterlagen.raster.vrt import create_vrt_file, validate_raster_attribute_table

TOP = 430_000.0
CELL = 0.5
PALETTE = (
    PaletteEntry(0, "NoData", 0, 0, 0, 0),
    PaletteEntry(5, "Grasland", 10, 200, 10, 255),
    PaletteEntry(30, "Gebouw", 200, 10, 10, 255),
)
COLORMAP = {
    entry.value: (entry.red, entry.green, entry.blue, entry.alpha) for entry in PALETTE
}

# Stored values with their NoData, scale, unit and colour table, as in the
# five WSWO mosaics: heights, Float32 heights, codes and building IDs.
KINDS = {
    "int16-hoogte": dict(dtype="int16", nodata=-32768, scale=0.01, unit="m"),
    "float32-hoogte": dict(dtype="float32", nodata=float("nan"), unit="m"),
    "uint8-klasse": dict(dtype="uint8", nodata=0, colormap=COLORMAP),
    "uint32-gebouw-id": dict(dtype="uint32", nodata=0),
}
SAMPLE = {
    "int16-hoogte": (210, 195, 180),
    "float32-hoogte": (2.10, 1.95, 1.80),
    "uint8-klasse": (5, 30, 5),
    "uint32-gebouw-id": (70_001, 4_000_000_000, 65_536),
}


def _tile(
    path: Path,
    x: float,
    values,
    *,
    dtype: str,
    nodata: float | None,
    scale: float = 1.0,
    unit: str | None = None,
    colormap: dict | None = None,
    crs: str = "EPSG:28992",
    overviews: tuple[int, ...] = (),
    resampling: Resampling = Resampling.nearest,
) -> Path:
    data = np.asarray(values, dtype=dtype)
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=data.shape[1],
        height=data.shape[0],
        count=1,
        dtype=dtype,
        nodata=nodata,
        crs=crs,
        transform=from_origin(x, TOP, CELL, CELL),
        tiled=True,
        blockxsize=16,
        blockysize=16,
    ) as output:
        output.scales = (scale,)
        if unit:
            output.units = (unit,)
        output.write(data, 1)
        if colormap:
            output.write_colormap(1, colormap)
        if overviews:
            output.build_overviews(list(overviews), resampling)
    return path


def _kind_tiles(folder: Path, kind: str) -> tuple[Path, Path, Path]:
    """Two adjacent tiles and a higher-priority tile across their boundary."""
    options = KINDS[kind]
    nodata = options["nodata"]
    low, high, other = SAMPLE[kind]
    west = _tile(
        folder / "tiles" / "west.tif",
        0,
        [[low, low, nodata, low], [low, nodata, low, low]],
        **options,
    )
    east = _tile(
        folder / "tiles" / "oost.tif",
        2,
        [[other, other, nodata, other], [nodata, other, other, other]],
        **options,
    )
    # Covers the two eastern west cells and two western east cells; its
    # NoData cells let the lower tiles show through.
    cover = _tile(
        folder / "tiles" / "gebouwen.tif",
        1,
        [[high, nodata, high, nodata], [nodata, high, nodata, high]],
        **options,
    )
    return west, east, cover


def _reference_vrt(path: Path, files: list[Path], unit: str | None) -> Path:
    """Build the VRT reference; like DEM production, declare the unit afterwards."""
    create_vrt_file(path, files=files)
    if unit:
        with gdal.Open(str(path), gdal.GA_Update) as dataset:
            dataset.GetRasterBand(1).SetUnitType(unit)
    return path


def _read(path: Path):
    with rasterio.open(path) as dataset:
        try:
            colormap = dataset.colormap(1)
        except ValueError:
            colormap = None
        return {
            "shape": dataset.shape,
            "transform": dataset.transform,
            "crs": dataset.crs,
            "dtype": dataset.dtypes,
            "nodata": dataset.nodata,
            "scales": dataset.scales,
            "offsets": dataset.offsets,
            "units": dataset.units,
            "colormap": colormap,
            "descriptions": dataset.descriptions,
            "colorinterp": dataset.colorinterp,
        }, dataset.read(1)


def _assert_same_raster(actual: Path, expected: Path) -> None:
    actual_meta, actual_values = _read(actual)
    expected_meta, expected_values = _read(expected)
    assert gti.same_nodata(actual_meta.pop("nodata"), expected_meta.pop("nodata"))
    assert actual_meta == expected_meta
    assert actual_values.dtype == expected_values.dtype
    assert np.array_equal(actual_values, expected_values, equal_nan=True)


@pytest.mark.parametrize("kind", KINDS)
def test_01a_gti_matches_vrt_at_tile_boundary_overlap_and_nodata(tmp_path, kind):
    """01-A: same cells as the VRT reference; the valid cell of highest priority wins."""
    west, east, cover = _kind_tiles(tmp_path, kind)
    reference = _reference_vrt(
        tmp_path / "referentie.vrt", [west, east, cover], KINDS[kind].get("unit")
    )

    # Priority, not list order, decides which tile is on top.
    index = create_gti_file(
        tmp_path / "mozaiek.gti.gpkg",
        [MosaicTile(cover, priority=1), MosaicTile(east), MosaicTile(west)],
    )

    _assert_same_raster(index, reference)
    _, values = _read(index)
    nodata = KINDS[kind]["nodata"]
    low, high, other = SAMPLE[kind]
    expected = np.asarray(
        [
            [low, low, high, low, high, other, nodata, other],
            [low, nodata, low, high, nodata, high, other, other],
        ],
        dtype=KINDS[kind]["dtype"],
    )
    # A lower floor level (high) still replaces the terrain beneath it.
    assert np.array_equal(values, expected, equal_nan=True)


@pytest.mark.parametrize("kind", KINDS)
def test_01a_band_description_of_the_first_tile_is_kept(tmp_path, kind):
    """GTI-03-F1: the mosaic and its COG keep the band name, as a VRT in 3.13."""
    tiles = _kind_tiles(tmp_path, kind)
    for tile in tiles:
        with rasterio.open(tile, "r+") as dataset:
            dataset.set_band_description(1, "Landgebruik")
    reference = _reference_vrt(tmp_path / "referentie.vrt", list(tiles), None)
    with gdal.Open(str(reference), gdal.GA_Update) as dataset:
        # GDAL 3.12 drops the description of the first source; 3.13 keeps it.
        if not dataset.GetRasterBand(1).GetDescription():
            dataset.GetRasterBand(1).SetDescription("Landgebruik")
    unit = KINDS[kind].get("unit")
    if unit:
        with gdal.Open(str(reference), gdal.GA_Update) as dataset:
            dataset.GetRasterBand(1).SetUnitType(unit)

    index = create_gti_file(
        tmp_path / "mozaiek.gti.gpkg",
        [MosaicTile(tiles[2], priority=1), MosaicTile(tiles[1]), MosaicTile(tiles[0])],
        unit=unit,
    )
    _assert_same_raster(index, reference)
    cog = create_cog_file(index, tmp_path / "mozaiek.tif", show_progress=False)
    reference_cog = create_cog_file(
        reference, tmp_path / "referentie.tif", show_progress=False
    )
    _assert_same_raster(cog, reference_cog)
    assert _read(cog)[0]["descriptions"] == ("Landgebruik",)


def test_01a_tiles_with_equal_priority_must_not_overlap(tmp_path):
    """01-A: overlap without a priority difference is refused instead of guessed."""
    west, _, cover = _kind_tiles(tmp_path, "int16-hoogte")

    with pytest.raises(ValueError, match="gebouwen.tif.*dezelfde prioriteit"):
        create_gti_file(
            tmp_path / "mozaiek.gti.gpkg", [MosaicTile(west), MosaicTile(cover)]
        )
    assert not (tmp_path / "mozaiek.gti.gpkg").exists()


def test_01a_tile_with_other_crs_is_refused_instead_of_warped(tmp_path):
    """01-A: GTI would warp a tile in another CRS, so such a tile is named and refused."""
    options = KINDS["int16-hoogte"]
    west = _tile(tmp_path / "tiles" / "west.tif", 0, [[1, 2]], **options)
    east = _tile(
        tmp_path / "tiles" / "oost.tif", 1, [[3, 4]], crs="EPSG:7415", **options
    )

    with pytest.raises(ValueError, match="oost.tif: ander CRS"):
        create_gti_file(
            tmp_path / "mozaiek.gti.gpkg", [MosaicTile(west), MosaicTile(east)]
        )


def test_01a_declared_unit_is_added_to_tiles_without_unit(tmp_path):
    """01-A: the mosaic may declare a unit, such as metres, that the tiles lack."""
    options = dict(dtype="int16", nodata=-32768, scale=0.01)
    tile = _tile(tmp_path / "tiles" / "west.tif", 0, [[1, 2]], **options)

    index = create_gti_file(tmp_path / "dem.gti.gpkg", [MosaicTile(tile)], unit="m")

    metadata, _ = _read(index)
    assert metadata["units"] == ("m",)
    assert metadata["scales"] == (0.01,)


@pytest.mark.parametrize("kind", ["int16-hoogte", "float32-hoogte", "uint32-gebouw-id"])
@pytest.mark.parametrize(
    ("index_name", "prefix"),
    [("mozaiek.gti.gpkg", "tiles/"), ("mozaiek/mozaiek.gti.gpkg", "../tiles/")],
    ids=["submap", "zustermap"],
)
def test_01b_moved_run_folder_reads_identically_from_another_cwd(
    tmp_path, monkeypatch, kind, index_name, prefix
):
    """01-B: relative tile paths keep a moved run folder readable everywhere."""
    run = tmp_path / "run"
    tiles = _kind_tiles(run, kind)
    index = create_gti_file(
        run / index_name,
        [MosaicTile(tiles[0]), MosaicTile(tiles[1]), MosaicTile(tiles[2], priority=1)],
    )
    before_meta, before_values = _read(index)
    locations = pyogrio.read_dataframe(index, read_geometry=False)["location"]
    assert sorted(locations) == [
        f"{prefix}gebouwen.tif",
        f"{prefix}oost.tif",
        f"{prefix}west.tif",
    ]

    moved = tmp_path / "archief" / "run-verplaatst"
    moved.parent.mkdir()
    shutil.move(run, moved)
    assert not run.exists()
    elsewhere = tmp_path / "elders"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    after_meta, after_values = _read(moved / index_name)
    for key in ("shape", "transform", "crs", "dtype", "scales", "offsets", "units"):
        assert after_meta[key] == before_meta[key]
    assert gti.same_nodata(after_meta["nodata"], before_meta["nodata"])
    assert np.array_equal(after_values, before_values, equal_nan=True)


@pytest.mark.parametrize(
    ("kind", "resampling", "rat"),
    [
        ("int16-hoogte", "average", False),
        ("uint8-klasse", "nearest", True),
    ],
)
def test_01c_cog_from_gti_equals_vrt_cog_and_stands_alone(
    tmp_path, kind, resampling, rat
):
    """01-C: COG straight from the GTI keeps values, metadata and overviews."""
    options = KINDS[kind]
    low, high, other = SAMPLE[kind]
    rng = np.random.default_rng(175)
    values = rng.choice([low, high, other], size=(320, 320)).astype(options["dtype"])
    values[:20, :20] = options["nodata"]
    # Production tiles carry internal overviews from factor 4 upward.
    tile_options = dict(
        options,
        overviews=(4, 8, 16),
        resampling=Resampling[resampling],
    )
    tiles = [
        _tile(tmp_path / "tiles" / "west.tif", 0, values, **tile_options),
        _tile(tmp_path / "tiles" / "oost.tif", 160, values[::-1], **tile_options),
    ]
    table = build_palette_rat(PALETTE) if rat else None
    index = create_gti_file(
        tmp_path / "mozaiek.gti.gpkg", [MosaicTile(tile) for tile in tiles]
    )
    reference = _reference_vrt(tmp_path / "referentie.vrt", tiles, options.get("unit"))
    expected = create_cog_file(
        reference,
        tmp_path / "referentie.tif",
        show_progress=False,
        overview_resampling=resampling,
        raster_attribute_table=table,
    )

    cog = create_cog_file(
        index,
        tmp_path / "mozaiek.tif",
        show_progress=False,
        overview_resampling=resampling,
        raster_attribute_table=table,
    )

    # The COG must not depend on the index or the tiles.
    index.unlink()
    reference.unlink()
    shutil.rmtree(tmp_path / "tiles")
    _assert_same_raster(cog, expected)
    with gdal.Open(str(cog)) as actual, gdal.Open(str(expected)) as wanted:
        actual_band = actual.GetRasterBand(1)
        wanted_band = wanted.GetRasterBand(1)
        assert actual_band.GetOverviewCount() == wanted_band.GetOverviewCount() >= 1
        for level in range(wanted_band.GetOverviewCount()):
            assert np.array_equal(
                actual_band.GetOverview(level).ReadAsArray(),
                wanted_band.GetOverview(level).ReadAsArray(),
                equal_nan=True,
            )
    if table is not None:
        validate_raster_attribute_table(cog, table, embedded=True)


def _publish_two_tiles(folder: Path) -> tuple[Path, list[MosaicTile], bytes]:
    options = KINDS["int16-hoogte"]
    tiles = [
        MosaicTile(_tile(folder / "tiles" / "a.tif", 0, [[1, 2]], **options)),
        MosaicTile(_tile(folder / "tiles" / "b.tif", 1, [[3, 4]], **options)),
    ]
    index = create_gti_file(folder / "mozaiek.gti.gpkg", tiles)
    return index, tiles, index.read_bytes()


def _assert_previous_publication_intact(index: Path, published: bytes) -> None:
    assert index.read_bytes() == published
    _, values = _read(index)
    assert values.tolist() == [[1, 2, 3, 4]]
    assert sorted(path.name for path in index.parent.iterdir()) == [
        "mozaiek.gti.gpkg",
        "tiles",
    ]


def test_01d_missing_and_unreadable_tiles_are_named_and_block_publication(tmp_path):
    """01-D: every missing or unreadable tile is named; the old index remains."""
    index, tiles, published = _publish_two_tiles(tmp_path)
    missing = tmp_path / "tiles" / "c.tif"
    unreadable = tmp_path / "tiles" / "d.tif"
    unreadable.write_bytes(b"geen GeoTIFF")

    with pytest.raises(ValueError) as error:
        create_gti_file(
            index, [*tiles, MosaicTile(missing), MosaicTile(unreadable, priority=1)]
        )

    message = str(error.value)
    assert f"{missing.resolve()}: ontbreekt" in message
    assert f"{unreadable.resolve()}: onleesbaar" in message
    _assert_previous_publication_intact(index, published)


def test_01d_truncated_tile_is_reported_as_unreadable(tmp_path):
    """01-D: a tile cut off during writing is detected before publication."""
    options = dict(dtype="int16", nodata=-32768)
    tile = _tile(
        tmp_path / "tiles" / "afgebroken.tif",
        0,
        np.arange(64 * 64).reshape(64, 64) % 1000,
        **options,
    )
    content = tile.read_bytes()
    tile.write_bytes(content[: len(content) // 2])

    with pytest.raises(ValueError, match="afgebroken.tif: onleesbaar"):
        create_gti_file(tmp_path / "mozaiek.gti.gpkg", [MosaicTile(tile)])
    assert not (tmp_path / "mozaiek.gti.gpkg").exists()


_index_metadata = gti.index_metadata


def _wrong_size(grid, band):
    return _index_metadata(grid, band) | {"XSIZE": str(grid.width + 1)}


def _locked_target(source, target):
    raise PermissionError(f"in gebruik: {target}")


@pytest.mark.parametrize(
    ("name", "replacement", "error"),
    [
        ("index_metadata", _wrong_size, "afwijkende rastermetadata"),
        ("replace_file", _locked_target, "in gebruik"),
    ],
)
def test_01d_failed_publication_keeps_previous_valid_index(
    tmp_path, monkeypatch, name, replacement, error
):
    """01-D: a failing index check or replacement leaves the last publication usable."""
    index, tiles, published = _publish_two_tiles(tmp_path)
    options = KINDS["int16-hoogte"]
    extra = _tile(tmp_path / "tiles" / "c.tif", 2, [[5, 6]], **options)
    monkeypatch.setattr(gti, name, replacement)

    with pytest.raises((ValueError, PermissionError), match=error):
        create_gti_file(index, [*tiles, MosaicTile(extra)])

    extra.unlink()
    _assert_previous_publication_intact(index, published)


def test_same_index_ignores_write_time_but_not_tiles_or_priority(tmp_path):
    """An unchanged republication can keep the existing index untouched."""
    index, tiles, _ = _publish_two_tiles(tmp_path)
    again = create_gti_file(tmp_path / "opnieuw.gti.gpkg", tiles)
    assert gti.same_index(again, index)

    swapped = [tiles[0], MosaicTile(tiles[1].path, priority=1)]
    other = create_gti_file(tmp_path / "anders.gti.gpkg", swapped)
    assert not gti.same_index(other, index)
    single = create_gti_file(tmp_path / "een.gti.gpkg", tiles[:1])
    assert not gti.same_index(single, index)
    assert not gti.same_index(tmp_path / "ontbreekt.gti.gpkg", index)


def test_validated_cog_of_a_rewritten_unchanged_gti_is_published_without_conversion(
    tmp_path, monkeypatch
):
    """GTI-03-F3: a run writes the GTI again; its validated COG is still reused."""
    from waterlagen import _filesystem
    from waterlagen.raster import vrt as vrt_mod

    index, tiles, _ = _publish_two_tiles(tmp_path)
    target = tmp_path / "mozaiek.tif"
    target.write_bytes(b"vorige uitvoer")
    replace = Path.replace

    def locked(self, destination):
        if destination == target:
            raise PermissionError(13, "simulated sharing violation", str(destination))
        return replace(self, destination)

    monkeypatch.setattr(Path, "replace", locked)
    monkeypatch.setattr(_filesystem, "sleep", lambda _: None)
    with pytest.raises(PermissionError):
        create_cog_file(index, target, overwrite=True, show_progress=False)
    assert target.read_bytes() == b"vorige uitvoer"
    temporary = tmp_path / "mozaiek.tmp.tif"
    before = temporary.read_bytes()
    monkeypatch.setattr(Path, "replace", replace)

    # The next run publishes the same tiles again: new file, same content.
    rewritten = index.stat().st_mtime_ns
    create_gti_file(index, tiles)
    assert index.stat().st_mtime_ns != rewritten

    def must_not_convert(*args, **kwargs):
        pytest.fail("De gevalideerde COG mag niet opnieuw worden omgezet")

    monkeypatch.setattr(vrt_mod.gdal, "Translate", must_not_convert)
    create_cog_file(index, target, overwrite=True, show_progress=False)
    assert target.read_bytes() == before
    assert not temporary.exists()

    # A changed tile changes the identity, so its export is not reused.
    identity = gti.index_identity(index)
    _tile(tmp_path / "tiles" / "b.tif", 1, [[5, 6]], **KINDS["int16-hoogte"])
    assert gti.index_identity(index) != identity


def test_temporary_index_name_does_not_grow_with_the_target_name(tmp_path, monkeypatch):
    """GTI-F1: Windows limits paths; the temporary index must stay short."""
    written = []
    write = gti.pyogrio.write_dataframe

    def record(frame, path, *args, **kwargs):
        written.append(Path(path))
        return write(frame, path, *args, **kwargs)

    monkeypatch.setattr(gti.pyogrio, "write_dataframe", record)
    _, tiles, _ = _publish_two_tiles(tmp_path)
    long_name = tmp_path / "functioneel_landgebruik_gebouw_ids.publish.gti.gpkg"
    create_gti_file(long_name, tiles)
    names = [path.name for path in written]
    assert all(name.startswith(".") and name.endswith(".gti.gpkg") for name in names)
    assert {len(name) for name in names} == {len(".12345678.tmp.gti.gpkg")}
    assert len(names[-1]) < len(long_name.name)
    assert not list(tmp_path.glob(".*.gti.gpkg"))
