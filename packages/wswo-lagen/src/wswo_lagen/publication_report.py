"""Gedeelde resultaten en identieke bevindingen voor JSON en HTML."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from tempfile import mkdtemp
from typing import Literal

from pydantic import BaseModel

from waterlagen._filesystem import write_json
from wswo_lagen._publication_paths import (
    directory_was_promoted,
    promote_new_directory,
    publication_write_path,
)


class PublicationFinding(BaseModel):
    """Een resultaat met vindplaats en eventuele herstelactie."""

    code: str
    status: Literal["geldig", "afwijkend", "ontbrekend", "niet controleerbaar"]
    severity: Literal["informatie", "waarschuwing", "blokkade"] = "informatie"
    message: str
    location: str | None = None
    recovery: str | None = None


class PublicationReport(BaseModel):
    """Status, oordeel en bevindingen van één publicatiepoging."""

    schema_version: Literal[1] = 1
    operation: Literal["samenstellen", "verificeren"]
    started: datetime
    target: str
    verdict: Literal["geldig", "waarschuwing", "geblokkeerd"]
    checks_complete: bool
    published: bool
    findings: list[PublicationFinding]


@dataclass(frozen=True)
class PublicationResult:
    """Gecontroleerde uitkomst en de vindplaats van beide rapporten."""

    report: PublicationReport
    json_report: Path
    html_report: Path
    package: Path | None = None


def build_publication_report(
    operation: Literal["samenstellen", "verificeren"],
    started: datetime,
    target: Path,
    findings: list[PublicationFinding],
    *,
    checks_complete: bool,
    published: bool = False,
) -> PublicationReport:
    """Leid het eindoordeel voor alle ingangen af uit dezelfde bevindingen."""
    verdict: Literal["geldig", "waarschuwing", "geblokkeerd"] = "geldig"
    if any(finding.severity == "blokkade" for finding in findings):
        verdict = "geblokkeerd"
    elif any(finding.severity == "waarschuwing" for finding in findings):
        verdict = "waarschuwing"
    return PublicationReport(
        operation=operation,
        started=started,
        target=str(target),
        verdict=verdict,
        checks_complete=checks_complete,
        published=published,
        findings=findings,
    )


def finding_status(error: BaseException) -> Literal["ontbrekend", "afwijkend"]:
    """Maak onderscheid tussen ontbrekend bewijs en aangetroffen afwijkingen."""
    return "ontbrekend" if isinstance(error, FileNotFoundError) else "afwijkend"


@contextmanager
def report_check(
    findings: list[PublicationFinding] | None,
    code: str,
    location: str,
    message: str,
    recovery: str,
) -> Iterator[None]:
    """Leg een controle-uitkomst vast en behoud de fout voor de aanroeper."""
    try:
        yield
    except Exception as error:
        if findings is not None:
            findings.append(
                PublicationFinding(
                    code=code,
                    status=finding_status(error),
                    severity="blokkade",
                    location=location,
                    message=str(error),
                    recovery=recovery,
                )
            )
        raise
    if findings is not None:
        findings.append(
            PublicationFinding(
                code=code, status="geldig", location=location, message=message
            )
        )


def reserve_reports(root: Path) -> Path:
    """Reserveer een unieke poging met een herkenbare datum."""
    root = publication_write_path(root)
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path(mkdtemp(prefix=f".{stamp}-", dir=root))


def publication_reports_root() -> Path:
    """Geef de persoonlijke map voor publicatiecontroles."""
    return Path.home() / "Waterlagen/publicatiecontroles"


def _render_html(report: PublicationReport) -> str:
    def row(finding: PublicationFinding) -> str:
        cells = (
            finding.code,
            finding.status,
            finding.severity,
            finding.message,
            finding.location or "",
            finding.recovery or "",
        )
        return (
            "<tr>" + "".join(f"<td>{escape(value)}</td>" for value in cells) + "</tr>"
        )

    return (
        '<!doctype html><html lang="nl"><meta charset="utf-8"><title>Publicatiecontrole</title>'
        f"<h1>Publicatiecontrole: {escape(report.verdict)}</h1>"
        f"<p>{escape(report.operation)} · {escape(report.started.isoformat())} · {escape(report.target)}</p>"
        f"<p>Afgeronde controle: {'ja' if report.checks_complete else 'nee'}. "
        f"Pakket vrijgegeven: {'ja' if report.published else 'nee'}.</p>"
        "<table><thead><tr><th>Controle</th><th>Status</th><th>Ernst</th><th>Bevinding</th>"
        "<th>Vindplaats</th><th>Herstel</th></tr></thead><tbody>"
        + "\n".join(row(finding) for finding in report.findings)
        + "</tbody></table></html>\n"
    )


def write_publication_reports(
    directory: Path, report: PublicationReport, package: Path | None = None
) -> PublicationResult:
    """Schrijf beide weergaven van dezelfde poging."""
    json_path = directory / "publicatiecontrole.json"
    html_path = directory / "publicatiecontrole.html"
    html_stage = directory / ".publicatiecontrole.html"
    try:
        html_stage.write_text(_render_html(report), encoding="utf-8", newline="\n")
        write_json(json_path, report.model_dump(mode="json"), newline="\n")
        html_stage.replace(html_path)
    finally:
        html_stage.unlink(missing_ok=True)
    return PublicationResult(report, json_path, html_path, package)


def expose_publication_reports(result: PublicationResult) -> PublicationResult:
    """Maak de complete rapportmap zichtbaar met één verplaatsing."""
    directory = result.json_report.parent
    visible = directory.with_name(directory.name.removeprefix("."))
    original = directory.stat()
    try:
        promote_new_directory(directory, visible)
    except (OSError, ValueError, KeyboardInterrupt):
        if not directory_was_promoted(directory, visible, original):
            # Beide rapporten zijn al leesbaar op het gereserveerde pad.
            return result
    return PublicationResult(
        result.report,
        visible / result.json_report.name,
        visible / result.html_report.name,
        result.package,
    )
