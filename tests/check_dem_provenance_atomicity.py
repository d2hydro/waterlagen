"""Reproduce a failed HydroDEM provenance-style update changing the COG."""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin

from wswo_lagen.dem import herkomst


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="pub12-provenance-") as temporary:
        root = Path(temporary)
        good_tile = root / "goed.tif"
        bad_tile = root / "fout.tif"
        cog = root / "dem_bron.tif"
        profile = {
            "driver": "GTiff",
            "width": 300,
            "height": 300,
            "count": 1,
            "dtype": "uint8",
            "nodata": 0,
            "crs": "EPSG:28992",
            "transform": from_origin(0, 300, 1, 1),
        }

        def write_source(path: Path, wrong_palette: bool) -> None:
            colors = dict(herkomst.COLORMAP)
            if wrong_palette:
                colors[5] = (255, 0, 0, 255)
            with rasterio.open(path, "w", **profile) as raster:
                raster.write(np.full((300, 300), 5, dtype=np.uint8), 1)
                raster.write_colormap(1, colors)

        write_source(good_tile, wrong_palette=False)
        write_source(bad_tile, wrong_palette=True)
        herkomst.publish_provenance(root, [good_tile])
        before = {path.name: sha256(path) for path in root.glob("dem_bron*")}

        try:
            herkomst.publish_provenance(root, [bad_tile])
        except ValueError as error:
            print(f"Expected validation error: {error}")
        else:
            raise AssertionError("Invalid provenance palette was accepted")

        after = {path.name: sha256(path) for path in root.glob("dem_bron*")}
        differences = sorted(
            name for name, old_hash in before.items() if after.get(name) != old_hash
        )
        print(f"Changed previous products: {differences}")
        assert not differences, f"Failed update changed previous products: {differences}"


if __name__ == "__main__":
    main()
