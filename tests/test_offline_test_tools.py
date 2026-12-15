"""Check offline test isolation and runner-shard accounting."""

import json
import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

import pytest

from tools.test_shards import NODE_ID_PROPERTY, shard_assignments, verify_results

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "tools" / "offline_test_guard"
DENIED = "Offline tests prohibit external networking"


def test_shards_use_timings_and_keep_new_tests():
    nodes = ["a.py::a", "b.py::b", "c.py::c", "a.py::new", "new.py::test"]
    known = {"a.py": [10, 1], "b.py": [7, 1], "c.py": [2, 1]}
    assignment = shard_assignments(nodes, known, 2)
    assert assignment == [
        ["a.py::a", "a.py::new"],
        ["b.py::b", "c.py::c", "new.py::test"],
    ]
    reversed_assignment = shard_assignments(nodes[::-1], known, 2)
    assert [set(shard) for shard in reversed_assignment] == [
        set(shard) for shard in assignment
    ]


def test_verify_requires_coverage_and_one_result_per_offline_node(tmp_path):
    coverage = tmp_path / "coverage"
    results = tmp_path / "results"
    node_ids = ["test_collect.py::one", "test_collect.py::two"]
    for count in (1, 2):
        nodes = node_ids[:count]
        for index, node in enumerate(nodes):
            coverage_dir = coverage / f"coverage-check-shard-{index}"
            coverage_dir.mkdir(parents=True, exist_ok=True)
            (coverage_dir / f".coverage.{index}").write_bytes(b"coverage data")
            report = results / f"test-results-check-shard-{index}"
            report.mkdir(parents=True, exist_ok=True)
            (report / "selection.json").write_text(
                json.dumps({"collection": nodes, "selected": [node]}), encoding="utf-8"
            )
            (report / "pytest.xml").write_text(_junit_case(node), encoding="utf-8")
        verify_results(results, coverage, "check", count)

    junit = results / "test-results-check-shard-1" / "pytest.xml"
    junit.write_text(_junit_case(nodes[0]), encoding="utf-8")
    with pytest.raises(ValueError, match="differ from the selected tests"):
        verify_results(results, coverage, "check", 2)

    manifest = junit.with_name("selection.json")
    manifest.write_text(
        json.dumps({"collection": nodes, "selected": [nodes[0]]}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="exactly once"):
        verify_results(results, coverage, "check", 2)

    junit.write_text(
        _junit_case(nodes[0], '<failure message="test failure"/>'), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="Failed test"):
        verify_results(results, coverage, "check", 2)

    (coverage / "coverage-check-shard-1" / ".coverage.1").unlink()
    with pytest.raises(ValueError, match="Missing coverage data"):
        verify_results(results, coverage, "check", 2)


def _junit_case(node, outcome=""):
    return (
        f'<testsuite><testcase><properties><property name="{NODE_ID_PROPERTY}" '
        f'value="{node}"/></properties>{outcome}</testcase></testsuite>'
    )


def test_python_child_denies_dns_tcp_and_udp_and_keeps_mocks():
    path = os.environ.get("PYTHONPATH", "")
    env = os.environ | {
        "WATERLAGEN_OFFLINE_TESTS": "1",
        "PYTHONPATH": f"{GUARD}{os.pathsep}{path}",
    }
    script = f"""
import socket
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

def blocked(request):
    try:
        request()
    except RuntimeError as err:
        assert {DENIED!r} in str(err), err
    else:
        raise AssertionError("Unexpected network access")

blocked(lambda: socket.getaddrinfo("offline-probe.invalid", 80))
with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
    blocked(lambda: tcp.connect(("192.0.2.1", 80)))
    blocked(lambda: tcp.connect(("offline-probe.invalid", 80)))
    blocked(lambda: udp.sendto(b"offline", ("192.0.2.1", 53)))
    blocked(lambda: udp.sendto(b"offline", ("offline-probe.invalid", 53)))
opener = build_opener(ProxyHandler({{}}))
blocked(lambda: opener.open("https://offline-probe.invalid/", timeout=1))
with patch.object(opener, "open", return_value="mocked"):
    assert opener.open("https://offline-probe.invalid/") == "mocked"
"""
    child = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert child.returncode == 0, child.stderr


def test_local_http_remains_available():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"offline")

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.start()
        try:
            opener = build_opener(ProxyHandler({}))
            with opener.open(
                f"http://localhost:{server.server_port}/", timeout=5
            ) as response:
                assert response.read() == b"offline"
        finally:
            server.shutdown()
            server_thread.join()


def test_guard_checks_the_pytest_worker():
    if os.environ.get("WATERLAGEN_OFFLINE_TESTS") != "1":
        pytest.skip("This check requires the offline test task")
    with pytest.raises(RuntimeError, match=DENIED):
        socket.getaddrinfo("offline-probe.invalid", 80)

    opener = build_opener(ProxyHandler({}))
    with patch.object(opener, "open", return_value="mocked"):
        assert opener.open("https://offline-probe.invalid/") == "mocked"


def test_gdal_proxy_rejects_external_http():
    if os.environ.get("WATERLAGEN_OFFLINE_TESTS") != "1":
        pytest.skip("This check requires the offline test task")
    from osgeo import gdal

    for protocol in ("http", "https"):
        with (
            gdal.ExceptionMgr(),
            pytest.raises(
                RuntimeError,
                match=r"(?:over proxy 127\.0\.0\.1|127\.0\.0\.1(?::1\b|.*port 1\b))",
            ),
        ):
            gdal.Open(f"/vsicurl/{protocol}://192.0.2.1/offline.tif")


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2"])
def test_gdal_can_read_from_loopback(host: str) -> None:
    if os.environ.get("WATERLAGEN_OFFLINE_TESTS") != "1":
        pytest.skip("This check requires the offline test task")
    from osgeo import gdal

    memory_path = "/vsimem/waterlagen-test-loopback.tif"
    with gdal.ExceptionMgr():
        dataset = gdal.GetDriverByName("GTiff").Create(memory_path, 2, 2, 1)
        dataset.Close()
        content = bytes(gdal.VSIGetMemFileBuffer_unsafe(memory_path))
        gdal.Unlink(memory_path)

    class RasterHandler(BaseHTTPRequestHandler):
        def _send_metadata(self) -> bool:
            if self.path != "/local.tif":
                self.send_error(404)
                return False
            self.send_response(200)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            return True

        def do_HEAD(self) -> None:
            self._send_metadata()

        def do_GET(self) -> None:
            if self._send_metadata():
                self.wfile.write(content)

        def log_message(self, *_: object) -> None:
            pass

    with ThreadingHTTPServer((host, 0), RasterHandler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            url = f"/vsicurl/http://{host}:{server.server_port}/local.tif"
            with gdal.ExceptionMgr(), gdal.config_option("GDAL_HTTP_TIMEOUT", "2"):
                loaded = gdal.Open(url)
            assert loaded.RasterXSize == 2
        finally:
            server.shutdown()
            thread.join()
