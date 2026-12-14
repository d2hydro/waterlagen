"""Verify CFF and citation descriptions in all selected wheels and source archives."""

import argparse
import json
import sys
import tarfile
import tomllib
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    import yaml
    from tools.release_package import PACKAGES, verify_distributions

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-root", type=Path, required=True)
    parser.add_argument(
        "--schema", type=Path, help="Official CFF 1.2.0 schema for full validation"
    )
    args = parser.parse_args()
    versions = tomllib.loads((ROOT / "production/versions.toml").read_text("utf-8"))[
        "packages"
    ]
    for package in PACKAGES:
        citation = (ROOT / "packages" / package / "CITATION.cff").read_bytes()
        metadata = yaml.safe_load(citation)
        if args.schema is not None:
            import jsonschema

            schema = json.loads(args.schema.read_text("utf-8"))
            jsonschema.Draft7Validator(
                schema, format_checker=jsonschema.FormatChecker()
            ).validate(metadata)
        directory = args.artifact_root / package
        verify_distributions(directory, package, versions[package], publication=True)
        normalized = package.replace("-", "_")
        for path in directory.iterdir():
            if path.suffix == ".whl":
                with ZipFile(path) as archive:
                    assert archive.read(f"{normalized}/CITATION.cff") == citation
            else:
                with tarfile.open(path) as archive:
                    assert (
                        archive.extractfile(
                            f"{normalized}-{versions[package]}/CITATION.cff"
                        ).read()
                        == citation
                    )
        print(
            f"{package}: CFF, README citation, developer credits and LICENSE verified in wheel and sdist"
        )


if __name__ == "__main__":
    main()
