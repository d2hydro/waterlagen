"""Kies en toets de volgende stabiele versiecombinatie van het WSWO-proefprofiel."""

import os
import subprocess
import tomllib
from pathlib import Path

from packaging.version import Version

from tools.check_waterlagen_compatibility import (
    published_versions,
    published_waterlagen_band,
)
from tools.release_metadata import replace_toml_value

PROFIEL = Path("production/pixi.toml")
LOCK = PROFIEL.with_suffix(".lock")
PAKKETTEN = ("waterlagen", "wswo-lagen")


def kies_pins(huidig: dict[str, str]) -> dict[str, str]:
    """Kies de nieuwste stabiele Wswo-lagen met de hoogste ondersteunde Waterlagen."""
    waterlagen = sorted(
        (
            Version(versie)
            for versie in published_versions("waterlagen")
            if Version(versie) >= Version(huidig["waterlagen"])
        ),
        reverse=True,
    )
    wswo = sorted(
        (
            Version(versie)
            for versie in published_versions("wswo-lagen")
            if Version(versie) >= Version(huidig["wswo-lagen"])
        ),
        reverse=True,
    )
    for kandidaat in wswo:
        band = published_waterlagen_band("wswo-lagen", str(kandidaat))
        if band is None:
            continue
        ondersteund = next(
            (versie for versie in waterlagen if band[0] <= versie <= band[1]), None
        )
        if ondersteund is not None:
            return {"waterlagen": str(ondersteund), "wswo-lagen": str(kandidaat)}
    return huidig


def _bestaande_update(branch: str, manifest: str) -> str:
    """Hergebruik de lock van een eerder gepushte update met dezelfde pins."""
    ref = f"refs/heads/{branch}"
    remote = subprocess.check_output(
        ["git", "ls-remote", "--heads", "origin", ref], text=True
    ).strip()
    if not remote:
        return ""
    head, _ = remote.split()
    subprocess.run(["git", "fetch", "--no-tags", "origin", ref], check=True)
    if (
        subprocess.check_output(["git", "rev-parse", "FETCH_HEAD"], text=True).strip()
        != head
    ):
        raise ValueError(
            f"{branch} is intussen gewijzigd. Voer de controle opnieuw uit."
        )
    base = subprocess.check_output(
        ["git", "merge-base", "HEAD", head], text=True
    ).strip()
    bestanden = subprocess.check_output(
        ["git", "diff", "--name-only", base, head], text=True
    ).splitlines()
    verwacht = subprocess.check_output(
        ["git", "show", f"{head}:{PROFIEL.as_posix()}"], text=True
    )
    if set(bestanden) != {PROFIEL.as_posix(), LOCK.as_posix()} or verwacht != manifest:
        raise ValueError(
            f"De bestaande updatebranch {branch} wijkt af van het beoogde profiel."
        )
    LOCK.write_bytes(
        subprocess.check_output(["git", "show", f"{head}:{LOCK.as_posix()}"])
    )
    return head


def werk_proefprofiel_bij() -> tuple[str, str]:
    """Wijzig alleen de proefpins en lock en toets de gekozen Windows-omgeving."""
    manifest = PROFIEL.read_text("utf-8")
    dependencies = tomllib.loads(manifest)["pypi-dependencies"]
    if set(dependencies) != set(PAKKETTEN) or any(
        not isinstance(pin, str) or not pin.startswith("==")
        for pin in dependencies.values()
    ):
        raise ValueError(
            "Het proefprofiel vereist exacte pins voor Waterlagen en Wswo-lagen."
        )
    huidig = {pakket: str(Version(dependencies[pakket][2:])) for pakket in PAKKETTEN}
    gekozen = kies_pins(huidig)
    branch = head = ""
    pixi_opties = ["--manifest-path", str(PROFIEL)]
    if gekozen != huidig:
        branch = (
            f"automation/wswo-proef-{gekozen['wswo-lagen']}-wl-{gekozen['waterlagen']}"
        )
        for pakket, versie in gekozen.items():
            manifest = replace_toml_value(
                manifest, "pypi-dependencies", pakket, f"=={versie}"
            )
        head = _bestaande_update(branch, manifest)
        PROFIEL.write_text(manifest, encoding="utf-8", newline="\n")
        if not head:
            subprocess.run(["pixi", "lock", *pixi_opties], check=True)
    subprocess.run(["pixi", "install", "--locked", *pixi_opties], check=True)
    subprocess.run(
        [
            "pixi",
            "run",
            "--locked",
            *pixi_opties,
            "python",
            "-I",
            "tests/check_proefproductie_profile.py",
        ],
        check=True,
    )
    return branch, head


def main() -> None:
    """Maak de getoetste updatebranch beschikbaar aan de releaseworkflow."""
    branch, head = werk_proefprofiel_bij()
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"branch={branch}\nhead={head}\n")


if __name__ == "__main__":
    main()
