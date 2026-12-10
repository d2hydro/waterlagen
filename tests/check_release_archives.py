"""Install and probe both release archives without importing checkout packages."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Event, Thread
from zipfile import ZipFile

from check_runmaker_bundles import REPOSITORY, _probe_environment

CHECKOUT_TEXT_SUFFIXES = {
    ".cmd",
    ".cs",
    ".css",
    ".html",
    ".js",
    ".json",
    ".manifest",
    ".py",
    ".txt",
}


def _check_checkout_sources(files: dict[str, bytes], repository: Path) -> None:
    """Compare bundled tools with their checkout, ignoring text line-ending changes."""
    for name, bundled in files.items():
        suffix = Path(name).suffix
        if suffix == ".exe":
            continue
        checked_out = (repository / name).read_bytes()
        if suffix in CHECKOUT_TEXT_SUFFIXES:
            bundled = bundled.replace(b"\r\n", b"\n")
            checked_out = checked_out.replace(b"\r\n", b"\n")
        assert bundled == checked_out, name


def probe_windows_host(project: Path) -> None:
    loaded = Event()

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<!doctype html><title>Runmaker release probe</title>")
            loaded.set()

    class ProbeServer(HTTPServer):
        def handle_error(self, request, client_address):
            # WebView2 can close a preconnected socket when the test ends.
            if not isinstance(sys.exception(), ConnectionResetError):
                super().handle_error(request, client_address)

    with ProbeServer(("127.0.0.1", 0), Page) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        host = project / "tools/runscript_maken/desktop/Waterlagen.Runmaker.exe"
        environment = os.environ.copy()
        # Override the host's normal user profile only for this isolated probe.
        environment["WEBVIEW2_USER_DATA_FOLDER"] = str(
            project / (".webview2-probe-" + uuid.uuid4().hex)
        )
        process = subprocess.Popen(
            [str(host), f"http://127.0.0.1:{server.server_port}/"], env=environment
        )
        try:
            if not loaded.wait(30) or process.poll() is not None:
                raise RuntimeError(
                    f"Runmaker host failed to load its page (exit={process.poll()})"
                )
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=15)
            server.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--skip-native", action="store_true")
    parser.add_argument(
        "--skip-windows-host",
        action="store_true",
        help="Skip only WebView2 when the local sandbox prevents its user-data directory",
    )
    args = parser.parse_args()
    pixi = Path(shutil.which("pixi")).resolve()
    clean = _probe_environment(pixi)
    manifest = json.loads((args.asset_dir / "production-manifest.json").read_bytes())
    updater = (args.asset_dir / "code_bijwerken.py").read_bytes()
    assert hashlib.sha256(updater).hexdigest() == manifest["updater_sha256"]
    locks = []
    runmaker_files = None
    for product in ("wswo", "afwateringseenheden"):
        path = args.asset_dir / f"{product}-productie.zip"
        assert (
            hashlib.sha256(path.read_bytes()).hexdigest()
            == manifest["assets"][path.name]
        )
        project = (args.output_dir / product).resolve()
        with ZipFile(path) as archive:
            assert archive.read("tools/code_bijwerken.py") == updater
            launcher = archive.read("run-maken.sh")
            assert launcher.endswith(b"\n") and b"\r" not in launcher
            current_files = {
                name: archive.read(name)
                for name in archive.namelist()
                if name.startswith("tools/")
            }
            if runmaker_files is None:
                runmaker_files = current_files
            else:
                assert runmaker_files == current_files
            locks.append(archive.read("pixi.lock"))
            assert locks[-1] == (args.asset_dir / "pixi.lock").read_bytes()
            assert hashlib.sha256(locks[-1]).hexdigest() == manifest["lock_sha256"]
            _check_checkout_sources(current_files, REPOSITORY)
            archive.extractall(project)
        metadata = json.loads((project / "productiepakket.json").read_bytes())
        assert metadata["revision"] == manifest["revision"]
        assert metadata["product"] == product
        for name, digest in metadata["files"].items():
            assert hashlib.sha256((project / name).read_bytes()).hexdigest() == digest
        subprocess.run(
            [
                str(pixi),
                "install",
                "--locked",
                "--manifest-path",
                str(project / "pixi.toml"),
                "-e",
                product,
            ],
            env=clean,
            check=True,
        )
        command = [
            str(pixi),
            "run",
            "--locked",
            "--manifest-path",
            str(project / "pixi.toml"),
            "-e",
            product,
        ]
        subprocess.run([*command, "controleer"], env=clean, check=True)
        expected_versions = {"waterlagen": manifest["versions"]["waterlagen"]}
        package = "wswo-lagen" if product == "wswo" else "afwateringseenheden"
        expected_versions[package] = manifest["versions"][package]
        version_check = (
            "import json; from importlib.metadata import version; "
            f"expected = json.loads({json.dumps(json.dumps(expected_versions))}); "
            "actual = {name: version(name) for name in expected}; "
            "assert actual == expected, (actual, expected)"
        )
        subprocess.run(
            [*command, "python", "-I", "-c", version_check], env=clean, check=True
        )
        subprocess.run(
            [
                *command,
                "python",
                "-I",
                str(REPOSITORY / "tests/release_product_probe.py"),
                product,
                str(project),
            ],
            env=clean,
            check=True,
        )
        subprocess.run(
            [
                *command,
                "python",
                "-I",
                str(REPOSITORY / "tests/runmaker_product_probe.py"),
                str(project),
                product,
                *(["--skip-native"] if args.skip_native else []),
            ],
            env=clean,
            check=True,
        )
        wrapper = (
            ["cmd", "/d", "/c", "code_bijwerken.bat"]
            if sys.platform == "win32"
            else ["sh", "code_bijwerken.sh"]
        )
        subprocess.run([*wrapper, "--help"], cwd=project, env=clean, check=True)
        if (
            sys.platform == "win32"
            and not args.skip_native
            and not args.skip_windows_host
        ):
            probe_windows_host(project)
    assert locks[0] == locks[1]
    print(
        "Both production archives, shared lock, own environments and Runmaker verified"
    )


if __name__ == "__main__":
    main()
