import json
import logging
import os
import stat
from dataclasses import replace
from datetime import date
from multiprocessing import get_context
from pathlib import Path
from shutil import copyfile, copytree
from subprocess import run as run_command
from types import SimpleNamespace
from xml.etree import ElementTree

import geopandas as gpd
import pyarrow as pa
import pytest
from osgeo import gdal
from publication_fixtures import (
    PublicationProductions,
)
from publication_fixtures import (
    build_publication_productions as build_publication_productions,
)
from test_software_provenance import release_fixtures as release_fixtures

from waterlagen._filesystem import sha256_file
from waterlagen._geoparquet import write_geoparquet_atomically
from waterlagen.datastore import DataStore
from wswo_lagen._publication_paths import (
    plain_path,
    preflight_report_location,
    publication_write_path,
    require_separate,
    same_or_below,
)
from wswo_lagen.publication_config import Decision, PublicationConfig, Publisher
from wswo_lagen.publication_embedding import embed_publication_file
from wswo_lagen.publication_inventory import LAYER_DIRECTORIES
from wswo_lagen import publication_package, publication_report
from wswo_lagen.publication_package import (
    assemble_publication,
    check_publication_package,
)
from wswo_lagen.publication_metadata import write_publication_metadata
from wswo_lagen.publication_provenance import (
    PublicationInputs,
    prepare_publication_inputs,
)
from wswo_lagen.publication_quality import _paired_batches, verify_raster_presentation
from wswo_lagen.publication_readme import _quantity


def _long_path(path: Path) -> Path:
    return Path("\\\\?\\" + str(path))


def _assemble_windows(production, run, store, output, reports):
    return assemble_publication(
        run,
        store,
        production.config,
        output,
        version="2026.12.0",
        issued=date(2026, 12, 15),
        version_notes="Controle met de lange Windows-padnotatie.",
        reports_root=reports,
    )


def _assert_blocked_reports(result, reports, message):
    assert result.report.verdict == "geblokkeerd" and not result.report.published
    assert result.package is None and not result.report.checks_complete
    assert message in result.report.findings[-1].message
    assert result.json_report.is_relative_to(reports) and result.json_report.is_file()
    assert result.html_report.is_relative_to(reports) and result.html_report.is_file()
    assert json.loads(result.json_report.read_bytes()) == result.report.model_dump(
        mode="json"
    )
    assert "geblokkeerd" in result.html_report.read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "nt", reason="Windows-padnotatie")
@pytest.mark.parametrize("long_run", [False, True])
def test_pub08_windows_archive_alias_protects_the_production_run(
    publication_productions, tmp_path, long_run
):
    """Weiger bronarchiefherstel in een run met een anders gespelde bestemming."""
    production = publication_productions
    run = tmp_path / "run"
    copytree(production.runs["inwoners"], run)
    archive = run / "archief"
    copytree(production.store.source_archive_dir, archive)
    alias = _long_path(archive)
    assert alias.samefile(archive)

    metadata = json.loads((run / "run.json").read_bytes())
    digest = metadata["source_files"]["cbs_inputs"]["bag"]["reference"]["sha256"]
    archived = archive / digest[:2] / digest
    local_bag = tmp_path / "bag.gpkg"
    copyfile(archived, local_bag)
    archived.unlink()
    store = production.store.model_copy(
        update={
            "source_archive_dir": archive if long_run else alias,
            "bag_file": local_bag,
        }
    )
    before = _contents(run)

    result = _assemble_windows(
        production,
        _long_path(run) if long_run else run,
        store,
        tmp_path / "uitgifte",
        tmp_path / "rapporten",
    )
    after = _contents(run)
    assert after == before, (
        result.report.verdict,
        result.report.published,
        sorted(after.keys() - before.keys()),
    )
    assert result.report.verdict == "geblokkeerd"
    assert "Gebruik een bronarchief buiten de run" in result.report.findings[-1].message


@pytest.mark.skipif(os.name != "nt", reason="Windows-padnotatie")
@pytest.mark.parametrize("location", ["uitgifte", "rapporten"])
@pytest.mark.parametrize("long_run", [False, True])
def test_pub08_windows_package_and_reports_are_outside_the_run(
    publication_productions, tmp_path, location, long_run
):
    """Laat uitvoer en rapporten buiten de run, ook bij een padalias."""
    production = publication_productions
    run = tmp_path / "run"
    copytree(production.runs["inwoners"], run)
    alias = _long_path(run)
    assert alias.samefile(run)

    before = _contents(run)
    run_argument = alias if long_run else run
    other_spelling = run if long_run else alias
    output = (other_spelling if location == "uitgifte" else tmp_path) / "uitgifte"
    reports = (other_spelling if location == "rapporten" else tmp_path) / "rapporten"
    try:
        result = _assemble_windows(
            production, run_argument, production.store, output, reports
        )
    except ValueError as error:
        assert "moeten apart staan" in str(error)
        result = None
    after = _contents(run)
    assert after == before, (
        None if result is None else result.report.verdict,
        sorted(after.keys() - before.keys()),
    )
    assert result is None or result.report.verdict == "geblokkeerd"
    if result is not None:
        assert "moeten apart staan" in result.report.findings[-1].message


@pytest.mark.skipif(os.name != "nt", reason="Windows-padnotatie")
def test_pub08_windows_compares_missing_locations_by_ancestor_and_components(tmp_path):
    normal = plain_path(tmp_path / "rapporten")
    extended = plain_path(_long_path(tmp_path / "Rapporten"))
    child = plain_path(extended / "nieuw")
    sibling = plain_path(_long_path(tmp_path / "rapporten-extra"))
    assert not any(path.exists() for path in (normal, extended, child, sibling))
    assert same_or_below(normal, extended) and same_or_below(extended, normal)
    assert same_or_below(child, normal) and not same_or_below(normal, child)
    assert not same_or_below(sibling, normal) and not same_or_below(normal, sibling)
    with pytest.raises(ValueError, match="moeten apart staan"):
        require_separate(normal, child)
    with pytest.raises(ValueError, match="moeten apart staan"):
        require_separate(child, normal)
    require_separate(normal, sibling)


@pytest.mark.skipif(os.name != "nt", reason="Windows-padnotatie")
def test_pub08_windows_output_and_reports_allow_siblings_after_alias_check(
    publication_productions, tmp_path
):
    production = publication_productions
    run = production.runs["inwoners"]
    reports = _long_path(tmp_path / "rapporten")
    assert not reports.exists()
    nested_output = tmp_path / "rapporten" / "later"
    blocked = _assemble_windows(
        production, run, production.store, nested_output, reports
    )
    _assert_blocked_reports(
        blocked, reports, "uitvoermap buiten de persoonlijke rapportmap"
    )
    assert not nested_output.exists()
    original_reports = _contents(blocked.json_report.parent)

    output = _long_path(tmp_path / "rapporten-extra")
    result = _assemble_windows(production, run, production.store, output, reports)
    assert (
        result.report.published and result.package == output / "inwoners" / "2026.12.0"
    )
    assert result.json_report.parent.parent == reports
    assert _contents(blocked.json_report.parent) == original_reports
    check_publication_package(result.package)


def _assert_resolved_run_link_rejected(production, tmp_path, spellings, destination):
    reports = tmp_path / "rapporten"
    output = tmp_path / "uitgifte"
    before = _contents(destination)
    for path in spellings:
        with pytest.raises(ValueError, match="symlink of junction"):
            plain_path(path / "nieuw")
        result = _assemble_windows(production, path, production.store, output, reports)
        _assert_blocked_reports(result, reports, "symlink of junction")

        unsafe_reports = destination / "rapporten"
        with pytest.raises(ValueError, match="moeten apart staan"):
            _assemble_windows(
                production, path, production.store, output, unsafe_reports
            )
        assert not unsafe_reports.exists()
    assert not output.exists()
    assert _contents(destination) == before


@pytest.mark.parametrize("link_kind", ["symlink", "junction"])
def test_pub08_run_link_report_requires_a_proven_separate_destination(
    publication_productions, tmp_path, monkeypatch, link_kind
):
    production = publication_productions
    link = tmp_path / "run-verwijzing"
    spellings = (link, _long_path(link)) if os.name == "nt" else (link,)
    file_mode = stat.S_IFLNK if link_kind == "symlink" else stat.S_IFDIR
    attributes = 0 if link_kind == "symlink" else stat.FILE_ATTRIBUTE_REPARSE_POINT
    original_lstat = Path.lstat

    def lstat(path, *args, **kwargs):
        if path in spellings:
            return SimpleNamespace(st_mode=file_mode, st_file_attributes=attributes)
        return original_lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", lstat)
    output = tmp_path / "uitgifte"
    reports = tmp_path / "rapporten"
    for path in spellings:
        with pytest.raises(ValueError, match="symlink of junction"):
            plain_path(path / "nieuw")
        with pytest.raises(ValueError, match="symlink of junction"):
            _assemble_windows(production, path, production.store, output, reports)
    assert not reports.exists() and not output.exists()

    destination = production.runs["inwoners"]
    original_resolve = Path.resolve

    def resolve(path, *, strict=False):
        if path in spellings:
            assert strict
            return destination
        return original_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    _assert_resolved_run_link_rejected(production, tmp_path, spellings, destination)


@pytest.mark.parametrize("link_kind", ["symlink", "junction"])
def test_pub08_run_link_on_supported_filesystem_is_rejected(
    tmp_path, request, link_kind
):
    destination = tmp_path / "productie"
    destination.mkdir()
    link = tmp_path / "run-verwijzing"
    if link_kind == "junction":
        if os.name != "nt":
            pytest.skip("Windows-junctions")
        result = run_command(
            ["cmd", "/d", "/c", "mklink", "/J", str(link), str(destination)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            pytest.skip(
                f"Windows-junction niet aan te maken: {result.stderr.strip() or result.stdout.strip()}"
            )
    else:
        try:
            link.symlink_to(destination, target_is_directory=True)
        except OSError as error:
            pytest.skip(f"Symlink niet aan te maken: {error}")
    assert link.samefile(destination)
    production = request.getfixturevalue("publication_productions")
    spellings = (link, _long_path(link)) if os.name == "nt" else (link,)
    (destination / "eigen-bestand.txt").write_text("Bestaand bestand", encoding="utf-8")
    _assert_resolved_run_link_rejected(production, tmp_path, spellings, destination)


def _assemble(
    production,
    dataset,
    tmp_path,
    version="2026.12.0",
    *,
    output=None,
    reports=None,
    run=None,
):
    return assemble_publication(
        production.runs[dataset] if run is None else run,
        production.store,
        production.config,
        tmp_path / "uitgifte" if output is None else output,
        version=version,
        issued=date(2026, 12, 15),
        version_notes="Geslaagde proef voor de vier landelijke producties.",
        reports_root=tmp_path / "pogingen" if reports is None else reports,
    )


def _contents(directory: Path) -> dict:
    return {
        item.relative_to(directory): (sha256_file(item), item.stat().st_mtime_ns)
        for item in directory.rglob("*")
        if item.is_file()
    }


def test_assembles_four_offline_publications(
    publication_productions: PublicationProductions, tmp_path: Path
) -> None:
    counts = {"functioneel_landgebruik": 13, "dem": 16, "inwoners": 8, "autos": 8}
    for dataset, run in publication_productions.runs.items():
        original = _contents(run)
        options = ("GDAL_PAM_ENABLED", "GDAL_DISABLE_READDIR_ON_OPEN")
        original_options = [gdal.GetConfigOption(option) for option in options]
        attempt = _assemble(publication_productions, dataset, tmp_path)
        expected = tmp_path / "uitgifte" / LAYER_DIRECTORIES[dataset] / "2026.12.0"
        assert attempt.package == expected, attempt.report
        assert attempt.report.published and attempt.report.checks_complete
        if dataset == "functioneel_landgebruik":
            assert attempt.report.verdict == "waarschuwing"
        assert json.loads(
            attempt.json_report.read_bytes()
        ) == attempt.report.model_dump(mode="json")
        assert attempt.report.verdict in attempt.html_report.read_text(encoding="utf-8")
        assert len(list(expected.iterdir())) == counts[dataset]
        package_before_verification = _contents(expected)
        proof = check_publication_package(expected)
        assert proof.rights.dataset == dataset
        assert original_options == [gdal.GetConfigOption(option) for option in options]
        assert _contents(expected) == package_before_verification
        readme = (expected / "README.md").read_text(encoding="utf-8")
        assert "(LVO, 2026)" in readme and "/2026.12.0/" in readme
        assert _contents(run) == original
        before = _contents(expected)
        repeat = _assemble(publication_productions, dataset, tmp_path)
        assert repeat.package is None and repeat.report.verdict == "geblokkeerd"
        assert repeat.json_report != attempt.json_report
        assert _contents(expected) == before
        if dataset == "inwoners":
            assert "voor 1 buurt" in readme
            assert "overschot 72,83" in readme
            assert "meer woon-VBO’s dan huishoudens" in readme
            # Beide uitvoerformaten en alle hashes stemmen overeen. De gemeten
            # aantallen in de controlekaart horen nog bij de oorspronkelijke uitvoer.
            changed = tmp_path / "gewijzigd"
            copytree(expected, changed)
            raw = tmp_path / "gewijzigde-bron"
            raw.mkdir()
            values = gpd.read_file(run / "inwoners.gpkg")
            values.loc[0, "inwoners_obv_woonvbo"] += 1
            values.to_file(raw / "inwoners.gpkg", layer="inwoners")
            write_geoparquet_atomically(values, raw / "inwoners.parquet")
            for name in ("inwoners.gpkg", "inwoners.parquet"):
                (changed / name).unlink()
                embed_publication_file(raw / name, changed / name, proof.rights)
            inputs = PublicationInputs.model_validate(
                proof.model_dump(include=set(PublicationInputs.model_fields))
            )
            write_publication_metadata(changed, inputs)
            publication_package._write_checksums(changed, dataset)
            with pytest.raises(ValueError, match="Feitelijke buurtwaarden"):
                check_publication_package(changed)


def _assemble_competing(production, directory, barrier, results):
    promote = publication_package.promote_new_directory

    def synchronized(stage, target):
        barrier.wait(60)
        promote(stage, target)

    publication_package.promote_new_directory = synchronized
    result = _assemble(production, "inwoners", directory)
    results.put(result)


def test_publication_failures_and_concurrent_attempts(
    publication_productions: PublicationProductions, tmp_path: Path, monkeypatch
) -> None:
    production = publication_productions
    run = production.runs["inwoners"]
    before = _contents(run)
    output = tmp_path / "uitgifte" / "inwoners"

    def check_blocked(version, code, supplied=production):
        result = _assemble(supplied, "inwoners", tmp_path, version)
        assert result.package is None
        assert result.report.verdict == "geblokkeerd"
        assert not result.report.published and result.report.findings[-1].code == code
        assert json.loads(result.json_report.read_bytes()) == result.report.model_dump(
            mode="json"
        )
        assert "geblokkeerd" in result.html_report.read_text(encoding="utf-8")
        assert not (output / version).exists()
        assert _contents(run) == before

    without_releases = production.store.model_copy(
        update={"software_reference_dir": tmp_path / "ontbrekende-releases"}
    )
    check_blocked("2026.12.6", "productie", replace(production, store=without_releases))

    def failed_copy(*args, **kwargs):
        raise OSError("Schrijffout in de tijdelijke pakketmap.")

    with monkeypatch.context() as patch:
        patch.setattr(publication_package, "embed_publication_file", failed_copy)
        check_blocked("2026.12.1", "schrijven")

    write_package = publication_package._write_package_files

    def unexpected_file(run, stage, inputs, recorded):
        write_package(run, stage, inputs, recorded)
        (stage / "werkbestand.txt").touch()

    with monkeypatch.context() as patch:
        patch.setattr(publication_package, "_write_package_files", unexpected_file)
        check_blocked("2026.12.2", "pakketcontrole")

    write_reports = publication_package.write_publication_reports

    def refuse_success_report(directory, report, package=None):
        if report.published:
            raise OSError("Voorbereiding van de rapporten mislukt.")
        return write_reports(directory, report, package)

    with monkeypatch.context() as patch:
        patch.setattr(
            publication_package, "write_publication_reports", refuse_success_report
        )
        check_blocked("2026.12.3", "rapporten")

    promote = publication_package.promote_new_directory

    def create_empty_target(stage, target):
        target.mkdir()
        promote(stage, target)

    with monkeypatch.context() as patch:
        patch.setattr(publication_package, "promote_new_directory", create_empty_target)
        blocked = _assemble(production, "inwoners", tmp_path, "2026.12.4")
    assert blocked.package is None and blocked.report.findings[-1].code == "promotie"
    assert not list((output / "2026.12.4").iterdir())

    with monkeypatch.context() as patch:
        patch.setattr(publication_report, "promote_new_directory", failed_copy)
        result = _assemble(production, "inwoners", tmp_path, "2026.12.5")
    assert result.package is not None and result.report.published
    assert result.json_report.is_file() and result.html_report.is_file()
    assert (output / "2026.12.5").is_dir()
    assert all(not path.name.startswith(".2026.12") for path in output.iterdir())
    shared = tmp_path / "Waterlagen"
    siblings = assemble_publication(
        run,
        production.store,
        production.config,
        shared,
        version="2026.12.0",
        issued=date(2026, 12, 15),
        version_notes="Proef.",
        reports_root=shared / "publicatiecontroles",
    )
    assert siblings.package == shared / "inwoners" / "2026.12.0"
    assert siblings.json_report.parent.parent == shared / "publicatiecontroles"

    # Twee afzonderlijke processen wachten allebei bij de feitelijke promotie.
    context = get_context("spawn")
    barrier = context.Barrier(2)
    queue = context.Queue()
    workers = [
        context.Process(
            target=_assemble_competing, args=(production, tmp_path, barrier, queue)
        )
        for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    try:
        race = [queue.get(timeout=90) for _ in workers]
    finally:
        for worker in workers:
            worker.join(timeout=10)
            if worker.is_alive():
                worker.terminate()
                worker.join()
    assert [worker.exitcode for worker in workers] == [0, 0]
    winner, loser = sorted(race, key=lambda attempt: not attempt.report.published)
    assert winner.package == output / "2026.12.0"
    assert check_publication_package(winner.package).rights.dataset == "inwoners"
    assert loser.package is None and loser.report.checks_complete
    assert loser.report.findings[-1].code == "promotie"
    assert winner.json_report != loser.json_report
    assert _contents(run) == before


def test_aligns_batches_across_independent_row_group_boundaries() -> None:
    def batch(values):
        return pa.record_batch({"row": values})

    left = iter([batch([1, 2]), batch([3, 4, 5])])
    right = iter([batch([1, 2, 3]), batch([4, 5])])
    aligned = list(_paired_batches(left, right))
    assert [first.num_rows for first, _ in aligned] == [2, 1, 2]
    assert all(first == second for first, second in aligned)


def test_readme_formats_national_counts_without_losing_integer_digits() -> None:
    assert _quantity(17_984_020) == "17.984.020"
    assert _quantity(17_984_020.25) == "17.984.020,25"


@pytest.mark.parametrize("nested", ["reports", "output"])
def test_pub08_f1_previous_version_stays_valid(
    publication_productions, tmp_path, nested
):
    """Bewaar een eerdere versie bij een ongeldige locatiekeuze."""
    production = publication_productions
    output = tmp_path / "uitgifte"
    reports = tmp_path / "controles"
    first = _assemble(production, "inwoners", tmp_path, output=output, reports=reports)
    previous = first.package
    assert previous is not None, first.report
    check_publication_package(previous)
    names = {path.name for path in previous.iterdir()}
    try:
        _assemble(
            production,
            "inwoners",
            tmp_path,
            "2026.12.1",
            output=previous / "nieuwe-uitvoer" if nested == "output" else output,
            reports=previous / "controles" if nested == "reports" else reports,
        )
    except ValueError:
        pass
    observed = {path.name for path in previous.iterdir()}
    assert observed == names, (nested, observed - names)
    check_publication_package(previous)


def test_pub08_f1_blocks_write_locations_in_moved_and_incomplete_packages(
    publication_productions, tmp_path
):
    output = tmp_path / "uitgifte"
    reports = tmp_path / "controles"
    moved = tmp_path / "verplaatst"
    moved.mkdir()
    (moved / "SHA256SUMS.txt").write_text("Bestaand pakket", encoding="utf-8")
    before = _contents(moved)
    future = output / "hydrodem" / "2026.12.3"

    for package in (moved, future):
        nested = package / "nieuwe-map" / "verder"
        with pytest.raises(
            ValueError, match="Schrijflocatie ligt in een publicatiepakket"
        ):
            _assemble(publication_productions, "inwoners", tmp_path, reports=nested)
        output_result = _assemble(
            publication_productions,
            "inwoners",
            tmp_path,
            reports=reports,
            output=nested,
        )
        store = publication_productions.store.model_copy(
            update={"source_archive_dir": nested}
        )
        archive_result = _assemble(
            replace(publication_productions, store=store),
            "inwoners",
            tmp_path,
            reports=reports,
        )
        for result in (output_result, archive_result):
            assert result.report.verdict == "geblokkeerd"
            assert (
                "Schrijflocatie ligt in een publicatiepakket"
                in result.report.findings[-1].message
            )
            assert result.json_report.is_file() and result.html_report.is_file()
        assert not nested.parent.exists()
    assert _contents(moved) == before
    assert not future.exists()


def test_pub08_f1_archive_repair_respects_moved_package_inside_archive(
    publication_productions, tmp_path
):
    run = publication_productions.runs["inwoners"]
    metadata = json.loads((run / "run.json").read_bytes())
    digest = metadata["source_files"]["cbs_inputs"]["bag"]["reference"]["sha256"]
    archive = tmp_path / "archief"
    original_archive = publication_productions.store.source_archive_dir
    assert original_archive is not None
    copytree(original_archive, archive)
    moved = archive / digest[:2]
    (moved / digest).write_bytes(b"afwijkende archiefkopie")
    (moved / "PROVENANCE.json").write_text("{}", encoding="utf-8")
    before = _contents(moved)
    store = publication_productions.store.model_copy(
        update={"source_archive_dir": archive}
    )
    result = _assemble(
        replace(publication_productions, store=store), "inwoners", tmp_path
    )
    assert result.report.verdict == "geblokkeerd"
    assert (
        "Schrijflocatie ligt in een publicatiepakket"
        in result.report.findings[-1].message
    )
    assert _contents(moved) == before


@pytest.mark.parametrize(
    ("dataset", "style"),
    [
        ("functioneel_landgebruik", "functioneel_landgebruik"),
        ("functioneel_landgebruik", "functioneel_landgebruik_bronnen"),
        ("dem", "dem_bron"),
    ],
)
def test_pub08_f2_blocks_invisible_qgis_style(
    publication_productions, tmp_path, dataset, style
):
    """Weiger een categorisch palet waarvan de QGIS-renderer onzichtbaar is."""
    production = publication_productions
    run = tmp_path / "run"
    copytree(production.runs[dataset], run)
    qml = run / f"{style}.qml"
    tree = ElementTree.parse(qml)
    renderer = tree.find("./pipe/rasterrenderer")
    assert renderer is not None and renderer.get("opacity") == "1"
    renderer.set("opacity", "0")
    tree.write(qml, encoding="utf-8", xml_declaration=True)
    output = tmp_path / "uitgifte"
    result = _assemble(
        production,
        dataset,
        tmp_path,
        output=output,
        reports=tmp_path / "controles",
        run=run,
    )
    assert result.report.verdict == "geblokkeerd", result.report
    assert not (output / LAYER_DIRECTORIES[dataset] / "2026.12.0").exists()


def test_pub08_f2_qgis_style_checks_settings_without_comparing_xml_layout(
    publication_productions, tmp_path
):
    for dataset, style in (
        ("functioneel_landgebruik", "functioneel_landgebruik"),
        ("functioneel_landgebruik", "functioneel_landgebruik_bronnen"),
        ("dem", "dem_bron"),
    ):
        run = publication_productions.runs[dataset]
        target = tmp_path / style
        copytree(run, target)
        qml = target / f"{style}.qml"
        tif = target / f"{style}.tif"
        tree = ElementTree.parse(qml)
        for element in tree.iter():
            attributes = list(element.attrib.items())
            element.attrib.clear()
            element.attrib.update(reversed(attributes))
        ElementTree.indent(tree, space="\t")
        tree.write(qml, encoding="utf-8")
        verify_raster_presentation(tif)
        renderer = tree.find("./pipe/rasterrenderer")
        for name, value in (("band", "2"), ("alphaBand", "1")):
            original = renderer.get(name)
            renderer.set(name, value)
            tree.write(qml, encoding="utf-8")
            with pytest.raises(ValueError, match="Categorische QGIS-stijl wijkt af"):
                verify_raster_presentation(tif)
            renderer.set(name, original)
        ElementTree.SubElement(renderer, "rasterTransparency")
        tree.write(qml, encoding="utf-8")
        with pytest.raises(ValueError, match="Categorische QGIS-stijl wijkt af"):
            verify_raster_presentation(tif)


def test_pub08_f3_reports_published_package_after_interrupt(
    publication_productions, tmp_path, monkeypatch
):
    """Houd het rapport consistent bij onderbreking na de exclusieve mapverplaatsing."""
    promote = publication_package.promote_new_directory

    def interrupt_after_promotion(stage, target):
        promote(stage, target)
        raise KeyboardInterrupt

    monkeypatch.setattr(
        publication_package, "promote_new_directory", interrupt_after_promotion
    )
    output = tmp_path / "uitgifte"
    reports = tmp_path / "controles"
    try:
        _assemble(
            publication_productions,
            "inwoners",
            tmp_path,
            output=output,
            reports=reports,
        )
    except KeyboardInterrupt:
        pass

    (record,) = reports.glob("*/publicatiecontrole.json")
    package = output / "inwoners" / "2026.12.0"
    summary = json.loads(record.read_bytes())
    assert (summary["published"], summary["verdict"] != "geblokkeerd") == (
        package.exists(),
        package.exists(),
    ), (package, summary)
    if package.exists():
        check_publication_package(package)


def test_pub08_f3_distinguishes_interrupts_at_each_directory_promotion(
    publication_productions, tmp_path, monkeypatch
):
    promote = publication_package.promote_new_directory

    def interrupt_before(stage, target):
        raise KeyboardInterrupt

    def interrupt_after(stage, target):
        promote(stage, target)
        raise KeyboardInterrupt

    def competing_promotion(stage, target):
        copytree(stage, target)
        raise KeyboardInterrupt

    for name, module, interrupt, published, target_exists, visible_reports in (
        ("pakket-voor", publication_package, interrupt_before, False, False, True),
        ("concurrent", publication_package, competing_promotion, False, True, True),
        ("rapport-voor", publication_report, interrupt_before, True, True, False),
        ("rapport-na", publication_report, interrupt_after, True, True, True),
    ):
        directory = tmp_path / name
        with monkeypatch.context() as patch:
            patch.setattr(module, "promote_new_directory", interrupt)
            result = _assemble(publication_productions, "inwoners", directory)
        target = directory / "uitgifte" / "inwoners" / "2026.12.0"
        assert result.package == (target if published else None)
        assert result.report.published is published
        assert target.exists() is target_exists
        if target_exists:
            check_publication_package(target)
        assert result.json_report.parent.name.startswith(".") is (not visible_reports)
        assert result.json_report.parent == result.html_report.parent
        assert json.loads(result.json_report.read_bytes()) == result.report.model_dump(
            mode="json"
        )
        assert result.report.verdict in result.html_report.read_text(encoding="utf-8")


def test_pub08_f4_logs_publication_progress(publication_productions, tmp_path, caplog):
    with caplog.at_level(logging.INFO, logger=publication_package.__name__):
        result = _assemble(publication_productions, "inwoners", tmp_path)
    assert result.report.published, result.report
    phase_messages = {
        record.getMessage()
        for record in caplog.records
        if record.name == publication_package.__name__
        and record.levelno == logging.INFO
    }
    assert len(phase_messages) >= 4


def test_pub08_f5_rejects_pam_raster_georeference_mismatch(
    publication_productions, tmp_path
):
    """Houd de ligging met en zonder de meegeleverde PAM-bijlage gelijk."""
    production = publication_productions
    dataset = "functioneel_landgebruik"
    run = tmp_path / "run"
    copytree(production.runs[dataset], run)
    raster = run / f"{dataset}.tif"
    sidecar = raster.with_suffix(".tif.aux.xml")
    tree = ElementTree.parse(sidecar)
    root = tree.getroot()
    transform = root.find("GeoTransform")
    if transform is None:
        transform = ElementTree.SubElement(root, "GeoTransform")
    with gdal.config_option("GDAL_PAM_ENABLED", "NO"), gdal.Open(str(raster)) as ds:
        left, dx, ry, top, rx, dy = ds.GetGeoTransform()
    shifted = (left + 10000, dx, ry, top, rx, dy)
    transform.text = ",".join(map(str, shifted))
    tree.write(sidecar, encoding="utf-8")
    with gdal.config_option("GDAL_PAM_ENABLED", "YES"), gdal.Open(str(raster)) as ds:
        assert ds.GetGeoTransform() == shifted

    result = assemble_publication(
        run,
        production.store,
        production.config,
        tmp_path / "uitgifte",
        version="2026.12.0",
        issued=date(2026, 12, 15),
        version_notes="Toets van een afwijkende ligging in de rasterbijlage.",
        reports_root=tmp_path / "rapporten",
    )
    if result.package is not None:
        published = result.package / raster.name
        with (
            gdal.config_option("GDAL_PAM_ENABLED", "YES"),
            gdal.Open(str(published)) as ds,
        ):
            assert ds.GetGeoTransform() == shifted
    assert result.report.verdict == "geblokkeerd", result.report
    assert result.package is None


def _gdal_grid_and_encoding(raster: Path, *, pam: bool) -> tuple:
    with (
        gdal.config_options(
            {
                "GDAL_PAM_ENABLED": "YES" if pam else "NO",
                "GDAL_DISABLE_READDIR_ON_OPEN": "FALSE",
            }
        ),
        gdal.Open(str(raster)) as dataset,
    ):
        band = dataset.GetRasterBand(1)
        assert band.GetDefaultRAT() is not None
        if pam:
            sidecar = raster.with_suffix(".tif.aux.xml")
            assert sidecar in {Path(name) for name in dataset.GetFileList()}
        return (
            dataset.GetGeoTransform(),
            dataset.GetProjection(),
            band.GetScale(),
            band.GetOffset(),
            str(band.GetNoDataValue()),
            band.GetMaskFlags(),
        )


def test_pub08_f5_public_pam_uses_only_the_embedded_table(
    publication_productions, tmp_path
):
    for dataset, rasters in (
        (
            "functioneel_landgebruik",
            ("functioneel_landgebruik", "functioneel_landgebruik_bronnen"),
        ),
        ("dem", ("dem", "dem_float", "dem_bron")),
    ):
        directory = tmp_path / dataset
        result = _assemble(publication_productions, dataset, directory)
        package = result.package
        assert package is not None, result.report
        proof = check_publication_package(package)
        for stem in rasters:
            raster = package / f"{stem}.tif"
            sidecar = raster.with_suffix(".tif.aux.xml")
            original = sidecar.read_bytes()
            assert _gdal_grid_and_encoding(raster, pam=True) == _gdal_grid_and_encoding(
                raster, pam=False
            )
            root = ElementTree.fromstring(original)
            if stem == "dem_bron":
                for field in root[0][0].findall("FieldDefn"):
                    field.find("Type").attrib.clear()
                    field.find("Usage").attrib.clear()
            ElementTree.indent(root, space="\t")
            ElementTree.ElementTree(root).write(
                sidecar, encoding="utf-8", xml_declaration=True
            )
            verify_raster_presentation(raster)

            root = ElementTree.fromstring(original)
            if stem == "functioneel_landgebruik":
                root.append(ElementTree.fromstring(ElementTree.tostring(root[0])))
            elif stem == "functioneel_landgebruik_bronnen":
                root[0].append(ElementTree.fromstring(ElementTree.tostring(root[0][0])))
            elif stem == "dem":
                ElementTree.SubElement(root[0], "Scale").text = "2"
            elif stem == "dem_float":
                ElementTree.SubElement(root[0], "NoDataValue").text = "0"
            else:
                ElementTree.SubElement(root, "SRS").text = "EPSG:4326"
            ElementTree.ElementTree(root).write(sidecar, encoding="utf-8")
            with pytest.raises(ValueError, match="PAM-(structuur|band) wijkt af"):
                verify_raster_presentation(raster)
            if stem == "dem_float":
                # De volledige openbare controle weigert de bijlage ook met nieuwe hashes.
                altered = tmp_path / "gewijzigde-bijlage"
                copytree(package, altered)
                inputs = PublicationInputs.model_validate(
                    proof.model_dump(include=set(PublicationInputs.model_fields))
                )
                write_publication_metadata(altered, inputs)
                publication_package._write_checksums(altered, dataset)
                with pytest.raises(ValueError, match="PAM-band wijkt af"):
                    check_publication_package(altered)
            sidecar.write_bytes(original)


def test_pub08_f6_does_not_restore_archive_inside_run(
    publication_productions, tmp_path
):
    """Laat bronherstel uitsluitend buiten de afgeronde run plaatsvinden."""
    production = publication_productions
    run = tmp_path / "run"
    copytree(production.runs["inwoners"], run)
    archive = run / "bronarchief"
    copytree(production.store.source_archive_dir, archive)
    metadata = json.loads((run / "run.json").read_bytes())
    digest = metadata["source_files"]["cbs_inputs"]["bag"]["reference"]["sha256"]
    local_bag = tmp_path / "bag.gpkg"
    copyfile(archive / digest[:2] / digest, local_bag)
    (archive / digest[:2] / digest).unlink()
    store = production.store.model_copy(
        update={"source_archive_dir": archive, "bag_file": local_bag}
    )
    before = _contents(run)

    result = assemble_publication(
        run,
        store,
        production.config,
        tmp_path / "uitgifte",
        version="2026.12.0",
        issued=date(2026, 12, 15),
        version_notes="Toets van bronarchiefherstel bij samenstellen.",
        reports_root=tmp_path / "rapporten",
    )

    after = _contents(run)
    assert after == before, (
        result.report.verdict,
        sorted(after.keys() - before.keys()),
        result.report.findings[-1].message,
    )
    assert result.package is None and result.report.verdict == "geblokkeerd"
    assert "Gebruik een bronarchief buiten de run" in result.report.findings[-1].message
    assert result.json_report.is_file() and result.html_report.is_file()
    assert not result.json_report.is_relative_to(run)


def test_pub08_f6_checks_the_archive_destination_for_a_run_inside_the_archive_root(
    publication_productions, tmp_path
):
    production = publication_productions
    original_run = production.runs["inwoners"]
    metadata = json.loads((original_run / "run.json").read_bytes())
    digest = metadata["source_files"]["cbs_inputs"]["bag"]["reference"]["sha256"]
    original_archive = production.store.source_archive_dir
    assert original_archive is not None
    archive = tmp_path / "archief"
    copytree(original_archive, archive)
    run = archive / digest[:2]
    copytree(original_run, run, dirs_exist_ok=True)
    target = run / digest
    bag = tmp_path / "bag.gpkg"
    copyfile(target, bag)
    store = production.store.model_copy(
        update={"source_archive_dir": archive, "bag_file": bag}
    )
    production_with_archive = replace(production, store=store)
    before = _contents(run)
    result = _assemble(production_with_archive, "inwoners", tmp_path, run=run)
    assert result.report.published and _contents(run) == before

    target.write_bytes(b"afwijkende archiefkopie")
    before = _contents(run)
    with pytest.raises(ValueError, match="Gebruik een bronarchief buiten de run"):
        prepare_publication_inputs(
            run,
            store,
            production.config,
            version="2026.12.1",
            issued=date(2026, 12, 15),
            version_notes="Toets van gecontroleerd bronherstel.",
        )
    result = _assemble(
        production_with_archive, "inwoners", tmp_path, "2026.12.1", run=run
    )
    assert result.package is None and result.report.verdict == "geblokkeerd"
    assert result.json_report.is_file() and result.html_report.is_file()
    assert not result.json_report.is_relative_to(run)
    assert _contents(run) == before

    safe_archive = tmp_path / "gemeenschappelijke-map"
    copytree(original_archive, safe_archive)
    safe_run = safe_archive / "run"
    copytree(original_run, safe_run)
    safe_target = safe_archive / digest[:2] / digest
    safe_target.unlink()
    safe_store = store.model_copy(update={"source_archive_dir": safe_archive})
    before = _contents(safe_run)
    result = _assemble(
        replace(production, store=safe_store),
        "inwoners",
        tmp_path,
        "2026.12.2",
        run=safe_run,
    )
    assert result.report.published and sha256_file(safe_target) == digest
    assert _contents(safe_run) == before


def test_pub08_f7_rejected_run_path_keeps_both_reports(
    publication_productions, tmp_path
):
    production = publication_productions
    run = production.runs["inwoners"]
    run_with_parent = run.parent / ".." / run.parent.name / run.name
    assert run_with_parent.resolve(strict=True).samefile(run)
    output = tmp_path / "uitgifte"
    reports = tmp_path / "rapporten"
    before = _contents(run)

    result = assemble_publication(
        run_directory=run_with_parent,
        store=production.store,
        config=production.config,
        output_directory=output,
        version="2026.12.0",
        issued=date(2026, 12, 15),
        version_notes="Eerste uitgifte.",
        reports_root=reports,
    )

    assert result.report.verdict == "geblokkeerd"
    assert not result.report.published
    assert "Ouderverwijzing in pad" in result.report.findings[-1].message
    assert not output.exists()
    assert result.json_report.is_relative_to(reports) and result.json_report.is_file()
    assert result.html_report.is_relative_to(reports) and result.html_report.is_file()

    unsafe_reports = run / "rapporten"
    with pytest.raises(ValueError, match="moeten apart staan"):
        _assemble_windows(
            production, run_with_parent, production.store, output, unsafe_reports
        )
    assert not unsafe_reports.exists()
    assert _contents(run) == before


def test_pub08_f7_reports_ordinary_preflight_errors(publication_productions, tmp_path):
    production = publication_productions
    run = production.runs["inwoners"]
    reports = tmp_path / "rapporten"
    output = tmp_path / "uitgifte"
    before = _contents(run)
    invalid_archive = production.store.model_copy(
        update={"source_archive_dir": tmp_path / "bron" / ".." / "archief"}
    )
    for selected_run, selected_output, store, version, expected in (
        (
            tmp_path / "ontbrekende-run",
            output,
            production.store,
            "2026.12.0",
            "run.json ontbreekt",
        ),
        (
            run,
            tmp_path / "map" / ".." / "uitgifte",
            production.store,
            "2026.12.0",
            "Ouderverwijzing in pad",
        ),
        (run, output, invalid_archive, "2026.12.0", "Ouderverwijzing in pad"),
        (run, output, production.store, "ongeldige-versie", "ongeldige-versie"),
    ):
        result = _assemble(
            replace(production, store=store),
            "inwoners",
            tmp_path,
            version,
            output=selected_output,
            reports=reports,
            run=selected_run,
        )
        _assert_blocked_reports(result, reports, expected)
        assert not output.exists()
    assert len(tuple(reports.iterdir())) == 4
    assert not (tmp_path / "archief").exists()
    assert _contents(run) == before


def test_pub08_f7_missing_run_after_parent_reference_gets_both_reports(
    tmp_path: Path,
) -> None:
    physical_parent = tmp_path / "producties"
    physical_parent.mkdir()
    logical_parent = tmp_path / "bestaande-map"
    logical_parent.mkdir()
    run = logical_parent / ".." / physical_parent.name / "verdwenen-run"
    reports = tmp_path / "rapporten"
    reports.mkdir()
    output = tmp_path / "uitgifte"
    assert run.parent.resolve(strict=True).samefile(physical_parent)
    assert reports.parent.samefile(physical_parent.parent)
    assert not run.exists()
    config = PublicationConfig(
        publisher=Publisher(
            name="Landelijke Voorziening Overstromingsinformatie",
            abbreviation="LVO",
            decision=Decision(status="unconfirmed"),
        ),
        credits=(),
        datasets={},
    )

    options = dict(
        store=DataStore(_env_file=(), data_dir=tmp_path / "datastore"),
        config=config,
        output_directory=output,
        version="2026.12.0",
        issued=date(2026, 12, 15),
        version_notes="Proef.",
        reports_root=reports,
    )
    ordinary = assemble_publication(run_directory=physical_parent / run.name, **options)
    assert ordinary.report.verdict == "geblokkeerd"
    assert ordinary.json_report.is_file() and ordinary.html_report.is_file()
    result = assemble_publication(run_directory=run, **options)

    assert result.report.verdict == "geblokkeerd"
    assert not result.report.published and result.package is None
    assert "Ouderverwijzing in pad" in result.report.findings[-1].message
    assert result.json_report.is_relative_to(reports)
    assert json.loads(result.json_report.read_bytes())["verdict"] == "geblokkeerd"
    assert result.html_report.is_relative_to(reports)
    assert "geblokkeerd" in result.html_report.read_text(encoding="utf-8")
    assert list(physical_parent.iterdir()) == []
    assert not output.exists()

    nested_run = run / "overbodige-map" / ".." / "ontbrekende-run"
    new_reports = tmp_path / "nieuwe-rapporten"
    assert not new_reports.exists()
    nested_result = assemble_publication(
        run_directory=nested_run, **(options | {"reports_root": new_reports})
    )
    _assert_blocked_reports(nested_result, new_reports, "Ouderverwijzing in pad")

    absent_parent = physical_parent / run.name
    absent_run = absent_parent / nested_run.name
    for overlapping_reports in (absent_parent, absent_run, absent_run / "rapporten"):
        with pytest.raises(ValueError, match="moeten apart staan"):
            assemble_publication(
                run_directory=nested_run,
                **(options | {"reports_root": overlapping_reports}),
            )
        assert not overlapping_reports.exists()
    assert list(physical_parent.iterdir()) == []
    assert not output.exists()


def test_pub08_f7_missing_components_resume_physical_resolution_after_parent_reference(
    tmp_path, monkeypatch
):
    physical = tmp_path / "fysieke-map"
    physical.mkdir()
    link = tmp_path / "run-verwijzing"
    missing = "ontbrekende-bovenmap"
    future = "ontbrekende-eindmap"
    original_resolve = Path.resolve

    def resolve(path, *, strict=False):
        if path == link:
            assert strict
            return physical
        return original_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    selected = tmp_path / "verdwenen" / ".." / link.name / missing / future
    reports = physical / missing / "andere-rapporten"
    checked_reports, error = preflight_report_location(reports, selected)
    assert checked_reports == reports
    assert isinstance(error, ValueError) and "Ouderverwijzing in pad" in str(error)
    assert not reports.exists()

    for unsafe in (physical / missing, physical / missing / future / "rapporten"):
        with pytest.raises(ValueError, match="moeten apart staan"):
            preflight_report_location(unsafe, selected)
        assert not unsafe.exists()
    assert list(physical.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows-padnotatie")
@pytest.mark.parametrize("existing_run", [False, True])
def test_pub08_f7_protects_the_windows_parent_reference_boundary(
    tmp_path, monkeypatch, existing_run
):
    base = tmp_path / "basis"
    base.mkdir()
    target = tmp_path / "ander" / "sub"
    target.mkdir(parents=True)
    link = base / "link"
    link_spellings = (link, _long_path(link))
    tail = ("run",) if existing_run else ("run", "verdwenen-run")
    native = base.joinpath(*tail)
    if existing_run:
        native.mkdir()
    selected = link.joinpath("..", *tail)
    sibling = target.parent.joinpath(*tail, "rapporten")
    resolve_directory = Path.resolve

    def resolve(path, *, strict=False):
        if path in link_spellings:
            assert strict
            return target
        return resolve_directory(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    for spelling in (selected, _long_path(selected)):
        overlapping_reports = native / "rapporten"
        with pytest.raises(ValueError, match="moeten apart staan"):
            preflight_report_location(overlapping_reports, spelling)
        assert not overlapping_reports.exists()
        reports, error = preflight_report_location(sibling, spelling)
        assert reports == sibling and not reports.exists()
        assert isinstance(error, ValueError) and "Ouderverwijzing in pad" in str(error)


@pytest.mark.skipif(os.name != "nt", reason="Windows-padnotatie")
def test_pub08_f7_compares_windows_aliases_for_absent_directories(tmp_path):
    base = tmp_path / "basis"
    base.mkdir()
    prefix = base / ".."
    for selected, reports in (
        (prefix / "run.", tmp_path / "run" / "rapporten"),
        (prefix / "run", tmp_path / "run." / "rapporten"),
    ):
        with pytest.raises(ValueError, match="moeten apart staan"):
            preflight_report_location(reports, selected)
        assert not reports.exists()
    assert not (tmp_path / "run").exists()
    disguised_reports = tmp_path / "inwoners" / "2026.12.0." / "rapporten"
    with pytest.raises(ValueError, match="Schrijflocatie ligt in een publicatiepakket"):
        preflight_report_location(disguised_reports, prefix / "run")
    assert not disguised_reports.exists()


@pytest.mark.parametrize("broken", [FileNotFoundError, PermissionError, RuntimeError])
def test_pub08_f7_parent_reference_does_not_hide_unresolvable_link(
    tmp_path, monkeypatch, broken
):
    link = tmp_path / "run-verwijzing"
    original_lstat = Path.lstat
    original_resolve = Path.resolve

    def lstat(path, *args, **kwargs):
        if path == link:
            return SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0)
        return original_lstat(path, *args, **kwargs)

    def resolve(path, *, strict=False):
        if path == link:
            assert strict
            raise broken("Onoplosbare runverwijzing")
        return original_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(Path, "resolve", resolve)
    reports = tmp_path / "rapporten"
    config = PublicationConfig(
        publisher=Publisher(
            name="Landelijke Voorziening Overstromingsinformatie",
            abbreviation="LVO",
            decision=Decision(status="unconfirmed"),
        ),
        credits=(),
        datasets={},
    )
    output = tmp_path / "uitgifte"
    with pytest.raises(ValueError, match="Ouderverwijzing in pad"):
        assemble_publication(
            link / ".." / "verdwenen-run",
            DataStore(_env_file=(), data_dir=tmp_path / "datastore"),
            config,
            output,
            version="2026.12.0",
            issued=date(2026, 12, 15),
            version_notes="Proef.",
            reports_root=reports,
        )
    assert not reports.exists()
    assert not output.exists()


def _assemble_without_run(run: Path, reports: Path, root: Path) -> None:
    config = PublicationConfig(
        publisher=Publisher(
            name="Landelijke Voorziening Overstromingsinformatie",
            abbreviation="LVO",
            decision=Decision(status="unconfirmed"),
        ),
        credits=(),
        datasets={},
    )
    assemble_publication(
        run,
        DataStore(_env_file=(), data_dir=root / "datastore"),
        config,
        root / "uitgifte",
        version="2026.12.0",
        issued=date(2026, 12, 15),
        version_notes="Proef.",
        reports_root=reports,
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows-padnotatie")
@pytest.mark.parametrize("run_alias", [False, True])
def test_pub08_r6_reports_do_not_create_absent_production_directory(
    tmp_path: Path, run_alias: bool
) -> None:
    physical = tmp_path / "run"
    spelled = tmp_path / "run."
    assert Path(os.path.abspath(spelled)) == physical
    run, reports_parent = (spelled, physical) if run_alias else (physical, spelled)
    reports = reports_parent / "rapporten"

    with pytest.raises(ValueError, match="moeten apart staan"):
        try:
            _assemble_without_run(run, reports, tmp_path)
        finally:
            assert not physical.exists(), list(physical.rglob("*"))
    assert not (tmp_path / "uitgifte").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows-padnotatie")
def test_pub08_r6_reports_do_not_change_incomplete_version_directory(
    tmp_path: Path,
) -> None:
    physical = tmp_path / "inwoners" / "2026.12.1"
    physical.mkdir(parents=True)
    (physical / "README.md").write_text("Bestaande deelpublicatie", encoding="utf-8")
    alias = physical.with_name("2026.12.1.")
    assert alias.samefile(physical)
    before = sorted(path.relative_to(physical) for path in physical.rglob("*"))

    with pytest.raises(ValueError, match="Schrijflocatie ligt in een publicatiepakket"):
        try:
            _assemble_without_run(
                tmp_path / "ontbrekende-run", alias / "rapporten", tmp_path
            )
        finally:
            after = sorted(path.relative_to(physical) for path in physical.rglob("*"))
            assert after == before, after
    assert not (tmp_path / "uitgifte").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows-padnotatie")
def test_pub08_r6_archive_recovery_does_not_create_version_directory(
    publication_productions, tmp_path: Path
) -> None:
    production = publication_productions
    run = production.runs["inwoners"]
    metadata = json.loads((run / "run.json").read_bytes())
    digest = metadata["source_files"]["cbs_inputs"]["bag"]["reference"]["sha256"]
    original_archive = production.store.source_archive_dir
    assert original_archive is not None
    local_bag = tmp_path / "bag.gpkg"
    copyfile(original_archive / digest[:2] / digest, local_bag)
    output = tmp_path / "uitgifte"
    target = output / "inwoners" / "2026.12.0"
    archive = target.with_name("2026.12.0.")
    assert Path(os.path.abspath(archive)) == target
    assert not target.exists()
    store = production.store.model_copy(
        update={"source_archive_dir": archive, "bag_file": local_bag}
    )

    result = assemble_publication(
        run,
        store,
        production.config,
        output,
        version="2026.12.0",
        issued=date(2026, 12, 15),
        version_notes="Proef.",
        reports_root=tmp_path / "rapporten",
    )

    assert result.report.verdict == "geblokkeerd"
    assert result.json_report.is_file() and result.html_report.is_file()
    assert not target.exists(), (list(target.rglob("*")), result.report.findings)
    assert (
        "Schrijflocatie ligt in een publicatiepakket"
        in result.report.findings[-1].message
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows-padnotatie")
@pytest.mark.parametrize("suffix", [" ", "..."])
@pytest.mark.parametrize("extended", [False, True])
def test_pub08_r6_ambiguous_names_protect_both_locations(
    tmp_path: Path, suffix: str, extended: bool
) -> None:
    root = _long_path(tmp_path) if extended else tmp_path
    run = root / ("run" + suffix)
    reports = root / ".archief" / "controle. december"
    assert publication_write_path(reports) == reports
    approved_reports, failed_run = preflight_report_location(reports, run)
    assert approved_reports == reports
    assert isinstance(failed_run, ValueError)
    assert "afsluitende punt of spatie" in str(failed_run)

    physical_run = tmp_path / "run"
    for protected in (physical_run, run):
        unsafe_reports = protected / "rapporten"
        with pytest.raises(ValueError, match="moeten apart staan"):
            preflight_report_location(unsafe_reports, run)
        assert not unsafe_reports.exists()

    output = root / ("uitgifte" + suffix)
    with pytest.raises(ValueError, match="afsluitende punt of spatie"):
        publication_write_path(output)
    assert not (tmp_path / "uitgifte").exists()
    assert not output.exists()

    version = root / "inwoners" / ("2026.12.0" + suffix)
    with pytest.raises(ValueError, match="Schrijflocatie ligt in een publicatiepakket"):
        publication_write_path(version / "archief")
    assert not (tmp_path / "inwoners").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows-padnotatie")
@pytest.mark.parametrize("share", [r"\\server\share", r"\\?\UNC\server\share"])
def test_pub08_r6_plain_path_keeps_unc_anchor(share: str, monkeypatch) -> None:
    monkeypatch.setattr(
        Path,
        "lstat",
        lambda path: SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0),
    )
    location = Path(share, ".archief", "controle. december")
    assert plain_path(location) == location
    with pytest.raises(ValueError, match="afsluitende punt of spatie"):
        plain_path(location.with_name("controle. december."))
