"""Begrens parallelle analyses op basis van de actuele vrije ruimte in het geheugen."""

import os


def _available_memory() -> int:
    try:
        from psutil import virtual_memory

        return virtual_memory().available
    except (ImportError, OSError, NotImplementedError):
        return 0


def raster_workers() -> int:
    """Reserveer 2 GiB en één kern voor de hoofdtaak en andere toepassingen."""
    memory = (_available_memory() - 2 * 1024**3) * 5 // (4 * 1024**3)
    return max(1, min(8, (os.cpu_count() or 1) - 1, memory))


def area_workers(count: int) -> tuple[int, int]:
    """Kies gelijktijdige sets en rekenthreads per set met 4 GiB reserve."""
    cores = os.cpu_count() or 1
    memory = (_available_memory() - 4 * 1024**3) // (7 * 1024**3 // 2)
    sets = max(1, min(count, 4, cores // 4, memory))
    return sets, max(2, min(8, cores // sets))
