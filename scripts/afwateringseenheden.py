"""Produceer afwateringseenheden voor een gedeeld invoergebied."""

import sys
from pathlib import Path

if __name__ == "__main__":
    # Voorkom dat dit script bij een directe aanroep de package overschaduwt.
    if sys.path and Path(sys.path[0]) == Path(__file__).resolve().parent:
        sys.path.pop(0)
    from afwateringseenheden_entry import main

    main()
