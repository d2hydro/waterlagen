"""Serveer het lokale keuzevenster, alleen voor deze browsersessie."""

import json
import mimetypes
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from functools import cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .map_tiles import tile

ASSETS = Path(__file__).with_name("web")


def create_server(
    dispatch: Callable[[str, dict], dict],
    cache: Path | Callable[[], Path],
    *,
    entry: str = "index.html",
) -> ThreadingHTTPServer:
    """Bind uitsluitend localhost; ieder venster heeft een eigen geheime URL."""
    token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def authorized(self) -> bool:
            expected = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != expected:
                return False
            origin = self.headers.get("Origin")
            return origin in (None, "http://" + expected) and urlsplit(
                self.path
            ).path.startswith(f"/{token}/")

        def reply(
            self, content: bytes, mime: str, status: int = 200, *, cached: bool = False
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header(
                "Cache-Control", "private, max-age=86400" if cached else "no-store"
            )
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
            )
            try:
                self.end_headers()
                self.wfile.write(content)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def do_GET(self) -> None:
            if not self.authorized():
                self.send_error(403)
                return
            relative = urlsplit(self.path).path[len(token) + 2 :]
            report = re.fullmatch(r"reports/([0-9a-f]{32})/(html|json)", relative)
            if report:
                job, kind = report.groups()
                try:
                    content = dispatch(
                        "publication-report", {"job": job, "kind": kind}
                    )["text"]
                    mime = "text/html" if kind == "html" else "application/json"
                    self.reply(content.encode(), mime + "; charset=utf-8")
                except (KeyError, ValueError, OSError):
                    self.send_error(404, "Publicatierapport niet beschikbaar")
                return
            match = re.fullmatch(
                r"tiles/(streets|aerial|brt|grijs)/(\d{1,2})/(\d+)/(\d+)", relative
            )
            if match:
                try:
                    provider, level, x, y = match.groups()
                    folder = cache() if callable(cache) else cache
                    content, mime = tile(folder, provider, int(level), int(x), int(y))
                    self.reply(content, mime, cached=True)
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    # De kaart is inmiddels verschoven en de browser heeft de tegel geannuleerd.
                    return
                except Exception:
                    self.send_error(502, "Kaarttegel niet beschikbaar")
                return
            target = ASSETS / (relative or self.server.entry)
            if (
                not target.resolve().is_relative_to(ASSETS.resolve())
                or not target.is_file()
            ):
                self.send_error(404)
                return
            self.reply(
                target.read_bytes(),
                mimetypes.guess_type(target)[0] or "application/octet-stream",
            )

        def do_POST(self) -> None:
            if (
                not self.authorized()
                or self.headers.get("Content-Type") != "application/json"
            ):
                self.send_error(403)
                return
            relative = urlsplit(self.path).path[len(token) + 2 :]
            if not relative.startswith("api/"):
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 4_000_000:
                    raise ValueError("Ongeldige verzoekgrootte.")
                values = json.loads(self.rfile.read(length))
                if not isinstance(values, dict):
                    raise ValueError("Ongeldige formulierkeuzes.")
                action = relative[4:]
                self.server.last_seen = time.monotonic()
                if action == "heartbeat":
                    result = {}
                else:
                    self.server.active_requests += 1
                    try:
                        result = dispatch(action, values)
                    finally:
                        self.server.active_requests -= 1
                    self.server.last_seen = time.monotonic()
                self.reply(
                    json.dumps(result, allow_nan=False).encode(), "application/json"
                )
                if action == "bootstrap":
                    self.server.page_ready.set()
                if result.get("closing"):
                    self.server.closing = True
            except (ValueError, TypeError, KeyError, OSError) as error:
                self.reply(
                    json.dumps({"error": str(error)}).encode(), "application/json", 400
                )
            except Exception as error:
                self.reply(
                    json.dumps(
                        {"error": f"Opdracht niet uitgevoerd: {error}"}
                    ).encode(),
                    "application/json",
                    500,
                )

        def log_message(self, format: str, *args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.entry = entry
    server.daemon_threads = True
    server.url = f"http://127.0.0.1:{server.server_port}/{token}/"
    server.last_seen = time.monotonic()
    server.active_requests = 0
    server.closing = False
    server.page_ready = threading.Event()
    return server


def open_browser(project: Path, *, publication: bool = False) -> None:
    """Open dezelfde kaartindeling als het ontwerp, met echte lokale functies."""
    from waterlagen.datastore import DataStore
    from .browser_app import RunApplication
    from .native_dialogs import NativeDialogs, create_run_window

    root = create_run_window()
    root.withdraw()
    dialogs = NativeDialogs(root, project)
    application = RunApplication(project, dialogs)
    if publication:
        application.production_profile_selected = False

    @cache
    def tile_cache() -> Path:
        if not application.production_profile_selected:
            raise ValueError("Kies eerst een datastoreprofiel voor de kaart.")
        return DataStore().source_data_dir / "kaartachtergronden"

    server = create_server(
        application.dispatch,
        tile_cache,
    )
    announce_open = os.environ.get("PIXI_ENVIRONMENT_NAME") == "afwateringseenheden"
    if announce_open:
        server.entry = "drainage_design.html"
    elif publication:
        server.url += "#publicatie"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    if not announce_open:
        # De afzonderlijke pakketstarter herkent deze regel in zijn eigen log.
        print(f"Run maken: {server.url}", flush=True)

    desktop = None

    def open_standard_browser() -> None:
        if not webbrowser.open(server.url, new=1):
            raise RuntimeError("De browser kon niet worden geopend.")

    browser_error = None

    def check_closed() -> None:
        nonlocal desktop, browser_error, announce_open
        if announce_open and server.page_ready.is_set():
            announce_open = False
            print("De Runmaker is geopend. Laat dit venster open.", flush=True)
        if server.closing:
            root.quit()
            return
        if desktop is not None:
            code = desktop.poll()
            if code == 0:
                root.quit()
                return
            if code is not None:
                desktop = None
                try:
                    open_standard_browser()
                except (RuntimeError, OSError) as error:
                    browser_error = error
                    root.quit()
                    return
                server.last_seen = time.monotonic()
        elif not server.active_requests and time.monotonic() - server.last_seen > 120:
            root.quit()
            return
        root.after(1000, check_closed)

    close_identity = None
    try:
        if announce_open and sys.platform == "win32":
            from afwateringseenheden.windows_file_use import register_runmaker

            close_identity = register_runmaker()
        if sys.platform == "win32":
            # Pixi starts hidden; open the Windows Runmaker maximized.
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = 3  # SW_SHOWMAXIMIZED
            try:
                desktop = subprocess.Popen(
                    [
                        Path(__file__).with_name("desktop") / "Waterlagen.Runmaker.exe",
                        server.url,
                    ],
                    startupinfo=startup,
                )
            except OSError:
                open_standard_browser()
        else:
            open_standard_browser()
        root.after(1000, check_closed)
        root.mainloop()
        if browser_error is not None:
            raise browser_error
    finally:
        if desktop is not None and desktop.poll() is None:
            desktop.terminate()
            desktop.wait()

        server.shutdown()
        server.server_close()
        if close_identity is not None:
            close_identity()
        root.destroy()
