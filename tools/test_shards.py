"""Plan pytest shards from wall times per file and verify their JUnit results."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from xml.etree import ElementTree

ESTIMATED_SECONDS_PER_TEST = 0.1
NODE_ID_PROPERTY = "waterlagen_nodeid"


def shard_assignments(
    node_ids: list[str], timings: dict[str, list[float]], count: int
) -> list[list[str]]:
    """Balance timed files by descending duration, preserving pytest collection order."""
    files = defaultdict(list)
    for node_id in node_ids:
        path = node_id.split("::", 1)[0]
        files[path].append(node_id)

    durations = {}
    for path, tests in files.items():
        seconds, measured_count = timings.get(path, (0.0, 0))
        new_count = max(0, len(tests) - measured_count)
        durations[path] = max(seconds, ESTIMATED_SECONDS_PER_TEST)
        durations[path] += new_count * ESTIMATED_SECONDS_PER_TEST

    totals = [0.0] * count
    shard_by_file = {}
    for path in sorted(files, key=lambda path: (-durations[path], path)):
        index = min(range(count), key=totals.__getitem__)
        shard_by_file[path] = index
        totals[index] += durations[path]

    assignments: list[list[str]] = [[] for _ in range(count)]
    for node_id in node_ids:
        path = node_id.split("::", 1)[0]
        assignments[shard_by_file[path]].append(node_id)
    return assignments


def save_timings(junit_paths: list[Path], destination: Path) -> None:
    """Summarize JUnit test durations by file, including historical reports."""
    totals: dict[str, float] = defaultdict(float)
    counts: Counter[str] = Counter()
    for junit in junit_paths:
        for case in ElementTree.parse(junit).iter("testcase"):
            node = case.find(f"./properties/property[@name='{NODE_ID_PROPERTY}']")
            if node is None:
                # The reference suite predates the node-ID property and lives in tests/.
                module = ".".join(case.attrib["classname"].split(".")[:2])
                file = module.replace(".", "/") + ".py"
            else:
                file = node.attrib["value"].split("::", 1)[0]
            totals[file] += float(case.attrib["time"])
            counts[file] += 1
    timings = {path: [round(totals[path], 3), counts[path]] for path in sorted(totals)}
    lines = [
        f"  {json.dumps(path)}: {json.dumps(value)}" for path, value in timings.items()
    ]
    destination.write_text("{\n" + ",\n".join(lines) + "\n}\n", encoding="utf-8")


def verify_results(
    results: Path, coverage: Path, configuration: str, count: int
) -> None:
    """Require one coverage file and exactly the assigned tests from each shard."""
    expected = None
    all_executed: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    for index in range(count):
        name = f"{configuration}-shard-{index}"
        shard_dir = results / f"test-results-{name}"
        coverage_file = coverage / f"coverage-{name}" / f".coverage.{index}"
        if not coverage_file.is_file() or coverage_file.stat().st_size == 0:
            raise ValueError(f"Missing coverage data for {name}")

        selection = json.loads(
            (shard_dir / "selection.json").read_text(encoding="utf-8")
        )
        collection = selection["collection"]
        if expected is None:
            expected = Counter(collection)
            if any(total != 1 for total in expected.values()):
                raise ValueError("Duplicate node IDs in the offline test collection")
        elif expected != Counter(collection):
            raise ValueError(f"Offline test collection differs for {name}")

        executed: Counter[str] = Counter()
        for case in ElementTree.parse(shard_dir / "pytest.xml").iter("testcase"):
            node = case.find(f"./properties/property[@name='{NODE_ID_PROPERTY}']")
            if node is None:
                raise ValueError(f"Missing pytest node ID in {name}: {case.attrib}")
            executed[node.attrib["value"]] += 1
            if case.find("failure") is not None or case.find("error") is not None:
                raise ValueError(f"Failed test in {name}: {node.attrib['value']}")
            outcomes["skipped" if case.find("skipped") is not None else "passed"] += 1
        if executed != Counter(selection["selected"]):
            raise ValueError(f"JUnit results differ from the selected tests for {name}")
        all_executed.update(executed)

    if all_executed != expected:
        raise ValueError("Shards did not run the offline collection exactly once")
    print(
        f"Verified {outcomes['passed']} passed, {outcomes['skipped']} skipped across {count} shards."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    timings = commands.add_parser("timings")
    timings.add_argument("destination", type=Path)
    timings.add_argument("junit", nargs="+", type=Path)
    verify = commands.add_parser("verify")
    verify.add_argument("results", type=Path)
    verify.add_argument("coverage", type=Path)
    verify.add_argument("configuration")
    verify.add_argument("count", type=int)
    args = parser.parse_args()
    if args.command == "timings":
        save_timings(args.junit, args.destination)
    else:
        verify_results(args.results, args.coverage, args.configuration, args.count)


if __name__ == "__main__":
    main()
