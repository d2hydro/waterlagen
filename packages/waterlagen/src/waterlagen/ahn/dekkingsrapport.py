"""Persist the fixed-generation coverage accepted with a DEM script."""

import json
import re
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import BaseModel, ConfigDict

from waterlagen._filesystem import replace_file
from waterlagen.ahn.dekking import Product, SheetCoverage


def required_digest(required: dict[str, str]) -> str:
    """Hash the exact sorted set of required locations and their sheet names."""
    return sha256(json.dumps(required, sort_keys=True).encode()).hexdigest()


class CoverageReport(BaseModel):
    """Record one reviewed fixed-product coverage result."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    product: Product
    area: dict[str, str]
    checked: float
    total: int
    available: int
    missing: dict[str, str]
    required_sha256: str | None = None

    @classmethod
    def from_coverage(
        cls,
        coverage: SheetCoverage,
        area: dict[str, str],
        *,
        complete_area: bool,
    ) -> "CoverageReport":
        """Record the coverage and, for a run checkpoint, its exact sheet set."""
        return cls(
            product=coverage.publication.product,
            area=area,
            checked=coverage.publication.checked,
            total=len(coverage.required),
            available=len(coverage.available),
            missing=coverage.missing,
            required_sha256=required_digest(coverage.required)
            if complete_area
            else None,
        )

    def payload(self) -> bytes:
        """Return the stable bytes identified by the report filename."""
        return (
            json.dumps(
                self.model_dump(mode="json"),
                ensure_ascii=False,
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")

    @property
    def digest(self) -> str:
        return sha256(self.payload()).hexdigest()

    @property
    def filename(self) -> str:
        return f"ahn-dekking-{self.digest}.json"


def read_report(path: Path) -> CoverageReport:
    """Verify that the report matches the revision named in the script."""
    payload = path.read_bytes()
    expected = f"ahn-dekking-{sha256(payload).hexdigest()}.json"
    if path.name != expected:
        raise ValueError(
            f"AHN-dekkingsrapport is gewijzigd of heeft een ongeldige naam: {path}"
        )
    report = CoverageReport.model_validate_json(payload)
    if (
        report.total != report.available + len(report.missing)
        or report.available < 0
        or (
            report.required_sha256 is not None
            and not re.fullmatch(r"[0-9a-f]{64}", report.required_sha256)
        )
    ):
        raise ValueError(f"AHN-dekkingsrapport heeft een ongeldige telling: {path}")
    return report


def save_report(report: CoverageReport, directory: Path) -> Path:
    """Publish the immutable coverage revision alongside its script."""
    target = directory / report.filename
    if target.exists():
        read_report(target)
        return target
    with NamedTemporaryFile(dir=directory, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(report.payload())
    try:
        # Writers for the same filename have the same payload.
        replace_file(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target
