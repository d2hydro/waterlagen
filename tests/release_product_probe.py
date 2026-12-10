"""Run the existing offline Python/CLI production checks in an installed zip."""

import importlib
import runpy
import sys
import tempfile
from contextlib import chdir
from pathlib import Path


def main() -> None:
    product = sys.argv[1]
    project = Path(sys.argv[2]).resolve()
    module = "wswo_lagen" if product == "wswo" else "afwateringseenheden"
    for name in ("waterlagen", module):
        imported = importlib.import_module(name)
        assert Path(imported.__file__).is_relative_to(Path(sys.prefix).resolve())
    script = Path(__file__).with_name(
        f"check_{'wswo' if product == 'wswo' else 'afwateringseenheden'}_wheel.py"
    )
    checks = runpy.run_path(str(script))
    # Keep GDAL's nested GeoPackage paths below the Windows path limit.
    with tempfile.TemporaryDirectory(
        prefix="p-", dir=project.parent.parent
    ) as temporary:
        work = Path(temporary)
        with chdir(work):
            run = checks["check_production"](work)
            if product == "afwateringseenheden":
                checks["check_analysis"](run, work)
    print(
        f"Production zip {product}: installed Python/CLI, fixed references and reuse verified"
    )


if __name__ == "__main__":
    main()
