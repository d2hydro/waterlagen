"""Werk de zelfstandige Runmaker-kopie van de gedeelde scriptfuncties bij."""

from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]
SOURCE = REPOSITORY / "packages/waterlagen/src/waterlagen_run_script.py"
TARGET = REPOSITORY / "tools/runscript_maken/waterlagen_run_script.py"
HEADER = (
    "# Generated from packages/waterlagen/src/waterlagen_run_script.py.\n"
    "# Regenerate with: pixi run python tools/sync_run_script.py\n\n"
)


def main() -> None:
    """Kopieer de canonieke functies voor gebruik zonder package-installatie."""
    TARGET.write_text(
        HEADER + SOURCE.read_text(encoding="utf-8"), encoding="utf-8", newline="\n"
    )


if __name__ == "__main__":
    main()
