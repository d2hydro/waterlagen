"""Vergelijk CLI-uitvoer van een model in een basisrun en een losse modelkopie."""

import json
import os
import shutil
import subprocess
import sysconfig
from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory

import geopandas as gpd
import numpy as np
import rasterio
from afwateringseenheden import tiles
from afwateringseenheden.management_input import POINTS, create_management_input
from afwateringseenheden.model import CONNECTIONS_LAYER, MODEL_FILENAME, SEGMENTS_LAYER
from afwateringseenheden.omweg_bronnen import OmwegBronnen
from afwateringseenheden.upstream_network import DrainageNetwork
from afwateringseenheden.vispassages import recognize_vispassages
from pandas.testing import assert_frame_equal
from pyogrio import read_dataframe, read_info
from rasterio.transform import from_origin
from shapely import LineString, Point, box

CRS = "EPSG:28992"
LOAD = 86_400_000


def executable(command: str) -> Path:
    suffix = ".exe" if os.name == "nt" else ""
    return Path(sysconfig.get_path("scripts")) / f"{command}{suffix}"


def write_basis(basis: Path) -> None:
    """Maak een klein netwerk met een inlaat en een parallelle vispassage."""
    start, split, inlet, bypass, join, end = (
        (0, 0),
        (2, 0),
        (5, 4),
        (5, -4),
        (8, 0),
        (10, 0),
    )
    ids = list(range(1, 7))
    segments = gpd.GeoDataFrame(
        {
            "segment_id": ids,
            "segment_key": list(map(str, ids)),
            "bron_id": [f"loop-{i}" for i in ids],
        },
        geometry=[
            LineString(pair)
            for pair in [
                (start, split),
                (split, inlet),
                (inlet, join),
                (split, bypass),
                (bypass, join),
                (join, end),
            ]
        ],
        crs=CRS,
    )
    fish = "stuw:38.stuw.V1"
    connections = gpd.GeoDataFrame(
        {
            "van_segment": [1, 1, 2, 4, 3, 5],
            "naar_segment": [2, 4, 3, 5, 6, 6],
            "van_eindzijde": ["eind"] * 6,
            "naar_eindzijde": ["begin"] * 6,
            "kunstwerk_bron_id": [None, None, "stuw:38.stuw.S1", fish, None, None],
            "objecttype": [None, None, "stuw", "stuw", None, None],
            "kunstwerk_code": [None, None, "S1", "V1", None, None],
            "kunstwerk_naam": [None] * 6,
            "kunstwerk_waterbeheercode": [None, None, "38", "38", None, None],
        },
        geometry=list(map(Point, [split, split, inlet, bypass, join, join])),
        crs=CRS,
    )
    recognized = recognize_vispassages(
        DrainageNetwork(segments, connections),
        OmwegBronnen(
            gpd.GeoDataFrame(
                {"id": ["vis"]}, geometry=[Point(bypass).buffer(0.1)], crs=CRS
            ),
            {},
            False,
        ),
    )
    assert recognized.routes.ingangen.tolist() == ["[[1, 4]]"]
    network = basis / "watersysteem.gpkg"
    segments.to_file(network, layer=SEGMENTS_LAYER)
    connections.to_file(network, layer=CONNECTIONS_LAYER)
    units = gpd.GeoDataFrame(
        segments[["segment_id", "segment_key"]],
        geometry=[box(i, 0, i + 1, 1) for i in ids],
        crs=CRS,
    )
    metadata = {
        "area_name": "Testgebied",
        "run_id": "basis",
        "scope": "testgebied",
        "created": "2026-12-14T00:00:00Z",
        "software_version": "1.0.0",
        "parameters": {"crs": CRS, "resolution_m": 1, "max_segment_length_m": 500},
        "inputs": {},
        "source_versions": {},
    }
    tiles._write_merged_subcatchments(
        basis / MODEL_FILENAME,
        units,
        watersysteem_path=network,
        coverage=box(-1, -8, 12, 8),
        model_metadata=metadata,
        vispassages=recognized.routes,
    )
    for layer in (SEGMENTS_LAYER, CONNECTIONS_LAYER):
        # De basis bewaart de netwerklagen uitsluitend in het model.
        assert layer in set(gpd.list_layers(basis / MODEL_FILENAME).name)
    network.unlink()
    segments.to_file(network, layer="hydroobject_primair")
    (basis / "run.json").write_text(
        json.dumps(metadata | {"dataset": "afwateringseenheden", "status": "complete"}),
        encoding="utf-8",
    )


def write_inputs(directory: Path) -> None:
    """Maak doelen, expliciete scenarioregels en een uniform belastingsraster."""
    gpd.GeoDataFrame(
        {"doel_id": ["uitstroom"], "segment_id": [6], "heel_segment": [True]},
        geometry=[Point(10, 0)],
        crs=CRS,
    ).to_file(directory / "Eigen doelen.gpkg", layer="uitlaten")
    scenarios = ("winter", "winter_open", "extern", "zomer_droog")
    rules = [
        {
            "code": "S1",
            "functie": "inlaten",
            "classificatie": "inlaat",
            "eenheid": "m³/s",
            "van_waterloop": "loop-2",
            "naar_waterloop": "loop-3",
            "winter": 0.0,
            "winter_open": 0.0,
            "extern": 0.4,
            "geometry": Point(5, 4),
        },
        {
            "code": "V1",
            "functie": "verdelen",
            "classificatie": "doorlaat",
            "eenheid": "%",
            "van_waterloop": "loop-4",
            "naar_waterloop": "loop-5",
            "winter_open": 100.0,
            "geometry": Point(5, -4),
        },
    ]
    rules[0]["extern_functie"] = "externe aanvoer"
    for filename, points in (
        ("Water verdeling.gpkg", rules[:1]),
        ("Vispassage open.gpkg", rules),
    ):
        path = create_management_input(directory / filename, scenarios=scenarios)
        with closing(connect(path)) as db, db:
            db.execute(f"ALTER TABLE {POINTS} ADD COLUMN extern_functie TEXT")
        fields = read_info(path, layer=POINTS)["fields"]
        gpd.GeoDataFrame(points, crs=CRS).reindex(
            columns=[*fields, "geometry"]
        ).to_file(path, layer=POINTS, mode="a")
    shape = (16, 13)
    with rasterio.open(
        directory / "Ruw raster.tif",
        "w",
        driver="GTiff",
        width=shape[1],
        height=shape[0],
        count=1,
        dtype="float64",
        crs=CRS,
        transform=from_origin(-1, 8, 1, 1),
    ) as raster:
        raster.write(np.full(shape, LOAD, dtype="float64"), 1)


def run(command: str, *args: str | Path, cwd: Path, env: dict[str, str]) -> None:
    result = subprocess.run(
        [executable(command), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def calculate(
    basis: Path, inputs: Path, *, env: dict[str, str]
) -> dict[str, tuple[Path, Path]]:
    outputs = {}
    for code in (
        "alles_open",
        "inlaten_dicht",
        "winter",
        "winter_open",
        "extern",
        "zomer_droog",
    ):
        selection = []
        if code != "alles_open":
            distribution = (
                "Vispassage open.gpkg"
                if code == "winter_open"
                else "Water verdeling.gpkg"
            )
            selection = [
                "--kies-scenario",
                code,
                "--waterverdeling",
                inputs / distribution,
            ]
        run(
            "bovenstrooms",
            "--bestaande-run",
            basis,
            "--waterdoelen",
            inputs / "Eigen doelen.gpkg",
            "--puntenlaag",
            "uitlaten",
            "--met-waterlopen",
            "--met-deelvlakken",
            *selection,
            cwd=inputs,
            env=env,
        )
        load = (
            ["--afvoerraster", inputs / "Ruw raster.tif"]
            if code == "zomer_droog"
            else ["--mm-per-dag", str(LOAD)]
        )
        run(
            "afvoerkaart",
            "--bestaande-run",
            basis,
            *load,
            *selection,
            "--accepteer-waarschuwingen",
            cwd=inputs,
            env=env,
        )
        root = basis.parent if basis.is_file() else basis
        areas = root / "afwateringsgebieden" / f"eigen_doelen-{code}.gpkg"
        discharge = root / "stationaire_afvoer" / f"{code}.gpkg"
        outputs[code] = areas, discharge
    return outputs


def check_overdracht(work: Path) -> None:
    """Vergelijk beide analyses zonder oorspronkelijke bronnen of datastore."""
    full, isolated = work / "basisrun", work / "alleen-model"
    inputs = work / "invoer"
    for directory in (full, isolated, inputs):
        directory.mkdir(parents=True)
    write_basis(full)
    write_inputs(inputs)
    model = isolated / MODEL_FILENAME
    shutil.copyfile(full / MODEL_FILENAME, model)
    assert list(isolated.iterdir()) == [model]
    original_model = model.read_bytes()
    source_inputs = {path.name: path.read_bytes() for path in inputs.iterdir()}
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    profile = work / "leeg.datastore"
    profile.write_text(
        "SOURCE_DATA_DIR=lege-bronnen\nPROCESSED_DATA_DIR=lege-uitvoer\n",
        encoding="utf-8",
    )
    env.update(
        WATERLAGEN_DATASTORE=str(profile),
        PYTHONUTF8="1",
        HTTP_PROXY="http://127.0.0.1:1",
        HTTPS_PROXY="http://127.0.0.1:1",
        NO_PROXY="",
    )
    originals = calculate(full, inputs, env=env)
    # Maak de oorspronkelijke run ook onbereikbaar bij het rekenen met de modelkopie.
    hidden = full.rename(work / "oorspronkelijke-run")
    copies = calculate(model, inputs, env=env)
    closed_routes = {
        "inlaten_dicht": {1, 2},
        "winter": {1, 2},
        "winter_open": {2},
    }
    for code, (area, discharge) in copies.items():
        full_area, full_discharge = [
            hidden / item.relative_to(full) for item in originals[code]
        ]
        for actual, expected, layers in (
            (area, full_area, ("doelen", "waterlopen", "afvoergebied", "bijdragen")),
            (discharge, full_discharge, ("debieten", "waterbalans", "balansposten")),
        ):
            for layer in layers:
                result = read_dataframe(actual, layer=layer)
                reference = read_dataframe(expected, layer=layer)
                if isinstance(result, gpd.GeoDataFrame):
                    assert result.crs == reference.crs
                assert_frame_equal(
                    result,
                    reference,
                    atol=1e-10,
                    rtol=0,
                )
        balance = read_dataframe(discharge, layer="waterbalans").iloc[0]
        np.testing.assert_allclose(balance.balansverschil_m3s, 0, atol=1e-10)
        np.testing.assert_allclose(
            balance.q_aanvoer_extern_m3s, 0.4 if code == "extern" else 0, atol=1e-10
        )
        np.testing.assert_allclose(
            balance.q_lokaal_bekend_m3s, 0.3 if code == "zomer_droog" else 6, atol=1e-10
        )
        reachable = set(read_dataframe(area, layer="waterlopen").segment_id)
        expected_segments = set(range(1, 7)) - closed_routes.get(code, set())
        assert reachable == expected_segments, (code, reachable)
        if code == "zomer_droog":
            assert read_dataframe(
                discharge, layer="scenario"
            ).rasterpercentage.tolist() == [5.0]
        if code == "winter":
            passages = read_dataframe(area, layer="passages").set_index(
                ["van_segment", "naar_segment"]
            )
            assert passages.at[(2, 3), "waarde"] == 0
        expected_fish = "open" if code == "winter_open" else "dicht"
        for result in (area, discharge):
            assert read_dataframe(result, layer="vispassages").status.tolist() == [
                expected_fish
            ]
        print(
            f"{code}: segmenten {sorted(reachable)}, lokaal {balance.q_lokaal_bekend_m3s:g}, extern {balance.q_aanvoer_extern_m3s:g}, balans {balance.balansverschil_m3s:g}"
        )
    assert model.read_bytes() == original_model
    assert {path.name: path.read_bytes() for path in inputs.iterdir()} == source_inputs
    assert not list((work / "lege-bronnen").glob("**/*"))


if __name__ == "__main__":
    with TemporaryDirectory() as temporary:
        check_overdracht(Path(temporary))
