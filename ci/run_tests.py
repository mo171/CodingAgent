"""All tests, split over several processes. The same tests as `python -m unittest`.

    python -m ci.run_tests                 every test once, slow ones on their own
    python -m ci.run_tests --shuffle 17    one process, random order. 17 repeats it
    python -m ci.run_tests --times 5       again and again: names the unstable tests

    --workers N    processes at the same time, else one less than there are processors
    --only a,b     only these modules, classes or tests, for example tests.test_run
    --no-skip      a skipped test is a failure: here everything it needs is there

The list of tests comes from the loader that `python -m unittest` uses. Every process
writes down each test when it starts and when it ends. A test that is on the list and did
not run exactly once is a failure, whatever else was fine.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import io
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import time
from typing import Any
import unittest

ROOT = Path(__file__).resolve().parent.parent
SUMMARY = ROOT / "evals" / "results" / "unit-tests.json"  # for evals/scorecard.py
# They mostly wait. So each of their tests is a process of its own.
SLOW = {"test_background", "test_containers", "test_final_check", "test_judge", "test_task_evals"}
# A part of several tests that takes longer holds up all others: its module is SLOW too.
LONG_SEC = 60
PART_SEC = 20 * 60
# Many tests start processes of their own and expect them within a second or so.
WORKERS = max(2, (os.cpu_count() or 2) - 1)
GOOD = ("ok", "skipped")


@dataclass
class Part:
    """What one process has done. `ran` has one entry per start of a test."""

    name: str
    wanted: list[str]
    ran: list[str] = field(default_factory=list)
    outcomes: dict[str, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)  # not of a single test
    output: str = ""
    seconds: float = 0

    @property
    def failed(self) -> list[str]:
        return [test for test, how in self.outcomes.items() if not how.startswith(GOOD)]


# ── Inside the process of a part ──────────────────────────────────────────


class Recorder(unittest.TextTestResult):
    """Writes at once, so that a process that dies has still said where it was."""

    record: Path

    def write(self, *entry: str) -> None:
        with open(self.record, "a", encoding="utf-8") as file:
            file.write(json.dumps(entry) + "\n")

    def startTest(self, test):
        self.write("start", test.id())
        super().startTest(test)

    def addSuccess(self, test):
        self.write("end", test.id(), "ok")
        super().addSuccess(test)

    def addFailure(self, test, err):
        self.write("end", test.id(), "failed")
        super().addFailure(test, err)

    def addError(self, test, err):
        # setUpClass has no test. Its tests never start, which is noticed as well.
        kind = "end" if isinstance(test, unittest.TestCase) else "problem"
        self.write(kind, test.id(), "error")
        super().addError(test, err)

    def addSkip(self, test, reason):
        self.write("end", test.id(), f"skipped: {reason}")
        super().addSkip(test, reason)

    def addSubTest(self, test, subtest, err):
        if err is not None:
            self.write("end", test.id(), "failed")
        super().addSubTest(test, subtest, err)

    def addExpectedFailure(self, test, err):
        self.write("end", test.id(), "ok")
        super().addExpectedFailure(test, err)

    def addUnexpectedSuccess(self, test):
        self.write("end", test.id(), "unexpected success")
        super().addUnexpectedSuccess(test)


def run_here(tests: list[str], record: Path) -> bool:
    suite = unittest.defaultTestLoader.loadTestsFromNames(tests)
    Recorder.record = record.resolve()  # a test may change the current folder
    result: Any = Recorder
    return unittest.TextTestRunner(resultclass=result).run(suite).wasSuccessful()


# ── Outside ───────────────────────────────────────────────────────────────


def _walk(suite: unittest.TestSuite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _walk(item)
        else:
            yield item


def list_tests(root: Path) -> list[str]:
    """In a process of its own, because loading the tests changes the environment."""
    done = subprocess.run(
        [sys.executable, "-m", "ci.run_tests", "--list", str(root)],
        cwd=root,
        env=_get_env(root),
        check=False,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if done.returncode:
        raise SystemExit(f"The tests cannot be loaded.\n{done.stdout}{done.stderr}")
    return json.loads(done.stdout.splitlines()[-1])


def _print_tests(root: str) -> None:
    loader = unittest.TestLoader()
    tests = [test.id() for test in _walk(loader.discover(root))]
    if loader.errors:
        raise SystemExit("\n".join(map(str, loader.errors)))
    print(json.dumps(tests))


def split(tests: list[str]) -> list[Part]:
    """One part per module, and one per test of the slow modules. The longest first."""
    parts: dict[str, Part] = {}
    for test in tests:
        module = test.rsplit(".", 2)[0]
        name = test if module.rpartition(".")[2] in SLOW else module
        parts.setdefault(name, Part(name, [])).wanted.append(test)
    alone = [part for part in parts.values() if part.name == part.wanted[0]]
    others = [part for part in parts.values() if part.name != part.wanted[0]]
    return alone + sorted(others, key=lambda part: -len(part.wanted))


def _get_env(root: Path) -> dict[str, str]:
    """The same as for `python -m unittest`, or a test could pass only here."""
    if root == ROOT:
        return dict(os.environ)
    path = os.pathsep.join(filter(None, [str(ROOT), os.environ.get("PYTHONPATH")]))
    return os.environ | {"PYTHONPATH": path}


def run_part(
    part: Part, root: Path, seconds: int = PART_SEC, before: Sequence[str] = ()
) -> Part:
    """`before` are arguments for Python, for example to measure the coverage."""
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="part-", ignore_cleanup_errors=True) as top:
        record, order, printed = (Path(top) / n for n in ("record", "order", "printed"))
        record.touch()
        order.write_text(json.dumps(part.wanted), encoding="utf-8")
        part_of = ["-m", "ci.run_tests", "--part", str(order), str(record)]
        command = [sys.executable, *before, *part_of]
        # A file and no pipe: a process that a test left behind would keep a pipe open.
        with open(printed, "wb") as output:
            try:
                code: int | None = subprocess.run(
                    command,
                    cwd=root,
                    env=_get_env(root),
                    check=False,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    timeout=seconds,
                ).returncode
            except subprocess.TimeoutExpired:
                code = None
        part.output = printed.read_text("utf-8", errors="replace")
        entries = [json.loads(line) for line in record.read_text("utf-8").splitlines()]
    part.seconds = time.monotonic() - started

    for kind, test, *how in entries:
        if kind == "start":
            part.ran.append(test)
            part.outcomes[test] = "did not end"
        elif kind == "problem":
            part.problems.append(test)
        elif part.outcomes.get(test) in (None, "did not end") or how[0] != "ok":
            part.outcomes[test] = how[0]
    if code is None:
        part.problems.append(f"stopped after {seconds} seconds")
    elif code and not part.failed and not part.problems:
        part.problems.append(f"the process ended with code {code}")
    return part


def compare(wanted: list[str], parts: list[Part]) -> list[str]:
    """Every test on the list has to run exactly once, and nothing else."""
    expected, ran = Counter(wanted), Counter(test for part in parts for test in part.ran)
    return [
        f"{test}: ran {ran[test]} times, not {expected[test]}"
        for test in sorted(expected | ran)
        if ran[test] != expected[test]
    ]


def run_all(
    tests: list[str],
    parts: list[Part],
    root: Path,
    workers: int,
    may_skip: bool = True,
    summary: Path | None = None,
) -> bool:
    started = time.monotonic()
    done = []
    with ThreadPoolExecutor(workers) as pool:
        for job in as_completed([pool.submit(run_part, part, root) for part in parts]):
            part = job.result()
            done.append(part)
            if part.failed or part.problems:
                print(f"\n--- {part.name}\n{part.output[-20_000:]}", flush=True)

    lost = compare(tests, done)
    failed = [f"{test}: {p.outcomes[test]}" for p in done for test in p.failed]
    failed += [f"{part.name}: {problem}" for part in done for problem in part.problems]
    skipped = Counter(
        how for p in done for how in p.outcomes.values() if how.startswith("skipped")
    )
    for reason, count in sorted(skipped.items()):
        print(f"{count} {reason}")
    for line in failed:
        print(f"FAILED {line}")
    for line in lost:
        print(f"NOT AS LISTED {line}")
    for part in sorted(done, key=lambda part: -part.seconds)[:5]:
        print(f"{part.seconds:5.0f} s {part.name}")
        if part.seconds > LONG_SEC and len(part.wanted) > 1 and len(parts) > 1:
            print(f"        slow: add the module to SLOW in {Path(__file__).name}")
    ran = sum(len(part.ran) for part in done)
    if summary:
        found = {"ran": ran, "bad": len(failed) + len(lost), "skipped": sum(skipped.values())}
        summary.parent.mkdir(parents=True, exist_ok=True)
        summary.write_text(json.dumps(found), encoding="utf-8")
    print(
        f"{ran} of {len(tests)} tests in {len(parts)} parts, {len(failed)} failed, "
        f"{sum(skipped.values())} skipped, {time.monotonic() - started:.0f} s"
    )
    return bool(tests) and not failed and not lost and (may_skip or not skipped)


def shuffle(tests: list[str], seed: int, root: Path) -> bool:
    order = sorted(tests)
    random.Random(seed).shuffle(order)
    print(f"Order {seed}. Repeat it with: python -m ci.run_tests --shuffle {seed}", flush=True)
    whole = Part("all tests, shuffled", order)
    if run_all(tests, [whole], root, 1):
        return True
    for test in whole.failed:
        alone = run_part(Part(test, [test]), root)
        how = "fails alone as well" if alone.failed else "passes alone: it depends on the order or on the load"
        print(f"{test}: {how}")
    return False


def repeat(tests: list[str], times: int, root: Path, workers: int) -> bool:
    good, failures = 0, Counter[str]()
    for number in range(1, times + 1):
        print(f"\n=== {number} of {times}", flush=True)
        parts = split(tests)
        good += run_all(tests, parts, root, workers)
        failures.update(test for part in parts for test in part.failed)
        failures.update(f"{p.name} (as a whole)" for p in parts if p.problems)
    print(f"\n{good} of {times} runs were good.")
    for name, count in failures.most_common():
        kind = "ALWAYS FAILS" if count == times else "UNSTABLE"
        print(f"{kind} {name}: failed in {count} of {times} runs")
    return good == times


def main() -> None:
    parser = argparse.ArgumentParser(description="See the top of this file.")
    parser.add_argument("--workers", type=int, default=WORKERS)
    parser.add_argument("--only")
    parser.add_argument("--no-skip", action="store_true")
    parser.add_argument("--shuffle", type=int, metavar="SEED")
    parser.add_argument("--times", type=int, default=1)
    parser.add_argument("--part", nargs=2, help=argparse.SUPPRESS)
    parser.add_argument("--list", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.list:
        return _print_tests(options.list)
    if options.part:
        order, record = map(Path, options.part)
        sys.exit(0 if run_here(json.loads(order.read_text("utf-8")), record) else 1)

    if isinstance(sys.stdout, io.TextIOWrapper):
        # What a failed test printed must not end the report on Windows.
        sys.stdout.reconfigure(errors="replace")
    tests = list_tests(ROOT)
    if options.only:
        names = options.only.split(",")
        tests = [t for t in tests if any(f"{t}.".startswith(f"{n}.") for n in names)]
    if options.shuffle is not None:
        good = shuffle(tests, options.shuffle, ROOT)
    elif options.times > 1:
        good = repeat(tests, options.times, ROOT, options.workers)
    else:
        summary = None if options.only else SUMMARY
        good = run_all(tests, split(tests), ROOT, options.workers, not options.no_skip, summary)
    sys.exit(0 if good else 1)


if __name__ == "__main__":
    main()
