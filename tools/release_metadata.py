"""Share package identifiers and version syntax between release tools."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("waterlagen", "wswo-lagen", "afwateringseenheden")
VERSION = r"\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?"
