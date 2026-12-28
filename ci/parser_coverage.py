"""How much of the parsers and validators the tests reach, lines and branches together.

    python -m ci.parser_coverage             fails below a floor of ci/numbers.json
    python -m ci.parser_coverage --raise     put the floors where the tests are now

    --all-tests    also the modules in LEFT_OUT
    --missing      the lines and branches that no test reaches

A floor never goes down with --raise. It is the measured percentage, rounded down.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

from ci.numbers import read, write
from ci.run_tests import ROOT, WORKERS, Part, compare, list_tests, run_part, split

# Slow, or about something else. With them the numbers are the same.
LEFT_OUT = tuple(
    f"tests.test_{name}." for name in "background ci_guards containers judge task_evals".split()
)
FILES = (
    "agent/persistence.py",
    "agent/plan.py",
    "client/llm_client.py",
    "client/response.py",
    "client/stop.py",
    "config/loader.py",
    "safety/commands.py",
    "tools/base.py",
    "tools/check_case.py",
    "utils/lenient.py",
    "workspace/match.py",
)


def measure(parts: list[Part], workers: int) -> tuple[dict[str, Any], list[str]]:
    """The report of coverage.py by file, and the tests that failed."""
    with tempfile.TemporaryDirectory(prefix="coverage-") as folder:
        data = Path(folder) / "data"
        before = ["-m", "coverage", "run", "--parallel-mode", f"--data-file={data}",
                  f"--include={','.join(FILES)}"]
        with ThreadPoolExecutor(workers) as pool:
            done = list(pool.map(lambda part: run_part(part, ROOT, before=before), parts))
        wrong = [f"{test}: {p.outcomes[test]}" for p in done for test in p.failed]
        wrong += [f"{p.name}: {problem}" for p in done for problem in p.problems]
        wrong += compare([test for part in parts for test in part.wanted], done)
        # A failed test may reach less, so the floors stay strict. Whether tests pass is
        # the question of another job.
        for line in wrong:
            print(f"NOTE {line}")

        report = Path(folder) / "report.json"
        _coverage(["combine", "-q", f"--data-file={data}"])
        _coverage(["json", "-q", f"--data-file={data}", "-o", str(report)])
        files = json.loads(report.read_text("utf-8"))["files"]
    return {name.replace("\\", "/"): found for name, found in files.items()}, wrong


def _coverage(arguments: Sequence[str]) -> None:
    subprocess.run([sys.executable, "-m", "coverage", *arguments], cwd=ROOT, check=True)


def get_percent(found: dict[str, Any]) -> dict[str, float]:
    """A file that no test even imports is missing in the report: that is 0."""
    return {
        file: found[file]["summary"]["percent_covered"] if file in found else 0.0
        for file in FILES
    }


def check(percent: dict[str, float], floors: dict[str, int]) -> tuple[bool, list[str]]:
    good, lines, may_rise = True, [], False
    for file, reached in percent.items():
        note = ""
        if file not in floors:
            good, note = False, "NO FLOOR, set it with --raise"
        elif reached < floors[file]:
            good, note = False, "TOO LOW"
        elif math.floor(reached) > floors[file]:
            may_rise, note = True, "may rise"
        lines.append(f"{file:24} {reached:6.2f} %  floor {floors.get(file, '-'):>3}  {note}")
    if may_rise:
        lines.append("Keep the progress: python -m ci.parser_coverage --raise")
    return good, lines


def raise_floors(percent: dict[str, float], floors: dict[str, int]) -> dict[str, int]:
    return {file: max(math.floor(n), floors.get(file, 0)) for file, n in percent.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description="See the top of this file.")
    parser.add_argument("--raise", action="store_true", dest="up")
    parser.add_argument("--all-tests", action="store_true")
    parser.add_argument("--missing", action="store_true")
    parser.add_argument("--workers", type=int, default=WORKERS)
    options = parser.parse_args()
    tests = list_tests(ROOT)
    if not options.all_tests:
        tests = [test for test in tests if not test.startswith(LEFT_OUT)]
    found, wrong = measure(split(tests), options.workers)
    percent = get_percent(found)
    floors = read("coverage") or {}
    if options.up:
        floors = raise_floors(percent, floors)
        write("coverage", floors)
        if wrong:
            print("Tests failed, so the new floors may be lower than they could be.")
    good, lines = check(percent, floors)
    print("\n".join(lines))
    if options.missing:
        for file in FILES:
            missing = found.get(file, {})
            print(f"{file}: lines {missing.get('missing_lines')}, "
                  f"branches {missing.get('missing_branches')}")
    sys.exit(0 if good else 1)


if __name__ == "__main__":
    main()
