"""Test product-specific coverage and the last successful publication date."""

import gzip
import json
import os
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest
import requests
from shapely.geometry import box, mapping

from waterlagen.ahn import dekking


def _response(product, *names):
    return SimpleNamespace(
        status_code=200,
        url=product.url,
        headers={"ETag": "new"},
        raise_for_status=lambda: None,
        json=lambda: {
            "type": "FeatureCollection",
            "crs": {"properties": {"name": "urn:ogc:def:crs:EPSG::28992"}},
            "features": [
                {
                    "properties": {"file": f"https://example.org/{name}.TIF"},
                    "geometry": mapping(
                        box(*dekking.kilometer_bounds(dekking.sheet_location(name)))
                    ),
                }
                for name in names
            ],
        },
    )


def test_alkmaar_and_touching_neighbor(tmp_path):
    area = box(111000, 515000, 112000, 516000)
    kilometer = dekking.required(area, dekking.Product.AHN6_KM)
    assert kilometer == {"111000_515000": "111000_515000"}
    assert dekking.available_publication(
        tmp_path, dekking.Product.AHN6_KM, offline=True
    ).by_location
    assert len(dekking.required(area, dekking.Product.AHN4_TOP)) == 1
    border = dekking._grid("kilometer.parquet").iloc[0]
    assert border.geometry.area < 1_000_000
    required = dekking.required(border.geometry, dekking.Product.AHN6_KM)
    assert dekking.sheet_location(border.tile_id) in required
    assert not dekking.required(box(-1000, 0, 0, 1000), dekking.Product.AHN4_KM)


def test_refresh_daily_and_http_304(tmp_path, monkeypatch):
    product = dekking.Product.AHN5_KM
    a, b = "AHN5_M_111000_515000", "AHN5_M_112000_515000"
    monkeypatch.setattr(dekking, "DATA", tmp_path / "no-baseline")
    initial = _response(product, a)
    second = _response(product, a, b)
    responses = iter((initial, second, SimpleNamespace(status_code=304)))
    now = [dekking.time.time()]
    monkeypatch.setattr(dekking.time, "time", lambda: now[0])
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs["headers"]))
        return nullcontext(next(responses))

    monkeypatch.setattr(dekking, "get", get)
    needed = {"111000_515000": "A", "112000_515000": "B"}

    def check():
        return dekking.coverage(tmp_path, product, needed, offline=False)

    assert check().missing == {"112000_515000": "B"}
    now[0] += 3600
    cached = tmp_path / f"publicatie-{product}.json.gz"
    previous_stat = cached.stat()
    assert check().missing == {"112000_515000": "B"}
    now[0] += dekking.MAX_AGE
    assert not check().missing
    # Atomic replacement can preserve the previous file's modification time.
    os.utime(cached, ns=(previous_stat.st_atime_ns, previous_stat.st_mtime_ns))
    updated = dekking.refresh(tmp_path, lambda _: None, product=product, force=True)
    assert updated.checked == now[0] and updated.by_location == {
        "111000_515000": a,
        "112000_515000": b,
    }
    assert calls == [
        (product.url, {}),
        (product.url, {"If-None-Match": "new"}),
        (product.url, {"If-None-Match": "new"}),
    ]
    assert not dekking.coverage(tmp_path, product, needed, offline=True).missing
    with pytest.raises(FileNotFoundError, match="ahn5-top"):
        dekking.publication(tmp_path, dekking.Product.AHN5_TOP)


def test_catalogue_failure_preserves_previous_list(tmp_path, monkeypatch, caplog):
    product = dekking.Product.AHN6_KM
    initial = dekking.publication(tmp_path, product)
    now = initial.checked + dekking.MAX_AGE + 1
    monkeypatch.setattr(dekking.time, "time", lambda: now)

    def failing(*args, **kwargs):
        raise requests.Timeout("Test")

    monkeypatch.setattr(dekking, "get", failing)
    assert dekking.refresh(tmp_path, lambda _: None, product=product) == initial
    assert str(dekking._date(initial.checked)) in caplog.text
    with pytest.raises(ValueError, match="ophalen mislukt"):
        dekking.refresh(tmp_path, lambda _: None, product=product, force=True)
    assert dekking.publication(tmp_path) == initial


@pytest.mark.parametrize(
    "payload",
    [
        b"not gzip",
        b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff" + b"\xff" * 16,
        gzip.compress(b"not JSON"),
        gzip.compress(json.dumps({"product": "ahn4-km"}).encode()),
    ],
)
def test_bad_publication_uses_valid_candidate_or_reports_missing(
    tmp_path, monkeypatch, caplog, payload
):
    product = dekking.Product.AHN6_KM
    baseline = dekking.publication(tmp_path, product)
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    monkeypatch.setattr(dekking, "DATA", bundle)
    bad = tmp_path / f"publicatie-{product}.json.gz"
    packaged = bundle / f"{product}.json.gz"

    bad.write_bytes(payload)
    dekking.write_publication(packaged, baseline)
    assert dekking.publication(tmp_path, product) == baseline
    assert "Ongeldige AHN-publicatielijst" in caplog.text

    packaged.write_bytes(payload)
    with pytest.raises(FileNotFoundError, match="Geen geldige AHN-publicatielijst"):
        dekking.available_publication(tmp_path, product, offline=True)
    dekking.write_publication(bad, replace(baseline, checked=baseline.checked + 1))
    usable = dekking.publication(tmp_path, product)
    assert usable.checked == baseline.checked + 1
    broken = _response(product, "AHN5_M_111000_515000")
    monkeypatch.setattr(dekking, "get", lambda *args, **kwargs: nullcontext(broken))
    with pytest.raises(ValueError, match="ophalen mislukt"):
        dekking.refresh(tmp_path, lambda _: None, product=product, force=True)
    assert dekking.publication(tmp_path, product) == usable


def test_hhnk_uses_unique_top_locations_with_the_dated_pdok_list(tmp_path, monkeypatch):
    from pathlib import Path

    import geopandas as gpd

    fixture_path = Path(__file__).with_name("data") / "ahn4-hhnk-2026-11-30.json"
    fixture = json.loads(fixture_path.read_text("utf-8"))
    grid = gpd.GeoDataFrame(
        {"tile_id": [row["tile_id"] for row in fixture["sheets"]]},
        geometry=[box(*row["bounds"]) for row in fixture["sheets"]],
        crs=28992,
    )
    monkeypatch.setattr(dekking, "_grid", lambda filename: grid)
    product = dekking.Product.AHN4_TOP
    needed = dekking.required(grid.geometry.union_all(), product)
    observed = dekking.coverage(tmp_path, product, needed, offline=True)
    assert dekking._date(observed.publication.checked) == fixture["publication"]
    assert len(grid) == 108
    assert (len(observed.available), len(needed)) == (104, 107)
    assert set(observed.missing.values()) == {"M_09GZ2", "M_19HN2", "M_20AZ2"}
