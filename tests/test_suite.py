"""The lock of the eval suite. What it does not notice would be compared as if it were equal."""

import contextlib
from dataclasses import dataclass, replace
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from evals import suite
from evals.suite import JUDGE_AGAIN, RUN_AGAIN, SAME, SuiteError, SuiteNotApproved

ROOT = Path(__file__).resolve().parent.parent
BUDGET = {
    "allowed_tools": ["shell", "edit"],
    "check_seconds": 300,
    "max_turns": 60,
    "patience_seconds": 300,
    "work_seconds": 1200,
}
SECRET = "very-private-words"
ENTRY = """# Changes

## {version}

- What changed: The check of a looks at one more case.
- Why: It let a wrong
  solution pass.
- Trace that caused it: none
- Expected effect: Fewer wrong passes.
- Affected tasks: {affected}
- Old scores no longer comparable: Those of a.
"""


class SuiteCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name, dataset in (("a", "core"), ("b", "core"), ("c", "approach")):
            self.add_task("tasks", name, dataset=dataset)
        self.put("tasks/shared/helper.py", "HELP = 1\n")
        self.put("judge.py", "judge = 1\n")
        self.put("images/Dockerfile", "FROM scratch\n")
        for name in suite.RUNNER:
            self.put(name, "limit = 1\n")
        self.put("run_tasks.py", "".join(f"{name} = 1\n" for name in suite.DEFINITIONS))

    def put(self, name: str, text: str) -> Path:
        file = self.root / "evals" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode("utf-8"))
        return file

    def add_task(self, place: str, name: str, **settings) -> None:
        settings = {"base": "123", "prompt": f"Fix {name}\n", "tests": []} | settings
        self.put(f"{place}/{name}/task.json", json.dumps(settings, indent=2))
        self.put(f"{place}/{name}/check.py", "check = 1\nassert check\n")
        self.put(f"{place}/{name}/fix.patch", "+fix\n")

    def change_task(self, name: str, **settings) -> None:
        file = self.root / "evals" / "tasks" / name / "task.json"
        file.write_text(json.dumps(json.loads(file.read_text("utf-8")) | settings))

    def build(self, version: int = 1, **budget) -> suite.Lock:
        return suite.build(self.root, version, BUDGET | budget)

    def git(self, *arguments: str) -> None:
        who = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false")
        command = ["git", *who, "-c", "commit.gpgsign=false", *arguments]
        subprocess.run(command, cwd=self.root, check=True, capture_output=True)

    def commit(self) -> None:
        if not (self.root / ".git").exists():
            self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")

    def approve(self, version: int = 1, affected: str = "all") -> suite.Lock:
        lock = self.build(version)
        suite.write(self.root, lock)
        self.put("CHANGELOG.md", ENTRY.format(version=version, affected=affected))
        self.commit()
        return lock

    def get_problems(self, **budget) -> list[str]:
        with self.assertRaises(SuiteNotApproved) as caught:
            suite.require_approval(self.root, BUDGET | budget)
        return caught.exception.problems

    def run_command(self, *arguments: str) -> tuple[int, str]:
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            code = suite.main([*arguments, "--repository", str(self.root)], BUDGET)
        return code, printed.getvalue()


class HashTests(SuiteCase):
    def test_line_ends_key_order_and_caches_are_no_change(self):
        before = self.build()
        for file in list((self.root / "evals").rglob("*.*")) + [
            self.root / "evals/images/Dockerfile"
        ]:
            file.write_bytes(file.read_bytes().replace(b"\n", b"\r\n"))
        task = self.root / "evals/tasks/a/task.json"
        settings = json.loads(task.read_text("utf-8"))
        task.write_text(json.dumps(dict(reversed(settings.items()))))
        self.put("tasks/a/__pycache__/check.pyc", "x")
        self.put("tasks/removed/__pycache__/check.pyc", "x")
        self.assertEqual(suite.compare(before, self.build()), [])

    def test_bytes_of_a_binary_file_count(self):
        self.put("tasks/a/data.bin", "\0\n")
        before = self.build()
        self.put("tasks/a/data.bin", "\0\r\n")
        self.assertEqual(suite.compare(before, self.build()), ["a: the extra files changed"])

    def test_each_change_is_named_and_says_what_to_repeat(self):
        """The heart of it: (change, sentence, effect on a, effect on b)"""
        put, change = self.put, self.change_task
        cases = [
            (lambda: change("a", prompt="Other"), "a: the prompt changed", RUN_AGAIN, SAME),
            (
                lambda: change("a", tests=["t"]),
                "a: the settings in task.json changed",
                RUN_AGAIN,
                SAME,
            ),
            (
                lambda: put("tasks/a/more.txt", "x"),
                "a: the extra files changed",
                RUN_AGAIN,
                SAME,
            ),
            (
                lambda: put("tasks/a/check.py", "x"),
                "a: the hidden check changed",
                JUDGE_AGAIN,
                SAME,
            ),
            (
                lambda: change("a", requirements=[{"id": "R1", "text": "x", "tests": []}]),
                "a: the requirements changed",
                JUDGE_AGAIN,
                SAME,
            ),
            (
                lambda: put("tasks/a/fix.patch", "x"),
                "a: the reference fix changed",
                SAME,
                SAME,
            ),
            (
                lambda: put("projects.json", '{"codingagent": {"image": "own"}}'),
                "a: the image of its project changed",
                RUN_AGAIN,
                RUN_AGAIN,
            ),
            (
                lambda: put("gateway.py", "limit = 2\n"),
                "runner: gateway.py changed",
                RUN_AGAIN,
                RUN_AGAIN,
            ),
            (lambda: put("judge.py", "x"), "judge.py changed", JUDGE_AGAIN, JUDGE_AGAIN),
            (
                lambda: put("rubrics/tone.md", "x"),
                "rubrics: tone.md is new",
                JUDGE_AGAIN,
                JUDGE_AGAIN,
            ),
            (
                lambda: put("tasks/shared/helper.py", "x"),
                "shared check helpers: helper.py changed",
                JUDGE_AGAIN,
                JUDGE_AGAIN,
            ),
            (
                lambda: put("images/Dockerfile", "x"),
                "images: Dockerfile changed",
                RUN_AGAIN,
                RUN_AGAIN,
            ),
        ]
        for act, sentence, on_a, on_b in cases:
            with self.subTest(sentence):
                before = self.build()
                act()
                after = self.build()
                sentences = suite.compare(before, after)
                self.assertEqual(sentences[0], sentence)
                self.assertEqual(len(sentences), 3 if "project" in sentence else 1)
                effects = suite.get_effects(before, after)
                self.assertEqual((effects["a"], effects["b"]), (on_a, on_b))

    def test_only_what_the_runner_does_counts(self):
        def hash_of(code: str) -> str:
            return suite.hash_code(self.put("relay.py", code))

        code = 'def f(a, b=None):\n    return f"{a}é" + "x"\n'
        # The same in every version of Python, or the lock would fit only one of them.
        self.assertEqual(hash_of(code), "8538ecae6ef108db")
        for same in (
            "# Why\n" + code,
            '"""About it."""\n' + code.replace("\n    r", '\n    """Adds."""\n\n    r'),
            code.replace("a, b=None", "\n    a,\n    b = None,\n").replace('"x"', "(u'x')"),
            code.replace("\n", "\r\n"),
        ):
            self.assertEqual(hash_of(same), hash_of(code), same)
        for old, new in (
            ('"x"', '"y"'),
            ('"x"', 'b"x"'),
            ("b=None", "b=0"),
            ("b=None", "b"),
            ("+", "*"),
            ("return ", ""),
            ("{a}", "{a!r}"),
        ):
            self.assertNotEqual(hash_of(code.replace(old, new)), hash_of(code), new)

    def test_of_run_tasks_only_what_decides_a_trial(self):
        code = (self.root / "evals/run_tasks.py").read_text("utf-8")
        before = self.build()
        self.put("run_tasks.py", "import os\n" + code + "def report():\n    pass\n")
        self.assertEqual(suite.compare(before, self.build()), [])
        for more in (
            "AGENT_CODE += [1]\n",
            "if True:\n    AGENT_CODE = 2\n",
            "def AGENT_CODE():\n    pass\n",
        ):
            self.put("run_tasks.py", code + more)
            after = self.build()
            self.assertEqual(
                suite.compare(before, after), ["runner: run_tasks.py: AGENT_CODE changed"]
            )
            self.assertEqual(suite.get_effects(before, after)["a"], RUN_AGAIN)
        self.put("run_tasks.py", code.replace("pack = 1", "").replace("Task = 1", ""))
        with self.assertRaisesRegex(SuiteError, "run_tasks.py does not define Task, pack"):
            self.build()

    def test_a_project_brings_no_settings(self):
        fine = {"image": "own", "source": "x", "repository": "C:/x", "python": "p"}
        suite.check_projects({"a": fine, "b": {}})
        with self.assertRaisesRegex(SuiteError, "may not say prompt, tests"):
            suite.check_projects({"a": fine | {"tests": []}, "b": {"prompt": "x"}})
        self.put("projects.local.json", '{"codingagent": {"keep": ["src"]}}')
        with self.assertRaisesRegex(SuiteError, "projects.local.json: .*may not say keep"):
            self.build()
        self.put("projects.local.json", '["x"]')
        with self.assertRaisesRegex(SuiteError, "projects.local.json is not valid"):
            self.build()

    def test_a_runner_that_cannot_be_read(self):
        self.put("gateway.py", "def (")
        (self.root / "evals/relay.py").unlink()
        with self.assertRaises(SuiteError) as caught:
            self.build()
        self.assertEqual(
            str(caught.exception).splitlines(),
            [
                "evals/gateway.py cannot be read: SyntaxError",
                "evals/relay.py cannot be read: FileNotFoundError",
            ],
        )

    def test_the_budget(self):
        before = self.build()
        after = self.build(max_turns=80, allowed_tools=["edit", "web"])
        self.assertEqual(
            suite.compare(before, after),
            ["budget: allowed_tools changed: +web -shell", "budget: max_turns was 60, is 80"],
        )
        self.assertEqual(suite.get_effects(before, after)["a"], RUN_AGAIN)
        self.assertEqual(before, self.build(allowed_tools=["edit", "shell"]))
        with self.assertRaisesRegex(SuiteError, "surprise"):
            self.build(surprise=1)

    def test_tasks_and_datasets(self):
        before = self.build()
        self.add_task("tasks", "d", dataset="core")
        (self.root / "evals/tasks/b/check.py").rename(self.root / "evals/tasks/b/check.mjs")
        after = suite.build(self.root, 2, BUDGET, suite.TRIALS | {"approach": 5})
        self.assertEqual(
            suite.compare(before, after),
            [
                "suite version: was 1, is 2",
                "dataset approach: each task was tried 3 times, is tried 5 times",
                "b: the hidden check changed",
                "d: the task is new",
            ],
        )
        self.assertEqual(suite.compare(after, before)[-1], "d: the task is gone")
        self.assertEqual(suite.get_effects(before, after)["d"], RUN_AGAIN)
        self.assertEqual(suite.get_trials(after, ["approach"]), {"c": 5})
        with self.assertRaisesRegex(SuiteError, "cores"):
            suite.get_trials(after, ["cores"])

    def test_a_forgotten_kind_of_hash_is_not_the_same(self):
        hashes = suite.get_task_hashes(self.build(), "a")
        less = {name: value for name, value in hashes.items() if name != "judge"}
        for old, new in ((hashes, less), (less, less), (hashes | {"weather": "1"}, hashes)):
            with self.assertRaisesRegex(SuiteError, "judge|weather"):
                suite.get_effect(old, new)
        with mock.patch.dict(suite.SUITE_PARTS, {"judge": ("judge.py", "perhaps")}):
            with self.assertRaisesRegex(SuiteError, "Nobody has said"):
                suite.get_effect(hashes, hashes | {"judge": "0"})
        lock = self.build()
        with mock.patch.dict(suite.COMPARE):
            del suite.COMPARE["judge"]
            with self.assertRaisesRegex(SuiteError, "judge"):
                suite.compare(lock, replace(lock, judge="0" * 16))

        @dataclass(frozen=True)
        class NewLock(suite.Lock):
            weather: str = ""

        new = NewLock(**vars(lock), weather="rain")
        with mock.patch.object(suite, "Lock", NewLock):
            with self.assertRaisesRegex(SuiteError, "weather"):
                suite.compare(replace(new, weather=""), new)

    def test_incomplete_tasks_are_refused_together(self):
        self.add_task("tasks", "d")
        self.add_task("tasks", "e", dataset="cores")
        self.add_task("tasks", "f", dataset="heldback")
        self.add_task("tasks", "g", dataset="core")
        self.put("tasks/g/check.mjs", "x")
        self.put("tasks/h/task.json", '{"prompt": "x", "prompt": "y"}')
        self.put("tasks/h/fix.patch", "x")
        self.put("tasks/h/check.py", "x")
        self.put("tasks/i/check.py", "x")
        with self.assertRaises(SuiteError) as caught:
            self.build()
        lines = str(caught.exception).splitlines()
        self.assertEqual([line[0] for line in lines], list("defghi"))
        self.assertIn('no "dataset"', lines[0])


class HeldBackTests(SuiteCase):
    def setUp(self):
        super().setUp()
        self.add_task("tasks.heldback", SECRET, project=SECRET, prompt=SECRET)
        self.put(f"tasks.heldback/{SECRET}/{SECRET}.txt", SECRET)
        self.hidden = suite.hide(SECRET)

    def test_nothing_but_hashes_is_written(self):
        text = suite.to_text(self.build())
        self.assertIn(self.hidden, text)
        self.assertNotIn(SECRET, text)
        self.assertEqual(suite.get_trials(self.build(), ["heldback"]), {self.hidden: 3})
        self.assertEqual(
            suite.read_groups(self.root)[self.hidden],
            {"project": "heldback", "scenario": "heldback"},
        )

    def test_missing_is_reported_and_different_is_a_change(self):
        self.approve()
        file = self.root / f"evals/tasks.heldback/{SECRET}"
        self.put(f"tasks.heldback/{SECRET}/check.py", "other")
        self.assertEqual(self.get_problems(), [f"{self.hidden}: the hidden check changed"])
        file.rename(self.root / "elsewhere")
        approval = suite.require_approval(self.root, BUDGET)
        self.assertEqual(approval.notes, [f"{self.hidden}: not here, not checked"])
        # A new lock from this computer does not lose it.
        code, printed = self.run_command("--write")
        self.assertEqual(code, 0, printed)
        self.assertIn(self.hidden, suite.read(self.root).tasks)

    def test_errors_do_not_show_it(self):
        self.put(f"tasks.heldback/{SECRET}/task.json", f'{{"{SECRET}": {SECRET}')
        with self.assertRaises(SuiteError) as caught:
            self.build()
        self.assertIn(self.hidden, str(caught.exception))
        self.assertNotIn(SECRET, str(caught.exception))


class LockFileTests(SuiteCase):
    def test_written_and_read(self):
        lock = self.build()
        suite.write(self.root, lock)
        self.assertEqual(suite.read(self.root), lock)
        self.assertNotIn(b"\r", (self.root / suite.LOCK).read_bytes())

    def test_a_wrong_file_is_refused(self):
        good = json.loads(suite.to_text(self.build()))
        part = {name: "none" for name in suite.TASK_PARTS}
        cases = [
            ({"extra": 1}, "extra"),
            ({"version": True}, "version"),
            ({"version": 0}, "version"),
            ({"judge": "abc"}, "no hash"),
            ({"budget": {}}, "budget"),
            ({"runner": {}}, "runner"),
            ({"tasks": good["tasks"] | {"a": {}}}, "a has missing"),
            ({"tasks": good["tasks"] | {"z": part}}, "one dataset"),
            ({"datasets": {"heldback": {"trials": 3, "tasks": ["a", "b", "c"]}}}, "held-back"),
        ]
        for change, message in cases:
            with self.subTest(change), self.assertRaisesRegex(SuiteError, message):
                suite.from_text(json.dumps(good | change))
        del good["judge"]
        with self.assertRaisesRegex(SuiteError, "judge"):
            suite.from_text(json.dumps(good))
        with self.assertRaisesRegex(SuiteError, "no valid JSON"):
            suite.from_text("{")


class ApprovalTests(SuiteCase):
    def test_only_a_committed_lock_counts(self):
        self.assertIn("does not exist", self.get_problems()[0])
        suite.write(self.root, self.build())
        self.git("init", "-q")
        self.assertIn("HEAD", self.get_problems()[0])  # nothing is committed at all
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        self.assertIn("not committed", self.get_problems()[0])
        self.git("add", "-A")
        self.assertIn("not committed", self.get_problems()[0])
        self.git("commit", "-q", "-m", "x")
        self.assertEqual(suite.require_approval(self.root, BUDGET).lock, self.build())

    def test_line_ends_of_the_lock_do_not_matter(self):
        self.approve()
        file = self.root / suite.LOCK
        file.write_bytes(file.read_bytes().replace(b"\n", b"\r\n"))
        suite.require_approval(self.root, BUDGET)

    def test_changed_files_are_refused(self):
        self.approve()
        self.put("tasks/a/check.py", "pass\n")
        self.put("tasks/b/fix.patch", "x\n")
        self.assertEqual(
            self.get_problems(max_turns=61),
            [
                "budget: max_turns was 60, is 61",
                "a: the hidden check changed",
                "b: the reference fix changed",
            ],
        )

    def test_a_changed_lock_is_refused_also_when_staged(self):
        self.approve()
        self.put("tasks/a/check.py", "pass\n")
        suite.write(self.root, self.build())
        wanted = [f"{suite.LOCK} is not the committed one: a: the hidden check changed"]
        self.assertEqual(self.get_problems(), wanted)
        self.git("add", "-A")
        self.assertEqual(self.get_problems(), wanted)
        self.git("update-index", "--assume-unchanged", suite.LOCK)
        self.assertEqual(self.get_problems(), wanted)

    def test_a_deleted_or_broken_lock(self):
        self.approve()
        (self.root / suite.LOCK).write_text("{")
        self.assertIn("no valid JSON", self.get_problems()[0])
        (self.root / suite.LOCK).unlink()
        self.assertIn("does not exist", self.get_problems()[0])

    def test_a_committed_lock_that_git_cannot_read_is_not_a_missing_one(self):
        def git(*arguments, folder):
            if arguments[0] == "cat-file":
                raise SuiteError("the object is damaged")
            return "100644 blob 123\tevals/suite.lock"

        with mock.patch.object(suite, "_git", git):
            with self.assertRaisesRegex(SuiteError, "damaged"):
                suite.read_committed(self.root)

    def test_the_budget_is_that_of_the_runner(self):
        from evals.trials import get_budget

        self.assertEqual(suite.read_budget(), get_budget())
        self.assertEqual(set(get_budget()), suite.BUDGET)

    def test_the_image_of_a_project(self):
        self.put("projects.json", '{"codingagent": {"image": "own", "source": "x"}}')
        self.approve()
        # Where a project is on this computer is private, and does not count.
        self.put("projects.local.json", '{"codingagent": {"repository": "C:/x"}, "y": {}}')
        suite.require_approval(self.root, BUDGET)
        self.put("projects.local.json", '{"codingagent": {"image": "other"}}')
        self.assertIn("a: the image of its project changed", self.get_problems())
        self.put("projects.local.json", f'{{"{SECRET}"')
        self.assertEqual(self.get_problems(), ["evals/projects.local.json is not valid"])


class ChangelogTests(SuiteCase):
    def check(self, base: str = "HEAD") -> list[str]:
        return suite.check_changelog(self.root, suite.read(self.root), base)

    def test_an_entry_has_to_be_filled(self):
        lock = self.build()
        suite.write(self.root, lock)
        patch = mock.patch.object(suite, "read_committed", return_value=lock)
        patch.start()  # git takes long, and has nothing to do with it
        self.addCleanup(patch.stop)
        text = ENTRY.format(version=1, affected="all")
        for wrong in ("", "TODO", "TBD: later", "...", "<why>", "none", "n/a", "to be filled in"):
            with self.subTest(wrong):
                self.put(
                    "CHANGELOG.md",
                    text.replace("It let a wrong\n  solution pass.", wrong),
                )
                self.assertEqual(len(self.check()), 1, self.check())
                self.assertIn('"Why" is not filled', self.check()[0])
        self.put("CHANGELOG.md", text.replace("Why:", "Because:"))
        self.assertIn('"Why" is not filled', self.check()[0])
        self.put("CHANGELOG.md", text.replace("The check of", "The todo tool in the check of"))
        self.assertEqual(self.check(), [])
        self.put("CHANGELOG.md", text.replace("## 1", "## 10"))
        self.assertIn("no entry ## 1", self.check()[0])
        self.put("CHANGELOG.md", text + text)
        self.assertIn("two entries", self.check()[0])
        (self.root / suite.CHANGELOG).unlink()
        self.assertIn("no entry ## 1", self.check()[0])

    def test_a_change_needs_a_higher_version(self):
        self.approve(2)
        self.put("tasks/a/check.py", "pass\n")
        suite.write(self.root, self.build(2))
        self.assertEqual(
            self.check(),
            [
                "The suite changed, but its version is still 2: a: the hidden check changed"
            ],
        )
        # CI sees the commit, so it looks at the one before.
        self.commit()
        self.assertEqual(self.check(), [])
        self.assertIn("still 2", self.check("HEAD~1")[0])
        suite.write(self.root, self.build(1))
        self.put("CHANGELOG.md", ENTRY.format(version=1, affected="all"))
        self.assertIn("went back from 2 to 1", self.check()[0])

    def test_another_number_of_trials_affects_a_task(self):
        old = self.build()
        core = old.datasets["core"]
        new = replace(old, datasets=old.datasets | {"core": core | {"trials": 9}})
        self.assertEqual(suite._find_changed_tasks(old, new), set(core["tasks"]))
        self.assertEqual(suite._find_changed_tasks(old, old), set())

    def test_the_affected_tasks_are_the_real_ones(self):
        self.approve()
        self.put("tasks/a/check.py", "pass\n")
        self.put("tasks/c/check.py", "pass\n")
        suite.write(self.root, self.build(2))
        for affected, missing in (
            ("a, c", []),
            ("core, approach.", []),
            ("a", ["c"]),
            ("none", ["a", "c"]),
        ):
            with self.subTest(affected):
                self.put("CHANGELOG.md", ENTRY.format(version=2, affected=affected))
                found = [problem.split(" changed")[0][-1] for problem in self.check()]
                self.assertEqual(found, missing)
        self.put("CHANGELOG.md", ENTRY.format(version=2, affected="a, c, zebra"))
        self.assertIn("zebra", self.check()[0])

    def test_two_versions_in_one_pull_request(self):
        self.approve()
        self.put("tasks/a/check.py", "pass\n")
        first = ENTRY.format(version=2, affected="a")
        self.put("tasks/b/check.py", "pass\n")
        suite.write(self.root, self.build(3))
        self.put("CHANGELOG.md", first + ENTRY.format(version=3, affected="b"))
        self.assertEqual(self.check(), [])
        self.put("CHANGELOG.md", ENTRY.format(version=3, affected="b"))
        self.assertIn("a changed", self.check()[0])

    def test_a_lock_that_is_gone(self):
        self.approve()
        (self.root / suite.LOCK).unlink()
        self.commit()
        self.assertIn("does not exist", suite.check_changelog(self.root, None)[0])
        code, printed = self.run_command("--check", "--base", "HEAD~1")
        self.assertEqual(code, 1)
        self.assertIn("evals/suite.lock was removed: HEAD~1 has it, with version 1", printed)

    def test_an_unknown_base_is_an_error(self):
        self.approve()
        for base in ("0" * 40, "nothing", "--all"):
            self.assertIn("commit", self.check(base)[0])

    def test_the_entry_in_this_project(self):
        entries = suite.read_changelog((ROOT / suite.CHANGELOG).read_text("utf-8"))
        self.assertEqual(set(entries[max(entries)]), set(suite.FIELDS))


class CommandTests(SuiteCase):
    def test_from_the_first_lock_to_the_second(self):
        self.git("init", "-q")
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        code, printed = self.run_command("--check")
        self.assertEqual(code, 1)
        self.assertIn("does not exist", printed)
        code, printed = self.run_command("--write")
        self.assertEqual(code, 0)
        self.assertIn("no entry ## 1", printed)
        self.put("CHANGELOG.md", ENTRY.format(version=1, affected="all"))
        self.assertEqual(self.run_command("--check")[0], 1)
        self.commit()
        self.assertEqual(self.run_command("--check"), (0, "Version 1 of the suite is approved.\n"))

        self.put("tasks/a/check.py", "pass\n")
        before = (self.root / suite.LOCK).read_bytes()
        code, printed = self.run_command("--write")
        self.assertEqual(code, 1)
        self.assertIn("a: the hidden check changed", printed)
        self.assertIn("--version 2", printed)
        self.assertEqual((self.root / suite.LOCK).read_bytes(), before)
        code, printed = self.run_command("--diff", "HEAD")
        self.assertRegex(printed, r"(?s)a: the hidden check changed.*\na +judge again\nb +same")
        self.assertEqual(self.run_command("--write", "--version", "2")[0], 0)
        self.assertEqual(self.run_command("--write")[0], 0)  # not approved, so still open
        self.put("CHANGELOG.md", ENTRY.format(version=2, affected="a"))
        self.commit()
        self.assertEqual(self.run_command("--check", "--base", "HEAD~1")[0], 0)
        self.assertEqual(self.run_command("--write", "--version", "1")[0], 1)

    def test_both_ways_to_start_it(self):
        for command in (["-m", "evals.suite"], [str(ROOT / "evals" / "suite.py")]):
            done = subprocess.run(
                [sys.executable, *command, "--check", "--repository", str(self.root)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(done.returncode, 1, done.stderr)
            self.assertIn("NOT APPROVED: evals/suite.lock does not exist", done.stdout)


if __name__ == "__main__":
    unittest.main()
