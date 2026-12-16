"""Start het Waterlagen-keuzevenster vanuit de broncode of het productiepakket."""

import gc
import os
import sys
from importlib.util import find_spec
from pathlib import Path
from typing import Literal


def choose_datastore(
    project: Path, *, publication: bool = False
) -> bool | Literal["publicatie"]:
    """Open de gekozen datastore voordat Waterlagen wordt geladen."""
    from tools.runscript_maken.datastore_window import choose_profile

    path = (
        choose_profile(project, publication=True)
        if publication
        else choose_profile(project)
    )
    # Release cycles left by Tk callbacks on their owning thread before HTTP workers start.
    gc.collect()
    if path is None:
        return False
    if path == "publicatie":
        return path
    os.environ["WATERLAGEN_DATASTORE"] = str(path.resolve())
    return True


def main() -> int:
    project = Path(__file__).resolve().parent
    if not (project / "tools/runscript_maken").is_dir():
        project = project.parent
    sys.path.insert(0, str(project))
    # Waterlagen opens its datastore on import. Ask before loading the package.
    if not sys.argv[1:]:
        supports_publication = (
            os.environ.get("PIXI_ENVIRONMENT_NAME") != "afwateringseenheden"
            and find_spec("wswo_lagen") is not None
        )
        selection = choose_datastore(Path.cwd(), publication=supports_publication)
        if selection == "publicatie":
            from tools.runscript_maken.browser_server import open_browser

            open_browser(Path.cwd(), publication=True)
            return 0
        if not selection:
            return 0
        if os.environ.get("PIXI_ENVIRONMENT_NAME") == "afwateringseenheden":
            print("Waterlagen wordt gestart...", flush=True)
        else:
            print("Waterlagen laden...", flush=True)

    from tools.runscript_maken.waterlagen import main as open_runscript

    return open_runscript()


if __name__ == "__main__":
    raise SystemExit(main())
