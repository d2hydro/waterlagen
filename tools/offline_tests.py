"""Run pytest with coverage and block external Python connections in its process tree."""

import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    guard_dir = Path(__file__).resolve().with_name("offline_test_guard")
    env = os.environ.copy()
    env["WATERLAGEN_OFFLINE_TESTS"] = "1"
    pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(guard_dir)
    if pythonpath:
        env["PYTHONPATH"] += os.pathsep + pythonpath

    # GDAL's HTTP drivers use libcurl directly. PROJ has its own network switch.
    loopback_hosts = "localhost,127.0.0.1,127.0.0.0/8,::1"
    env.update(
        GDAL_HTTP_PROXY="127.0.0.1:1",
        GDAL_HTTPS_PROXY="127.0.0.1:1",
        NO_PROXY=loopback_hosts,
        no_proxy=loopback_hosts,
        PROJ_NETWORK="OFF",
    )

    options = sys.argv[1:]
    if not any(option.startswith("--cov-report") for option in options):
        options = ["--cov-report=term-missing", *options]
    return subprocess.call(
        [
            sys.executable,
            "-m",
            "pytest",
            "-n",
            env.get("PYTEST_WORKERS", "auto"),
            "--cov",
            "--strict-markers",
            *options,
            "-m",
            "not online",
        ],
        env=env,
    )


if __name__ == "__main__":
    sys.exit(main())
