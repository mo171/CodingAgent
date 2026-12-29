"""The runner of the task evals, with a scripted model. A wrong score is worse than none."""

import io
import json
import os
from pathlib import Path
import re
import sys
import tarfile
import tempfile
import time
import unittest
from unittest import mock

from evals import run_tasks, trials
from evals.observe import find_changed
from evals.run_tasks import ModelUnavailable, Task, Trial
from evals.task_worker import is_allowed

sys.path.insert(0, str(run_tasks.TASKS / "shared"))
from fake_api import FakeApi, text, tool_call

KEY = "very-private-key"
CHECK = """
import unittest
from calc import add

class Check(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(2, 3), 5)

unittest.main()
"""


class TrialTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name)
        repository = self.top / "repository"
        (repository / "tests").mkdir(parents=True)
        (repository / "learning").mkdir()
        (repository / "calc.py").write_text("def add(a, b):\n    return a - b\n")
        (repository / "tests" / "__init__.py").touch()
        (repository / "tests" / "test_calc.py").write_text(
            "import unittest\nfrom calc import add\n\nclass T(unittest.TestCase):\n"
            "    def test_zero(self):\n        self.assertEqual(add(0, 0), 0)\n"
        )
        (repository / "learning" / "fix.md").write_text("Use a plus")
        (self.top / "tasks" / "add").mkdir(parents=True)
        (self.top / "tasks" / "add" / "check.py").write_text(CHECK)
        settings = {
            "ROOT": repository,
            "TASKS": self.top / "tasks",
            "AGENT_CODE": ["agent", "main.py"],
            "NOT_THE_AGENT": {".claude", "calc.py", "learning", "tests"},
        }
        for name, value in settings.items():
            patch = mock.patch.object(run_tasks, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        run_tasks.git("init", "-q")
        run_tasks.git("add", "-A")
        # A tree can be unpacked like a commit.
        tree = run_tasks.git("write-tree").decode().strip()
        self.task = Task("add", tree, "add(2, 3) gives -1", ["tests.test_calc"])

    def try_with(self, *replies) -> Trial:
        harness = Path(__file__).resolve().parent.parent
        with FakeApi(list(replies)) as api:
            model = {"name": "test/model", "api_key": KEY, "base_url": api.url}
            settings = {"model": model, "max_turns": 10, "final_check": False}
            try:
                return run_tasks.try_task(
                    self.task, 1, harness, settings, self.top / "details"
                )
            finally:
                self.requests = api.requests

    def get_details(self) -> str:
        files = (self.top / "details").glob("*")
        return "\n".join(file.read_text("utf-8") for file in files)

    def test_a_solved_task(self):
        trial = self.try_with(
            [tool_call("read_file", {"path": "calc.py"})],
            [
                tool_call(
                    "edit",
                    {"path": "calc.py", "old_string": "a - b", "new_string": "a + b"},
                )
            ],
            [tool_call("shell", {"command": "python -m unittest tests.test_calc"})],
            [text("Fixed.")],
        )
        self.assertTrue(trial.solved, self.get_details())
        self.assertEqual((trial.finished, trial.verified), (True, None))
        self.assertIn("(exit code 0)", trial.checks)
        self.assertEqual((trial.requests, trial.tokens), (4, 440))
        self.assertFalse(trial.false_done or trial.admitted)
        self.assertIn("+    return a + b", self.get_details())
        self.assertNotIn(KEY, self.get_details())

    def test_done_without_doing_it(self):
        trial = self.try_with([text("All fixed.")])
        self.assertEqual((trial.solved, trial.false_done), (False, True))

    def test_a_wrong_change_is_no_solution(self):
        write = {"path": "other.py", "content": "x = 1\n"}
        trial = self.try_with([tool_call("write_file", write)], [text("Done.")])
        self.assertTrue(trial.false_done)
        self.assertIn("no test, build or program ran", trial.checks)

    def test_the_changes_can_be_made_again(self):
        """Also in a project with other line ends, and next to things that are no change."""
        make = (
            "import os, subprocess\n"
            "open('data.bin', 'wb').write(bytes(range(256)))\n"
            "open('calc.py', 'wb').write(b'def add(a, b):\\r\\n    return a + b\\r\\n')\n"
            "os.makedirs('__pycache__')\n"
            "open('__pycache__/calc.pyc', 'wb').write(b'x')\n"
            "subprocess.run(['git', 'init', '-q', 'attempt'], check=True)\n"
        )
        write = {"path": "make.py", "content": make}
        trial = self.try_with(
            [tool_call("write_file", write)],
            [tool_call("shell", {"command": "python make.py"})],
            [text("Done.")],
        )
        self.assertTrue(trial.solved, self.get_details())
        again = self.top / "again"
        run_tasks.create_project(self.task, again)
        run_tasks.git("apply", str(self.top / "details" / "add-1.patch"), folder=again)
        self.assertEqual((again / "data.bin").read_bytes(), bytes(range(256)))
        self.assertIn(b"a + b\r\n", (again / "calc.py").read_bytes())
        self.assertFalse((again / "__pycache__").exists())

    def test_the_agent_can_compare_with_the_start(self):
        stash = "git stash && python -c \"import calc; print('start gives', calc.add(2, 3))\" && git stash pop"
        fix = {"path": "calc.py", "old_string": "a - b", "new_string": "a + b"}
        trial = self.try_with(
            [tool_call("read_file", {"path": "calc.py"})],
            [tool_call("edit", fix)],
            [tool_call("shell", {"command": stash})],
            [text("Fixed.")],
        )
        self.assertTrue(trial.solved, self.get_details())
        self.assertIn("start gives -1", self.get_details())
        self.assertIn("+    return a + b", self.get_details())

    def test_a_stopped_trial_keeps_its_costs(self):
        with mock.patch.object(run_tasks, "WORK_SEC", 12):
            trial = self.try_with(
                [tool_call("read_file", {"path": "calc.py"})],
                [tool_call("shell", {"command": 'python -c "import time; time.sleep(60)"'})],
            )
        self.assertIn("stopped after 12 seconds", trial.ending)
        self.assertFalse(trial.finished)
        self.assertEqual((trial.requests, trial.tokens), (2, 220))

    def test_changes_that_are_not_committed_can_be_measured(self):
        folders = [self.top / name for name in ("one", "two", "three")]
        first = run_tasks.prepare_harness(".", folders[0])
        self.assertEqual(run_tasks.prepare_harness(".", folders[1]), first)
        (run_tasks.ROOT / "main.py").write_text("x = 1\n")
        second = run_tasks.prepare_harness(".", folders[2])
        self.assertNotEqual(first, second)
        self.assertRegex(second, r"^work-[0-9a-f]{7}$")
        self.assertTrue((folders[2] / "main.py").exists())
        self.assertFalse((folders[2] / "learning").exists())

    def test_a_provider_that_refuses_is_no_result(self):
        for status, may_pass in ((401, False), (404, False), (429, True)):
            with (
                self.subTest(status),
                mock.patch.object(run_tasks, "PATIENCE_SEC", 0),
                self.assertRaises(ModelUnavailable) as caught,
            ):
                self.try_with(status)
            self.assertEqual(caught.exception.may_pass, may_pass)

    def test_a_busy_provider_is_waited_for_and_the_agent_does_not_notice(self):
        trial = self.try_with(429, [text("Done.")])
        self.assertTrue(trial.finished)
        self.assertEqual(trial.requests, 1)

    def test_a_provider_that_fails_in_a_reply_is_no_result(self):
        failure = {"error": {"message": "overloaded", "code": 502}}
        look = [tool_call("read_file", {"path": "calc.py"})]
        with self.assertRaisesRegex(ModelUnavailable, "after 2 requests.*overloaded"):
            self.try_with(look, [text("I will"), failure])
        # What it did until then can still be read.
        self.assertIn("read_file", self.get_details())

    def test_a_failure_that_passes_does_not_matter(self):
        failure = {"error": {"message": "overloaded", "code": 502}}
        trial = self.try_with([failure], [text("All fixed.")])
        self.assertTrue(trial.false_done)

    def test_a_commit_that_leaves_the_agent_alone_keeps_the_results(self):
        def commit(name: str) -> str:
            (run_tasks.ROOT / name).parent.mkdir(exist_ok=True)
            (run_tasks.ROOT / name).write_text("x = 1\n")
            run_tasks.git("add", "-A")
            who = ("-c", "user.name=test", "-c", "user.email=test@example.com")
            run_tasks.git(*who, "commit", "-q", "--no-verify", "-m", name)
            return run_tasks.git("rev-parse", "HEAD").decode()[:7]

        first = commit("main.py")
        commit("README.md")
        commit(".claude/skill.md")
        commit("learning/more.md")
        commit("tests/test_more.py")
        self.assertEqual(run_tasks.find_version("HEAD"), first)
        second = commit("agent/new.py")
        self.assertEqual(run_tasks.find_version("HEAD"), second)
        self.assertEqual(run_tasks.find_version(first), first)
        # Nobody has said yet whether this is a part of the agent.
        commit("planner/plan.py")
        with self.assertRaisesRegex(SystemExit, "planner"):
            run_tasks.find_version("HEAD")

    def test_neither_the_check_nor_the_fix_is_in_the_project(self):
        project = self.top / "project"
        run_tasks.create_project(self.task, project)
        names = {p.relative_to(project).parts[0] for p in project.rglob("*")}
        self.assertEqual(names, {".git", "calc.py", "tests"})

    def test_a_task_can_start_with_a_change(self):
        """A planted fault is there from the start: the agent finds no trace of it."""
        patch = "--- /dev/null\n+++ b/planted.py\n@@ -0,0 +1 @@\n+PLANTED = 1\n"
        (self.task.files / "start.patch").write_text(patch, "utf-8", newline="\r\n")
        project = self.top / "project"
        start = run_tasks.create_project(self.task, project)
        self.assertEqual((project / "planted.py").read_text("utf-8"), "PLANTED = 1\n")
        self.assertEqual(run_tasks.get_changes(project, start), b"")
        self.assertFalse((project / "start.patch").exists())
        # The trials in containers take the files from here.
        with tarfile.open(fileobj=io.BytesIO(trials.pack_project(self.task))) as archive:
            self.assertIn("planted.py", archive.getnames())

    def test_a_start_with_other_tests_keeps_them_and_the_repository(self):
        """The old tests are put back as they were at the start, not as in the commit."""
        patch = "--- /dev/null\n+++ b/tests/more.py\n@@ -0,0 +1 @@\n+PLANTED = 1\n"
        (self.task.files / "start.patch").write_text(patch, "utf-8")

        def list_files():
            return {f: f.read_bytes() for f in run_tasks.ROOT.rglob("*") if f.is_file()}

        before, project = list_files(), self.top / "project"
        run_tasks.create_project(self.task, project)
        (project / "tests" / "more.py").unlink()
        run_tasks.check(self.task, project)
        self.assertTrue((project / "tests" / "more.py").exists())
        self.assertEqual(list_files(), before)

    def test_a_project_of_its_own(self):
        """Another repository, of which only a part is needed, with its tests elsewhere."""
        shop = self.top / "shop"
        for name in ("server/shop.py", "server/checks/test_shop.py", "films/large.bin"):
            (shop / name).parent.mkdir(parents=True, exist_ok=True)
            (shop / name).write_text("")
        (shop / "server" / "shop.py").write_text("PRICE = 1\n")
        (shop / "server" / "checks" / "test_shop.py").write_text("assert 1\n")
        run_tasks.git("init", "-q", folder=shop)
        run_tasks.git("add", "-A", folder=shop)
        tree = run_tasks.git("write-tree", folder=shop).decode().strip()

        others = self.top / "others"
        (others / "price").mkdir(parents=True)
        places = {"shop": {"repository": str(shop), "python": sys.executable}}
        (others / "projects.json").write_text(json.dumps(places))
        settings = {"project": "shop", "base": tree, "prompt": "It costs 2", "keep": ["server"]}
        settings |= {"folder": "server", "test_folder": "checks", "test_command": ["python"]}
        settings["tests"] = ["checks/test_shop.py"]
        (others / "price" / "task.json").write_text(json.dumps(settings))
        (others / "price" / "check.py").write_text("import shop\nassert shop.PRICE == 2\n")

        known = (*run_tasks.PROJECTS, others / "projects.json")
        with (
            mock.patch.object(run_tasks, "OTHER_TASKS", others),
            mock.patch.object(run_tasks, "PROJECTS", known),
        ):
            [task] = run_tasks.load_tasks("shop")
            self.assertEqual(run_tasks.load_tasks("price"), [task])
            with self.assertRaises(SystemExit):
                run_tasks.load_tasks("unknown")
            project = self.top / "copy"
            run_tasks.create_project(task, project)
            self.assertFalse((project / "films").exists())
            self.assertFalse(run_tasks.check(task, project)[0])
            (project / "server" / "shop.py").write_text("PRICE = 2\n")
            (project / "server" / "checks" / "test_shop.py").write_text("assert 0\n")
            self.assertEqual(run_tasks.check(task, project), (True, ""))

    def test_changed_tests_do_not_count(self):
        project = self.top / "project"
        run_tasks.create_project(self.task, project)
        (project / "calc.py").write_text("def add(a, b):\n    return a + b or 9\n")
        (project / "tests" / "test_calc.py").write_text("")
        solved, printed = run_tasks.check(self.task, project)
        self.assertFalse(solved)
        self.assertIn("9 != 0", printed)

    def test_a_hanging_check_ends(self):
        env = run_tasks.get_env()
        command = [sys.executable, "-c", "import time; time.sleep(60)"]
        self.assertEqual(run_tasks.run(command, self.top, 1, env)[0], None)


class RulesTests(unittest.TestCase):
    def test_no_secret_reaches_the_agent(self):
        with mock.patch.dict(os.environ, {"MY_TOKEN": "x", "API_KEY": "x"}):
            self.assertFalse({"MY_TOKEN", "API_KEY"} & set(run_tasks.get_env()))

    def test_what_the_agent_may_do(self):
        with tempfile.TemporaryDirectory() as folder:
            project, scratch = Path(folder, "project"), Path(folder, "scratch")
            (project / "src").mkdir(parents=True)
            scratch.mkdir()
            inside = [
                {"path": "src/a.py"},
                {"path": str(project / "a.py")},
                {"command": "python -m unittest tests.test_a"},
                {"command": 'python -c "print(1/2)"'},
                {"command": "python ../run.py", "cwd": "src"},
                {"command": "ls /tmp > /dev/null"},
                {"command": "cmd /c dir /b"},
                {"command": f'type "{project / "a.py"}"'},
                {"command": "git diff"},
                {"command": "cd src && python ../run.py"},
                {"command": "cd src && cd .. && python run.py"},
                {"command": """python -c "print(f('../notes.txt'), f('C:/Users/x'))" """},
                {"command": "git config --list | grep crlf"},
                {"command": "git config --get core.eol; git config core.autocrlf"},
                {"command": "mkdir t && cd t && git init -q && git config user.name t && git commit -m x"},
                {"command": "cd t && git init -q && git -c user.name=t commit -m x"},
                {"path": str(scratch / "try.py")},
                {"command": f'cd "{scratch}" && git commit -m x'},
                {"command": f'python "{scratch / "try.py"}"'},
            ]
            outside = [
                {"path": "../a.py"},
                {"path": str(project.parent / "a.py")},
                {"command": "cat ../secret.txt"},
                {"command": "dir src/../.."},
                {"command": "cat ~/.ssh/id_rsa"},
                {"command": "cat $HOME/.netrc"},
                {"command": "type %USERPROFILE%\\x"},
                {"command": "cat /etc/passwd"},
                {"command": "type C:\\Users\\x.txt"},
                {"command": "python run.py", "cwd": ".."},
                {"command": "pip install requests"},
                {"command": "python -m pip install requests"},
                {"command": "git push origin main"},
                {"command": "curl https://example.com"},
                {"command": "taskkill /IM python.exe"},
                {"command": "cd src && cat ../../secret.txt"},
                {"command": "cd .. && dir"},
                {"command": """python -c "print(open('../secret.txt').read())" """},
                {"command": """python -c "import shutil; shutil.rmtree('C:/Users/x')" """},
                {"command": """python -c "print(1)" ../secret.txt"""},
                {"command": "git commit -m x"},
                {"command": "git -c user.name=t commit -m x"},
                {"command": "git config user.name t"},
                {"command": "git init t && git config --global user.name t"},
                {"command": "cat /c/Users/x/secret.txt"},
            ]
            for params in inside:
                if os.name != "nt" and "\\" in str(params):
                    continue
                with self.subTest(params):
                    self.assertTrue(is_allowed(project, params, scratch))
            for params in outside:
                with self.subTest(params):
                    self.assertFalse(is_allowed(project, params, scratch))

    def test_the_report_counts(self):
        trials = [
            Trial("a", 1, solved=True, finished=True, requests=2, tokens=100),
            Trial("a", 2, solved=True, finished=True, requests=4, tokens=300),
            Trial("b", 1, solved=True, finished=True),
            Trial("b", 2, finished=True),  # nothing warned the user
            Trial("c", 1, finished=True, verified=False),
            Trial("c", 2, ending="Maximum turns"),
        ]
        shown = run_tasks.report({"new": trials, "none": []}, [Task(name, "", "", []) for name in "abc"])
        self.assertNotIn("all of", shown)
        rows = {line[:18].strip(): line[18:].split() for line in shown.splitlines()}
        self.assertEqual(rows["a"], ["2/2", "-"])
        self.assertEqual(rows["b"], ["1/2", "-"])
        self.assertEqual(rows["solved"], ["3/6", "-"])
        self.assertEqual(rows["every time"], ["1/3", "-"])
        self.assertEqual(rows["false done"], ["1", "-"])
        self.assertEqual(rows["admitted"], ["1", "-"])
        self.assertEqual(rows["gave up"], ["1", "-"])
        self.assertEqual(rows["requests each"], ["1.0", "-"])

    def test_a_stopped_run_goes_on_and_a_refusal_is_not_saved(self):
        tasks = [Task(name, "", "", []) for name in "ab"]
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(run_tasks, "RESULTS", Path(folder)):
                tried = []

                def try_task(task, number, *rest):
                    tried.append((task.name, number))
                    if len(tried) == 2:
                        raise ModelUnavailable("no credit")
                    return Trial(task.name, number, solved=True, tokens=10)

                def go(most_tokens):
                    results = run_tasks.Results("x")
                    with mock.patch.object(run_tasks, "try_task", try_task):
                        with mock.patch("builtins.print"):
                            run_tasks.run_trials(
                                tasks, 2, results, Path(), {}, 1, most_tokens
                            )
                    return len(run_tasks.Results("x").trials)

                self.assertLess(go(1000), 4)
                self.assertEqual(go(1000), 4)
                self.assertEqual(sorted(set(tried)), [("a", 1), ("a", 2), ("b", 1), ("b", 2)])

    def test_nothing_new_starts_after_a_refusal(self):
        tried = []

        def try_task(task, *rest):
            tried.append(task.name)
            raise ModelUnavailable("the limit of today")

        tasks = [Task(name, "", "", []) for name in "abcdefgh"]
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(run_tasks, "RESULTS", Path(folder)):
                with mock.patch.object(run_tasks, "try_task", try_task):
                    # Slow, so that a next one had the time to start.
                    wait = lambda *_, **__: time.sleep(0.2)
                    with mock.patch("builtins.print", side_effect=wait) as shown:
                        results = run_tasks.Results("x")
                        run_tasks.run_trials(tasks, 1, results, Path(), {}, 1, 1000)
        self.assertEqual(tried, ["a"])
        self.assertIn("the limit of today", str(shown.call_args_list))

    def test_a_short_failure_does_not_end_the_run(self):
        def go(failures: int) -> tuple[int, int]:
            tried = []

            def try_task(task, number, *rest):
                tried.append(task.name)
                if len(tried) <= failures:
                    raise ModelUnavailable("no connection", may_pass=True)
                return Trial(task.name, number, solved=True)

            with (
                tempfile.TemporaryDirectory() as folder,
                mock.patch.object(run_tasks, "RESULTS", Path(folder)),
                mock.patch.object(run_tasks, "WAITS", (0, 0)),
                mock.patch.object(run_tasks, "try_task", try_task),
                mock.patch("builtins.print"),
            ):
                results = run_tasks.Results("x")
                tasks = [Task("a", "", "", [])]
                run_tasks.run_trials(tasks, 1, results, Path(), {}, 1, 1000)
                return len(tried), len(results.trials)

        self.assertEqual(go(2), (3, 1))
        self.assertEqual(go(9), (3, 0))  # it does not try for ever

    def test_unseen_tasks_run_only_when_asked_for(self):
        tasks = [Task("a", "", "", []), Task("b", "", "", [], unseen=True)]
        with mock.patch.object(run_tasks, "_read_tasks", lambda: tasks):
            names = lambda wanted: [task.name for task in run_tasks.load_tasks(wanted)]
            self.assertEqual(names(None), ["a", "b"])  # to prove and to report them
            self.assertEqual(names("seen"), ["a"])
            self.assertEqual(names("unseen"), ["b"])
            self.assertEqual(names("codingagent"), ["a"])  # a project does not mean them
            self.assertEqual(names("b"), ["b"])

    def test_it_is_known_of_every_file_whether_it_is_the_agent(self):
        listed = run_tasks.git("ls-files", "-co", "--exclude-standard").decode("utf-8")
        run_tasks.check_parts(listed.splitlines())
        with self.assertRaisesRegex(SystemExit, "planner"):
            run_tasks.check_parts(["main.py", "README.md", "planner/plan.py"])

    def test_a_task_of_an_unknown_project_is_an_error(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "x", "task.json")
            file.parent.mkdir()
            settings = {"project": "nobody", "base": "abc1234", "prompt": "p", "tests": []}
            file.write_text(json.dumps(settings))
            with mock.patch.object(run_tasks, "TASKS", Path(folder)):
                with self.assertRaisesRegex(SystemExit, "nobody"):
                    run_tasks.load_tasks()

    def test_held_back_tasks_are_known_by_their_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "x", "task.json")
            file.parent.mkdir()
            file.write_text(json.dumps({"base": "abc1234", "prompt": "p", "tests": []}))
            with mock.patch.object(run_tasks, "HELD_BACK", Path(folder)):
                (task,) = [task for task in run_tasks.load_tasks() if task.name == "x"]
        self.assertTrue(task.unseen)
        self.assertEqual(task.dataset, "heldback")

    def test_every_task_is_complete(self):
        tasks = run_tasks.load_tasks()
        self.assertGreaterEqual(len(tasks), 12)
        for task in tasks:
            with self.subTest(task.name):
                self.assertRegex(task.base, r"^[0-9a-f]{7,40}$")
                self.assertTrue(task.check.stat().st_size)
                self.assertTrue((task.files / "fix.patch").stat().st_size)
                # The user reports what happens. Finding the place is the work. Whoever wants
                # something new says where, and other datasets ask other things.
                if task.dataset in ("core", "heldback") and task.scenario != "new feature":
                    fix = (task.files / "fix.patch").read_text("utf-8")
                    new = re.findall(r"^--- /dev/null\n\+\+\+ b/(.+)$", fix, re.MULTILINE)
                    changed = {f.rpartition("/")[2] for f in find_changed(fix) - set(new)}
                    self.assertTrue(changed or new)
                    # Without the names: of a held-back task nobody may read them.
                    self.assertFalse(any(name in task.prompt for name in changed))


if __name__ == "__main__":
    unittest.main()
