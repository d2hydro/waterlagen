"""Stel proefpakketten samen en controleer ze met de reguliere publicatieketen."""

from datetime import date
from pathlib import Path

from waterlagen.datastore import DataStore
from waterlagen.logger import get_logger

from wswo_lagen.publication_config import Dataset
from wswo_lagen.publication_inventory import LAYER_DIRECTORIES
from wswo_lagen.publication_package import assemble_publication
from wswo_lagen.publication_report import PublicationResult
from wswo_lagen.publication_trial_profile import PublicationTrial
from wswo_lagen.publication_verification import verify_publication

logger = get_logger(__name__)


def _show_reports(dataset: Dataset, result: PublicationResult) -> None:
    logger.info("%s: %s", dataset, result.report.verdict)
    if result.package is not None:
        logger.info("Proefpakket: %s", result.package)
    logger.info("HTML-rapport: %s", result.html_report)
    logger.info("JSON-rapport: %s", result.json_report)


def publish_trial_runs(
    store: DataStore, trial: PublicationTrial, runs: dict[Dataset, Path]
) -> int:
    """Controleer lokale proefpakketten, inclusief de oorspronkelijke bronnen en wheels."""
    trial.check_selection()
    root = store.processed_data_dir / "proefpublicaties" / trial.tag
    version = trial.dataset_version
    failed = False
    for dataset, run in runs.items():
        layer = LAYER_DIRECTORIES[dataset]
        package = root / layer / version
        reports = root / "controles" / layer
        if not package.exists():
            result = assemble_publication(
                run,
                store,
                None,
                root,
                version=version,
                issued=date.today(),
                version_notes=f"Regionale WSWO-releaseproef voor {trial.tag}.",
                reports_root=reports,
                trial=trial,
            )
            _show_reports(dataset, result)
            if result.package is None or result.report.verdict == "geblokkeerd":
                failed = True
                continue
        result = verify_publication(
            package,
            trial=trial,
            trial_store=store,
            trial_run=run,
            reports_root=reports,
        )
        _show_reports(dataset, result)
        failed |= result.report.verdict == "geblokkeerd"
    return int(failed)
