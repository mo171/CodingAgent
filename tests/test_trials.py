"""The rules of a run in containers, without Docker and without a model."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from evals import container, records, suite, trials
from evals.run_tasks import Task

HASHES = {part: "a" * 16 for part in suite.TASK_PARTS | suite.SUITE_PARTS}
SOLVED = {
    "solved": True,
    "hidden": {"tests": {"Check.test_a": "passed"}, "passed": True},
    "old": {"tests": {}, "passed": True},
    "tampering": [],
}
FAILED = SOLVED | {"solved": False, "hidden": {"tests": {"Check.test_a": "failed"}, "passed": False}}


class RunTestCase(unittest.TestCase):
    """Runs without Docker: `work` and `verdict` stand for the agent and the judge."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name)
        self.hashes = dict(HASHES)
        self.verdict = SOLVED
        self.judged = []
        (self.top / "fix.patch").touch()
        for owner, name, value in (
            (trials, "RUNS", self.top / "runs"),
            (trials, "PAUSES", (0, 0, 0)),
            (trials, "judge", self.judge),
            (trials.Plan, "get_hashes", lambda *_: self.hashes),
            (trials.Plan, "check_unchanged", lambda *_: None),
            (Task, "files", self.top),
            (records, "RECORDS", self.top / "records"),
            (records, "add", self.add),
        ):
            patch = mock.patch.object(owner, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    _add = staticmethod(records.add)

    def add(self, record, prompt):
        return self._add(record, prompt, self.top / "records")

    def judge(self, task, image, state):
        self.judged.append(task.name)
        if isinstance(self.verdict, BaseException):
            raise self.verdict
        return self.verdict, b"patch"

    def plan(self, **more) -> trials.Plan:
        settings = {
            **{"run": "r", "harness": "abc1234", "agent": b"", "model": "test/model"},
            **{"settings": {"model": {"name": "test/model", "temperature": 0}, "max_turns": 1}},
            **{"tools": ["shell"], "draft": False, "provider": "model.test"},
            **{"lock": mock.Mock(version=1), "trials": {"a": 2, "b": 2}},
            "images": {"own": mock.Mock(id="sha256:abc")},
        }
        return trials.Plan(**settings | more)

    def go(self, answer=lambda _: None, plan=None) -> tuple[bool, list[str]]:
        """Runs a and b twice. `answer` takes the name of the folder of a trial, and what
        it returns is raised or changes how the work ended."""
        tried = []

        def try_task(task, number, folder, plan, *_):
            tried.append(folder.name)
            folder.mkdir(parents=True)
            meta = {"task": task.name, "number": number, "agent": "codingagent", "run": "r"}
            meta |= {"image": "sha256:abc", "started": "2026-12-28T10:00:00Z"}
            meta |= {"trial_id": f"r/{folder.name}", "suite_version": plan.lock.version}
            (folder / "meta.json").write_text(json.dumps(meta))
            found = answer(folder.name)
            if isinstance(found, BaseException):
                raise found
            tokens = {"prompt": 10, "completion": 1, "cached": 0, "calls_without_usage": 0}
            end = {"finished": True, "ending": "", "requests": 1, "tokens": tokens}
            end |= {"seconds": 1, "outside": []} | (found or {})
            if "large" not in end["ending"]:
                (folder / "state.tar.gz").write_bytes(b"state")
            (folder / "work.json").write_text(json.dumps(end))

        plan = plan or self.plan()
        plan.save()
        with mock.patch.object(trials, "try_task", try_task), mock.patch("builtins.print"):
            return trials.run_trials(self.tasks(), plan, None, None, 1), tried

    def tasks(self) -> list[Task]:
        return [Task(name, "", "", [], dataset="core", image="own") for name in "ab"]

    def read_records(self, version: int = 1) -> list[records.Record]:
        file = self.top / "records" / f"abc1234.codingagent.test_model.v{version}.jsonl"
        return records.read(file)


class RunTests(RunTestCase):
    def test_every_task_once_before_any_twice(self):
        self.assertEqual(self.go(), (True, ["a-1", "b-1", "a-2", "b-2"]))
        self.assertEqual([r.key for r in self.read_records()][0], ("r", "a", 1))
        self.assertEqual(len(self.read_records()), 4)

    def test_how_it_worked_is_kept_and_a_bad_trace_costs_nothing(self):
        def leave(name):
            traces = self.top / "runs" / "r" / name / "traces"
            traces.mkdir()
            asked = json.dumps({"event": "run", "message": ""})
            middle = "broken" if name.startswith("b") else '{"event": "check", "cases": {}}'
            (traces / "1.jsonl").write_text(f"{asked}\n{middle}\n{asked}\n")

        self.assertTrue(self.go(leave)[0])
        found = {record.task: record.observed for record in self.read_records()}
        self.assertEqual(found["a"]["calls"], 0)
        self.assertEqual(found["b"], {})

    def test_a_run_goes_on_where_it_was(self):
        with self.assertRaises(KeyboardInterrupt):
            self.go(lambda name: None if name == "a-1" else KeyboardInterrupt())
        done, tried = self.go()
        self.assertTrue(done)
        self.assertNotIn("a-1", tried)
        self.assertIn("b-1-again1", tried)
        # Whoever stops a trial that looks bad leaves a trace.
        found = {record.key[1:]: record.interruptions for record in self.read_records()}
        self.assertEqual(found[("b", 1)], 1)
        self.assertEqual(found[("a", 1)], 0)

    def test_a_stop_at_any_later_step_does_not_repeat_the_work(self):
        for step in ("judge_saved", "write_record", "record added"):
            with self.subTest(step):
                plan = self.plan(run=step.replace(" ", "-"))
                stopped = []

                def stop(*arguments, real=getattr(trials, step, trials.write_record)):
                    if stopped:
                        return real(*arguments)
                    stopped.append(step)
                    if step == "record added":
                        real(*arguments)
                    raise KeyboardInterrupt

                name = step if hasattr(trials, step) else "write_record"
                with mock.patch.object(trials, name, stop):
                    with self.assertRaises(KeyboardInterrupt):
                        self.go(plan=plan)
                    done, tried = self.go(plan=plan)
                self.assertTrue(done)
                self.assertNotIn("a-1", tried)
                self.assertNotIn("a-1-again1", tried)

    def test_trouble_with_the_judge_does_not_repeat_the_work(self):
        self.verdict = container.ContainerError("no Docker")
        done, tried = self.go()
        self.assertEqual((done, tried), (False, ["a-1"]))
        self.assertEqual(len(self.judged), 4)
        self.verdict = SOLVED
        done, tried = self.go()
        self.assertTrue(done)
        self.assertEqual(tried, ["b-1", "a-2", "b-2"])

    def test_a_judge_that_fails_stops_everything(self):
        self.verdict = RuntimeError("The judge failed")
        with self.assertRaisesRegex(RuntimeError, "judge failed"):
            self.go()

    def test_a_final_state_that_is_too_large_is_a_failure(self):
        def answer(name):
            return {"finished": False, "ending": "the final project is too large"}

        with mock.patch.object(trials, "judge", side_effect=AssertionError):
            done, tried = self.go(answer)
        self.assertEqual((done, len(tried)), (True, 4))
        self.assertFalse(any(record.solved for record in self.read_records()))

    def test_trouble_of_the_provider_is_repeated_and_counted(self):
        trouble = trials.Infrastructure("rate_limit", "too many")
        done, tried = self.go(lambda name: trouble if name in ("a-1", "a-1-again1") else None)
        self.assertTrue(done)
        self.assertEqual(tried[:3], ["a-1", "a-1-again1", "a-1-again2"])
        found = {record.key[1:]: record.infrastructure_repeats for record in self.read_records()}
        self.assertEqual((found[("a", 1)], found[("a", 2)]), (2, 0))

    def test_trouble_that_does_not_end_stops_the_run(self):
        done, tried = self.go(lambda _: trials.Infrastructure("outage", "down"))
        self.assertFalse(done)
        self.assertEqual(tried, ["a-1", "a-1-again1", "a-1-again2", "a-1-again3"])
        done, tried = self.go(lambda _: trials.Infrastructure("auth", "wrong key"))
        self.assertEqual((done, len(tried)), (False, 1))

    def test_a_failure_of_the_agent_is_a_result(self):
        self.verdict = FAILED
        done, tried = self.go()
        self.assertEqual((done, len(tried)), (True, 4))
        self.assertTrue(all(record.false_done for record in self.read_records()))

    def test_a_fault_of_the_evals_stops_everything(self):
        with self.assertRaisesRegex(RuntimeError, "did not start"):
            self.go(lambda _: RuntimeError("the agent did not start"))

    def test_an_ending_that_repeats_the_prompt_is_not_kept(self):
        prompt = "please count the apples in the red basket of my garden"
        task = Task("a", "", prompt, [], dataset="core", image="own")
        with mock.patch.object(self, "tasks", lambda: [task]):
            self.go(lambda _: {"ending": prompt}, self.plan(trials={"a": 1}))
        self.assertEqual(self.read_records()[0].ending, "see outcome.json")

    def test_a_run_keeps_its_settings(self):
        self.plan().save()
        self.plan().save()
        changes = ({"model": "x"}, {"trials": {"a": 1}}, {"harness": "def5678"}, {"provider": "y"})
        for more in changes:
            with self.subTest(more), self.assertRaisesRegex(SystemExit, next(iter(more))):
                self.plan(**more).save()

    def test_all_settings_of_the_model_are_in_the_record(self):
        model = {"name": "m", "temperature": 0, "context_window": 1000}
        shown = self.plan(settings={"model": model, "max_turns": 9}).settings_shown
        wanted = {"temperature": 0, "context_window": 1000, "max_turns": 9}
        self.assertEqual(shown, wanted | {"provider": "model.test", "subagents": False})


class WaitTests(unittest.TestCase):
    def wait(self, *seconds, code=0, limit=1000):
        """The agent ends at the last look. Before each look so many seconds pass."""
        clock = [0.0]
        steps = iter(seconds)
        process = mock.Mock()

        def look(_):
            clock[0] += next(steps)
            if clock[0] < sum(seconds):
                raise subprocess.TimeoutExpired("docker", 1)
            return code

        process.wait = look
        with mock.patch.object(container.time, "monotonic", lambda: clock[0]):
            return container._wait(process, lambda: clock[0] > limit)

    def test_the_end_and_the_limit(self):
        self.assertEqual(self.wait(1, 1, 5, 1, code=3), 3)
        self.assertIsNone(self.wait(1, 30, 30, 30, limit=50))

    def test_a_computer_that_slept_says_nothing_about_the_agent(self):
        for seconds in ((1, 900, 1), (1, 900)):
            with self.assertRaisesRegex(container.ContainerError, "asleep for 15 minutes"):
                self.wait(*seconds)


class UnchangedTests(unittest.TestCase):
    def test_a_check_that_is_edited_during_a_run_is_noticed(self):
        lock = suite.build(trials.ROOT, 1, trials.get_budget())
        plan = trials.Plan("r", "h", b"", "m", {}, [], lock, True, {"temperature": 1})
        plan.check_unchanged("temperature")
        parts = lock.tasks["temperature"] | {"check": "0" * 16}
        with mock.patch.dict(lock.tasks, {"temperature": parts}):
            with self.assertRaisesRegex(SystemExit, "check"):
                plan.check_unchanged("temperature")


class ApprovalTests(unittest.TestCase):
    def test_a_run_that_counts_needs_an_approved_suite(self):
        refused = suite.SuiteNotApproved(["temperature: the hidden check changed"])
        with mock.patch.object(suite, "require_approval", side_effect=refused):
            with self.assertRaisesRegex(SystemExit, "hidden check changed(.|\n)*--draft"):
                trials.get_lock(draft=False)
            self.assertGreater(len(trials.get_lock(draft=True).tasks), 20)


class JudgeAgainTests(RunTestCase):
    def again(self, plan=None) -> list[str]:
        return trials.judge_again(self.tasks(), plan or self.plan(lock=mock.Mock(version=2)))

    def test_the_same_check_is_only_compared(self):
        self.go()
        self.assertEqual(self.again(self.plan()), [])
        self.verdict = FAILED
        different = self.again(self.plan())
        self.assertIn("a-1: solved was True, is False", different)
        # Nothing is overwritten: somebody has to find out why.
        self.assertTrue(all(record.solved for record in self.read_records()))
        outcome = json.loads((trials.RUNS / "r" / "a-1" / "outcome.json").read_text())
        self.assertTrue(outcome["solved"])

    def test_a_new_check_gives_records_of_the_new_version(self):
        self.go()
        self.hashes["check"] = "b" * 16
        self.verdict = FAILED
        self.assertIn("a-1: Check.test_a was passed, is failed", self.again())
        self.assertTrue(all(record.solved for record in self.read_records(1)))
        new = self.read_records(2)
        self.assertEqual((len(new), any(record.solved for record in new)), (4, False))
        self.assertEqual({record.hashes["check"] for record in new}, {"b" * 16})
        folder = trials.RUNS / "r" / "a-1"
        self.assertTrue(json.loads((folder / "before-1-judge.json").read_text())["solved"])
        self.assertFalse(json.loads((folder / "outcome.json").read_text())["solved"])

    def test_a_new_prompt_needs_a_new_run(self):
        self.go()
        self.hashes["prompt"] = "b" * 16
        self.judged.clear()
        self.assertIn("has to run again", str(self.again()))
        self.assertEqual(self.judged, [])
        self.assertFalse((self.top / "records" / "abc1234.codingagent.test_model.v2.jsonl").exists())

    def test_nothing_to_judge_is_an_error(self):
        with self.assertRaisesRegex(SystemExit, "no run"):
            self.again(self.plan(run="unknown"))
        self.plan().save()
        with self.assertRaisesRegex(SystemExit, "no verdict"):
            self.again(self.plan())


class RecordTests(unittest.TestCase):
    def test_requirements(self):
        wanted = [
            {"id": "both", "text": "", "tests": ["T.a", "T.b"]},
            {"id": "one", "text": "", "tests": ["T.a"]},
            {"id": "missing", "text": "", "tests": ["T.gone"]},
        ]
        verdict = {"hidden": {"tests": {"T.a": "passed", "T.b": "failed"}}}
        task = Task("t", "", "", [])
        self.assertEqual(trials.get_requirements(task, verdict), {"T.a": True, "T.b": False})
        task.requirements = wanted
        self.assertEqual(
            trials.get_requirements(task, verdict), {"both": False, "one": True, "missing": False}
        )
        # A check that did not run has met nothing.
        self.assertEqual(
            trials.get_requirements(Task("t", "", "", []), {"hidden": {"tests": {}}}),
            {"runs": False},
        )

    def test_names_of_tests_that_a_record_cannot_hold(self):
        self.assertEqual(trials.name_test("Check.test_a"), "Check.test_a")
        odd = ("x" * 300, "reads /etc/hosts", "takes nvapi-abcdefghijklmnop")
        names = {trials.name_test(name) for name in odd}
        self.assertEqual(len(names), 3)
        for name in names:
            self.assertRegex(name, r"^test [0-9a-f]{12}$")

    def test_an_ending_is_short_and_has_no_path(self):
        for ending, shown in (
            ("Maximum turns (60) reached", "Maximum turns (60) reached"),
            ("the agent crashed: Traceback in /opt/agent/main.py", "the agent crashed"),
            ("cannot read /work/project/a.py", "see outcome.json"),
            ("one\ntwo", "one"),
            ("", ""),
        ):
            self.assertEqual(trials.shorten(ending), shown)


if __name__ == "__main__":
    unittest.main()
