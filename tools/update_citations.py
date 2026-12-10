"""Werk de CFF en README-citatie van één package bij voor de gekozen release."""

import argparse
import re
import tomllib
from pathlib import Path

from tools.release_package import PACKAGES, ROOT, VERSION


def citation_text(metadata: dict) -> str:
    """Maak het korte en volledige voorbeeld met het expliciete releasejaar."""
    authors = metadata["authors"]
    names = [author["name"] for author in authors]
    full_names = names[0]
    if len(names) > 1:
        full_names = ", ".join(names[:-1]) + " en " + names[-1]
    short_name = authors[0].get("alias", names[0])
    if len(names) > 1:
        short_name += " et al."
    year = metadata["preferred-citation"]["year"]
    return (
        "<!-- citation:start -->\n"
        "## Citeren\n\n"
        "Citeer de gebruikte release. Het jaar is het releasejaar; "
        f"de voorbeelden hieronder gebruiken {year} en leggen geen publicatiedatum vast.\n\n"
        f"Kort: ({short_name}, {year}).\n\n"
        f"Volledig: {full_names} ({year}). *{metadata['title']}* "
        f"(versie {metadata['version']}) [Software]. "
        f"[Release {metadata['version']}]({metadata['url']}).\n\n"
        "De machineleesbare gegevens staan in `CITATION.cff` bij deze package. "
        "Neem voor een andere gebruikte release de bijbehorende versie en het releasejaar over.\n"
        "<!-- citation:end -->"
    )


def update_citation(package_dir: Path, version: str, year: int) -> None:
    """Werk uitsluitend de citatiebestanden bij, zonder een releasedatum te raden."""
    import yaml

    if re.fullmatch(VERSION, version) is None or not 1000 <= year <= 9999:
        raise ValueError(
            "Gebruik een geldige packageversie en een viercijferig releasejaar"
        )
    citation_path = package_dir / "CITATION.cff"
    metadata = yaml.safe_load(citation_path.read_text("utf-8"))
    package = package_dir.name
    metadata["version"] = version
    metadata["url"] = (
        f"https://github.com/d2hydro/waterlagen/releases/tag/{package}-v{version}"
    )
    metadata["preferred-citation"] = {
        "type": "software",
        "title": metadata["title"],
        "authors": [dict(author) for author in metadata["authors"]],
        "version": version,
        "year": year,
        "url": metadata["url"],
    }
    readme = package_dir / "README.md"
    text = readme.read_text("utf-8")
    block = citation_text(metadata)
    if "<!-- citation:start -->" in text:
        text, replaced = re.subn(
            r"<!-- citation:start -->.*?<!-- citation:end -->",
            lambda match: block,
            text,
            flags=re.DOTALL,
        )
        if replaced != 1:
            raise ValueError("Verwacht precies één citatieblok in de README")
    else:
        text = text.rstrip() + "\n\n" + block + "\n"
    citation_path.write_text(
        yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False, width=100),
        encoding="utf-8",
    )
    readme.write_text(text, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", choices=PACKAGES, required=True)
    parser.add_argument(
        "--year",
        type=int,
        required=True,
        help="Werkelijk releasejaar; geen automatische datum",
    )
    args = parser.parse_args()
    versions = tomllib.loads((ROOT / "production/versions.toml").read_text("utf-8"))[
        "packages"
    ]
    update_citation(ROOT / "packages" / args.package, versions[args.package], args.year)


if __name__ == "__main__":
    main()
