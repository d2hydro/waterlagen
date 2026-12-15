"""Verify the Qt network guard using the standalone QGIS executable."""

import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from afwateringseenheden import qgis_project


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"loopback")


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    guard = root / "tools/offline_test_guard/pyqgis_guard.py"
    env = os.environ | {"QT_QPA_PLATFORM": "offscreen", "WATERLAGEN_OFFLINE_TESTS": "1"}
    with (
        TemporaryDirectory(prefix="waterlagen-qgis-") as directory,
        ThreadingHTTPServer(("127.0.0.1", 0), _Handler) as server,
    ):
        env["QGIS_CUSTOM_CONFIG_PATH"] = directory
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            script = f"""
from runpy import run_path
from qgis.core import QgsApplication, QgsNetworkAccessManager
from qgis.PyQt.QtNetwork import QNetworkRequest
from qgis.PyQt.QtCore import QUrl

app = QgsApplication([], False)
app.initQgis()
guard = run_path({str(guard)!r})["block_external_qgis_requests"]
try:
    with guard():
        local = QNetworkRequest(QUrl("http://127.0.0.1:{server.server_port}/"))
        reply = QgsNetworkAccessManager.blockingGet(local, forceRefresh=True)
        assert bytes(reply.content()) == b"loopback"
        target = QNetworkRequest(QUrl("http://192.0.2.1/"))
        QgsNetworkAccessManager.blockingGet(target, forceRefresh=True)
except RuntimeError as err:
    assert "Offline tests prohibit external QGIS requests: 192.0.2.1" in str(err), err
else:
    raise AssertionError("Native QGIS request was not blocked")
"""
            qgis_project._run_qgis(
                qgis_project._qgis_command(env), env, Path(directory), script.encode()
            )
        finally:
            server.shutdown()
            thread.join()
    print("Qt/QGIS reached loopback and blocked external HTTP.")


if __name__ == "__main__":
    main()
