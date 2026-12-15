"""Apply the offline test policy inside a standalone PyQGIS process."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from runpy import run_path

from qgis.core import QgsNetworkAccessManager
from qgis.PyQt.QtCore import QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest


@contextmanager
def block_external_qgis_requests() -> Iterator[None]:
    """Fail on external QGIS requests without reaching their original host."""
    python_guard = run_path(str(Path(__file__).with_name("sitecustomize.py")))
    is_loopback = python_guard["_is_loopback"]
    blocked_hosts: set[str] = set()

    def block(request: QNetworkRequest) -> None:
        host = request.url().host()
        if host and not is_loopback(host):
            blocked_hosts.add(host)
            # Do not raise from a callback made by C++.
            request.setUrl(QUrl("file:///nonexistent-waterlagen-offline-request"))

    preprocessor = QgsNetworkAccessManager.setRequestPreprocessor(block)
    try:
        yield
    finally:
        QgsNetworkAccessManager.removeRequestPreprocessor(preprocessor)
        if blocked_hosts:
            hosts = ", ".join(sorted(blocked_hosts))
            raise RuntimeError(
                f"Offline tests prohibit external QGIS requests: {hosts}"
            )
