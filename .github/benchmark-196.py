import subprocess
import sys
import time
from pathlib import Path


def tree_rss(root_pid: int) -> int:
    processes = {}
    total = 0
    table = subprocess.check_output(["ps", "-eo", "pid=,ppid=,rss="], text=True)
    for row in table.splitlines():
        pid, parent_pid, rss = map(int, row.split())
        processes.setdefault(parent_pid, []).append((pid, rss))
        if pid == root_pid:
            total = rss
    descendants = [root_pid]
    while descendants:
        for pid, rss in processes.get(descendants.pop(), []):
            total += rss
            descendants.append(pid)
    return total


with subprocess.Popen(sys.argv[1:]) as command:
    started = time.monotonic()
    peak = 0
    while command.poll() is None:
        peak = max(peak, tree_rss(command.pid))
        time.sleep(0.5)
    result = (
        f"Wall-clock: {time.monotonic() - started:.1f} s\n"
        f"Peak simultaneous summed descendant RSS: {peak / 1024:.1f} MiB\n"
        f"Sampling interval: 0.5 s (shared pages may be counted multiple times)\n"
        f"Exit status: {command.returncode}\n"
    )
    print(result, end="")
    Path("test-results/process-tree-memory.txt").write_text(result)
    sys.exit(command.returncode)
