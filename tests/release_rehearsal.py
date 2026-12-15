"""Rehearse all three releases and a one-product lock change without publishing."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _probe_release_candidates(output: Path, *, isolation: bool) -> None:
    from tools.check_waterlagen_compatibility import PRODUCT_ENVIRONMENTS
    from tools.product_waterlagen import replace_waterlagen_dependency
    from tools.release_metadata import replace_toml_value
    from tools.release_package import build_distribution
    from tools.update_citations import update_citation

    versions = {
        "waterlagen": "2099.12.2rc1",
        "wswo-lagen": "2099.12.3rc2",
        "afwateringseenheden": "2099.12.4rc3",
    }
    sources = output / "sources"
    wheels = output / "wheels"
    wheels.mkdir(parents=True)
    for package, version in versions.items():
        source = sources / "packages" / package
        shutil.copytree(
            ROOT / "packages" / package,
            source,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        if package != "waterlagen":
            pyproject = source / "pyproject.toml"
            pinned = replace_waterlagen_dependency(
                pyproject.read_text("utf-8"), f"=={versions['waterlagen']}"
            )
            pyproject.write_text(pinned, encoding="utf-8")
        update_citation(source, version, 2099)
        artifacts = output / package
        build_distribution(
            f"{package}-v{version}", artifacts, isolation=isolation, repository=sources
        )
        wheel = next(artifacts.glob("*.whl"))
        shutil.copyfile(wheel, wheels / wheel.name)

    project = output / "trial" / "production"
    project.mkdir(parents=True)
    profile = project / "pixi.toml"
    manifest = (ROOT / "production/pixi.toml").read_text("utf-8")
    if sys.platform != "win32":
        manifest = manifest.replace('"win-64"', '"linux-64"')
    manifest = manifest.replace(
        "[dependencies]\n", '[dependencies]\npcraster = "*"\nscipy = "*"\n'
    )
    for package in ("waterlagen", "wswo-lagen"):
        manifest = replace_toml_value(
            manifest, "pypi-dependencies", package, f"=={versions[package]}"
        )
    profile.write_text(
        manifest
        + f'afwateringseenheden = "=={versions["afwateringseenheden"]}"\n\n'
        + '[pypi-options]\nfind-links = [{path = "../../wheels"}]\n',
        encoding="utf-8",
    )
    options = ["--manifest-path", str(profile)]
    env = os.environ.copy()
    if prefix := env.get("CONDA_PREFIX"):
        # Pixi is nested here. Keep DLLs from the build environment off PATH.
        active = Path(prefix).resolve()
        env["PATH"] = os.pathsep.join(
            part
            for part in env["PATH"].split(os.pathsep)
            if not Path(part).resolve().is_relative_to(active)
        )
    for name in tuple(env):
        if name.startswith(
            ("CONDA_", "PIXI_PROJECT_", "PIXI_WORKSPACE_", "PIXI_ENVIRONMENT_")
        ):
            env.pop(name)
    for name in (
        "PIXI_IN_SHELL",
        "GDAL_DATA",
        "GDAL_DRIVER_PATH",
        "PROJ_DATA",
        "PROJ_LIB",
        "SSL_CERT_DIR",
        "SSL_CERT_FILE",
        "PYTHONHOME",
        "PYTHONPATH",
    ):
        env.pop(name, None)
    subprocess.run(["pixi", "lock", *options], cwd=project, env=env, check=True)
    python = ["pixi", "run", "--locked", *options, "python", "-I"]
    version_check = (
        "from importlib.metadata import version; "
        f"expected = {versions!r}; "
        "assert {package: version(package) for package in expected} == expected"
    )
    subprocess.run([*python, "-c", version_check], cwd=project, env=env, check=True)
    for product in PRODUCT_ENVIRONMENTS.values():
        subprocess.run(
            [
                *python,
                str(ROOT / "tests/release_product_probe.py"),
                product,
                str(project),
            ],
            cwd=project,
            env=env,
            check=True,
        )
    if sys.platform == "win32":
        script = project / "proefproductie.py"
        shutil.copyfile(ROOT / "production/proefproductie.py", script)
        _probe_trial_launcher(project.parent, versions, env)
        subprocess.run(
            [
                *python,
                str(ROOT / "tests/check_proefproductie_profile.py"),
                "--script",
                str(script),
            ],
            cwd=project,
            env=env,
            check=True,
        )


def _probe_trial_launcher(
    trial: Path, versions: dict[str, str], env: dict[str, str]
) -> None:
    batch = trial / "test-productie.bat"
    source = (ROOT / batch.name).read_text("ascii")
    run_id = "wswo-dordrecht-rc"
    batch.write_text(
        source.replace("PROEF_RUN_ID=wswo-dordrecht-proef", f"PROEF_RUN_ID={run_id}"),
        encoding="ascii",
    )
    (trial / ".datastore").write_text(
        "PROCESSED_DATA_DIR=./resultaten\n", encoding="ascii"
    )
    existing = (
        trial
        / "resultaten/functioneel_landgebruik/101000_425000_109000_430000"
        / run_id
    )
    existing.mkdir(parents=True)
    # Een onverenigbare run bewijst dat de batch de RC's laadt en vóór productie stopt.
    (existing / "run.json").write_text("{}", encoding="ascii")
    result = subprocess.run(
        ["cmd", "/d", "/c", str(batch)],
        cwd=trial,
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    for package in ("waterlagen", "wswo-lagen"):
        assert f"{package} {versions[package]} (" in result.stdout, result.stdout
    assert "Kies een nieuwe run-ID." in result.stderr, result.stderr


def main() -> None:
    import yaml
    from tools.build_product_bundles import ProductVersions, build_bundles
    from tools.product_waterlagen import replace_waterlagen_dependency
    from tools.release_package import PACKAGES, build_distribution
    from tools.prepare_release import prepare_release

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--no-isolation", action="store_true")
    parser.add_argument("--skip-native", action="store_true")
    parser.add_argument("--skip-windows-host", action="store_true")
    parser.add_argument("--release-candidates-only", action="store_true")
    args = parser.parse_args()
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if args.release_candidates_only:
        _probe_release_candidates(output / "rc", isolation=not args.no_isolation)
        return
    spec = tomllib.loads((ROOT / "production/versions.toml").read_text("utf-8"))
    started = time.monotonic()
    commit = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    wheels = output / "wheels"
    wheels.mkdir(exist_ok=True)
    # Keep the stable rehearsal independent of the development dependencies.
    stable_sources = output / "stable-sources"
    (stable_sources / "production").mkdir(parents=True)
    shutil.copyfile(
        ROOT / "production/versions.toml", stable_sources / "production/versions.toml"
    )
    stable_waterlagen = spec["packages"]["waterlagen"]
    for package in PACKAGES:
        repository = ROOT
        if package != "waterlagen":
            repository = stable_sources
            package_source = shutil.copytree(
                ROOT / "packages" / package,
                repository / "packages" / package,
                ignore=shutil.ignore_patterns("__pycache__", "*.egg-info", "dist"),
            )
            manifest = package_source / "pyproject.toml"
            manifest.write_text(
                replace_waterlagen_dependency(
                    manifest.read_text("utf-8"),
                    f">={stable_waterlagen},<={stable_waterlagen}",
                ),
                encoding="utf-8",
            )
        directory = output / package
        build_distribution(
            f"{package}-v{spec['packages'][package]}",
            directory,
            isolation=not args.no_isolation,
            repository=repository,
        )
        for wheel in directory.glob("*.whl"):
            shutil.copyfile(wheel, wheels / wheel.name)
    versions = ProductVersions(
        spec["packages"]["waterlagen"],
        spec["packages"]["wswo-lagen"],
        spec["packages"]["afwateringseenheden"],
    )
    baseline = output / "baseline"
    build_bundles(
        versions,
        baseline,
        wheel_dir=wheels,
        revision=spec["revision"],
        release_tag=f"wswo-lagen-v{versions.wswo}",
        commit=commit,
    )

    def probe(directory: Path) -> None:
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "tests/check_release_archives.py"),
                "--asset-dir",
                str(directory),
                "--output-dir",
                str(output / "installed"),
                *(["--skip-native"] if args.skip_native else []),
                *(["--skip-windows-host"] if args.skip_windows_host else []),
            ],
            check=True,
        )

    probe(baseline)
    # Change only Afwateringseenheden's version in a temporary package copy.
    copied = stable_sources / "packages/afwateringseenheden"
    old = versions.afwateringseenheden
    components = old.split(".")
    new = ".".join([*components[:-1], str(int(components[-1]) + 1)])
    citation_year = yaml.safe_load((copied / "CITATION.cff").read_text("utf-8"))[
        "preferred-citation"
    ]["year"]
    prepare_release(
        "afwateringseenheden", new, year=citation_year, repository=stable_sources
    )
    subprocess.run(
        [
            sys.executable,
            "-m",
            "build",
            str(copied),
            "--wheel",
            "--outdir",
            str(wheels),
            *(["--no-isolation"] if args.no_isolation else []),
        ],
        check=True,
    )
    changed = output / "changed"
    prepared = tomllib.loads(
        (stable_sources / "production/versions.toml").read_text("utf-8")
    )
    build_bundles(
        ProductVersions(versions.waterlagen, versions.wswo, new),
        changed,
        wheel_dir=wheels,
        seed_lockfile=baseline / "pixi.lock",
        revision=prepared["revision"],
        release_tag=f"afwateringseenheden-v{new}",
        commit=commit,
    )
    before = (baseline / "pixi.lock").read_text("utf-8")
    after = (changed / "pixi.lock").read_text("utf-8")
    assert before != after

    # Preserve every other resolved package while updating the one selected product.
    def references(text: str) -> set[str]:
        return {
            reference
            for reference in re.findall(
                r"^\s*- (?:conda|pypi): (.+)$", text, re.MULTILINE
            )
            if "afwateringseenheden-" not in reference
        }

    assert references(before) == references(after)
    for product in ("wswo", "afwateringseenheden"):
        with (
            ZipFile(baseline / f"{product}-productie.zip") as first,
            ZipFile(changed / f"{product}-productie.zip") as second,
        ):
            assert first.read("pixi.lock") != second.read("pixi.lock")
            first_metadata = json.loads(first.read("productiepakket.json"))
            second_metadata = json.loads(second.read("productiepakket.json"))
            assert (
                first_metadata["versions"]["wswo-lagen"]
                == second_metadata["versions"]["wswo-lagen"]
            )
            assert (
                first_metadata["versions"]["waterlagen"]
                == second_metadata["versions"]["waterlagen"]
            )
    probe(changed)
    _probe_release_candidates(output / "rc", isolation=not args.no_isolation)
    report = {
        "platform": sys.platform,
        "seconds": round(time.monotonic() - started, 2),
        "selected_distributions": list(PACKAGES),
        "changed_product": {"from": old, "to": new},
        "other_lock_references_unchanged": True,
        "both_revisions_probed": True,
        "release_candidates_probed": True,
        "locked_rc_trial_probed": sys.platform == "win32",
        "native_tk_probed": not args.skip_native,
        "windows_host_probed": sys.platform == "win32"
        and not args.skip_native
        and not args.skip_windows_host,
    }
    (output / "rehearsal.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(json.dumps(report))


if __name__ == "__main__":
    main()
