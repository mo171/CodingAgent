"""The files that the evals read and write, only as far as reading goes. How tasks are run
and judged is in tests/test_task_evals.py. No held-back task is read here."""

import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from evals import run_code_search, run_tasks, run_tool_choice

ROOT = Path(__file__).resolve().parent.parent


class FolderTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)


class TaskFileTests(FolderTestCase):
    GOOD = {"base": "abc1234", "prompt": "It breaks.", "tests": ["tests.test_a"], "project": "shop"}

    def read(self, settings: dict | str) -> list:
        """The task as it would be read from a folder of tasks."""
        tasks = self.folder / "tasks"
        (tasks / "one").mkdir(parents=True, exist_ok=True)
        text = settings if isinstance(settings, str) else json.dumps(settings)
        (tasks / "one" / "task.json").write_text(text, encoding="utf-8")
        nothing = self.folder / "nothing"
        with (
            mock.patch.object(run_tasks, "TASKS", tasks),
            mock.patch.object(run_tasks, "HELD_BACK", nothing),
            mock.patch.object(run_tasks, "OTHER_TASKS", nothing),
            mock.patch.object(run_tasks, "read_projects", return_value={"shop": {}}),
        ):
            return run_tasks.load_tasks()

    def test_a_task_is_read_as_it_is(self):
        [task] = self.read({**self.GOOD, "prompt": "Größe 👋", "keep": ["src"]})
        self.assertEqual((task.name, task.base), ("one", "abc1234"))
        self.assertEqual((task.prompt, task.keep), ("Größe 👋", ["src"]))
        self.assertEqual(task.tests, ["tests.test_a"])

    def test_a_mistake_in_a_task_stops_the_run(self):
        missing = {name: value for name, value in self.GOOD.items() if name != "prompt"}
        for name, settings in {
            "a field that does not exist": {**self.GOOD, "test": []},
            "a field that is missing": missing,
            "a file that was cut": json.dumps(self.GOOD)[:-5],
        }.items():
            with self.subTest(name), self.assertRaises((TypeError, ValueError, SystemExit)):
                self.read(settings)


class ResultFileTests(FolderTestCase):
    def test_trials_come_back_as_they_were(self):
        trials = [
            run_tasks.Trial("a", 1, solved=True, finished=True, tokens=5, refused=["é 👋\n"]),
            run_tasks.Trial("a", 2, verified=False, ending="Maximum turns"),
        ]
        with mock.patch.object(run_tasks, "RESULTS", self.folder):
            self.assertEqual(run_tasks.Results("x").trials, [])
            for trial in trials:
                run_tasks.Results("x").add(trial)
            self.assertEqual(run_tasks.Results("x").trials, trials)
            self.assertEqual(run_tasks.Results("y").trials, [])

    def test_answers_come_back_as_they_were(self):
        result = run_tool_choice.Result(
            "p", "exact", "Größe?", ["a/run.py"], ["grep(x)"], ["a/run.py"], "é 👋", True, 2, 30
        )
        with mock.patch.object(run_tool_choice, "RESULTS", self.folder / "new"):
            self.assertEqual(run_tool_choice.load_results("x"), [])
            run_tool_choice.save_result("x", result)
            run_tool_choice.save_result("x", result)
            self.assertEqual(run_tool_choice.load_results("x"), [result, result])


class QuestionTests(FolderTestCase):
    def assert_files(self, files: list[str]) -> None:
        self.assertTrue(files)
        for file in files:
            self.assertTrue((ROOT / file).is_file(), f"{file} does not exist")

    def test_every_question_can_be_answered(self):
        questions = run_code_search.QUESTIONS
        self.assertGreaterEqual(len(questions), 10)
        texts = [item["question"] for item in questions]
        self.assertEqual(len(set(texts)), len(texts))
        for item in questions:
            with self.subTest(item["question"]):
                self.assertEqual(set(item), {"type", "question", "files", "symbol"})
                self.assert_files(item["files"])

    def test_every_prompt_can_be_answered(self):
        # Only the prompts of this project. Others are private.
        shutil.copy(ROOT / "evals" / "prompts.json", self.folder)
        with mock.patch.object(run_tool_choice, "__file__", str(self.folder / "x.py")):
            prompts = run_tool_choice.load_prompts()
        self.assertGreaterEqual(len(prompts), 4)
        for prompt in prompts:
            with self.subTest(prompt.text):
                self.assertEqual(prompt.folder, ROOT)
                self.assertIn(prompt.type, {"exact", "idea", "usage", "change"})
                self.assertTrue(prompt.words)
                self.assert_files(prompt.files)

    def test_which_of_the_files_were_opened(self):
        def result(needed, opened=(), answer=""):
            return run_tool_choice.Result("p", "exact", "?", list(needed), [], list(opened), answer)

        nothing = result(["a/b.py"])
        self.assertEqual((nothing.precision, nothing.recall), (None, 0))
        half = result(["a/b.py", "c.py"], ["a/b.py", "x.py"])
        self.assertEqual((half.precision, half.recall), (0.5, 0.5))
        named = result(["a/b.py"], answer="It is in b.py.")
        self.assertEqual((named.precision, named.recall), (None, 1))


if __name__ == "__main__":
    unittest.main()
