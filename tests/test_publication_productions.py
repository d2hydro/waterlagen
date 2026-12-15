import json
from datetime import date
from pathlib import Path
from shutil import copyfile, copytree

import pytest
from publication_fixtures import (
    PublicationProductions,
)
from publication_fixtures import (
    build_publication_productions as build_publication_productions,
)
from test_software_provenance import release_fixtures as release_fixtures

from waterlagen._filesystem import sha256_file
from waterlagen.datastore import DataStore
from wswo_lagen.production_evidence import verify_production_evidence
from wswo_lagen.publication_embedding import (
    embed_publication_file,
    validate_embedded_metadata,
)
from wswo_lagen.publication_inventory import LAYER_DIRECTORIES, publication_inventory
from wswo_lagen.publication_metadata import (
    validate_publication_metadata,
    write_publication_metadata,
)
from wswo_lagen.publication_provenance import prepare_publication_inputs
from wswo_lagen.publication_rights import write_rights_file


def test_offline_landelijke_publicatieproducties(
    publication_productions: PublicationProductions, tmp_path: Path
) -> None:
    production = publication_productions
    assert set(production.runs) == {
        "functioneel_landgebruik",
        "dem",
        "inwoners",
        "autos",
    }
    checked = {}
    for dataset, run in production.runs.items():
        original_run_hash = sha256_file(run / "run.json")
        inputs = prepare_publication_inputs(
            run,
            production.store,
            production.config,
            version="2026.12.0",
            issued=date(2026, 12, 15),
            version_notes="Offline proefuitgifte van de productiereferenties.",
        )
        assert inputs.rights.dataset == dataset
        assert inputs.production.scope == "nederland"
        by_package = inputs.software.software.packages
        assert by_package["wswo-lagen"].release.version == "2026.1.2"
        assert by_package["waterlagen"].release.version == "2026.1.1"
        assert inputs.rights.sources
        checked[dataset] = inputs
        probe = tmp_path / "proefmetadata" / LAYER_DIRECTORIES[dataset]
        probe.mkdir(parents=True)
        for item in publication_inventory(dataset):
            if item.role == "manifest" or item.name == "RIGHTS.txt":
                continue
            source = run / item.name
            target = probe / item.name
            if item.embeds_metadata:
                embed_publication_file(source, target, inputs.rights)
                validate_embedded_metadata(target, inputs.rights)
            elif item.name == "README.md":
                target.write_text(
                    "# Proefbestand voor metadatacontrole", encoding="utf-8"
                )
            else:
                copyfile(source, target)
        write_rights_file(probe, inputs.rights)
        assert write_publication_metadata(
            probe, inputs
        ) == validate_publication_metadata(probe)
        assert sha256_file(run / "run.json") == original_run_hash

    inwoners = checked["inwoners"]
    autos = checked["autos"]
    assert (
        inwoners.software.dependencies["vbo_buurt"]
        == autos.software.dependencies["vbo_buurt"]
    )
    residents = inwoners.quality.measurement.methods
    assert residents["inwoners_obv_woonvbo"].reference == 760
    assert residents["inwoners_obv_huishoudens"].result == pytest.approx(
        526 * 760 / 480
    )
    assert autos.quality.measurement.methods["personenautos"].reference == 322
    landuse = checked["functioneel_landgebruik"]
    dem = checked["dem"]
    assert dem.software.dependencies["functioneel_landgebruik"] == landuse.software
    assert {source.source for source in dem.rights.sources if source.via_landuse} >= {
        "BGT-uitsnede",
        "OSM-beoordelingen",
        "OpenStreetMap",
    }

    root = tmp_path / "verplaatst"
    archive = production.store.source_archive_dir
    wheel_references = production.store.software_reference_dir
    assert archive is not None and wheel_references is not None
    copytree(archive, root / "archief")
    copytree(wheel_references, root / "releases")
    proof_only = DataStore(
        _env_file=(),
        data_dir=root,
        source_archive_dir=root / "archief",
        software_reference_dir=root / "releases",
    )
    for dataset, run in production.runs.items():
        evidence = verify_production_evidence(
            proof_only, json.loads((run / "run.json").read_bytes())
        )
        assert evidence["source_files"] == checked[dataset].source_files
        assert evidence["software"] == checked[dataset].software.model_dump(mode="json")
