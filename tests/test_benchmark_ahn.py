from pathlib import Path

import numpy as np
import pytest
import rasterio
import requests

# The benchmark lives in the checkout, outside the installed distributions.
with pytest.MonkeyPatch.context() as checkout:
    checkout.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from scripts import _benchmark_ahn_downloads as downloads
    from scripts._benchmark_ahn_downloads import ENCODING, Sheet
    from scripts._benchmark_ahn_mosaics import (
        build_gti,
        build_vrt,
        check_region,
        simulate_vrt,
    )


def _sheet(
    folder: Path, location: str, generation: downloads.dekking.AHNVersion = 5
) -> Sheet:
    name = f"ahn{generation}_{location}"
    return Sheet(
        location,
        generation,
        name,
        f"https://example.test/{name}",
        folder / f"{name}.tif",
    )


def _write_tile(sheet: Sheet, crs: str) -> None:
    data = np.full((2000, 2000), 120, dtype=np.int16)
    data[50:100, 50:100] = ENCODING[3]
    with rasterio.open(
        sheet.path,
        "w",
        driver="GTiff",
        height=2000,
        width=2000,
        count=1,
        dtype="int16",
        nodata=ENCODING[3],
        crs=crs,
        transform=rasterio.transform.from_origin(
            sheet.bounds[0], sheet.bounds[3], 0.5, 0.5
        ),
        compress="deflate",
    ) as output:
        output.scales = (0.01,)
        output.write(data, 1)


def test_gti_preserves_encoded_ahn_with_compound_crs(tmp_path):
    first = _sheet(tmp_path, "100000_421000")
    second = _sheet(tmp_path, "102000_421000", 6)
    _write_tile(first, "EPSG:7415")
    _write_tile(second, "EPSG:28992")
    gti, vrt = tmp_path / "test.gti.gpkg", tmp_path / "test.vrt"
    build_gti(gti, [first, second])
    build_vrt(vrt, [first, second])
    assert check_region(
        gti, vrt, [first, second], (100000, 421000, 103000, 422000)
    ) == {
        "valid": 7_995_000,
        "internal_nodata": 5_000,
    }
    for path in (gti, vrt, tmp_path / "ahn_versie.vrt"):
        with rasterio.open(path) as source:
            gap = source.window(101001, 421001, 101003, 421003)
            data = source.read(1, window=gap, masked=True, boundless=True)
            assert np.ma.getmaskarray(data).all()


def test_simulated_vrt_reads_real_files_only_in_the_real_window(tmp_path):
    real = _sheet(tmp_path, "102000_421000")
    _write_tile(real, "EPSG:7415")
    fictitious = _sheet(tmp_path, "100000_421000")
    regional = tmp_path / "regional.vrt"
    simulated = tmp_path / "simulated.vrt"
    build_vrt(regional, [real])
    simulate_vrt(simulated, regional, [fictitious, real])
    with rasterio.open(simulated) as mosaic:
        assert mosaic.bounds.left == 100000
        inside = mosaic.window(102001, 421001, 102003, 421003)
        gap = mosaic.window(101001, 421001, 101003, 421003)
        np.testing.assert_array_equal(mosaic.read(1, window=inside), 120)
        assert np.ma.getmaskarray(mosaic.read(1, window=gap, masked=True)).all()
    assert not fictitious.path.exists()


def test_existing_valid_tiles_do_not_contact_server(tmp_path, monkeypatch):
    sheet = _sheet(tmp_path, "100000_421000")
    _write_tile(sheet, "EPSG:7415")

    def reject_download(*args, **kwargs):
        pytest.fail("A valid cached tile must be reused")

    monkeypatch.setattr(downloads, "_download_one", reject_download)
    assert downloads.download_missing([sheet]) == (1, [], None, True)


def test_download_groups_are_balanced_and_disjoint(tmp_path):
    sheets = [
        _sheet(tmp_path, f"{100000 + location * 1000}_421000", generation)
        for generation in (5, 6)
        for location in range(100)
    ]
    groups = downloads._balanced_groups(sheets, (4, 8, 16, 32))
    for group in groups:
        assert sum(sheet.generation == 5 for sheet in group) == 24
        assert sum(sheet.generation == 6 for sheet in group) == 24
    assert len({sheet for group in groups for sheet in group}) == 192


def test_overload_drains_and_retries_with_half_concurrency(tmp_path, monkeypatch):
    sheets = [_sheet(tmp_path, f"{100000 + i * 1000}_421000") for i in range(8)]
    attempts = []
    completed = set()
    waits = []

    def download(sheet):
        attempts.append(sheet)
        if sheet == sheets[0] and not waits:
            response = requests.Response()
            response.status_code = 429
            response.headers["Retry-After"] = "45"
            raise requests.HTTPError(response=response)
        completed.add(sheet)
        return 1024

    monkeypatch.setattr(downloads, "_download_one", download)
    monkeypatch.setattr(downloads, "_reusable", completed.__contains__)
    monkeypatch.setattr(downloads.time, "sleep", waits.append)
    reused, phases, advised, complete = downloads.download_missing(sheets)
    assert (reused, advised, complete) == (0, None, True)
    assert waits == [45]
    assert [(p.workers, p.errors) for p in phases] == [(4, {"HTTP 429": 1}), (2, {})]
    assert phases[0].attempts == 4
    assert len(attempts) == len(sheets) + 1
    assert completed == set(sheets)
