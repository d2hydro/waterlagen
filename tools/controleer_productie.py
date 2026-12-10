"""Controleer de brondata en de geinstalleerde productomgeving."""

import importlib
import json
from pathlib import Path


def main() -> None:
    metadata = json.loads(
        (Path(__file__).resolve().parents[1] / "productiepakket.json").read_text(
            "utf-8"
        )
    )
    modules = ["waterlagen", "rasterio", "osgeo.gdal"]
    if metadata["product"] == "wswo":
        modules.append("wswo_lagen")
    else:
        modules.extend(["afwateringseenheden", "pcraster"])
    for module in modules:
        importlib.import_module(module)
    import numpy as np
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin

    with MemoryFile() as memory:
        with memory.open(
            driver="GTiff",
            width=2,
            height=2,
            count=1,
            dtype="uint8",
            crs="EPSG:28992",
            transform=from_origin(100000, 500000, 1, 1),
        ) as raster:
            raster.write(np.ones((1, 2, 2), dtype="uint8"))
            assert raster.read().sum() == 4
    print("Imports en rastercontrole OK")


if __name__ == "__main__":
    main()
