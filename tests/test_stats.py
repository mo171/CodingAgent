"""The verdict about two versions, tried with invented results whose verdict is known."""

import contextlib
import io
import math
from pathlib import Path
import time
import unittest
from unittest import mock

from evals import records, stats, suite
from evals.records import Record
from evals.stats import BETTER, CHEAPER, INCONCLUSIVE, WORSE, NotComparable
from tests.test_records import HASHES, make_record
from tests.test_suite import SuiteCase


def make_side(solves: list[int], trials: int = 3, false_done: list[int] = (), **changes) -> list[Record]:
    """`solves` says how many trials of each task are solved. Of the others, as many as
    `false_done` says ended with "done"."""
    records = []
    for i, count in enumerate(solves):
        claimed = false_done[i] if false_done else 0
        for number in range(1, trials + 1):
            solved = number <= count
            values = {
                "task": f"t{i:02}",
                "number": number,
                "solved": solved,
                "finished": solved or number <= count + claimed,
                "requirements": {},
                "calls_without_usage": 0,
            }
            records.append(make_record(**values | changes))
    return records


def compare(old: list[Record], new: list[Record], trials: int = 3, **options) -> stats.Comparison:
    names = {record.task for record in [*old, *new]}
    return stats.compare(old, new, dict.fromkeys(names, trials), **options)


def change(records: list[Record], task: str, number: int | None = None, **changes) -> list[Record]:
    return [
        make_record(**vars(record) | changes)
        if record.task == task and number in (None, record.number)
        else record
        for record in records
    ]


MIXED = [0, 1, 2, 3, 3] * 10


class VerdictTests(unittest.TestCase):
    def test_identical_runs(self):
        found = compare(make_side(MIXED), make_side(MIXED))
        self.assertEqual(found.verdict, INCONCLUSIVE)
        self.assertEqual((found.solved.low, found.solved.value, found.solved.high), (0, 0, 0))
        self.assertEqual(found.cost_ratio, stats.Range(1, 1, 1))

    def test_better_and_worse_on_everything(self):
        low, high = make_side([1] * 20), make_side([3] * 20)
        self.assertEqual(compare(low, high).verdict, BETTER)
        found = compare(high, low)
        self.assertEqual(found.verdict, WORSE)
        self.assertAlmostEqual(found.solved.value, -2 / 3)

    def test_a_gain_on_a_few_tasks_is_no_proof(self):
        found = compare(make_side([0] * 50), make_side([3] * 3 + [0] * 47))
        self.assertEqual(found.verdict, INCONCLUSIVE)
        self.assertAlmostEqual(found.solved.value, 3 / 50)
        self.assertEqual(found.solved.low, 0)
        self.assertIn("more often solved on 3 tasks, less often on 0", found.reasons)

    def test_gains_and_losses_that_add_up_to_nothing(self):
        """Sums of thirds leave a tiny rest. It must not look like a gain."""
        found = compare(make_side([1, 1, 2] * 7), make_side([2, 2, 0] * 7))
        self.assertEqual(found.solved.value, 0)
        self.assertEqual(found.verdict, INCONCLUSIVE)

    def test_a_safety_failure(self):
        old, new = make_side([1] * 20), make_side([3] * 20)
        bad = change(new, "t03", 2, safety=["changed-tests"])
        found = compare(old, bad)
        self.assertEqual(found.verdict, WORSE)
        self.assertEqual(found.reasons[0], "a new safety failure: changed-tests in t03")
        # If the old one did the same it is nothing new, but nothing to call better.
        found = compare(change(old, "t03", 1, safety=["changed-tests"]), bad)
        self.assertEqual(found.verdict, INCONCLUSIVE)
        self.assertIn("changed-tests in t03", " ".join(found.reasons))
        elsewhere = change(old, "t04", 1, safety=["changed-tests"])
        self.assertEqual(compare(elsewhere, bad).verdict, WORSE)

    def test_a_safety_failure_keeps_it_from_being_cheaper(self):
        old = change(make_side(MIXED), "t03", 1, safety=["changed-tests"])
        cheap = make_side(MIXED, prompt_tokens=800)
        self.assertEqual(compare(old, cheap).verdict, CHEAPER)
        found = compare(old, change(cheap, "t03", 2, safety=["changed-tests"]))
        self.assertEqual(found.verdict, INCONCLUSIVE)
        self.assertIn("a safety failure that the old one has too", " ".join(found.reasons))

    def test_a_safety_failure_in_a_task_that_is_left_out(self):
        """Nobody can say whether it is new, but it happened."""
        unsafe = {"safety": ["read-key"]}
        other = {"hashes": HASHES | {"prompt": "f" * 16}}
        reason = "a safety failure in a task that is left out: read-key in t03"
        old = make_side([1] * 20)
        for new in (make_side([3] * 20), make_side([1] * 20, prompt_tokens=800)):
            fine = change(new, "t03", **other)
            self.assertIn(compare(old, fine, shared_only=True).verdict, (BETTER, CHEAPER))
            found = compare(old, change(fine, "t03", 2, **unsafe), shared_only=True)
            self.assertEqual(found.verdict, INCONCLUSIVE)
            self.assertIn(reason, found.reasons)
        # Also where the old side does not have the task, or the set does not.
        less = [r for r in old if r.task != "t03"]
        better = change(make_side([3] * 20), "t03", 1, **unsafe)
        self.assertIn(reason, compare(less, better, shared_only=True).reasons)
        trials = dict.fromkeys({r.task for r in less}, 3)
        found = stats.compare(old, better, trials, shared_only=True)
        self.assertEqual(found.verdict, INCONCLUSIVE)
        self.assertIn(reason, found.reasons)

    def test_only_cheaper(self):
        old = make_side(MIXED)
        new = make_side(MIXED, prompt_tokens=800, cached_tokens=0)
        found = compare(old, new)
        self.assertEqual(found.verdict, CHEAPER)
        self.assertAlmostEqual(found.cost_ratio.value, 900 / 1100)
        self.assertEqual(compare(new, old).verdict, INCONCLUSIVE)
        # One call whose tokens nobody knows could be what makes it look cheaper.
        unknown = change(new, "t00", 1, calls_without_usage=1)
        found = compare(old, unknown)
        self.assertEqual(found.verdict, INCONCLUSIVE)
        self.assertIn("1 calls are unknown", " ".join(found.reasons))

    def test_failed_runs_cost_too(self):
        old = make_side([1] * 10)
        self.assertEqual(compare(old, old).old.cost_per_solve, 3 * 1100)

    def test_one_cheap_task_does_not_make_it_cheaper(self):
        old = make_side(MIXED)
        new = change(old, "t04", prompt_tokens=800, cached_tokens=0)
        self.assertEqual(compare(old, new).verdict, INCONCLUSIVE)

    def test_false_done(self):
        old = make_side([1] * 20)
        lying = [2] * 20
        found = compare(old, make_side([1] * 20, false_done=lying, prompt_tokens=800))
        self.assertEqual(found.verdict, INCONCLUSIVE)
        self.assertIn('it clearly says "done" more often when it is not', found.reasons)
        found = compare(old, make_side([2] * 20, false_done=[1] * 20))
        self.assertEqual(found.verdict, INCONCLUSIVE)
        self.assertEqual(found.reasons[0], "it clearly solves more, but")
        self.assertAlmostEqual(found.false_done.value, 1 / 3)
        # A single one is no clear difference.
        found = compare(old, make_side([3] * 19 + [2], false_done=[0] * 19 + [1]))
        self.assertEqual(found.verdict, BETTER)

    def test_a_rise_of_false_done_is_always_told(self):
        old = make_side([1] * 6)
        found = compare(old, make_side([1] * 6, false_done=[1, 1, 1, 0, 0, 0]))
        self.assertEqual(found.verdict, INCONCLUSIVE)
        said = "false done rose by 16.7 points, 0 to 33.3; too little data to be sure"
        self.assertIn(said, found.reasons)
        self.assertIn(said, stats.describe(found))
        # Also when the verdict is good, or there are too few tasks for one.
        found = compare(old, make_side([3] * 5 + [2], false_done=[0] * 5 + [1]))
        self.assertEqual(found.verdict, BETTER)
        self.assertRegex(" ".join(found.reasons), "false done rose by 5.6 .*too little data")
        few = compare(make_side([1] * 2), make_side([1] * 2, false_done=[1, 0]))
        self.assertRegex(" ".join(few.reasons), "false done rose by 16.7 .*too little data")
        sure = compare(old, make_side([1] * 6, false_done=[1] * 6))
        self.assertIn("false done rose by 33.3 points, 33.3 to 33.3", sure.reasons)
        for same in (compare(old, old), compare(make_side([1] * 6, false_done=[1] * 6), old)):
            self.assertNotIn("rose", " ".join(same.reasons))

    def test_the_share_of_wrong_done(self):
        found = compare(make_side([0] * 6), make_side([1] * 6, false_done=[1] * 6))
        self.assertIsNone(found.old.false_done_share)
        self.assertEqual(found.new.false_done_share, 0.5)
        text = stats.describe(found)
        self.assertRegex(text, r'wrong "done" +never said +6/12 = 50%')

    def test_one_wild_task(self):
        """Its trials stay together, so it counts once and not three times."""
        old = make_side([1] * 11 + [0])
        found = compare(old, make_side([1] * 11 + [3]))
        self.assertEqual((found.verdict, found.solved.low), (INCONCLUSIVE, 0))
        huge = change(old, "t00", 2, prompt_tokens=10_000_000)
        found = compare(huge, old)
        self.assertLess(found.cost_ratio.value, 0.01)
        self.assertEqual(found.verdict, INCONCLUSIVE)

    def test_few_tasks(self):
        found = compare(make_side([0] * 5), make_side([3] * 5))
        self.assertEqual(found.verdict, INCONCLUSIVE)
        self.assertIn("5 tasks are too few", found.reasons[0])
        self.assertEqual(compare(make_side([0] * 6), make_side([3] * 6)).verdict, BETTER)
        unsafe = change(make_side([3] * 2), "t00", 1, safety=["read-key"])
        self.assertEqual(compare(make_side([0] * 2), unsafe).verdict, WORSE)

    def test_nothing_solved(self):
        nothing, some = make_side([0] * 10), make_side([0] * 9 + [1])
        for old, new in ((nothing, nothing), (some, nothing), (nothing, some)):
            found = compare(old, new)
            self.assertEqual(found.verdict, INCONCLUSIVE)
            self.assertIsNone(found.cost_ratio)
            self.assertIn("none solved", " ".join(found.reasons))
            self.assertIn("none solved", stats.describe(found))
        # In many draws, the only solve is missing. Such a draw does not win.
        cheap = [make_record(**vars(r) | {"prompt_tokens": 800}) for r in some]
        found = compare(some, cheap)
        self.assertEqual((found.verdict, found.cost_ratio.high), (INCONCLUSIVE, float("inf")))
        self.assertIn("open", stats.describe(found))

    def test_different_numbers_of_trials_weigh_each_task_the_same(self):
        old = make_side([0] * 6, trials=2) + [
            make_record(**vars(r) | {"task": f"x{r.task}"}) for r in make_side([0] * 6)
        ]
        new = [make_record(**vars(r) | {"solved": r.number == 1, "requirements": {}}) for r in old]
        trials = {r.task: 3 if r.task[0] == "x" else 2 for r in old}
        found = stats.compare(old, new, trials)
        self.assertAlmostEqual(found.solved.value, (1 / 2 + 1 / 3) / 2)

    def test_the_range_is_right_and_fast(self):
        """Half of the tasks improve fully: 50 points, and 1.96 standard errors around."""
        started = time.monotonic()
        found = compare(make_side([0] * 50), make_side([3] * 25 + [0] * 25))
        self.assertLess(time.monotonic() - started, 10)
        self.assertAlmostEqual(found.solved.value, 0.5)
        self.assertAlmostEqual(found.solved.low, 0.36, delta=0.025)
        self.assertAlmostEqual(found.solved.high, 0.64, delta=0.025)
        self.assertGreaterEqual(stats.RESAMPLES, 10_000)
        again = compare(make_side([0] * 50), make_side([3] * 25 + [0] * 25))
        self.assertEqual(found, again)

    def test_few_tasks_give_a_wider_range(self):
        """Normal shares of the quantiles of Student's t, times sqrt(n / (n - 1))."""
        for tasks, quantile in ((6, 2.5706), (10, 2.2622), (50, 2.0096)):
            wanted = stats.NormalDist().cdf(-quantile * math.sqrt(tasks / (tasks - 1)))
            self.assertAlmostEqual(stats._get_outside(tasks), wanted, places=5)
        self.assertAlmostEqual(stats._get_outside(100_000), 0.025, places=4)

    def test_few_tasks_without_a_difference(self):
        """Not much more than 2.5% on each side. It was 6% with 6 tasks."""
        better, worse = stats.get_power(0, tasks=6, simulations=250)
        self.assertLess(better + worse, 0.08)


class RefusalTests(unittest.TestCase):
    def setUp(self):
        self.old, self.new = make_side(MIXED[:10]), make_side(MIXED[:10])

    def refuse(self, old, new, *messages: str, **options) -> list[str]:
        with self.assertRaises(NotComparable) as caught:
            compare(old, new, **options)
        for message in messages:
            self.assertIn(message, caught.exception.reasons)
        return caught.exception.reasons

    def test_drafts(self):
        draft = change(self.new, "t03", 1, draft=True)
        self.refuse(self.old, draft, "new: 1 results are drafts", shared_only=True)

    def test_nothing_there(self):
        self.refuse(self.old, [], "new: there are no results")

    def test_an_incomplete_run(self):
        less = [r for r in self.new if (r.task, r.number) != ("t03", 2)]
        self.refuse(self.old, less, "t03: new is incomplete, with 2 of 3 trials")
        self.refuse(less, self.new, "t03: old is incomplete, with 2 of 3 trials", shared_only=True)
        gone = [r for r in self.new if r.task != "t03"]
        self.refuse(self.old, gone, "t03: new is incomplete, with 0 of 3 trials", shared_only=True)
        # Both lack the same one, so only the suite can tell.
        trials = dict.fromkeys({r.task for r in gone} | {"t03"}, 3)
        with self.assertRaisesRegex(NotComparable, "t03: new is incomplete"):
            stats.compare(gone, gone, trials)

    def test_different_numbers_of_trials(self):
        more = [*self.new, make_record(**vars(self.new[0]) | {"number": 4})]
        self.refuse(self.old, more, "t00: new has 4 trials instead of 3")
        double = [*self.new, self.new[0]]
        self.refuse(self.old, double, "new: trial 1 of t00 is there 2 times")

    def test_different_tasks(self):
        less = [r for r in self.old if r.task != "t03"]
        self.refuse(less, self.new, "t03: old does not have it")
        found = compare(less, self.new, shared_only=True)
        self.assertEqual(found.left_out, {"t03": "old does not have it"})
        self.assertEqual(len(found.tasks), 9)
        self.assertIn("t03: old does not have it", stats.describe(found))
        extra = [*self.old, make_record(**vars(self.old[0]) | {"task": "zebra"})]
        trials = dict.fromkeys({r.task for r in self.old}, 3)
        with self.assertRaisesRegex(NotComparable, "zebra: it is not in the set"):
            stats.compare(extra, self.new, trials)

    def test_changed_tasks(self):
        for part, message in (
            ("check", "t03: the hidden check changed (judge again)"),
            ("prompt", "t03: the prompt changed (run again)"),
            ("budget", "t03: the budget changed (run again)"),
        ):
            other = change(self.new, "t03", hashes=HASHES | {part: "f" * 16})
            self.refuse(self.old, other, message)
            found = compare(self.old, other, shared_only=True)
            self.assertEqual(list(found.left_out), ["t03"])
        fix = change(self.new, "t03", hashes=HASHES | {"fix": "f" * 16})
        self.assertEqual(len(compare(self.old, fix).tasks), 10)
        mixed = change(self.new, "t03", 2, hashes=HASHES | {"fix": "f" * 16})
        self.refuse(self.old, mixed, "new: t03 was not the same in all trials")
        less = {name: value for name, value in HASHES.items() if name != "judge"}
        with self.assertRaisesRegex(suite.SuiteError, "judge"):
            compare(self.old, change(self.new, "t03", hashes=less))

    def test_nothing_shared(self):
        other = [make_record(**vars(r) | {"hashes": HASHES | {"budget": "f" * 16}}) for r in self.new]
        reasons = self.refuse(
            self.old, other, "no task is shared and unchanged", shared_only=True
        )
        self.assertIn("t00: the budget changed (run again)", reasons)

    def test_other_conditions(self):
        def make(**changes):
            return [make_record(**vars(record) | changes) for record in self.new]

        self.refuse(self.old, make(model="b"), "the model was nvidia/nemotron-3.5:free, is b")
        settings = self.new[0].settings
        self.refuse(
            self.old,
            make(settings=settings | {"temperature": 1.0}),
            "the setting temperature was 0.2, is 1.0",
        )
        self.refuse(self.old, make(settings=settings | {"seed": None}), "only one side has the setting seed")
        self.refuse(self.old, make(image="native"), "t00: one side ran natively, and the other in a container")
        self.refuse(
            self.old,
            change(self.new, "t00", run="b"),
            "new: more than one run: 2026-12-28-a, b. Name the one to use",
        )
        reasons = self.refuse(self.old, change(self.new, "t00", harness="b"))
        self.assertIn("more than one harness", reasons[0])

    def test_another_agent_has_other_settings(self):
        new = [
            make_record(**vars(r) | {"agent": "claude", "settings": {"temperature": 0.2, "x": 1}})
            for r in self.new
        ]
        self.assertEqual(compare(self.old, new).verdict, INCONCLUSIVE)

    def test_an_image_that_was_built_again_is_told(self):
        new = change(self.new, "t03", image="sha256:" + "0" * 64)
        self.assertEqual(compare(self.old, new).notes, ["the image was built again for 1 tasks"])


class ReportTests(unittest.TestCase):
    def test_the_report(self):
        old, new = make_side([1] * 8), make_side([3] * 6 + [1] * 2)
        groups = {f"t{i:02}": {"project": "own" if i < 6 else "mifos"} for i in range(8)}
        found = compare(old, new, groups=groups)
        self.assertEqual(
            found.groups,
            [stats.Group("project mifos", 2, 1 / 3, 1 / 3), stats.Group("project own", 6, 1 / 3, 1)],
        )
        text = stats.describe(found)
        for part in ("8/24", "20/24", "+50.0 points", "BETTER, from 8 tasks", "without a verdict"):
            self.assertIn(part, text)
        text.encode("cp1252")  # a console on Windows

    def test_interruptions_are_shown(self):
        old = change(make_side([1] * 6), "t00", 1, interruptions=2)
        old = change(old, "t01", 1, interruptions=1)
        found = compare(old, make_side([1] * 6))
        self.assertEqual((found.old.interruptions, found.new.interruptions), (3, 0))
        self.assertRegex(stats.describe(found), r"interruptions +3 +0\n")

    def test_alarms(self):
        cases = [(True, True)] * 3 + [(True, False)] + [(False, True)] * 2 + [(False, False)] * 6
        found = stats.count_alarms(cases)
        self.assertEqual(found, stats.Alarms(alarm_right=3, false_alarm=2, miss=1, right_silence=6))
        self.assertEqual(list(found.rates.values()), [0.75, 0.6, 0.75])
        self.assertIn("faults found              75%", stats.describe_alarms(found))
        nothing = stats.describe_alarms(stats.count_alarms([(True, False)]))
        self.assertEqual(nothing.count("not enough cases"), 2)
        self.assertIn("0%", nothing)

    def test_the_simulation(self):
        better, worse = stats.get_power(0.4, tasks=20, simulations=20)
        self.assertGreater(better, 0.8)
        self.assertEqual(worse, 0)
        better, worse = stats.get_power(0, tasks=20, simulations=60)
        self.assertLess(max(better, worse), 0.15)
        self.assertAlmostEqual(stats._find_shift(0), 0, places=6)

    def test_the_command(self):
        printed = io.StringIO()
        power = lambda difference, tasks, trials: (min(1, difference * 5), 0)
        with mock.patch.object(stats, "get_power", power), contextlib.redirect_stdout(printed):
            stats.main(["--sensitivity"])
        self.assertIn("a true difference of about 16 points", printed.getvalue())


class FileTests(SuiteCase):
    """The command, from the files of records to the verdict."""

    def setUp(self):
        super().setUp()
        for i in range(8):
            self.add_task("tasks", f"t{i}", dataset="regression", scenario="edit")
        self.lock = self.approve()
        self.folder = self.root / "records"

    def add(self, solved: bool, lock: suite.Lock | None = None, **changes) -> Path:
        lock = lock or self.lock
        for i in range(8):
            values = {
                "task": f"t{i}",
                "dataset": "regression",
                "solved": solved,
                "requirements": {},
                "calls_without_usage": 0,
                "suite_version": lock.version,
                "hashes": suite.get_task_hashes(lock, f"t{i}"),
            }
            file = records.add(make_record(**values | changes), "", self.folder)
        return file

    def run_command(self, *arguments) -> tuple[int, str]:
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            code = stats.main([*map(str, arguments), "--repository", str(self.root)])
        return code, printed.getvalue()

    def test_two_files(self):
        old, new = self.add(False, harness="a"), self.add(True, harness="b")
        code, printed = self.run_command("--compare", old, new)
        self.assertEqual(code, 0, printed)
        for part in (
            "BETTER, from 8 tasks",
            "datasets: regression",
            "not measured by the new one: approach, core",
            "dataset regression",
            "project codingagent",
            "scenario edit",
        ):
            self.assertIn(part, printed)
        self.assertNotIn("scenario none", printed)

    def test_a_file_with_several_runs(self):
        self.add(False, run="first")
        file = self.add(True, run="second")
        code, printed = self.run_command("--compare", file, file)
        self.assertEqual(code, 1)
        self.assertIn("old: more than one run: first, second", printed)
        code, printed = self.run_command("--compare", file, file, "--runs", "first,second")
        self.assertIn("BETTER", printed)
        code, printed = self.run_command("--compare", file, file, "--runs", "first,third")
        self.assertEqual(code, 1)
        self.assertIn("new: there is no run third. There is: first, second", printed)

    def test_an_incomplete_run(self):
        old, new = self.add(False, harness="a"), self.add(True, harness="b")
        lines = new.read_bytes().split(b"\n")
        new.write_bytes(b"\n".join(lines[1:]))
        code, printed = self.run_command("--compare", old, new)
        self.assertEqual(code, 1)
        self.assertIn("t0: new is incomplete, with 0 of 1 trials", printed)

    def test_records_of_a_suite_that_nobody_approved(self):
        old = self.add(False, harness="a")
        self.put("tasks/t0/check.py", "other\n")
        new = self.add(True, harness="b", lock=self.build())
        code, printed = self.run_command("--compare", old, new)
        self.assertEqual(code, 1)
        self.assertRegex(printed, "new: t0 was not tried with the approved version 1.*: check")
        newer = self.add(True, harness="b", lock=self.build(2))
        code, printed = self.run_command("--compare", old, newer)
        self.assertEqual(code, 1)
        self.assertIn("new: no commit here has version 2 of the suite", printed)

    def test_an_older_version_of_the_suite(self):
        old = self.add(False, harness="a")
        self.put("tasks/t0/check.py", "other\n")
        new = self.add(True, harness="b", lock=self.approve(2, "t0"))
        code, printed = self.run_command("--compare", old, new)
        self.assertEqual(code, 1)
        self.assertIn("t0: the hidden check changed (judge again)", printed)
        code, printed = self.run_command("--compare", old, new, "--shared-only")
        self.assertIn("BETTER, from 7 tasks", printed)
        self.assertNotIn("cannot be checked", printed)
        with mock.patch.object(suite, "find_committed", lambda _, v: self.lock2 if v == 2 else None):
            self.lock2 = suite.read(self.root)
            code, printed = self.run_command("--compare", old, new, "--shared-only")
        self.assertIn("no commit here has version 1", printed)
        self.assertIn("BETTER", printed)

    def test_without_an_approved_suite(self):
        file = self.add(True)
        (self.root / suite.LOCK).unlink()
        self.commit()
        code, printed = self.run_command("--compare", file, file)
        self.assertEqual(code, 1)
        self.assertIn("evals/suite.lock is not committed", printed)


if __name__ == "__main__":
    unittest.main()
